"""PostgreSQL schema — the authoritative record for the whole system.

Two kinds of table live here and the distinction matters:

* **Sandbox tables** (`suppliers`, `components`, `purchase_orders`, …) are the
  simulated operational environment the problem statement requires. They stand
  in for an ERP, a warehouse system and a carrier feed.
* **Control tables** (`incidents`, `plans`, `audit_events`, …) are TwinCouncil's
  own reasoning record.

Contract payloads are stored as JSONB with the Pydantic model as the source of
truth, while the fields needed for querying, constraints and indexes are lifted
into real columns. That keeps the schema evolvable without letting an invalid
state become persistable: check constraints below enforce the invariants that
must hold even if application code has a bug.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative base with a portable JSON type.

    JSONB is used on PostgreSQL for indexable payloads; the variant keeps the
    models importable under SQLite for fast unit tests.
    """

    type_annotation_map = {dict[str, Any]: JSON().with_variant(JSONB, "postgresql")}


def _now() -> datetime:
    return datetime.now(UTC)


TS = DateTime(timezone=True)


# ===========================================================================
# Accounts — signup/login and per-user workspaces
# ===========================================================================


class User(Base):
    """A person using TwinCouncil. Owns incidents and approves plans."""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    # Argon2id hash. The plaintext password never reaches the database or logs.
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    # Drives the policy gate: only a plant_manager may authorise safety-stock use.
    role: Mapped[str] = mapped_column(String(50), default="procurement_manager")
    created_at: Mapped[datetime] = mapped_column(TS, default=_now)
    last_login_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "role IN ('procurement_manager','plant_manager','operations_manager','viewer')",
            name="ck_users_role",
        ),
    )


class UserActivity(Base):
    """Append-only record of what each account did, for the workspace view."""

    __tablename__ = "user_activity"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    incident_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    detail: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(TS, default=_now, index=True)


# ===========================================================================
# Sandbox — the simulated operational environment
# ===========================================================================


class Supplier(Base):
    """A supplier in the simulated catalogue, with real geography for routing."""

    __tablename__ = "suppliers"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    certifications: Mapped[dict[str, Any]] = mapped_column(default=dict)
    quality_score: Mapped[float] = mapped_column(Float, default=0.8)
    # Rolling historical on-time rate; the ML reliability model refines this.
    on_time_delivery_rate: Mapped[float] = mapped_column(Float, default=0.8)
    avg_response_hours: Mapped[float] = mapped_column(Float, default=6.0)
    minimum_order_quantity: Mapped[int] = mapped_column(Integer, default=0)
    # Real coordinates so OSRM returns genuine drive times to the plant.
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    city: Mapped[str] = mapped_column(String(120), default="")
    supports_expedite: Mapped[bool] = mapped_column(Boolean, default=True)
    is_original_supplier: Mapped[bool] = mapped_column(Boolean, default=False)
    contact_email: Mapped[str] = mapped_column(String(320), default="")
    created_at: Mapped[datetime] = mapped_column(TS, default=_now)

    __table_args__ = (
        CheckConstraint("quality_score BETWEEN 0 AND 1", name="ck_supplier_quality"),
        CheckConstraint("on_time_delivery_rate BETWEEN 0 AND 1", name="ck_supplier_otd"),
    )


class Component(Base):
    """A purchased component and its consumption profile."""

    __tablename__ = "components"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    required_certifications: Mapped[dict[str, Any]] = mapped_column(default=dict)
    minimum_quality_score: Mapped[float] = mapped_column(Float, default=0.85)
    unit_price_baseline: Mapped[float] = mapped_column(Float, default=100.0)
    criticality: Mapped[int] = mapped_column(Integer, default=3)
    daily_consumption: Mapped[float] = mapped_column(Float, default=1.0)
    safety_stock: Mapped[int] = mapped_column(Integer, default=0)

    __table_args__ = (
        CheckConstraint("criticality BETWEEN 1 AND 5", name="ck_component_criticality"),
        CheckConstraint("daily_consumption > 0", name="ck_component_consumption"),
    )


class SupplierCapability(Base):
    """What a supplier can supply, independent of what it has shipped before.

    A real supplier catalogue declares capability. Inferring it only from
    historical purchase orders would hide any supplier who is qualified but
    has not yet won an order — exactly the alternate the system most needs to
    find during a disruption.
    """

    __tablename__ = "supplier_capabilities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    component_id: Mapped[str] = mapped_column(ForeignKey("components.id"), index=True)
    available_quantity: Mapped[int] = mapped_column(Integer, default=0)
    unit_price: Mapped[float] = mapped_column(Float, nullable=False)
    lead_time_days: Mapped[float] = mapped_column(Float, default=7.0)
    expedite_fee: Mapped[float] = mapped_column(Float, default=0.0)
    expedited_lead_time_days: Mapped[float] = mapped_column(Float, default=4.0)

    __table_args__ = (
        UniqueConstraint("supplier_id", "component_id", name="uq_capability"),
        CheckConstraint("unit_price >= 0", name="ck_capability_price"),
        CheckConstraint("available_quantity >= 0", name="ck_capability_quantity"),
    )


class InventoryRecord(Base):
    """A stock reading from one source at one time.

    Deliberately not a single current-stock column: Feature 1's entire purpose
    is reconciling a stale ERP figure against a fresher warehouse count, which
    is only possible if both readings coexist with their own timestamps.
    """

    __tablename__ = "inventory_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    component_id: Mapped[str] = mapped_column(ForeignKey("components.id"), index=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    usable_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(TS, nullable=False, index=True)
    note: Mapped[str] = mapped_column(Text, default="")

    __table_args__ = (
        CheckConstraint("quantity >= 0 AND usable_quantity >= 0", name="ck_inventory_non_negative"),
        CheckConstraint("usable_quantity <= quantity", name="ck_inventory_usable_within_total"),
        CheckConstraint(
            "source IN ('erp','warehouse','cycle_count','document')", name="ck_inventory_source"
        ),
        Index("ix_inventory_component_time", "component_id", "observed_at"),
    )


class PurchaseOrder(Base):
    """An order placed with a supplier, original or created during recovery."""

    __tablename__ = "purchase_orders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    component_id: Mapped[str] = mapped_column(ForeignKey("components.id"), index=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[float] = mapped_column(Float, nullable=False)
    expedite_fee: Mapped[float] = mapped_column(Float, default=0.0)
    ordered_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    promised_delivery: Mapped[datetime] = mapped_column(TS, nullable=False)
    revised_delivery: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    delivered_quantity: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(32), default="open", index=True)
    is_recovery_order: Mapped[bool] = mapped_column(Boolean, default=False)
    incident_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=_now)

    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_po_quantity"),
        CheckConstraint(
            "status IN ('open','delayed','partial','delivered','cancelled','reserved')",
            name="ck_po_status",
        ),
        CheckConstraint("delivered_quantity <= quantity", name="ck_po_delivered_within_ordered"),
    )


class ProductionOrder(Base):
    """A scheduled production run that consumes a component."""

    __tablename__ = "production_orders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(32), nullable=False)
    component_id: Mapped[str] = mapped_column(ForeignKey("components.id"), index=True)
    required_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=3, index=True)
    scheduled_start: Mapped[datetime] = mapped_column(TS, nullable=False)
    scheduled_end: Mapped[datetime] = mapped_column(TS, nullable=False)
    value: Mapped[float] = mapped_column(Float, default=0.0)
    customer_commitment: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(32), default="scheduled")
    delay_hours: Mapped[float] = mapped_column(Float, default=0.0)

    __table_args__ = (
        CheckConstraint("priority BETWEEN 1 AND 5", name="ck_production_priority"),
        CheckConstraint("scheduled_end >= scheduled_start", name="ck_production_window"),
        CheckConstraint("required_quantity > 0", name="ck_production_quantity"),
    )


class TrackingEvent(Base):
    """A carrier scan for a purchase order.

    The gap between "label created" and an actual pickup is the evidence that
    contradicts a supplier's dispatch claim, so scans are stored individually.
    """

    __tablename__ = "tracking_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    po_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    carrier: Mapped[str] = mapped_column(String(80), default="")
    tracking_reference: Mapped[str] = mapped_column(String(80), default="")
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    location: Mapped[str] = mapped_column(String(120), default="")
    occurred_at: Mapped[datetime] = mapped_column(TS, nullable=False, index=True)

    __table_args__ = (
        CheckConstraint(
            "event_type IN ('label_created','picked_up','in_transit','customs',"
            "'out_for_delivery','delivered','exception','no_scan')",
            name="ck_tracking_event_type",
        ),
    )


class SupplierMessage(Base):
    """An inbound or outbound supplier message in the simulated inbox.

    `channel` distinguishes the deterministic simulator from the real Gmail
    adapter, so the audit trail always shows which path a message travelled.
    """

    __tablename__ = "supplier_messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    incident_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    po_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    channel: Mapped[str] = mapped_column(String(24), default="simulator")
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, nullable=False)
    attachment_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    sent_at: Mapped[datetime] = mapped_column(TS, nullable=False, index=True)
    reply_deadline: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(200), nullable=True)

    __table_args__ = (
        CheckConstraint("direction IN ('inbound','outbound')", name="ck_message_direction"),
        CheckConstraint("channel IN ('simulator','gmail')", name="ck_message_channel"),
    )


class BudgetState(Base):
    """Procurement budget and the authority threshold that governs it."""

    __tablename__ = "budget_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    period: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    total_budget: Mapped[float] = mapped_column(Float, nullable=False)
    committed: Mapped[float] = mapped_column(Float, default=0.0)
    approval_threshold: Mapped[float] = mapped_column(Float, default=150_000.0)
    updated_at: Mapped[datetime] = mapped_column(TS, default=_now, onupdate=_now)

    __table_args__ = (
        CheckConstraint("committed >= 0 AND total_budget >= 0", name="ck_budget_non_negative"),
    )


class SupplierPerformanceHistory(Base):
    """Closed historical deliveries — the training set for the reliability model.

    Long-term memory in the sense the brief means it: promise accuracy and
    realised outcomes accumulated across disruptions, not conversation history.
    """

    __tablename__ = "supplier_performance_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    component_id: Mapped[str] = mapped_column(String(32), index=True)
    promised_days: Mapped[float] = mapped_column(Float, nullable=False)
    actual_days: Mapped[float] = mapped_column(Float, nullable=False)
    promised_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    delivered_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    quality_passed: Mapped[bool] = mapped_column(Boolean, default=True)
    was_expedited: Mapped[bool] = mapped_column(Boolean, default=False)
    response_hours: Mapped[float] = mapped_column(Float, default=6.0)
    had_contradiction: Mapped[bool] = mapped_column(Boolean, default=False)
    distance_km: Mapped[float] = mapped_column(Float, default=0.0)
    on_time: Mapped[bool] = mapped_column(Boolean, nullable=False, index=True)
    occurred_at: Mapped[datetime] = mapped_column(TS, nullable=False)


class ConsumptionHistory(Base):
    """Daily component consumption, the input to demand-anomaly detection."""

    __tablename__ = "consumption_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    component_id: Mapped[str] = mapped_column(ForeignKey("components.id"), index=True)
    day: Mapped[datetime] = mapped_column(TS, nullable=False, index=True)
    units_consumed: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        UniqueConstraint("component_id", "day", name="uq_consumption_component_day"),
    )


# ===========================================================================
# Control plane — TwinCouncil's own reasoning record
# ===========================================================================


class Incident(Base):
    """The incident record. The JSONB `state` holds the full `IncidentState`."""

    __tablename__ = "incidents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    component_id: Mapped[str] = mapped_column(String(32), index=True)
    triggering_po_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    severity: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    hours_until_stockout: Mapped[float] = mapped_column(Float, default=0.0)
    overall_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    value_at_risk: Mapped[float] = mapped_column(Float, default=0.0)
    replan_count: Mapped[int] = mapped_column(Integer, default=0)
    state: Mapped[dict[str, Any]] = mapped_column(default=dict)
    opened_at: Mapped[datetime] = mapped_column(TS, default=_now, index=True)
    closed_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(TS, default=_now, onupdate=_now)

    __table_args__ = (
        CheckConstraint(
            "severity IN ('informational','low','medium','high','critical')",
            name="ck_incident_severity",
        ),
        CheckConstraint(
            "status IN ('detected','investigating','planning','tournament',"
            "'awaiting_approval','executing','watching','replanning','resolved','failed')",
            name="ck_incident_status",
        ),
        CheckConstraint("overall_confidence BETWEEN 0 AND 1", name="ck_incident_confidence"),
    )

    plans: Mapped[list[PlanRecord]] = relationship(
        back_populates="incident", cascade="all, delete-orphan"
    )


class EvidenceRecord(Base):
    """One observation, claim, contradiction or promise, kept for provenance.

    Stored in a single table with a `kind` discriminator because every consumer
    wants the same thing: fetch all evidence for an incident, cite it by id.
    """

    __tablename__ = "evidence_records"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    subject: Mapped[str] = mapped_column(String(200), default="")
    source: Mapped[str] = mapped_column(String(32), default="")
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(24), default="unverified")
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    observed_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=_now)

    __table_args__ = (
        CheckConstraint(
            "kind IN ('observation','claim','contradiction','promise','quote','rfq')",
            name="ck_evidence_kind",
        ),
    )


class PlanRecord(Base):
    """A candidate recovery plan, versioned so nothing is silently replaced."""

    __tablename__ = "plans"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), index=True
    )
    council_run_id: Mapped[str] = mapped_column(String(64), index=True)
    planner: Mapped[str] = mapped_column(String(32), nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    estimated_cost: Mapped[float] = mapped_column(Float, default=0.0)
    expected_production_saved: Mapped[float] = mapped_column(Float, default=0.0)
    feasible: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    rejected: Mapped[bool] = mapped_column(Boolean, default=False)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    plan_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(TS, default=_now)

    incident: Mapped[Incident] = relationship(back_populates="plans")

    __table_args__ = (
        # The version store the resource map calls for: a re-run produces a new
        # version rather than overwriting the plan a decision was based on.
        UniqueConstraint(
            "incident_id", "council_run_id", "planner", "version", name="uq_plan_version"
        ),
        CheckConstraint(
            "planner IN ('cost','continuity','supplier_risk','hybrid')", name="ck_plan_planner"
        ),
    )


class TournamentRecord(Base):
    """One complete plan tournament and its deterministic outcome."""

    __tablename__ = "tournaments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), index=True
    )
    council_run_id: Mapped[str] = mapped_column(String(64), index=True)
    scenario_set_id: Mapped[str] = mapped_column(String(64))
    seed: Mapped[int] = mapped_column(Integer, default=0)
    selected_plan_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    total_runs: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[float] = mapped_column(Float, default=0.0)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(TS, default=_now)


class SimulationRun(Base):
    """One plan-scenario simulation, stored so the tournament is reproducible."""

    __tablename__ = "simulation_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tournament_id: Mapped[str] = mapped_column(
        ForeignKey("tournaments.id", ondelete="CASCADE"), index=True
    )
    plan_id: Mapped[str] = mapped_column(String(64), index=True)
    scenario_id: Mapped[str] = mapped_column(String(64), index=True)
    seed: Mapped[int] = mapped_column(Integer, default=0)
    survived: Mapped[bool] = mapped_column(Boolean, default=False)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(TS, default=_now)

    __table_args__ = (
        UniqueConstraint("tournament_id", "plan_id", "scenario_id", name="uq_sim_run"),
    )


class PolicyDecisionRecord(Base):
    """The gate's verdict, kept so an execution can always be traced to it."""

    __tablename__ = "policy_decisions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(String(64), index=True)
    plan_id: Mapped[str] = mapped_column(String(64), index=True)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    plan_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(TS, default=_now)

    __table_args__ = (
        CheckConstraint(
            "outcome IN ('auto_execute','approval_required','blocked')", name="ck_policy_outcome"
        ),
    )


class ApprovalRecord(Base):
    """A decision brief and the human decision taken on it."""

    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(String(64), index=True)
    plan_id: Mapped[str] = mapped_column(String(64), index=True)
    decision_id: Mapped[str] = mapped_column(String(64))
    decision: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    deadline: Mapped[datetime] = mapped_column(TS, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(TS, default=_now)

    __table_args__ = (
        CheckConstraint(
            "decision IN ('pending','approved','rejected','request_cheaper',"
            "'request_safer','expired')",
            name="ck_approval_decision",
        ),
    )


class ExecutedAction(Base):
    """One committed action against the simulated ERP.

    The unique `idempotency_key` is the structural guarantee that a retried or
    concurrently processed command cannot place the same order twice.
    """

    __tablename__ = "executed_actions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(String(64), index=True)
    plan_id: Mapped[str] = mapped_column(String(64), index=True)
    action_id: Mapped[str] = mapped_column(String(64))
    tool_name: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    parameters: Mapped[dict[str, Any]] = mapped_column(default=dict)
    response: Mapped[dict[str, Any]] = mapped_column(default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[float] = mapped_column(Float, default=0.0)
    executed_at: Mapped[datetime] = mapped_column(TS, default=_now)

    __table_args__ = (
        CheckConstraint(
            "status IN ('succeeded','failed','skipped','rolled_back')", name="ck_action_status"
        ),
    )


class WatchRecord(Base):
    """A live assumption check owned by the Watchdog Agent."""

    __tablename__ = "watched_assumptions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(String(64), index=True)
    plan_id: Mapped[str] = mapped_column(String(64))
    assumption_id: Mapped[str] = mapped_column(String(64))
    claim: Mapped[str] = mapped_column(Text, nullable=False)
    verification_tool: Mapped[str] = mapped_column(String(80), nullable=False)
    comparator: Mapped[str] = mapped_column(String(24), nullable=False)
    threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    checks_performed: Mapped[int] = mapped_column(Integer, default=0)
    deadline: Mapped[datetime] = mapped_column(TS, nullable=False, index=True)
    next_check_at: Mapped[datetime] = mapped_column(TS, nullable=False, index=True)
    breach_detected_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(TS, default=_now)

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','holding','breached','satisfied','expired')",
            name="ck_watch_status",
        ),
    )


class AuditEntry(Base):
    """One link in the append-only, hash-chained decision ledger.

    `(incident_id, sequence)` is unique, so two writers cannot both claim the
    same position in the chain; the loser retries and re-links.
    """

    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    actor: Mapped[str] = mapped_column(String(80), nullable=False)
    action: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    incident_version: Mapped[int] = mapped_column(Integer, default=1)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    input_hash: Mapped[str | None] = mapped_column(String(80), nullable=True)
    output_hash: Mapped[str | None] = mapped_column(String(80), nullable=True)
    previous_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    recorded_at: Mapped[datetime] = mapped_column(TS, default=_now, index=True)

    __table_args__ = (
        UniqueConstraint("incident_id", "sequence", name="uq_audit_sequence"),
        Index("ix_audit_incident_seq", "incident_id", "sequence"),
    )


class ReceiptRecord(Base):
    """A decision receipt anchored on the local chain.

    `chain_error` is populated rather than raising when the chain is down: the
    PostgreSQL ledger is authoritative, and losing the anchor must not stop an
    incident being resolved.
    """

    __tablename__ = "decision_receipts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[str] = mapped_column(String(64), index=True)
    input_snapshot_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    selected_plan_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    approval_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    audit_log_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    tx_hash: Mapped[str | None] = mapped_column(String(80), nullable=True)
    block_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    contract_address: Mapped[str | None] = mapped_column(String(80), nullable=True)
    chain_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    anchored_at: Mapped[datetime] = mapped_column(TS, default=_now)


class IncidentOutcome(Base):
    """Closed-incident memory: what was chosen and what it actually achieved.

    This is the accumulating asset the business model rests on — the record
    that lets a later incident retrieve which strategy worked for this
    component and this supplier.
    """

    __tablename__ = "incident_outcomes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    component_id: Mapped[str] = mapped_column(String(32), index=True)
    strategy: Mapped[str] = mapped_column(String(64), index=True)
    selected_plan_id: Mapped[str] = mapped_column(String(64))
    predicted_production_saved: Mapped[float] = mapped_column(Float, default=0.0)
    realised_production_saved: Mapped[float] = mapped_column(Float, default=0.0)
    predicted_cost: Mapped[float] = mapped_column(Float, default=0.0)
    realised_cost: Mapped[float] = mapped_column(Float, default=0.0)
    replans_required: Mapped[int] = mapped_column(Integer, default=0)
    assumptions_breached: Mapped[dict[str, Any]] = mapped_column(default=dict)
    succeeded: Mapped[bool] = mapped_column(Boolean, default=False)
    summary: Mapped[str] = mapped_column(Text, default="")
    closed_at: Mapped[datetime] = mapped_column(TS, default=_now)
