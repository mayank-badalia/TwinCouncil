"""Red-Team scenario generation and realism validation — Feature 4, sub-features 2-3.

The Red-Team Agent's job is to break plans, but only in ways that could
actually happen. The specification is explicit: *the Red-Team Agent must create
plausible events connected to actual plan dependencies. It cannot inject random
irrelevant problems.* A tournament won by surviving impossible attacks tells
nobody anything.

Three mechanisms enforce that:

1. **Every scenario must name a target assumption.** The contract requires
   `target_assumption_id`, so an attack that corresponds to nothing the plans
   actually depend on cannot be represented.
2. **The validator checks relevance and bounds.** A weather delay against
   inventory already inside the factory is rejected; so is a 400% demand spike,
   or a delay longer than the incident's own horizon.
3. **Magnitudes are sampled with a seeded generator.** The same seed produces
   the same tournament, so a plan's survival rate is reproducible rather than a
   roll of the dice.

The scenario set is frozen and shared across every plan. Fairness demands it:
if each plan faced its own attacks, the survival rates would not be comparable
and the Judge would be ranking noise.
"""

from __future__ import annotations

import numpy as np
from pydantic import Field

from app.contracts import (
    Assumption,
    RecoveryPlan,
    Scenario,
    ScenarioSet,
    ScenarioType,
    StrictModel,
)
from app.llm.cerebras import LLMUnavailable, llm
from app.logging_setup import log_event

# Plausible magnitude bounds per scenario type, as (minimum, maximum, unit).
# These are the realism envelope: a supplier slipping three more days is an
# ordinary Tuesday, a supplier slipping ninety days is a different company.
MAGNITUDE_BOUNDS: dict[ScenarioType, tuple[float, float, str]] = {
    ScenarioType.SUPPLIER_DELAY_EXTENDED: (1.0, 7.0, "days"),
    ScenarioType.SUPPLIER_QUANTITY_REDUCED: (0.15, 0.60, "fraction of committed quantity"),
    ScenarioType.SUPPLIER_WITHDRAWS_QUOTE: (1.0, 1.0, "whole quote"),
    ScenarioType.EXPEDITE_UNAVAILABLE: (1.0, 1.0, "expedited option"),
    ScenarioType.TRACKING_CONTRADICTION: (1.0, 1.0, "claim"),
    ScenarioType.INVENTORY_CORRECTED_DOWN: (0.05, 0.30, "fraction of usable stock"),
    ScenarioType.DEMAND_SPIKE: (0.10, 0.35, "fraction above baseline"),
    ScenarioType.QUALITY_CERT_REJECTED: (1.0, 1.0, "certificate"),
    ScenarioType.PRODUCTION_PRIORITY_CHANGED: (1.0, 2.0, "priority levels"),
    ScenarioType.APPROVAL_DELAYED: (2.0, 12.0, "hours"),
    ScenarioType.ROUTE_UNAVAILABLE: (12.0, 72.0, "hours of additional transit"),
}

# Which scenario types can meaningfully attack which kind of assumption.
# This table is what stops a quality-certificate rejection being aimed at an
# approval-timing assumption.
RELEVANT_TYPES: dict[str, list[ScenarioType]] = {
    "supplier_delivery": [
        ScenarioType.SUPPLIER_DELAY_EXTENDED,
        ScenarioType.SUPPLIER_QUANTITY_REDUCED,
        ScenarioType.SUPPLIER_WITHDRAWS_QUOTE,
        ScenarioType.EXPEDITE_UNAVAILABLE,
        ScenarioType.QUALITY_CERT_REJECTED,
        ScenarioType.ROUTE_UNAVAILABLE,
    ],
    "partial_collection": [
        ScenarioType.SUPPLIER_QUANTITY_REDUCED,
        ScenarioType.TRACKING_CONTRADICTION,
        ScenarioType.SUPPLIER_DELAY_EXTENDED,
    ],
    "inventory": [
        ScenarioType.INVENTORY_CORRECTED_DOWN,
        ScenarioType.DEMAND_SPIKE,
    ],
    "approval": [ScenarioType.APPROVAL_DELAYED],
    "production": [
        ScenarioType.PRODUCTION_PRIORITY_CHANGED,
        ScenarioType.DEMAND_SPIKE,
    ],
}


def classify_assumption(assumption: Assumption) -> str:
    """Bucket an assumption so only relevant attack types are considered."""
    claim = assumption.claim.lower()
    if "collection" in claim or "releases" in claim:
        return "partial_collection"
    if "delivers" in claim or "delivery" in claim:
        return "supplier_delivery"
    if "stock" in claim or "usable" in claim:
        return "inventory"
    if "approval" in claim:
        return "approval"
    if "delay" in claim or "production" in claim or "commitment" in claim:
        return "production"
    return "supplier_delivery"


class ProposedScenario(StrictModel):
    """One attack the Red-Team proposes, before validation."""

    target_assumption_index: int = Field(
        ge=0, description="Index into the assumption list this attack targets"
    )
    scenario_type: str = Field(description="One of the allowed scenario type names")
    description: str = Field(description="What happens, in one operational sentence")
    severity: str = Field(description="low, medium or high — how hard this hits")
    occurs_at_hours: float = Field(
        ge=0, description="Hours after execution begins that the event lands"
    )
    rationale: str = Field(description="Why this is plausible for THIS supplier or entity")


class RedTeamOutput(StrictModel):
    """The Red-Team's proposed attack set."""

    scenarios: list[ProposedScenario] = Field(
        description="Attacks targeting the stated assumptions, most damaging first"
    )


REDTEAM_SYSTEM = """\
You are the Red-Team Agent. You try to break supply-chain recovery plans before
they are trusted with real money and real production lines.

You are given the assumptions a set of plans depends on. Your job is to propose
realistic events that would make those assumptions false.

RULES:
- Every scenario MUST target one of the listed assumptions by index. An attack
  that corresponds to no stated assumption will be discarded.
- Attacks must be PLAUSIBLE for the specific entity named. A supplier with a
  62% on-time record slipping again is plausible. That same supplier being
  destroyed by a meteor is not. You are modelling a bad week, not a disaster
  film.
- Prefer the failure that is most likely AND most damaging. A tiny delay to a
  supplier nobody depends on is a wasted scenario.
- Do not propose the same failure twice with different wording.
- You may only use these scenario types:
  supplier_delay_extended, supplier_quantity_reduced, supplier_withdraws_quote,
  expedite_unavailable, tracking_contradiction, inventory_corrected_down,
  demand_spike, quality_cert_rejected, production_priority_changed,
  approval_delayed, route_unavailable

Think about which single event would embarrass the planners most: the thing
they all quietly assumed would hold.\
"""


def _sample_magnitude(
    scenario_type: ScenarioType, severity: str, rng: np.random.Generator
) -> tuple[float, str]:
    """Draw a bounded magnitude for an attack, scaled by its stated severity.

    Seeded so the tournament is reproducible: the same incident and seed always
    produce the same attacks with the same force.
    """
    low, high, unit = MAGNITUDE_BOUNDS[scenario_type]
    if high == low:
        return low, unit

    fraction = {"low": (0.0, 0.4), "medium": (0.3, 0.7), "high": (0.6, 1.0)}.get(
        severity.lower(), (0.3, 0.7)
    )
    position = float(rng.uniform(*fraction))
    return round(low + (high - low) * position, 3), unit


def _deterministic_scenarios(
    assumptions: list[Assumption], rng: np.random.Generator
) -> list[Scenario]:
    """Generate one targeted attack per high-value assumption, without a model.

    The fallback, and also the floor: whatever the model proposes, the plans are
    always tested against a direct attack on each critical dependency. A
    tournament that only ran the model's ideas would vary in rigour run to run.
    """
    scenarios: list[Scenario] = []
    for assumption in assumptions:
        if assumption.criticality == "low":
            continue
        bucket = classify_assumption(assumption)
        candidates = RELEVANT_TYPES.get(bucket, [ScenarioType.SUPPLIER_DELAY_EXTENDED])
        scenario_type = candidates[int(rng.integers(0, len(candidates)))]
        severity = "high" if assumption.criticality == "high" else "medium"
        magnitude, unit = _sample_magnitude(scenario_type, severity, rng)

        scenarios.append(Scenario(
            scenario_type=scenario_type,
            target_assumption_id=assumption.assumption_id,
            description=(
                f"{scenario_type.value.replace('_', ' ')} affecting "
                f"{assumption.subject_entity}: {assumption.failure_effect}"
            ),
            affected_entity=assumption.subject_entity,
            magnitude=magnitude,
            magnitude_unit=unit,
            occurs_at_hours=round(float(rng.uniform(2.0, 36.0)), 1),
            probability_band=severity,
            rationale=(
                f"directly attacks a {assumption.criticality}-criticality dependency "
                f"with modelled probability {assumption.probability:.0%}"
            ),
        ))
    return scenarios


def validate_scenario(
    scenario: Scenario, assumptions_by_id: dict[str, Assumption], horizon_hours: float
) -> tuple[bool, str]:
    """Reject impossible, irrelevant or unfair attacks.

    Returns `(accepted, reason)`. The reason is recorded either way, so the UI
    can show what the Red-Team tried and why it was disallowed — which is itself
    evidence that the tournament was fair.
    """
    assumption = assumptions_by_id.get(scenario.target_assumption_id)
    if assumption is None:
        return False, "targets no stated assumption; attacks must be grounded in a dependency"

    allowed = RELEVANT_TYPES.get(classify_assumption(assumption), [])
    if scenario.scenario_type not in allowed:
        return False, (
            f"'{scenario.scenario_type.value}' cannot affect an assumption about "
            f"{classify_assumption(assumption).replace('_', ' ')}"
        )

    low, high, _unit = MAGNITUDE_BOUNDS[scenario.scenario_type]
    if not (low - 1e-9) <= scenario.magnitude <= (high + 1e-9):
        return False, (
            f"magnitude {scenario.magnitude} is outside the plausible range "
            f"{low}-{high} for {scenario.scenario_type.value}"
        )

    if scenario.occurs_at_hours > horizon_hours:
        return False, (
            f"lands at {scenario.occurs_at_hours:.0f}h, beyond the "
            f"{horizon_hours:.0f}h recovery horizon — it could not affect the outcome"
        )

    return True, "targets a stated dependency with a plausible magnitude and timing"


def generate_scenario_set(
    plans: list[RecoveryPlan],
    assumptions: list[Assumption],
    *,
    incident_id: str,
    horizon_hours: float,
    seed: int = 20260822,
    use_model: bool = True,
) -> ScenarioSet:
    """Build the frozen, shared set of attacks every plan will face.

    Args:
        plans: the feasible plans entering the tournament.
        assumptions: every assumption mined across all plans.
        incident_id: for the live log.
        horizon_hours: how far ahead the simulation runs.
        seed: makes magnitudes and timings reproducible.
        use_model: set False to run only the deterministic attack set.

    Returns:
        A `ScenarioSet` holding both accepted and rejected scenarios.
    """
    rng = np.random.default_rng(seed)
    assumptions_by_id = {a.assumption_id: a for a in assumptions}

    scenarios = _deterministic_scenarios(assumptions, rng)

    if use_model and assumptions:
        listing = "\n".join(
            f"[{i}] {a.claim}\n"
            f"     entity: {a.subject_entity} | criticality: {a.criticality} | "
            f"holds with probability {a.probability:.0%}\n"
            f"     if it fails: {a.failure_effect}"
            for i, a in enumerate(assumptions)
        )
        context = (
            f"Recovery horizon: {horizon_hours:.0f} hours.\n"
            f"{len(plans)} competing plans depend on these assumptions:\n\n{listing}\n\n"
            f"Propose the attacks most likely to break them."
        )
        try:
            proposed = llm.structured(
                RedTeamOutput, REDTEAM_SYSTEM, context,
                actor="RedTeamAgent", incident_id=incident_id,
                heavy=True, temperature=0.5, max_tokens=5000,
            )
            for item in proposed.scenarios:
                if not 0 <= item.target_assumption_index < len(assumptions):
                    continue
                try:
                    scenario_type = ScenarioType(item.scenario_type)
                except ValueError:
                    continue
                target = assumptions[item.target_assumption_index]
                magnitude, unit = _sample_magnitude(scenario_type, item.severity, rng)
                scenarios.append(Scenario(
                    scenario_type=scenario_type,
                    target_assumption_id=target.assumption_id,
                    description=item.description,
                    affected_entity=target.subject_entity,
                    magnitude=magnitude,
                    magnitude_unit=unit,
                    occurs_at_hours=min(item.occurs_at_hours, horizon_hours),
                    probability_band=(
                        item.severity.lower()
                        if item.severity.lower() in ("low", "medium", "high")
                        else "medium"
                    ),
                    rationale=item.rationale,
                ))
        except LLMUnavailable:
            log_event(
                "scenario", "RedTeamAgent",
                "model unavailable; using the deterministic attack set only",
                incident_id=incident_id, level="warning",
            )

    # --- validation and de-duplication ---------------------------------------
    accepted: list[Scenario] = []
    rejected: list[Scenario] = []
    seen: set[tuple[str, str, float]] = set()

    for scenario in scenarios:
        ok, reason = validate_scenario(scenario, assumptions_by_id, horizon_hours)
        if not ok:
            rejected.append(scenario.model_copy(update={
                "accepted": False, "rejection_reason": reason
            }))
            continue

        fingerprint = (
            scenario.scenario_type.value,
            scenario.affected_entity,
            round(scenario.magnitude, 2),
        )
        if fingerprint in seen:
            rejected.append(scenario.model_copy(update={
                "accepted": False,
                "rejection_reason": "duplicate of an attack already in the set",
            }))
            continue

        seen.add(fingerprint)
        accepted.append(scenario.model_copy(update={"rationale": scenario.rationale}))

    scenario_set = ScenarioSet(
        incident_id=incident_id,
        created_by="RedTeamAgent",
        scenarios=accepted,
        rejected_scenarios=rejected,
        seed=seed,
    )

    log_event(
        "scenario", "ScenarioValidator",
        f"scenario set frozen: {len(accepted)} accepted, {len(rejected)} rejected",
        incident_id=incident_id,
        data={
            "types": sorted({s.scenario_type.value for s in accepted}),
            "rejections": [
                {"type": s.scenario_type.value, "reason": s.rejection_reason}
                for s in rejected
            ][:6],
            "seed": seed,
        },
    )
    return scenario_set
