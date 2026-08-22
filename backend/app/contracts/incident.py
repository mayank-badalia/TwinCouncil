"""Incident contracts — the single state every other feature reads and writes.

Feature 1 produces `IncidentState`; Features 2 to 5 amend it under a monotonic
version. Nothing in the system passes a bare dictionary between features.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import Field, computed_field, field_validator, model_validator

from app.contracts.base import (
    Contract,
    IncidentStatus,
    Severity,
    StrictModel,
    new_id,
    utc_now,
)


class AffectedProductionOrder(StrictModel):
    """One production order standing downstream of the shortage."""

    production_order_id: str
    product_id: str
    priority: int = Field(ge=1, le=5, description="1 is highest business priority")
    required_quantity: int = Field(ge=0, description="Units of the component required")
    scheduled_start: datetime
    scheduled_end: datetime
    value: float = Field(ge=0, description="Revenue at risk if this order stops")
    customer_commitment: str | None = None

    @model_validator(mode="after")
    def _window_is_valid(self) -> AffectedProductionOrder:
        if self.scheduled_end < self.scheduled_start:
            raise ValueError("scheduled_end cannot precede scheduled_start")
        return self


class ProductionImpact(StrictModel):
    """Deterministic output of the stockout and consequence clock.

    Every number here is computed in Python from tool-returned values. The
    distinction that matters operationally is between raw coverage — which
    burns the safety buffer — and safe coverage, which does not:

        safe_coverage_days = (usable_stock - safety_stock) / daily_consumption

    In the reference example 390 usable units against 150 safety stock and 90
    units/day gives 4.33 raw days but only 2.67 safe days, i.e. 64 hours.
    """

    component_id: str
    usable_stock: int = Field(ge=0, description="Units physically usable now")
    erp_stock: int | None = Field(
        default=None, ge=0, description="What the ERP believes, when it differs"
    )
    safety_stock: int = Field(ge=0)
    daily_consumption: float = Field(gt=0, description="Units burned per day")
    inbound_delayed_quantity: int = Field(default=0, ge=0)
    delay_days: float = Field(default=0.0, ge=0)

    raw_coverage_days: float = Field(ge=0)
    safe_coverage_days: float = Field(description="May be negative when already breached")
    hours_until_safety_breach: float
    hours_until_stockout: float

    affected_orders: list[AffectedProductionOrder] = Field(default_factory=list)
    units_at_risk: int = Field(default=0, ge=0)
    value_at_risk: float = Field(default=0.0, ge=0)
    high_priority_units_at_risk: int = Field(default=0, ge=0)
    shortage_quantity: int = Field(
        default=0, ge=0, description="Units that must be sourced to protect production"
    )
    demand_anomaly_detected: bool = False
    demand_anomaly_note: str | None = None

    @computed_field
    @property
    def safety_stock_breached(self) -> bool:
        """Whether meeting demand already requires eating the safety buffer."""
        return self.usable_stock <= self.safety_stock

    @computed_field
    @property
    def safe_deployable_stock(self) -> int:
        """Units available without touching safety stock; never negative."""
        return max(0, self.usable_stock - self.safety_stock)


class IncidentState(Contract):
    """The verified incident every feature coordinates through.

    The brief specifies exactly what an incident must hold: confirmed facts,
    unverified claims, missing information, current risks, tool-call budget,
    decisions already made, actions awaiting approval, and the assumptions
    being monitored. Those are the fields below.
    """

    incident_id: str = Field(default_factory=lambda: new_id("INC"))
    component_id: str
    component_name: str = ""
    triggering_po_id: str | None = None
    original_supplier_id: str | None = None

    severity: Severity
    status: IncidentStatus = IncidentStatus.DETECTED
    opened_at: datetime = Field(default_factory=utc_now)
    response_deadline: datetime | None = None
    closed_at: datetime | None = None

    impact: ProductionImpact
    overall_confidence: float = Field(
        ge=0.0, le=1.0, description="Confidence in the evidence this rests on"
    )

    confirmed_facts: list[str] = Field(default_factory=list)
    unverified_claims: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    current_risks: list[str] = Field(default_factory=list)

    tool_budget: int = Field(default=25, ge=0, description="Tool calls this incident may spend")
    tool_calls_used: int = Field(default=0, ge=0)

    approval_threshold: float = Field(
        default=150_000.0, ge=0, description="Spend above which a human must approve"
    )
    budget_remaining: float = Field(default=0.0, ge=0)

    decisions_made: list[str] = Field(default_factory=list)
    pending_approvals: list[str] = Field(default_factory=list)
    watched_assumption_ids: list[str] = Field(default_factory=list)
    replan_count: int = Field(default=0, ge=0)

    owner_user_id: str | None = Field(
        default=None, description="Account whose workspace this incident belongs to"
    )

    @field_validator("opened_at", "response_deadline", "closed_at")
    @classmethod
    def _require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware")
        return value

    @model_validator(mode="after")
    def _budget_not_overspent(self) -> IncidentState:
        """Tool spend may reach the budget but never exceed it.

        The Tool-Efficiency Agent enforces this before each call; the contract
        makes an accounting bug impossible to persist.
        """
        if self.tool_calls_used > self.tool_budget:
            raise ValueError(
                f"tool_calls_used ({self.tool_calls_used}) exceeds budget ({self.tool_budget})"
            )
        return self

    @computed_field
    @property
    def tool_calls_remaining(self) -> int:
        """Calls still available to the investigation loop."""
        return max(0, self.tool_budget - self.tool_calls_used)

    @computed_field
    @property
    def is_open(self) -> bool:
        """Whether this incident still demands action."""
        return self.status not in (IncidentStatus.RESOLVED, IncidentStatus.FAILED)
