"""Watched assumptions and automatic replanning — Feature 5, sub-features 4-5.

This is the capability the specification says converts the product from
automation into an agentic controller: executing a plan is not the end of the
incident. Every assumption the plan depends on becomes a scheduled check, and a
breach reopens the loop rather than being noticed by a human three days later.

The mechanism:

* Each assumption from the winning plan becomes a `WatchRecord` with a
  verification tool, a comparator, a threshold and a deadline.
* Redis holds a sorted set keyed by `next_check_at`, so finding what is due is
  a range query rather than a table scan — the pattern the resource map
  recommends for deadline queues.
* A due check calls the real tool and compares the real answer.
* A breach emits `assumption.breached` with old and new evidence, and the
  Replanning Agent reopens the narrowest branch that can fix it.

Scoping the replan matters. A supplier failing to deliver does not invalidate
the inventory reading or the production schedule, so re-running the entire
pipeline would waste the incident's remaining time and tool budget. The branch
chosen depends on what actually broke.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import redis
from sqlalchemy import select

from app.config import settings
from app.contracts import (
    Assumption,
    AssumptionStatus,
    IncidentStatus,
    RecoveryPlan,
    WatchedAssumption,
)
from app.db import repo
from app.db.models import WatchRecord
from app.db.session import serializable_scope, session_scope
from app.features.f5_governance import ledger
from app.logging_setup import log_error, log_event
from app.sandbox.tools import READ_TOOLS, ToolError

# Redis sorted set of pending checks, scored by their due timestamp.
WATCH_QUEUE = "twincouncil:watches"

# How often a holding assumption is re-checked. Frequent enough to catch a
# breach while it still matters, sparse enough not to burn the tool budget.
DEFAULT_CHECK_INTERVAL_SECONDS = 900

# An incident may only be replanned this many times before it escalates to a
# human instead. Without a cap the watchdog re-triggers on the same standing
# breach on every sweep — observed running to 54 replans on one incident,
# because nothing ever marked the breach as acted upon. A recovery that has
# failed five times is not going to be fixed by a sixth automatic attempt.
MAX_REPLANS_PER_INCIDENT = 5


def _redis() -> Any | None:
    """Connect to Redis for the deadline queue, degrading to database-only."""
    try:
        client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
        client.ping()
        return client
    except Exception:
        return None


def register_watches(
    plan: RecoveryPlan, assumptions: list[Assumption], *, incident_id: str
) -> list[WatchedAssumption]:
    """Convert the executed plan's assumptions into live monitoring rules.

    Only assumptions belonging to the winning plan are watched. The other
    plans' assumptions were mined for the tournament and are not commitments
    anyone made.
    """
    watches: list[WatchedAssumption] = []
    now = datetime.now(UTC)
    client = _redis()

    for assumption in assumptions:
        if assumption.plan_id != plan.plan_id:
            continue
        if assumption.verification_tool not in READ_TOOLS:
            log_event(
                "watchdog", "WatchdogAgent",
                f"cannot watch '{assumption.claim[:50]}': no tool "
                f"'{assumption.verification_tool}'",
                incident_id=incident_id, level="warning",
            )
            continue

        # First check lands early enough to matter but not before anything could
        # plausibly have changed.
        first_check = now + timedelta(
            seconds=min(
                DEFAULT_CHECK_INTERVAL_SECONDS,
                max(60, (assumption.verification_deadline - now).total_seconds() / 4),
            )
        )

        watch = WatchedAssumption(
            incident_id=incident_id,
            plan_id=plan.plan_id,
            assumption_id=assumption.assumption_id,
            claim=assumption.claim,
            verification_tool=assumption.verification_tool,
            check_parameters=_check_parameters(assumption, plan),
            comparator=assumption.comparator,
            threshold=assumption.threshold,
            deadline=assumption.verification_deadline,
            next_check_at=first_check,
            check_interval_seconds=DEFAULT_CHECK_INTERVAL_SECONDS,
            status=AssumptionStatus.PENDING,
            failure_action="reopen_plan_tournament",
        )
        watches.append(watch)

        with session_scope() as session:
            session.add(WatchRecord(
                id=watch.watch_id,
                incident_id=incident_id,
                plan_id=plan.plan_id,
                assumption_id=assumption.assumption_id,
                claim=watch.claim,
                verification_tool=watch.verification_tool,
                comparator=watch.comparator,
                threshold=watch.threshold,
                status=watch.status.value,
                deadline=watch.deadline,
                next_check_at=watch.next_check_at,
                payload=watch.model_dump(mode="json"),
            ))

        if client is not None:
            try:
                client.zadd(WATCH_QUEUE, {watch.watch_id: first_check.timestamp()})
            except Exception:
                pass

    incident = repo.load_incident(incident_id)
    if incident is not None:
        repo.save_incident(incident.model_copy(update={
            "status": IncidentStatus.WATCHING,
            "watched_assumption_ids": [w.watch_id for w in watches],
        }))

    ledger.append(
        incident_id=incident_id, actor="WatchdogAgent",
        action="assumptions_registered", category="watchdog",
        payload={
            "plan_id": plan.plan_id,
            "watches": [
                {"claim": w.claim, "tool": w.verification_tool,
                 "deadline": w.deadline.isoformat()}
                for w in watches
            ],
        },
    )
    log_event(
        "watchdog", "WatchdogAgent",
        f"monitoring {len(watches)} assumption(s) from the executed plan",
        incident_id=incident_id,
        data={"next_check": min((w.next_check_at for w in watches), default=None)},
    )
    return watches


def _check_parameters(assumption: Assumption, plan: RecoveryPlan) -> dict[str, Any]:
    """Work out what to call the verification tool with."""
    tool = assumption.verification_tool
    if tool in ("inventory.read", "production.schedule"):
        # The component is not on the assumption, so it is resolved from the
        # incident at check time. Returning empty is what signals that.
        return {}
    if tool == "purchase_order.read":
        # Named by supplier at mining time; `_recovery_po_for` resolves it to a
        # real order id once execution has created one.
        return {"po_id": assumption.subject_entity}
    if tool == "tracking.read":
        return {"po_id": assumption.subject_entity}
    if tool in ("supplier.messages", "supplier.profile"):
        return {"supplier_id": assumption.subject_entity}
    return {}


def _recovery_po_for(incident_id: str, supplier_id: str) -> str | None:
    """Find the recovery purchase order placed with a supplier for this incident.

    Assumptions are mined before execution, so they can only name the supplier.
    The order id is created when the plan runs, which is why the lookup happens
    at check time rather than at registration.
    """
    from app.db.models import PurchaseOrder

    with session_scope() as session:
        query = select(PurchaseOrder.id).where(
            PurchaseOrder.incident_id == incident_id,
            PurchaseOrder.is_recovery_order.is_(True),
        )
        if supplier_id.startswith("SUP-"):
            query = query.where(PurchaseOrder.supplier_id == supplier_id)
        return session.scalars(query.order_by(PurchaseOrder.created_at.desc())).first()


def _approval_settled(incident_id: str) -> bool:
    """Whether a human decision has already been recorded for this incident."""
    from app.db.models import ApprovalRecord

    with session_scope() as session:
        return session.scalars(
            select(ApprovalRecord.id).where(
                ApprovalRecord.incident_id == incident_id,
                ApprovalRecord.decision == "approved",
            )
        ).first() is not None


def check_watch(watch_id: str, *, component_id: str | None = None) -> dict[str, Any]:
    """Evaluate one watched assumption against live sandbox state.

    Returns a dict describing the outcome, including `breached` and the
    evidence behind it. A tool failure is reported as unresolved rather than as
    a breach: not knowing is different from knowing the assumption failed, and
    treating them alike would trigger spurious replans.
    """
    with session_scope() as session:
        record = session.get(WatchRecord, watch_id)
        if record is None:
            raise ValueError(f"unknown watch {watch_id}")
        incident_id = record.incident_id
        tool_name = record.verification_tool
        comparator = record.comparator
        threshold = record.threshold
        claim = record.claim
        parameters = dict(record.payload.get("check_parameters") or {})
        deadline = record.deadline

    # Approval assumptions are settled by the approval record itself. Reading
    # the supplier inbox to decide whether a manager approved something is not
    # a check, it is a category error — and an empty inbox reads as a breach.
    if "approval" in claim.lower():
        granted = _approval_settled(incident_id)
        with serializable_scope() as session:
            record = session.get(WatchRecord, watch_id)
            if record is not None:
                record.checks_performed += 1
                record.status = (
                    AssumptionStatus.SATISFIED.value if granted
                    else AssumptionStatus.BREACHED.value
                )
                if not granted:
                    record.breach_detected_at = datetime.now(UTC)
        return {
            "watch_id": watch_id, "incident_id": incident_id, "claim": claim,
            "tool": "approval_record", "observed": granted, "threshold": True,
            "comparator": "event_occurs", "breached": not granted, "resolved": True,
            "status": (
                AssumptionStatus.SATISFIED.value if granted
                else AssumptionStatus.BREACHED.value
            ),
        }

    tool = READ_TOOLS.get(tool_name)
    if tool is None:
        return {"watch_id": watch_id, "breached": False, "resolved": False,
                "reason": f"no tool '{tool_name}'"}

    # A supplier-delivery assumption names the SUPPLIER, because the recovery
    # purchase order does not exist until execution creates it. Resolve it now.
    if tool_name == "purchase_order.read":
        po_id = parameters.get("po_id")
        if not po_id or not str(po_id).startswith("PO-") or "<" in str(po_id):
            resolved = _recovery_po_for(incident_id, str(po_id or ""))
            if resolved is None:
                return {"watch_id": watch_id, "breached": False, "resolved": False,
                        "reason": f"no purchase order yet for '{po_id}'"}
            parameters = {"po_id": resolved}

    # Fill in the component when the parameters could not be derived at
    # registration time.
    if tool_name in ("inventory.read", "production.schedule") and not parameters:
        if component_id is None:
            incident = repo.load_incident(incident_id)
            component_id = incident.component_id if incident else None
        if component_id is None:
            return {"watch_id": watch_id, "breached": False, "resolved": False,
                    "reason": "component unknown"}
        parameters = {"component_id": component_id}

    try:
        answer = tool(**parameters, incident_id=incident_id)
    except ToolError as exc:
        log_error("WatchdogAgent", f"check failed for {watch_id}", exc,
                  incident_id=incident_id)
        return {"watch_id": watch_id, "breached": False, "resolved": False,
                "reason": str(exc)}

    observed, breached = _evaluate(tool_name, answer, comparator, threshold)
    now = datetime.now(UTC)
    expired = now > deadline

    # A commitment is not broken until it is late. "SUP-42 delivers 600 units
    # within 4 days" reads as zero delivered on day one, which is exactly what
    # an in-progress order looks like — treating that as a breach would reopen
    # the tournament seconds after execution, every time. Only once the
    # deadline has passed does an unmet threshold mean anything.
    if breached and not expired and comparator in ("gte", "lte", "eq"):
        breached = False

    with serializable_scope() as session:
        record = session.get(WatchRecord, watch_id)
        if record is None:
            raise ValueError(f"watch {watch_id} disappeared mid-check")
        record.checks_performed += 1
        if breached:
            record.status = AssumptionStatus.BREACHED.value
            record.breach_detected_at = now
        elif expired:
            # Reaching the deadline without a breach means the assumption held.
            record.status = AssumptionStatus.SATISFIED.value
        else:
            record.status = AssumptionStatus.HOLDING.value
            record.next_check_at = now + timedelta(
                seconds=int(
                    record.payload.get("check_interval_seconds")
                    or DEFAULT_CHECK_INTERVAL_SECONDS
                )
            )
        payload = dict(record.payload)
        payload["last_observed"] = observed
        record.payload = payload
        status = record.status

    result = {
        "watch_id": watch_id, "incident_id": incident_id, "claim": claim,
        "tool": tool_name, "observed": observed, "threshold": threshold,
        "comparator": comparator, "breached": breached, "resolved": True,
        "status": status,
    }

    if breached:
        ledger.append(
            incident_id=incident_id, actor="WatchdogAgent",
            action="assumption_breached", category="watchdog",
            payload={
                "claim": claim, "tool": tool_name,
                "observed": observed, "expected": threshold,
                "comparator": comparator,
            },
        )
        log_event(
            "watchdog", "WatchdogAgent",
            f"ASSUMPTION BREACHED — {claim[:70]}",
            incident_id=incident_id,
            data={"observed": observed, "expected": threshold},
            level="error",
        )
    else:
        log_event(
            "watchdog", "WatchdogAgent",
            f"assumption {status}: {claim[:60]}",
            incident_id=incident_id, data={"observed": observed},
        )
    return result


def _evaluate(
    tool_name: str, answer: Any, comparator: str, threshold: float | None
) -> tuple[Any, bool]:
    """Extract the measured value from a tool response and test the predicate."""
    observed: Any = None

    if tool_name == "inventory.read" and isinstance(answer, dict):
        readings = answer.get("readings") or []
        observed = readings[0]["usable_quantity"] if readings else None
    elif tool_name == "purchase_order.read" and isinstance(answer, dict):
        observed = answer.get("delivered_quantity", 0)
    elif tool_name == "tracking.read" and isinstance(answer, dict):
        observed = answer.get("physically_moved")
    elif tool_name == "production.schedule" and isinstance(answer, list):
        observed = len(answer)
    elif isinstance(answer, list):
        observed = len(answer)
    elif isinstance(answer, dict):
        observed = answer.get("available") or answer.get("quantity")

    if observed is None:
        return observed, False

    if comparator == "gte" and threshold is not None:
        return observed, float(observed) < float(threshold)
    if comparator == "lte" and threshold is not None:
        return observed, float(observed) > float(threshold)
    if comparator == "eq" and threshold is not None:
        return observed, float(observed) != float(threshold)
    if comparator == "event_occurs":
        return observed, not bool(observed)
    if comparator == "event_absent":
        return observed, bool(observed)
    return observed, False


def due_watches(limit: int = 50) -> list[str]:
    """Return watch ids whose next check is due, soonest first."""
    now = datetime.now(UTC)
    client = _redis()

    if client is not None:
        try:
            ids = client.zrangebyscore(WATCH_QUEUE, 0, now.timestamp(), start=0, num=limit)
            if ids:
                return list(ids)
        except Exception:
            pass

    # Redis is a convenience, not the record. The database always knows.
    with session_scope() as session:
        return list(session.scalars(
            select(WatchRecord.id)
            .where(
                WatchRecord.next_check_at <= now,
                WatchRecord.status.in_((
                    AssumptionStatus.PENDING.value, AssumptionStatus.HOLDING.value,
                )),
            )
            .order_by(WatchRecord.next_check_at.asc())
            .limit(limit)
        ).all())


def _retire_watches(incident_id: str, *, reason: str) -> int:
    """Close out an incident's watches so they cannot re-fire.

    A breached watch left in place is re-detected on every sweep, which is how
    one standing failure became fifty-four replans. The replacement plan
    registers a fresh set when it executes.
    """
    from sqlalchemy import update as sql_update

    with session_scope() as session:
        result = session.execute(
            sql_update(WatchRecord)
            .where(
                WatchRecord.incident_id == incident_id,
                WatchRecord.status.in_((
                    AssumptionStatus.PENDING.value,
                    AssumptionStatus.HOLDING.value,
                    AssumptionStatus.BREACHED.value,
                )),
            )
            .values(status=AssumptionStatus.EXPIRED.value)
        )
        retired = int(result.rowcount or 0)

    client = _redis()
    if client is not None:
        try:
            client.delete(WATCH_QUEUE)
        except Exception:
            pass

    if retired:
        log_event(
            "watchdog", "WatchdogAgent",
            f"retired {retired} watch(es): {reason}",
            incident_id=incident_id,
        )
    return retired


def scope_replan(breach: dict[str, Any]) -> tuple[str, str]:
    """Decide which branch to reopen for a given breach.

    Returns `(branch, reason)`. Reopening the narrowest branch that can fix the
    problem is the difference between a controller that adapts and one that
    restarts — the incident's remaining time and tool budget do not survive a
    full re-run of every feature.
    """
    tool = breach.get("tool", "")

    if tool in ("purchase_order.read", "tracking.read"):
        return "investigation", (
            "a supplier commitment failed, so the recovery needs fresh quotes and a "
            "new supplier position before any plan can be rebuilt"
        )
    if tool == "inventory.read":
        return "radar", (
            "the stock position that every plan was built on has changed, so impact "
            "and severity must be recalculated first"
        )
    if tool == "production.schedule":
        return "council", (
            "production requirements changed but the evidence still holds, so only "
            "the plans need rebuilding"
        )
    return "council", "plan assumptions no longer hold; rebuilding the plan set"


def trigger_replan(breach: dict[str, Any]) -> dict[str, Any]:
    """Mark the incident for replanning and record why.

    Deliberately does not run the replan inline. The caller — the API endpoint
    or the Celery worker — owns that, because reopening the loop from inside a
    watchdog check would nest the whole pipeline inside a monitoring call.
    """
    incident_id = breach["incident_id"]
    branch, reason = scope_replan(breach)

    incident = repo.load_incident(incident_id)
    if incident is None:
        return {"incident_id": incident_id, "reopened": False,
                "reason": "incident not found"}

    if incident.replan_count >= MAX_REPLANS_PER_INCIDENT:
        # Stop and escalate rather than looping. Retiring the watches is what
        # actually breaks the cycle: a breach left in `breached` re-fires on
        # every subsequent sweep.
        _retire_watches(incident_id, reason="replan limit reached")
        repo.save_incident(incident.model_copy(update={
            "status": IncidentStatus.FAILED,
            "current_risks": [
                *incident.current_risks,
                f"automatic recovery abandoned after {incident.replan_count} "
                f"replans; escalated for human intervention",
            ],
        }))
        ledger.append(
            incident_id=incident_id, actor="ReplanningAgent",
            action="replan_limit_reached", category="watchdog",
            payload={
                "replan_count": incident.replan_count,
                "limit": MAX_REPLANS_PER_INCIDENT,
                "breached_claim": breach.get("claim"),
            },
        )
        log_event(
            "watchdog", "ReplanningAgent",
            f"ESCALATING — {incident.replan_count} replans without a stable "
            f"recovery; a human needs to intervene",
            incident_id=incident_id, level="error",
        )
        return {
            "incident_id": incident_id, "reopened": False,
            "escalated": True,
            "reason": f"replan limit of {MAX_REPLANS_PER_INCIDENT} reached",
            "replan_count": incident.replan_count,
        }

    # The breach has now been acted on. Retiring the watches stops the same
    # standing breach from triggering a fresh replan on the next sweep; the
    # replacement plan registers its own.
    _retire_watches(incident_id, reason="superseded by replan")

    updated = repo.save_incident(incident.model_copy(update={
        "status": IncidentStatus.REPLANNING,
        "replan_count": incident.replan_count + 1,
        "current_risks": [
            *incident.current_risks,
            f"assumption breached: {breach.get('claim', '')[:90]}",
        ],
    }))

    ledger.append(
        incident_id=incident_id, actor="ReplanningAgent",
        action="replan_triggered", category="watchdog",
        payload={
            "branch": branch, "reason": reason,
            "breached_claim": breach.get("claim"),
            "observed": breach.get("observed"),
            "expected": breach.get("threshold"),
            "replan_count": updated.replan_count,
        },
        incident_version=updated.version,
    )
    log_event(
        "watchdog", "ReplanningAgent",
        f"REPLANNING from '{branch}' (replan #{updated.replan_count}) — {reason}",
        incident_id=incident_id,
        data={"breached": breach.get("claim", "")[:80]},
        level="warning",
    )
    return {
        "incident_id": incident_id, "reopened": True, "branch": branch,
        "reason": reason, "replan_count": updated.replan_count,
    }


# How long one sweep may hold the lock before another may start. Longer than a
# sweep takes, short enough that a crashed worker frees it quickly.
SWEEP_LOCK_SECONDS = 120


def sweep(*, limit: int = 50) -> dict[str, Any]:
    """Check everything due and trigger replans for breaches.

    The watchdog's main loop, called by the Celery beat schedule or the API.

    Only one sweep runs at a time. Two overlapping sweeps evaluate the same
    watches and write the same rows, which produced a stream of serialization
    conflicts and failed sweeps once the beat schedule and manual triggers
    started overlapping.
    """
    client = _redis()
    lock = None
    if client is not None:
        try:
            lock = client.set(
                "twincouncil:sweep-lock", "1", nx=True, ex=SWEEP_LOCK_SECONDS
            )
            if not lock:
                return {
                    "checked": 0, "breaches": 0, "replans": [],
                    "skipped": "another sweep is already running",
                }
        except Exception:
            client = None

    try:
        return _sweep_inner(limit=limit)
    finally:
        if client is not None and lock:
            try:
                client.delete("twincouncil:sweep-lock")
            except Exception:
                pass


def _sweep_inner(*, limit: int = 50) -> dict[str, Any]:
    """The sweep body, run under the lock above."""
    ids = due_watches(limit=limit)
    checked = 0
    breaches: list[dict[str, Any]] = []

    for watch_id in ids:
        try:
            result = check_watch(watch_id)
        except ValueError:
            continue
        checked += 1
        if result.get("breached"):
            breaches.append(result)

    # One replan per incident, however many assumptions broke. Several
    # assumptions failing together is usually one underlying event — a supplier
    # missing its commitment breaks the delivery, the quantity and the schedule
    # at once — and triggering a separate replan for each would inflate the
    # replan count and reopen the loop repeatedly for a single cause.
    by_incident: dict[str, list[dict[str, Any]]] = {}
    for breach in breaches:
        by_incident.setdefault(breach["incident_id"], []).append(breach)

    replans = []
    for incident_id, incident_breaches in by_incident.items():
        # Reopen the earliest branch any breach requires: an inventory
        # correction invalidates more than a supplier slip, so radar beats
        # investigation beats council.
        order = {"radar": 0, "investigation": 1, "council": 2}
        widest = min(
            incident_breaches,
            key=lambda b: order.get(scope_replan(b)[0], 3),
        )
        widest = {
            **widest,
            "claim": "; ".join(b.get("claim", "")[:60] for b in incident_breaches),
        }
        replans.append(trigger_replan(widest))

    if checked:
        log_event(
            "watchdog", "WatchdogAgent",
            f"sweep: {checked} assumption(s) checked, {len(breaches)} breached",
            data={"replans_triggered": len(replans)},
            level="warning" if breaches else "info",
        )
    return {"checked": checked, "breaches": len(breaches), "replans": replans}
