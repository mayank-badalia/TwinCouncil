"""TwinCouncil HTTP API and live event socket.

Every feature is reachable here, and every response carries the real output of
the real engine — there is no demo mode and no canned data. The endpoints
mirror the product's six screens:

    /api/incidents              Control Room
    /api/incidents/{id}         Incident Workspace
    /api/incidents/{id}/council Council Chamber
    /api/incidents/{id}/tournament  Simulation Replay
    /api/approvals              Approval Console
    /api/incidents/{id}/audit   Audit Trail

Long-running work — investigation, the council, the tournament — is dispatched
to a background thread and reported over the WebSocket as it happens, because a
tournament takes ten seconds and an HTTP request that blocks that long tells
the operator nothing while it waits.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.auth import accounts
from app.config import settings
from app.contracts import ApprovalDecision
from app.db import repo
from app.db.session import check_database, init_database, session_scope
from app.features.f5_governance import ledger, receipts, watchdog
from app.logging_setup import configure_stdlib_logging, current_log_file, log_event
from app.realtime.stream import hub

app = FastAPI(
    title="TwinCouncil",
    description=(
        "Autonomous multi-agent supply-chain disruption controller with "
        "adversarial plan testing"
    ),
    version="1.0.0",
)

# The tunnelled front-end origin is not known until cloudflared assigns one, so
# trycloudflare subdomains are matched by pattern rather than listed. This only
# decides which origins a browser may issue requests from; every endpoint still
# requires a bearer token.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        settings.frontend_origin,
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    # Tunnel hostnames rotate on every restart and Vercel mints a new
    # deployment hostname per push, so both are matched by shape rather than
    # listed. Neither grants access on its own — every endpoint still requires
    # a bearer token.
    allow_origin_regex=(
        r"https://([a-z0-9-]+\.trycloudflare\.com|[a-z0-9-]+\.vercel\.app)"
    ),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

security = HTTPBearer(auto_error=False)

# In-flight pipeline runs, keyed by incident. Prevents two councils convening
# for the same incident because an operator clicked twice.
_running: dict[str, str] = {}

# The most recent pipeline artefacts per incident, so the council and
# tournament screens can render without recomputing.
_artefacts: dict[str, dict[str, Any]] = {}


# ===========================================================================
# Lifecycle
# ===========================================================================


@app.on_event("startup")
async def startup() -> None:
    """Prepare the schema, seed if empty, and start the live relay."""
    configure_stdlib_logging()
    init_database()

    from sqlalchemy import func, select

    from app.db.models import Component
    from app.db.seed import seed_sandbox

    with session_scope() as session:
        if not session.scalar(select(func.count(Component.id))):
            seed_sandbox(session)

    from app.graph.dependency_graph import sync_from_postgres

    with contextlib.suppress(Exception):
        sync_from_postgres()

    await hub.start()
    log_event(
        "system", "API",
        f"TwinCouncil API ready on port {settings.api_port}",
        data={"log_file": current_log_file(), "llm": settings.llm_configured},
    )


@app.on_event("shutdown")
async def shutdown() -> None:
    """Release the event relay."""
    await hub.stop()


# ===========================================================================
# Auth
# ===========================================================================


class SignupBody(BaseModel):
    email: str
    password: str
    full_name: str = ""
    role: str = "procurement_manager"


class LoginBody(BaseModel):
    email: str
    password: str


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> dict[str, Any]:
    """Resolve the caller from their bearer token."""
    if credentials is None:
        raise HTTPException(401, "authentication required")
    try:
        return accounts.verify_token(credentials.credentials)
    except accounts.AuthError as exc:
        raise HTTPException(401, str(exc)) from exc


@app.post("/api/auth/signup")
def signup(body: SignupBody) -> dict[str, Any]:
    """Create an account."""
    try:
        account = accounts.signup(
            body.email, body.password, full_name=body.full_name, role=body.role
        )
    except accounts.AuthError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {**account, **accounts.login(body.email, body.password)}


@app.post("/api/auth/login")
def login(body: LoginBody) -> dict[str, Any]:
    """Exchange credentials for a session token."""
    try:
        return accounts.login(body.email, body.password)
    except accounts.AuthError as exc:
        raise HTTPException(401, str(exc)) from exc


@app.get("/api/auth/me")
def me(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """The signed-in account and everything it has done."""
    return accounts.workspace(user["user_id"])


# ===========================================================================
# Control Room
# ===========================================================================


@app.get("/api/health")
def health() -> dict[str, Any]:
    """Component-by-component readiness, for the status bar."""
    from app.graph.dependency_graph import check_graph
    from app.llm.cerebras import llm
    from app.ml.contradiction import model_status as nli_status
    from app.ml.reliability import model_status as reliability_status

    database_ok, database_detail = check_database()
    graph_ok, graph_detail = check_graph()
    llm_ok, llm_detail = llm.health()

    return {
        "status": "ok" if database_ok else "degraded",
        "postgres": {"ok": database_ok, "detail": database_detail},
        "neo4j": {"ok": graph_ok, "detail": graph_detail},
        "llm": {"ok": llm_ok, "models": llm_detail, "usage": llm.usage()},
        "nli_model": nli_status(),
        "reliability_model": reliability_status(),
        "websocket_clients": hub.client_count,
        "log_file": current_log_file(),
        "time": datetime.now(UTC).isoformat(),
    }


@app.get("/api/incidents")
def list_incidents(
    open_only: bool = False, user: dict[str, Any] = Depends(current_user)
) -> list[dict[str, Any]]:
    """Active disruptions for the Control Room."""
    return repo.list_incidents(open_only=open_only)


@app.get("/api/incidents/{incident_id}")
def get_incident(
    incident_id: str, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """Full incident state plus its evidence, for the Incident Workspace."""
    incident = repo.load_incident(incident_id)
    if incident is None:
        raise HTTPException(404, f"unknown incident {incident_id}")

    from app.graph.dependency_graph import incident_subgraph

    return {
        "incident": incident.model_dump(mode="json"),
        "evidence": repo.load_evidence(incident_id),
        "subgraph": incident_subgraph(incident.component_id),
        "running": _running.get(incident_id),
    }


@app.get("/api/sandbox")
def sandbox_state(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """The simulated operational environment, for the Simulation Replay screen."""
    from sqlalchemy import select

    from app.db.models import (
        BudgetState, Component, ProductionOrder, PurchaseOrder, Supplier,
    )

    with session_scope() as session:
        return {
            "suppliers": [
                {
                    "supplier_id": s.id, "name": s.name, "city": s.city,
                    "quality_score": s.quality_score,
                    "on_time_delivery_rate": s.on_time_delivery_rate,
                    "certifications": s.certifications.get("list", []),
                    "is_original_supplier": s.is_original_supplier,
                }
                for s in session.scalars(select(Supplier)).all()
            ],
            "components": [
                {"component_id": c.id, "name": c.name, "criticality": c.criticality,
                 "safety_stock": c.safety_stock, "daily_consumption": c.daily_consumption}
                for c in session.scalars(select(Component)).all()
            ],
            "purchase_orders": [
                {"po_id": p.id, "supplier_id": p.supplier_id,
                 "component_id": p.component_id, "quantity": p.quantity,
                 "status": p.status, "is_recovery_order": p.is_recovery_order}
                for p in session.scalars(
                    select(PurchaseOrder).order_by(PurchaseOrder.created_at.desc()).limit(40)
                ).all()
            ],
            "production_orders": [
                {"production_order_id": o.id, "priority": o.priority,
                 "required_quantity": o.required_quantity, "value": o.value,
                 "status": o.status, "delay_hours": o.delay_hours}
                for o in session.scalars(select(ProductionOrder)).all()
            ],
            "budget": [
                {"period": b.period, "total": b.total_budget, "committed": b.committed,
                 "available": b.total_budget - b.committed,
                 "approval_threshold": b.approval_threshold}
                for b in session.scalars(select(BudgetState)).all()
            ],
        }


# ===========================================================================
# The pipeline
# ===========================================================================


class ScanBody(BaseModel):
    component_id: str | None = Field(
        default=None, description="Scan one component, or all delayed orders when omitted"
    )


@app.post("/api/scan")
def scan(
    body: ScanBody, user: dict[str, Any] = Depends(current_user)
) -> list[dict[str, Any]]:
    """Run the Sentinel monitoring pass — Feature 1."""
    from app.features.f1_radar.radar import scan_all, scan_component

    accounts.record_activity(user["user_id"], "radar.scan")
    if body.component_id:
        return [scan_component(body.component_id, user_id=user["user_id"]).to_dict()]
    return [r.to_dict() for r in scan_all(user_id=user["user_id"])]


def _run_pipeline(incident_id: str, user_id: str) -> None:
    """Investigation, council and tournament, in a background thread."""
    from app.features.f2_investigation.investigator import investigate
    from app.features.f3_council.council import build_snapshot, convene
    from app.features.f4_tournament.tournament import run_tournament

    try:
        incident = repo.load_incident(incident_id)
        if incident is None:
            return

        _running[incident_id] = "investigating"
        investigation = investigate(incident)

        _running[incident_id] = "planning"
        council = convene(investigation)
        snapshot, problem = build_snapshot(investigation)

        _running[incident_id] = "tournament"
        tournament = run_tournament(
            council, snapshot, problem, incident_id=incident_id,
            tool_calls_used=investigation.tool_calls_used,
            tool_budget=investigation.incident.tool_budget,
        )

        _artefacts[incident_id] = {
            "investigation": investigation,
            "council": council,
            "snapshot": snapshot,
            "problem": problem,
            "tournament": tournament,
        }

        _running[incident_id] = "governing"
        from app.features.f5_governance import governor

        state = governor.govern(
            tournament, council, snapshot, incident_id=incident_id
        )
        _artefacts[incident_id]["governance"] = state
    except Exception as exc:  # noqa: BLE001 — a pipeline failure must surface, not vanish
        log_event(
            "error", "Pipeline", f"pipeline failed: {exc}",
            incident_id=incident_id, level="error",
        )
    finally:
        _running.pop(incident_id, None)


@app.post("/api/incidents/{incident_id}/run")
async def run_pipeline(
    incident_id: str, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """Investigate, convene the council, run the tournament, apply policy.

    Returns immediately; progress arrives over the WebSocket.
    """
    if repo.load_incident(incident_id) is None:
        raise HTTPException(404, f"unknown incident {incident_id}")
    if incident_id in _running:
        raise HTTPException(409, f"already running: {_running[incident_id]}")

    accounts.record_activity(
        user["user_id"], "pipeline.run", incident_id=incident_id
    )
    asyncio.get_running_loop().run_in_executor(
        None, _run_pipeline, incident_id, user["user_id"]
    )
    return {"incident_id": incident_id, "started": True}


@app.get("/api/incidents/{incident_id}/council")
def get_council(
    incident_id: str, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """The competing plans — Council Chamber."""
    from sqlalchemy import select

    from app.db.models import PlanRecord

    with session_scope() as session:
        # Only the most recent council run. A replanned incident keeps older
        # runs for the audit trail, but showing them alongside the current set
        # made the screen look like it was serving stale data — because it was.
        newest = session.scalars(
            select(PlanRecord.council_run_id)
            .where(PlanRecord.incident_id == incident_id)
            .order_by(PlanRecord.created_at.desc())
            .limit(1)
        ).first()
        if newest is None:
            return {"incident_id": incident_id, "council_run_id": None, "plans": []}

        plans = session.scalars(
            select(PlanRecord)
            .where(
                PlanRecord.incident_id == incident_id,
                PlanRecord.council_run_id == newest,
            )
            .order_by(PlanRecord.created_at.desc())
        ).all()
        return {
            "incident_id": incident_id,
            "council_run_id": newest,
            "plans": [
                {
                    "plan_id": p.id, "planner": p.planner, "version": p.version,
                    "estimated_cost": p.estimated_cost,
                    "expected_production_saved": p.expected_production_saved,
                    "feasible": p.feasible, "rejected": p.rejected,
                    "rejection_reason": p.rejection_reason,
                    "plan_hash": p.plan_hash, "payload": p.payload,
                }
                for p in plans
            ],
        }


@app.get("/api/incidents/{incident_id}/tournament")
def get_tournament(
    incident_id: str, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """Scores, scenarios and simulation runs — Simulation Replay."""
    from sqlalchemy import select

    from app.db.models import SimulationRun, TournamentRecord

    with session_scope() as session:
        record = session.scalars(
            select(TournamentRecord)
            .where(TournamentRecord.incident_id == incident_id)
            .order_by(TournamentRecord.created_at.desc())
        ).first()
        if record is None:
            return {"incident_id": incident_id, "tournament": None, "runs": []}

        runs = session.scalars(
            select(SimulationRun).where(SimulationRun.tournament_id == record.id)
        ).all()
        return {
            "incident_id": incident_id,
            "tournament": record.payload,
            "runs": [r.payload for r in runs],
        }


# ===========================================================================
# Approval Console
# ===========================================================================


class DecisionBody(BaseModel):
    decision: str = Field(description="approved, rejected, request_cheaper or request_safer")
    note: str | None = None


@app.get("/api/approvals")
def list_approvals(
    pending_only: bool = True, user: dict[str, Any] = Depends(current_user)
) -> list[dict[str, Any]]:
    """Briefs awaiting a decision."""
    from sqlalchemy import select

    from app.db.models import ApprovalRecord

    watchdog_expired = []
    with contextlib.suppress(Exception):
        from app.features.f5_governance.approval import expire_overdue

        watchdog_expired = expire_overdue()

    with session_scope() as session:
        query = select(ApprovalRecord).order_by(ApprovalRecord.created_at.desc())
        if pending_only:
            query = query.where(ApprovalRecord.decision == "pending")
        return [
            {
                "brief_id": r.id, "incident_id": r.incident_id, "plan_id": r.plan_id,
                "decision": r.decision, "deadline": r.deadline.isoformat(),
                "decided_by": r.decided_by,
                "expired_this_request": r.id in watchdog_expired,
                "brief": r.payload,
                "can_decide": user["role"] in (r.payload.get("required_roles") or []),
            }
            for r in session.scalars(query).all()
        ]


@app.post("/api/approvals/{brief_id}/decide")
def decide(
    brief_id: str, body: DecisionBody, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """Record a human decision and continue the governance loop."""
    from app.features.f5_governance import approval, governor

    try:
        decision = ApprovalDecision(body.decision)
    except ValueError as exc:
        raise HTTPException(400, f"unknown decision '{body.decision}'") from exc

    try:
        outcome = approval.record_decision(
            brief_id, decision, user_id=user["user_id"], note=body.note
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

    incident_id = None
    with session_scope() as session:
        from app.db.models import ApprovalRecord

        record = session.get(ApprovalRecord, brief_id)
        incident_id = record.incident_id if record else None

    result: dict[str, Any] = {"outcome": outcome.model_dump(mode="json")}

    artefacts = _artefacts.get(incident_id or "")
    if artefacts and incident_id:
        state = governor.resume_after_approval(
            outcome, artefacts["tournament"], artefacts["council"],
            incident_id=incident_id,
        )
        artefacts["governance"] = state
        result["governance"] = state.summary()
    else:
        result["note"] = (
            "decision recorded; the pipeline artefacts are no longer in memory, "
            "so re-run the incident to execute"
        )
    return result


# ===========================================================================
# Watchdog and audit
# ===========================================================================


@app.post("/api/watchdog/sweep")
def sweep(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """Check every due assumption and replan on breach — Feature 5."""
    accounts.record_activity(user["user_id"], "watchdog.sweep")
    return watchdog.sweep()


@app.get("/api/incidents/{incident_id}/watches")
def list_watches(
    incident_id: str, user: dict[str, Any] = Depends(current_user)
) -> list[dict[str, Any]]:
    """Assumptions currently being monitored."""
    from sqlalchemy import select

    from app.db.models import WatchRecord

    with session_scope() as session:
        return [
            {
                "watch_id": w.id, "claim": w.claim, "status": w.status,
                "tool": w.verification_tool, "comparator": w.comparator,
                "threshold": w.threshold,
                "checks_performed": w.checks_performed,
                "deadline": w.deadline.isoformat(),
                "next_check_at": w.next_check_at.isoformat(),
                "breach_detected_at": (
                    w.breach_detected_at.isoformat() if w.breach_detected_at else None
                ),
            }
            for w in session.scalars(
                select(WatchRecord).where(WatchRecord.incident_id == incident_id)
            ).all()
        ]


@app.get("/api/incidents/{incident_id}/audit")
def audit(
    incident_id: str, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """The complete hash-linked decision trail, with verification."""
    intact, message, entries = ledger.verify_chain(incident_id)
    return {
        "incident_id": incident_id,
        "intact": intact,
        "verification": message,
        "entries": entries,
        "trail": ledger.read_trail(incident_id),
        "receipt": receipts.verify_receipt(incident_id),
    }


# ===========================================================================
# Disruption injection — the Simulation Replay screen's controls
# ===========================================================================


class InjectBody(BaseModel):
    kind: str = Field(
        description=(
            "inventory_correction, supplier_withdraws, demand_spike, "
            "tracking_contradiction or quality_failure"
        )
    )
    component_id: str = "COMP-104"
    magnitude: float = Field(default=0.2, ge=0.0, le=1.0)


@app.post("/api/inject")
def inject(
    body: InjectBody, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """Inject a disruption into the sandbox so judges can watch it replan.

    Writes to the real sandbox tables, so the change is picked up by the same
    tools every agent uses — nothing about the injection is special-cased.
    """
    from sqlalchemy import select

    from app.db.models import InventoryRecord, PurchaseOrder, TrackingEvent

    accounts.record_activity(user["user_id"], f"inject.{body.kind}")
    now = datetime.now(UTC)

    with session_scope() as session:
        if body.kind == "inventory_correction":
            latest = session.scalars(
                select(InventoryRecord)
                .where(
                    InventoryRecord.component_id == body.component_id,
                    InventoryRecord.source == "warehouse",
                )
                .order_by(InventoryRecord.observed_at.desc())
            ).first()
            if latest is None:
                raise HTTPException(404, f"no stock record for {body.component_id}")
            lost = int(latest.usable_quantity * body.magnitude)
            session.add(InventoryRecord(
                component_id=body.component_id, source="warehouse",
                quantity=latest.quantity - lost,
                usable_quantity=latest.usable_quantity - lost,
                observed_at=now,
                note=f"Cycle count correction: {lost} units written off",
            ))
            detail = {"units_written_off": lost,
                      "new_usable": latest.usable_quantity - lost}

        elif body.kind == "supplier_withdraws":
            order = session.scalars(
                select(PurchaseOrder)
                .where(
                    PurchaseOrder.component_id == body.component_id,
                    PurchaseOrder.is_recovery_order.is_(True),
                    PurchaseOrder.status.in_(("open", "reserved")),
                )
                .order_by(PurchaseOrder.created_at.desc())
            ).first()
            if order is None:
                raise HTTPException(404, "no open recovery order to withdraw")
            order.status = "cancelled"
            detail = {"po_id": order.id, "supplier_id": order.supplier_id,
                      "quantity_lost": order.quantity}

        elif body.kind == "tracking_contradiction":
            session.add(TrackingEvent(
                po_id="PO-7712", carrier="BlueDart Surface",
                tracking_reference="BD-4471908", event_type="exception",
                location="Pune Hub", occurred_at=now,
            ))
            detail = {"po_id": "PO-7712", "event": "exception"}

        elif body.kind == "demand_spike":
            from app.db.models import ProductionOrder

            orders = session.scalars(
                select(ProductionOrder).where(
                    ProductionOrder.component_id == body.component_id
                )
            ).all()
            for order in orders:
                order.required_quantity = int(
                    order.required_quantity * (1 + body.magnitude)
                )
            detail = {"orders_increased": len(orders), "by": f"{body.magnitude:.0%}"}

        elif body.kind == "quality_failure":
            latest = session.scalars(
                select(InventoryRecord)
                .where(
                    InventoryRecord.component_id == body.component_id,
                    InventoryRecord.source == "warehouse",
                )
                .order_by(InventoryRecord.observed_at.desc())
            ).first()
            if latest is None:
                raise HTTPException(404, f"no stock record for {body.component_id}")
            quarantined = int(latest.usable_quantity * body.magnitude)
            session.add(InventoryRecord(
                component_id=body.component_id, source="warehouse",
                quantity=latest.quantity,
                usable_quantity=latest.usable_quantity - quarantined,
                observed_at=now,
                note=f"Quality hold: {quarantined} units quarantined",
            ))
            detail = {"quarantined": quarantined}

        else:
            raise HTTPException(400, f"unknown disruption '{body.kind}'")

    log_event(
        "observation", "DisruptionInjector",
        f"injected {body.kind} on {body.component_id}",
        data=detail, level="warning",
    )
    return {"injected": body.kind, "component_id": body.component_id, **detail}


# ===========================================================================
# Live events
# ===========================================================================


@app.get("/api/pipeline")
def pipeline_shape(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """The agent graph the workflow canvas draws — nodes, edges and stages."""
    from app.features.pipeline_map import as_dict

    return as_dict()


@app.get("/api/incidents/{incident_id}/nodes")
def pipeline_nodes(
    incident_id: str, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """Live status and result for every agent node on this incident."""
    from app.features.node_reports import node_states

    if repo.load_incident(incident_id) is None:
        raise HTTPException(404, f"unknown incident {incident_id}")
    return {
        "incident_id": incident_id,
        "running": _running.get(incident_id),
        "states": node_states(incident_id),
    }


@app.get("/api/incidents/{incident_id}/nodes/{node_id}/logs")
def pipeline_node_logs(
    incident_id: str, node_id: str, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """Everything one agent recorded, for the node inspector."""
    from app.features.node_reports import node_logs, node_states
    from app.features.pipeline_map import NODES_BY_ID

    node = NODES_BY_ID.get(node_id)
    if node is None:
        raise HTTPException(404, f"unknown node {node_id}")
    return {
        "node": {
            "id": node.id, "label": node.label, "stage": node.stage,
            "kind": node.kind, "plain": node.plain, "produces": node.produces,
        },
        "state": node_states(incident_id).get(node_id, {}),
        "logs": node_logs(incident_id, node_id),
    }


@app.get("/api/incidents/{incident_id}/nodes/{node_id}/report")
def download_node_report(
    incident_id: str, node_id: str, user: dict[str, Any] = Depends(current_user)
) -> Response:
    """Download one agent's report as Markdown."""
    from app.features.node_reports import node_report
    from app.features.pipeline_map import NODES_BY_ID

    if node_id not in NODES_BY_ID:
        raise HTTPException(404, f"unknown node {node_id}")
    accounts.record_activity(
        user["user_id"], "report.node", incident_id=incident_id, node=node_id
    )
    return Response(
        content=node_report(incident_id, node_id),
        media_type="text/markdown",
        headers={
            "Content-Disposition":
                f'attachment; filename="{incident_id}-{node_id}.md"'
        },
    )


@app.get("/api/incidents/{incident_id}/verdict")
def download_verdict(
    incident_id: str, user: dict[str, Any] = Depends(current_user)
) -> Response:
    """Download the final verified verdict for the whole run."""
    from app.features.node_reports import final_verdict

    if repo.load_incident(incident_id) is None:
        raise HTTPException(404, f"unknown incident {incident_id}")
    accounts.record_activity(
        user["user_id"], "report.verdict", incident_id=incident_id
    )
    return Response(
        content=final_verdict(incident_id),
        media_type="text/markdown",
        headers={
            "Content-Disposition":
                f'attachment; filename="{incident_id}-verified-verdict.md"'
        },
    )


@app.get("/api/incidents/{incident_id}/summary")
def incident_summary(
    incident_id: str, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """A plain-English account of the whole incident, assembled from real data.

    Every other screen shows one stage in detail. This one answers the question
    an operator actually opens the tool with — what went wrong, what was done
    about it, and what happens next — in sentences rather than tables. Nothing
    here is generated prose: each line is built from the stored record, so it
    cannot drift from what actually happened.
    """
    from sqlalchemy import select

    from app.db.models import (
        ApprovalRecord, ExecutedAction, PlanRecord, TournamentRecord, WatchRecord,
    )

    incident = repo.load_incident(incident_id)
    if incident is None:
        raise HTTPException(404, f"unknown incident {incident_id}")

    impact = incident.impact
    stages: list[dict[str, Any]] = []

    # --- 1. what went wrong ---------------------------------------------------
    erp_line = ""
    if impact.erp_stock and impact.erp_stock != impact.usable_stock:
        erp_line = (
            f" The ERP system still says {impact.erp_stock} units, but a fresher "
            f"warehouse count found only {impact.usable_stock} — so the ERP figure "
            f"was believed by nobody."
        )
    stages.append({
        "step": 1,
        "title": "What went wrong",
        "headline": (
            f"{incident.triggering_po_id or 'A purchase order'} from "
            f"{incident.original_supplier_id or 'the supplier'} is "
            f"{impact.delay_days:.0f} days late."
        ),
        "detail": (
            f"{incident.component_id} ({incident.component_name}) is running out. "
            f"There are {impact.usable_stock} units usable, of which "
            f"{impact.safety_stock} are protected emergency reserve, leaving "
            f"{impact.safe_deployable_stock} actually spendable. The factory uses "
            f"{impact.daily_consumption:.0f} a day."
            + erp_line
        ),
        "facts": [
            f"Runs out in {impact.hours_until_safety_breach:.0f} hours",
            f"Short by {impact.shortage_quantity} units",
            f"INR {impact.value_at_risk:,.0f} of production at risk",
            f"{len(impact.affected_orders)} production order(s) affected",
        ]
        + ([impact.demand_anomaly_note] if impact.demand_anomaly_note else []),
    })

    # --- 2. what was checked --------------------------------------------------
    evidence = repo.load_evidence(incident_id)
    contradictions = [e for e in evidence if e["kind"] == "contradiction"]
    stages.append({
        "step": 2,
        "title": "What we checked, and what we caught",
        "headline": (
            f"{len(contradictions)} thing(s) the records disagreed about."
            if contradictions else "Evidence was consistent."
        ),
        "detail": (
            "Before spending money, every claim was checked against a source that "
            "could disprove it — the courier feed, the warehouse count, the "
            "purchase order."
        ),
        "facts": [c["payload"].get("resolution_reason", "") for c in contradictions]
        + incident.confirmed_facts[:3],
    })

    # --- 3. the options -------------------------------------------------------
    with session_scope() as session:
        newest_run = session.scalars(
            select(PlanRecord.council_run_id)
            .where(PlanRecord.incident_id == incident_id)
            .order_by(PlanRecord.created_at.desc()).limit(1)
        ).first()
        plans = session.scalars(
            select(PlanRecord).where(
                PlanRecord.incident_id == incident_id,
                PlanRecord.council_run_id == newest_run,
            )
        ).all() if newest_run else []
        tournament = session.scalars(
            select(TournamentRecord)
            .where(TournamentRecord.incident_id == incident_id)
            .order_by(TournamentRecord.created_at.desc()).limit(1)
        ).first()
        approval = session.scalars(
            select(ApprovalRecord)
            .where(ApprovalRecord.incident_id == incident_id)
            .order_by(ApprovalRecord.created_at.desc()).limit(1)
        ).first()
        actions = session.scalars(
            select(ExecutedAction).where(ExecutedAction.incident_id == incident_id)
        ).all()
        watches = session.scalars(
            select(WatchRecord).where(WatchRecord.incident_id == incident_id)
        ).all()

    if plans:
        stages.append({
            "step": 3,
            "title": "The options considered",
            "headline": (
                f"{len(plans)} different rescue plans were built, each by a "
                f"planner with a different priority."
            ),
            "detail": (
                "They cannot see each other's work, so they genuinely disagree. "
                "A solver then proves whether each one is actually possible with "
                "the stock, money and delivery times that exist."
            ),
            "facts": [
                f"{p.planner.replace('_', ' ').title()}: INR "
                f"{p.estimated_cost:,.0f} — "
                f"{(p.payload or {}).get('strategy_summary', '')[:90]}"
                for p in plans
            ],
        })

    # --- 4. the decision ------------------------------------------------------
    if tournament and tournament.payload:
        payload = tournament.payload
        scores = {s["plan_id"]: s for s in payload.get("scores", [])}
        winner_id = payload.get("selected_plan_id")
        winner = scores.get(winner_id or "")
        by_id = {p.id: p for p in plans}
        winning_plan = by_id.get(winner_id or "")

        stages.append({
            "step": 4,
            "title": "How the winner was chosen",
            "headline": (
                f"Every plan was attacked with realistic disasters and simulated "
                f"{payload.get('total_runs', 0)} times."
            ),
            "detail": (
                "Suppliers going quiet, deliveries arriving short, stock counts "
                "being wrong, approval arriving late. A plan that only works when "
                "nothing goes wrong is not a plan. The winner is the one that "
                "survived most of those futures — not simply the cheapest."
            ),
            "facts": [
                f"{by_id[s['plan_id']].planner.replace('_', ' ').title()}: "
                f"survived {s['scenario_survival_rate']:.0%} of futures, "
                f"score {s['final_score']:.1f}"
                + (" — CHOSEN" if s["plan_id"] == winner_id else "")
                for s in sorted(scores.values(), key=lambda x: -x["final_score"])
                if s["plan_id"] in by_id
            ],
            "chosen": (
                {
                    "planner": winning_plan.planner.replace("_", " ").title(),
                    "cost": winning_plan.estimated_cost,
                    "strategy": (winning_plan.payload or {}).get("strategy_summary"),
                    "survival": winner["scenario_survival_rate"] if winner else None,
                    "reason": payload.get("selection_reason"),
                }
                if winning_plan else None
            ),
        })

    # --- 5. permission --------------------------------------------------------
    if approval:
        brief = approval.payload or {}
        decided = approval.decision != "pending"
        stages.append({
            "step": 5,
            "title": "Permission to spend",
            "headline": (
                f"A human {approval.decision.replace('_', ' ')} the plan."
                if decided else
                f"Waiting for {', '.join(brief.get('required_roles', []))} to decide."
            ),
            "detail": (
                f"The plan costs INR {brief.get('additional_cost', 0):,.0f}, which is "
                f"above the INR {incident.approval_threshold:,.0f} limit an agent may "
                f"spend on its own. Nothing was bought before this was answered."
            ),
            "facts": [
                f"Authorises: {brief.get('approval_scope', '')}",
                f"Decided by: {approval.decided_by or 'nobody yet'}",
            ],
        })

    # --- 6. what was done -----------------------------------------------------
    if actions:
        succeeded = [a for a in actions if a.status == "succeeded"]
        stages.append({
            "step": 6,
            "title": "What was actually done",
            "headline": (
                f"{len(succeeded)} of {len(actions)} actions were carried out in "
                f"the ERP."
            ),
            "detail": (
                "Real orders were placed, stock was allocated and production was "
                "rescheduled. Each action is recorded so it cannot happen twice."
            ),
            "facts": [
                f"{a.tool_name.replace('_', ' ')}: "
                f"{', '.join(f'{k}={v}' for k, v in list((a.response or {}).items())[:3])}"
                for a in actions
            ],
        })

    # --- 7. what happens next -------------------------------------------------
    if watches:
        breached = [w for w in watches if w.status == "breached"]
        stages.append({
            "step": 7,
            "title": "What we are still watching",
            "headline": (
                f"{len(watches)} promises are being monitored."
                + (f" {len(breached)} has already broken." if breached else "")
            ),
            "detail": (
                "The plan depends on suppliers doing what they said. Each promise "
                "is checked on a schedule, and if one breaks the system rebuilds "
                "the plan by itself rather than waiting for somebody to notice."
            ),
            "facts": [f"[{w.status}] {w.claim}" for w in watches[:6]],
        })

    status_plain = {
        "detected": "Just found — assessing",
        "investigating": "Gathering evidence",
        "planning": "Building rescue plans",
        "tournament": "Stress-testing the plans",
        "awaiting_approval": "Waiting for a human to approve",
        "executing": "Carrying out the plan",
        "watching": "Done — monitoring the promises",
        "replanning": "A promise broke — rebuilding the plan",
        "resolved": "Resolved",
        "failed": "Failed — needs a person",
    }.get(incident.status.value, incident.status.value)

    return {
        "incident_id": incident_id,
        "component": f"{incident.component_id} ({incident.component_name})",
        "status": incident.status.value,
        "status_plain": status_plain,
        "severity": incident.severity.value,
        "hours_left": impact.hours_until_safety_breach,
        "value_at_risk": impact.value_at_risk,
        "confidence": incident.overall_confidence,
        "stages": stages,
    }


class ResetBody(BaseModel):
    keep_accounts: bool = Field(
        default=True, description="Preserve user accounts and their history"
    )


@app.post("/api/reset")
def reset_sandbox(
    body: ResetBody, user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """Restore the simulated environment to its seeded starting state.

    Necessary because the sandbox is genuinely stateful: executing plans
    consumes stock and injecting disruptions writes it down, so after a few
    demo runs there is legitimately nothing left to plan with and every plan is
    correctly rejected. This puts the world back rather than leaving an
    operator wondering why the agents stopped working.

    Clears incidents, plans, tournaments, approvals, watches and the ledger,
    then reseeds the operational data.
    """
    from sqlalchemy import delete

    from app.db.models import (
        ApprovalRecord, AuditEntry, EvidenceRecord, ExecutedAction, Incident,
        IncidentOutcome, PlanRecord, PolicyDecisionRecord, ReceiptRecord,
        SimulationRun, TournamentRecord, WatchRecord,
    )
    from app.db.seed import seed_sandbox

    accounts.record_activity(user["user_id"], "sandbox.reset")

    with session_scope() as session:
        for model in (
            ReceiptRecord, WatchRecord, ExecutedAction, ApprovalRecord,
            PolicyDecisionRecord, SimulationRun, TournamentRecord, PlanRecord,
            AuditEntry, EvidenceRecord, IncidentOutcome, Incident,
        ):
            session.execute(delete(model))
        counts = seed_sandbox(session)

    _running.clear()
    _artefacts.clear()

    # Clear the watchdog queue so retired watches cannot resurface.
    try:
        import redis as redis_lib

        client = redis_lib.Redis.from_url(settings.redis_url, decode_responses=True)
        client.delete("twincouncil:watches", "twincouncil:sweep-lock")
    except Exception:
        pass

    with contextlib.suppress(Exception):
        from app.graph.dependency_graph import sync_from_postgres

        sync_from_postgres()

    log_event(
        "system", "API", "sandbox reset to seeded state", data=counts, level="warning"
    )
    return {"reset": True, "seeded": counts}


@app.websocket("/ws/events")
async def events(websocket: WebSocket) -> None:
    """Stream every agent step, tool call and error to the browser."""
    await hub.connect(websocket)
    try:
        while True:
            # The client sends nothing; this keeps the socket open and detects
            # disconnection promptly.
            await websocket.receive_text()
    except WebSocketDisconnect:
        hub.disconnect(websocket)
    except Exception:
        hub.disconnect(websocket)
