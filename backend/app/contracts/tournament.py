"""Tournament contracts — Feature 4 assumptions, scenarios, simulation, scoring.

This is where TwinCouncil differs from a recommender: a plan is not trusted
until its assumptions have been named, attacked with plausible events, and
simulated. The scoring model is fixed here rather than left to a judge's
opinion, so the same inputs always produce the same winner.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, computed_field, model_validator

from app.contracts.base import (
    AssumptionStatus,
    Contract,
    ScenarioType,
    StrictModel,
    new_id,
)

# Official problem-statement weights. Held as a module constant so the audit
# trail can record exactly which weighting produced a decision.
SCORE_WEIGHTS: dict[str, float] = {
    "production_continuity": 0.35,
    "cost_control": 0.20,
    "supplier_risk": 0.15,
    "tool_efficiency": 0.10,
    "recovery": 0.10,
    "audit_quality": 0.10,
}

# Fragility penalty coefficient in: final = base - LAMBDA * (1 - survival_rate).
# At 0.30 a plan surviving only 42% of scenarios loses ~17 points of 100 —
# enough that a cheap brittle plan cannot win on price alone, which is the
# explicit intent of the fragility penalty in the brief.
FRAGILITY_LAMBDA = 0.30


class Assumption(StrictModel):
    """A plan dependency restated as something that can actually be checked.

    The validator rejects vague assumptions such as "the supplier is reliable":
    an assumption with no observable measure and no deadline cannot be watched
    in Feature 5, so it would be decoration rather than control.
    """

    assumption_id: str = Field(default_factory=lambda: new_id("ASM"))
    plan_id: str
    claim: str = Field(min_length=8, description="What must hold, stated observably")
    subject_entity: str = Field(description="Supplier, PO, component or order it concerns")
    measure: str = Field(description="The quantity or event that settles it")
    threshold: float | None = Field(default=None, description="Numeric bound, when numeric")
    comparator: Literal["gte", "lte", "eq", "event_occurs", "event_absent"] = "event_occurs"
    probability: float = Field(ge=0.0, le=1.0, description="Modelled chance it holds")
    criticality: Literal["low", "medium", "high"] = "high"
    failure_effect: str = Field(description="What breaks in the plan if it fails")
    verification_tool: str
    verification_deadline: datetime
    status: AssumptionStatus = AssumptionStatus.PENDING
    evidence_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _numeric_comparators_need_thresholds(self) -> Assumption:
        """A numeric comparator without a bound can never be evaluated."""
        if self.comparator in ("gte", "lte", "eq") and self.threshold is None:
            raise ValueError(f"comparator '{self.comparator}' requires a threshold")
        return self


class Scenario(StrictModel):
    """One adversarial future the Red-Team Agent proposes.

    Scenarios must target a named assumption. The brief is explicit that the
    Red-Team cannot inject random irrelevant problems, and `target_assumption_id`
    is how that constraint is enforced structurally rather than by prompt.
    """

    scenario_id: str = Field(default_factory=lambda: new_id("SCN"))
    scenario_type: ScenarioType
    target_assumption_id: str
    description: str
    affected_entity: str = Field(description="Supplier, PO, component or order attacked")
    # Interpretation depends on scenario_type: days for a delay, a fraction for
    # a quantity reduction, units for an inventory correction.
    magnitude: float = Field(ge=0)
    magnitude_unit: str
    occurs_at_hours: float = Field(
        ge=0, description="Hours after execution begins that the event lands"
    )
    probability_band: Literal["low", "medium", "high"] = "medium"
    rationale: str = Field(default="", description="Why this is plausible here")
    accepted: bool = True
    rejection_reason: str | None = None
    grounded_in: list[str] = Field(
        default_factory=list, description="Historical incident ids supporting realism"
    )

    @model_validator(mode="after")
    def _rejection_is_explained(self) -> Scenario:
        if not self.accepted and not self.rejection_reason:
            raise ValueError("a rejected scenario must state why")
        return self


class ScenarioSet(Contract):
    """The frozen set of scenarios every plan is judged against.

    Fairness requires one shared set: if each plan faced its own attacks the
    survival rates would not be comparable. The set is immutable once created.
    """

    scenario_set_id: str = Field(default_factory=lambda: new_id("SCNSET"))
    scenarios: list[Scenario] = Field(default_factory=list)
    rejected_scenarios: list[Scenario] = Field(default_factory=list)
    baseline_included: bool = Field(
        default=True, description="Whether a no-disruption run is part of the set"
    )
    seed: int = Field(description="NumPy seed making every sampled magnitude reproducible")

    @computed_field
    @property
    def accepted_count(self) -> int:
        """How many attacks each plan will actually face."""
        return len(self.scenarios)


class SimulationOutcome(StrictModel):
    """Result of running one plan through one scenario in the digital twin.

    Produced by SimPy against a cloned state, so it is reproducible from
    `(plan_id, scenario_id, seed)` alone.
    """

    run_id: str = Field(default_factory=lambda: new_id("RUN"))
    plan_id: str
    scenario_id: str
    seed: int
    survived: bool = Field(description="Whether high-priority production was protected")
    production_stopped_hours: float = Field(ge=0)
    production_orders_completed: int = Field(ge=0)
    production_orders_total: int = Field(ge=0)
    units_produced: int = Field(ge=0)
    units_short: int = Field(ge=0)
    additional_cost: float = Field(ge=0)
    safety_stock_consumed: int = Field(ge=0)
    quality_violations: int = Field(default=0, ge=0)
    delivery_delay_hours: float = Field(default=0.0, ge=0)
    recovery_hours: float = Field(ge=0, description="Time to return to a safe state")
    approvals_required: int = Field(default=0, ge=0)
    remaining_risk: float = Field(ge=0.0, le=1.0)
    failure_reason: str | None = None
    event_log: list[str] = Field(
        default_factory=list, description="Ordered twin events, replayed in the UI"
    )

    @computed_field
    @property
    def production_completion_rate(self) -> float:
        """Share of production orders finished in this future."""
        if self.production_orders_total == 0:
            return 1.0
        return round(self.production_orders_completed / self.production_orders_total, 4)


class PlanScore(StrictModel):
    """Deterministic score for one plan across the whole scenario set.

    Components are stored raw alongside the weights so the UI can show how the
    number was reached, and so a later weighting change is auditable rather
    than invisible.
    """

    plan_id: str
    # Component scores, each normalised to 0-100 before weighting.
    production_continuity: float = Field(ge=0, le=100)
    cost_control: float = Field(ge=0, le=100)
    supplier_risk: float = Field(ge=0, le=100)
    tool_efficiency: float = Field(ge=0, le=100)
    recovery: float = Field(ge=0, le=100)
    audit_quality: float = Field(ge=0, le=100)

    base_score: float = Field(ge=0, le=100)
    scenario_survival_rate: float = Field(ge=0.0, le=1.0)
    fragility_penalty: float = Field(ge=0)
    final_score: float

    scenarios_run: int = Field(ge=0)
    scenarios_survived: int = Field(ge=0)
    expected_production_loss: float = Field(ge=0, description="Mean units short")
    worst_case_production_loss: float = Field(ge=0, description="Worst observed units short")
    mean_additional_cost: float = Field(ge=0)
    worst_case_cost: float = Field(ge=0)
    mean_recovery_hours: float = Field(ge=0)
    requires_approval: bool = False
    supplier_concentration: float = Field(ge=0.0, le=1.0)
    weights_used: dict[str, float] = Field(default_factory=lambda: dict(SCORE_WEIGHTS))
    fragility_lambda: float = FRAGILITY_LAMBDA

    @model_validator(mode="after")
    def _survival_counts_agree(self) -> PlanScore:
        """Survival rate must match the run counts it claims to summarise."""
        if self.scenarios_survived > self.scenarios_run:
            raise ValueError("cannot survive more scenarios than were run")
        if self.scenarios_run:
            expected = self.scenarios_survived / self.scenarios_run
            if abs(expected - self.scenario_survival_rate) > 1e-6:
                raise ValueError("scenario_survival_rate disagrees with run counts")
        return self


class TournamentResult(Contract):
    """The complete, explainable outcome of one plan tournament."""

    tournament_id: str = Field(default_factory=lambda: new_id("TRN"))
    council_run_id: str
    scenario_set_id: str
    assumptions: list[Assumption] = Field(default_factory=list)
    scores: list[PlanScore] = Field(default_factory=list)
    outcomes: list[SimulationOutcome] = Field(default_factory=list)
    selected_plan_id: str | None = None
    selection_reason: str = ""
    runner_up_plan_id: str | None = None
    explanation: str = Field(
        default="", description="Business-language comparison written by the Explanation Agent"
    )
    total_runs: int = Field(default=0, ge=0)
    duration_ms: float = Field(default=0.0, ge=0)

    @computed_field
    @property
    def ranking(self) -> list[str]:
        """Plan ids ordered by final score, strongest first."""
        return [s.plan_id for s in sorted(self.scores, key=lambda s: -s.final_score)]
