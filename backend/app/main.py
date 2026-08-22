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

from fastapi import Depends, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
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
    allow_origin_regex=r"https://[a-z0-9-]+\.trycloudflare\.com",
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
        plans = session.scalars(
            select(PlanRecord)
            .where(PlanRecord.incident_id == incident_id)
            .order_by(PlanRecord.created_at.desc())
        ).all()
        return {
            "incident_id": incident_id,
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
