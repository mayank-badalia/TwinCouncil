"""Celery worker — background compute and the watchdog heartbeat.

Two kinds of work belong off the request path:

* **The watchdog sweep**, which must run on a schedule whether or not anyone
  has the site open. An assumption that breaks at 03:00 should reopen the loop
  at 03:00, not when an operator next clicks something.
* **The recovery pipeline**, which takes tens of seconds. The API dispatches it
  to a thread today; routing it through Celery instead lets several incidents
  run concurrently without competing for the API process.

The worker shares the same `log_event` choke point as everything else, so its
activity appears in the browser's live feed through Redis — which is precisely
why the relay reads a stream rather than an in-process list.
"""

from __future__ import annotations

from typing import Any

from celery import Celery
from celery.schedules import crontab

from app.config import settings
from app.logging_setup import configure_stdlib_logging, log_error, log_event

celery_app = Celery("twincouncil", broker=settings.redis_url, backend=settings.redis_url)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    # A stuck simulation must not hold a worker slot forever.
    task_time_limit=600,
    task_soft_time_limit=540,
    worker_max_tasks_per_child=50,
    beat_schedule={
        "watchdog-sweep": {
            "task": "app.worker.tasks.watchdog_sweep",
            # Frequent enough to catch a breach while it still matters, sparse
            # enough not to burn the incident's tool budget on re-checks.
            "schedule": crontab(minute="*/5"),
        },
        "expire-approvals": {
            "task": "app.worker.tasks.expire_approvals",
            "schedule": crontab(minute="*/10"),
        },
    },
)


@celery_app.on_after_configure.connect
def _setup(sender: Any, **_: Any) -> None:
    """Route library logging through the same terminal as everything else."""
    configure_stdlib_logging()
    log_event("system", "Worker", "Celery worker ready")


@celery_app.task(name="app.worker.tasks.watchdog_sweep")
def watchdog_sweep() -> dict[str, Any]:
    """Check every due assumption and trigger scoped replans on breach."""
    from app.features.f5_governance import watchdog

    try:
        return watchdog.sweep()
    except Exception as exc:  # noqa: BLE001 — a failed sweep must not kill the beat
        log_error("Worker", "watchdog sweep failed", exc)
        return {"checked": 0, "breaches": 0, "replans": [], "error": str(exc)[:200]}


@celery_app.task(name="app.worker.tasks.expire_approvals")
def expire_approvals() -> dict[str, Any]:
    """Mark briefs past their deadline as expired.

    An approval that stays pending forever is indistinguishable from one nobody
    saw. Expiring it turns a non-decision into a breached assumption the
    watchdog can act on.
    """
    from app.features.f5_governance.approval import expire_overdue

    try:
        return {"expired": expire_overdue()}
    except Exception as exc:  # noqa: BLE001
        log_error("Worker", "approval expiry failed", exc)
        return {"expired": [], "error": str(exc)[:200]}


@celery_app.task(name="app.worker.tasks.run_pipeline")
def run_pipeline(incident_id: str) -> dict[str, Any]:
    """Investigate, convene the council, run the tournament, apply policy."""
    from app.db import repo
    from app.features.f2_investigation.investigator import investigate
    from app.features.f3_council.council import build_snapshot, convene
    from app.features.f4_tournament.tournament import run_tournament
    from app.features.f5_governance import governor

    try:
        incident = repo.load_incident(incident_id)
        if incident is None:
            return {"incident_id": incident_id, "error": "unknown incident"}

        investigation = investigate(incident)
        council = convene(investigation)
        snapshot, problem = build_snapshot(investigation)
        tournament = run_tournament(
            council, snapshot, problem, incident_id=incident_id,
            tool_calls_used=investigation.tool_calls_used,
            tool_budget=investigation.incident.tool_budget,
        )
        state = governor.govern(tournament, council, snapshot, incident_id=incident_id)
        return {"incident_id": incident_id, **state.summary()}
    except Exception as exc:  # noqa: BLE001
        log_error("Worker", f"pipeline failed for {incident_id}", exc)
        return {"incident_id": incident_id, "error": str(exc)[:300]}


@celery_app.task(name="app.worker.tasks.sync_graph")
def sync_graph() -> dict[str, int]:
    """Rebuild the Neo4j projection from PostgreSQL."""
    from app.graph.dependency_graph import sync_from_postgres

    return sync_from_postgres()
