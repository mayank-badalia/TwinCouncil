"""Plan contracts — the identical shape every council planner must return.

Without a single structured plan format the digital twin cannot simulate
anything, so this module is the hinge between Feature 3 and Feature 4. The
planners are separate LLM agents with deliberately different objectives, but
they all compile down to `RecoveryPlan`, and OR-Tools — not the model — decides
whether the numbers hold.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, computed_field, model_validator

from app.contracts.base import (
    ActionType,
    Contract,
    PlannerType,
    StrictModel,
    new_id,
)


class PlanAction(StrictModel):
    """One executable step. Every action must map to a real tool.

    `tool_name` is validated against the execution registry before a plan may
    leave Feature 3: a plan containing an action nothing can perform is not a
    plan, and would fail silently at execution time.
    """

    action_id: str = Field(default_factory=lambda: new_id("ACT"))
    action_type: ActionType
    tool_name: str = Field(description="Execution tool that performs this action")
    description: str
    parameters: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    sequence: int = Field(ge=0, description="Execution order; equal values may run in parallel")
    depends_on: list[str] = Field(
        default_factory=list, description="Action ids that must succeed first"
    )
    reversible: bool = Field(
        default=True, description="False for spend that cannot be recovered once committed"
    )
    estimated_cost: float = Field(default=0.0, ge=0)


class SupplierOrder(StrictModel):
    """A quantity committed to one supplier under one quote."""

    supplier_id: str
    quote_id: str | None = None
    quantity: int = Field(gt=0)
    unit_price: float = Field(ge=0)
    expedite_fee: float = Field(default=0.0, ge=0)
    expected_delivery_days: float = Field(ge=0)
    reliability_probability: float = Field(ge=0.0, le=1.0)
    is_partial_from_original: bool = Field(
        default=False, description="A rescued partial shipment from the delaying supplier"
    )

    @computed_field
    @property
    def line_cost(self) -> float:
        """Total INR committed on this line."""
        return round(self.quantity * self.unit_price + self.expedite_fee, 2)


class InventoryAllocation(StrictModel):
    """Existing stock assigned to a production order.

    `from_safety_stock` is separated because consuming the buffer is a policy
    event requiring plant-manager approval, not an ordinary allocation.
    """

    production_order_id: str
    quantity: int = Field(gt=0)
    from_safety_stock: int = Field(default=0, ge=0)
    justification: str | None = None

    @model_validator(mode="after")
    def _safety_use_is_justified(self) -> InventoryAllocation:
        """Safety stock may never be consumed silently."""
        if self.from_safety_stock > 0 and not self.justification:
            raise ValueError("consuming safety stock requires a written justification")
        if self.from_safety_stock > self.quantity:
            raise ValueError("safety-stock portion cannot exceed the allocation")
        return self


class ProductionChange(StrictModel):
    """A reschedule or repriorisation of a production order."""

    production_order_id: str
    change_type: Literal["delay", "advance", "reprioritise", "split"]
    delay_hours: float = Field(default=0.0, ge=0)
    new_priority: int | None = Field(default=None, ge=1, le=5)
    new_start: datetime | None = None
    reason: str
    revenue_impact: float = Field(default=0.0, ge=0, description="INR cost of the change")


class WatchedAssumptionSpec(StrictModel):
    """An assumption the plan depends on, declared by the planner itself.

    Feature 4 mines further assumptions from plan structure, and Feature 5
    converts the merged set into scheduled verification checks.
    """

    claim: str = Field(description="What must remain true, stated observably")
    verification_tool: str = Field(description="Tool that can check it")
    deadline_hours: float = Field(gt=0, description="Hours from execution to verify by")
    failure_action: Literal[
        "reopen_plan_tournament", "reopen_investigation", "escalate", "use_fallback"
    ] = "reopen_plan_tournament"
    criticality: Literal["low", "medium", "high"] = "high"


class FeasibilityCertificate(StrictModel):
    """Proof from the deterministic validator that a plan's numbers hold.

    A plan without a passing certificate never reaches the tournament. The
    solver status is recorded verbatim so a rejection can be explained rather
    than asserted.
    """

    feasible: bool
    solver_status: str = Field(description="CP-SAT status, e.g. OPTIMAL or INFEASIBLE")
    checks_passed: list[str] = Field(default_factory=list)
    violations: list[str] = Field(default_factory=list)
    repaired: bool = Field(
        default=False, description="Whether the optimiser adjusted allocations to fit"
    )
    repair_notes: list[str] = Field(default_factory=list)
    solve_ms: float = Field(default=0.0, ge=0)

    @model_validator(mode="after")
    def _verdict_matches_violations(self) -> FeasibilityCertificate:
        """A feasible plan cannot carry unresolved violations."""
        if self.feasible and self.violations:
            raise ValueError("a feasible certificate cannot list violations")
        if not self.feasible and not self.violations:
            raise ValueError("an infeasible certificate must state the violations")
        return self


class RecoveryPlan(Contract):
    """One complete, executable recovery strategy.

    Produced by exactly one planner from the shared frozen incident snapshot.
    The planners never see each other's output, which is what stops four LLM
    calls collapsing onto the same obvious answer.
    """

    plan_id: str = Field(default_factory=lambda: new_id("PLAN"))
    planner: PlannerType
    objective: str = Field(description="The planner's stated goal for this plan")
    strategy_summary: str = Field(description="One-line description a human can compare")
    council_run_id: str = Field(description="Groups the four plans generated together")

    actions: list[PlanAction] = Field(default_factory=list)
    supplier_orders: list[SupplierOrder] = Field(default_factory=list)
    production_changes: list[ProductionChange] = Field(default_factory=list)
    inventory_allocations: list[InventoryAllocation] = Field(default_factory=list)

    estimated_cost: float = Field(ge=0, description="Additional INR beyond business as usual")
    estimated_recovery_hours: float = Field(ge=0)
    expected_production_saved: float = Field(
        ge=0.0, le=1.0, description="Share of at-risk production this plan protects"
    )

    required_approvals: list[str] = Field(default_factory=list)
    hard_dependencies: list[str] = Field(default_factory=list)
    watched_assumptions: list[WatchedAssumptionSpec] = Field(default_factory=list)
    fallback_actions: list[PlanAction] = Field(default_factory=list)

    feasibility: FeasibilityCertificate | None = None
    rejected: bool = False
    rejection_reason: str | None = None
    reasoning: str = Field(default="", description="Why the planner chose this shape")

    @model_validator(mode="after")
    def _cost_matches_orders(self) -> RecoveryPlan:
        """Declared cost must agree with the supplier lines it comes from.

        An LLM that states a comfortable total while allocating something more
        expensive would otherwise slip past the approval threshold. A small
        tolerance allows for legitimate extras such as reschedule penalties.
        """
        line_total = sum(order.line_cost for order in self.supplier_orders)
        change_total = sum(change.revenue_impact for change in self.production_changes)
        floor = line_total  # procurement spend is not optional
        if self.estimated_cost + 1.0 < floor:
            raise ValueError(
                f"estimated_cost {self.estimated_cost} is below committed supplier "
                f"spend {floor}"
            )
        ceiling = line_total + change_total + max(1000.0, 0.05 * line_total)
        if self.estimated_cost > ceiling + 1.0:
            raise ValueError(
                f"estimated_cost {self.estimated_cost} exceeds explainable total {ceiling}"
            )
        return self

    @model_validator(mode="after")
    def _rejection_is_explained(self) -> RecoveryPlan:
        if self.rejected and not self.rejection_reason:
            raise ValueError("a rejected plan must state why")
        return self

    @computed_field
    @property
    def total_sourced_quantity(self) -> int:
        """Units this plan brings in from suppliers."""
        return sum(order.quantity for order in self.supplier_orders)

    @computed_field
    @property
    def uses_safety_stock(self) -> bool:
        """Whether execution would consume the protective buffer."""
        return any(a.from_safety_stock > 0 for a in self.inventory_allocations)

    @computed_field
    @property
    def supplier_concentration(self) -> float:
        """Share of sourced quantity resting on the single largest supplier.

        1.0 means one supplier failing takes the whole plan with it; this is
        what the Supplier-Risk Planner minimises and the Red-Team attacks.
        """
        total = self.total_sourced_quantity
        if total == 0:
            return 0.0
        by_supplier: dict[str, int] = {}
        for order in self.supplier_orders:
            by_supplier[order.supplier_id] = by_supplier.get(order.supplier_id, 0) + order.quantity
        return round(max(by_supplier.values()) / total, 4)

    @computed_field
    @property
    def is_executable(self) -> bool:
        """Whether this plan may enter the tournament."""
        return (
            not self.rejected
            and self.feasibility is not None
            and self.feasibility.feasible
        )


class CouncilResult(Contract):
    """Everything the council produced for one incident, valid and invalid."""

    council_run_id: str
    plans: list[RecoveryPlan] = Field(default_factory=list)
    snapshot_hash: str = Field(description="Hash of the frozen inputs all planners saw")
    constraints_applied: list[str] = Field(default_factory=list)

    @computed_field
    @property
    def valid_plans(self) -> list[RecoveryPlan]:
        """Plans that passed feasibility and may be simulated."""
        return [p for p in self.plans if p.is_executable]
