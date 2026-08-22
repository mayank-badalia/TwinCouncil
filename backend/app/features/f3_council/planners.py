"""The four council planners — Feature 3, sub-features 1-4.

Each planner is an LLM agent with a deliberately different objective, and each
is given the *same* frozen snapshot with no sight of the others' output. The
isolation is the mechanism: one model asked for four plans converges on four
rewordings of the same obvious answer, which would make the tournament
downstream meaningless.

The division of labour follows the specification exactly — *the LLM proposes
strategies, the optimiser determines whether they are mathematically feasible*:

    planner (LLM)  ->  chooses the SHAPE of the strategy
                       may safety stock be used? may orders slip? how many
                       suppliers? what trade-off weights?

    CP-SAT         ->  decides the NUMBERS
                       which supplier, how many units, what slips and by how
                       long, and whether the shape is possible at all

A planner therefore cannot invent an allocation, a price or a delivery date.
The worst it can do is propose a strategy shape that turns out infeasible, and
that comes back as a typed violation it gets one chance to repair.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.contracts import PlannerType, StrictModel
from app.features.f3_council.optimiser import (
    AllocationProblem,
    AllocationSolution,
    solve_allocation,
)
from app.llm.cerebras import LLMUnavailable, llm
from app.logging_setup import log_event


class StrategyChoice(StrictModel):
    """The shape of a recovery strategy, before any numbers are computed.

    Everything here is a constraint or a preference the optimiser can act on.
    There is deliberately no field for a quantity, a price or a supplier
    allocation — those are the optimiser's output, not the planner's opinion.
    """

    strategy_summary: str = Field(
        description="One line a procurement manager could compare against other plans"
    )
    reasoning: str = Field(description="Why this shape, given this specific situation")
    use_safety_stock: bool = Field(
        description="Whether consuming the protective buffer is acceptable for this objective"
    )
    allow_rescheduling: bool = Field(
        description="Whether lower-priority production may be delayed"
    )
    max_suppliers: int | None = Field(
        description=(
            "Cap on the number of distinct supply sources, or null for no cap. "
            "A partial shipment from the delaying supplier COUNTS as one source. "
            "Setting a low cap CONCENTRATES risk onto fewer suppliers — use null "
            "unless you specifically want to limit coordination overhead."
        )
    )
    prefer_partial_shipment: bool = Field(
        description="Whether to lean on a partial shipment from the delaying supplier"
    )
    key_risk: str = Field(description="The single biggest way this strategy could fail")


PLANNER_BRIEFS: dict[PlannerType, dict[str, str]] = {
    PlannerType.COST: {
        "role": "Cost Planner",
        "objective": "Prevent unacceptable disruption at the lowest additional cost.",
        "guidance": """\
You prefer using existing inventory, recovering through the original supplier,
lower-cost qualified suppliers, minimal expedited shipping, and rescheduling
wherever that is cheaper than emergency buying.

You are not reckless: an unacceptable disruption is still unacceptable. But
where two options both keep the business whole, you take the cheaper one.
You are willing to let low-priority production slip to avoid emergency spend.""",
    },
    PlannerType.CONTINUITY: {
        "role": "Continuity Planner",
        "objective": "Maximise the probability that high-priority production continues.",
        "guidance": """\
You accept higher cost when it is justified. You prefer fast suppliers, split
sourcing, partial shipments, backup quantity and early procurement action.

You buy redundancy deliberately. A plan sized exactly to demand fails outright
if one supplier slips, so you would rather over-procure from reliable suppliers
than arrive exactly on the deadline with no margin. You are reluctant to let
high-priority orders slip and reluctant to consume the safety buffer, because
the buffer is what protects you against the next disruption.""",
    },
    PlannerType.SUPPLIER_RISK: {
        "role": "Supplier-Risk Planner",
        "objective": "Minimise dependence on unreliable or unverified suppliers.",
        "guidance": """\
You weigh historical promise accuracy, quality scores, tracking contradictions,
supplier concentration and previous delivery failures.

The disruption you are recovering from was itself caused by depending on one
supplier. Rebuilding that dependency with a different name on it is the
failure mode you exist to prevent, so you spread quantity across suppliers even
at higher cost and more coordination. You distrust any supplier that has
already contradicted itself in this incident.

Do NOT cap the number of suppliers. A cap is the opposite of what you want: it
forces larger quantities onto fewer sources, which is the concentration you
exist to avoid. Leave max_suppliers null and let the optimiser spread the
quantity as widely as the constraints allow.""",
    },
    PlannerType.HYBRID: {
        "role": "Hybrid Planner",
        "objective": (
            "Combine inventory allocation, production rescheduling, partial "
            "shipments and supplier orders into the best overall balance."
        ),
        "guidance": """\
You are the most creative planner. You combine levers the others use singly:
some units from existing stock, some from one supplier, some from another, a
lower-priority order delayed, the safety buffer used with justification and
restored when the original order finally arrives.

You are explicitly permitted to use the safety stock where the justification is
sound, and to delay lower-priority production. Your job is the best overall
outcome, not the best score on any single axis.""",
    },
}


PLANNER_SYSTEM = """\
You are the {role} on an emergency supply-chain recovery council.

Your objective: {objective}

{guidance}

CRITICAL RULES:
- You choose the SHAPE of a strategy. A constraint solver computes the actual
  quantities, suppliers, costs and timings. Never state a quantity, a price, a
  supplier allocation or a delivery date — you have no authority over those and
  any number you invent would be discarded.
- Every fact you are given came from a verified tool call. Do not add facts.
- Other planners are working on this same incident with different objectives.
  You cannot see their work and must not try to guess it. Produce the strategy
  YOUR objective demands, even if you suspect another planner would disagree.
  Disagreement between planners is the point — it is what gets stress-tested.
- Be decisive. A hedged strategy that tries to satisfy every objective is worse
  than a clear one that satisfies yours, because the council needs genuinely
  different options to compare.\
"""


def _render_snapshot(snapshot: dict[str, object]) -> str:
    """Render the frozen incident snapshot every planner sees identically."""
    quotes = snapshot.get("quotes") or []
    orders = snapshot.get("orders") or []
    partial = snapshot.get("partial_offer")

    quote_lines = "\n".join(
        f"  - {q['supplier_id']}: up to {q['available_quantity']} units at "
        f"INR {q['unit_price']:,.2f}/unit, expedite fee INR {q['expedite_fee']:,.0f}, "
        f"arrives in {q['delivery_days']:.0f} days, "
        f"reliability {q['reliability_probability']:.0%}, "
        f"min order {q['minimum_order_quantity']}"
        for q in quotes
    ) or "  - none available"

    order_lines = "\n".join(
        f"  - {o['production_order_id']}: {o['required_quantity']} units needed in "
        f"{o['start_hours']:.0f}h, priority {o['priority']}, "
        f"value INR {o['value']:,.0f}"
        for o in orders
    ) or "  - none"

    partial_line = (
        f"  {partial['supplier_id']} offered {partial['offered_quantity']} units "
        f"as a partial shipment, "
        f"{'CONFIRMED with a pickup reference' if partial['committed'] else 'HEDGED — not committed, no reference given'}"
        if partial else "  none offered"
    )

    return f"""\
INCIDENT {snapshot['incident_id']} — {snapshot['component_id']}

POSITION (all figures tool-verified):
  Usable stock: {snapshot['usable_stock']} units
  Safety buffer: {snapshot['safety_stock']} units (protected)
  Deployable without touching the buffer: {snapshot['deployable_stock']} units
  Consumption: {snapshot['daily_consumption']:.0f} units/day
  Safety buffer breached in: {snapshot['hours_until_breach']:.0f} hours
  Shortage that must be sourced: {snapshot['shortage_quantity']} units

WHAT WENT WRONG:
{chr(10).join('  - ' + f for f in snapshot.get('findings', [])) or '  - supplier delay'}

PRODUCTION AT RISK:
{order_lines}

AVAILABLE QUOTES:
{quote_lines}

PARTIAL SHIPMENT FROM THE DELAYING SUPPLIER:
{partial_line}

COMMERCIAL LIMITS:
  Budget available: INR {snapshot['budget_available']:,.0f}
  Spend above INR {snapshot['approval_threshold']:,.0f} requires human approval
  (a plan may exceed it — that is a trade-off, not a prohibition)

Choose the shape of your strategy.\
"""


def _fallback_strategy(planner: PlannerType) -> StrategyChoice:
    """Deterministic strategy shape when the model is unavailable.

    Each fallback still expresses that planner's objective, so a model outage
    degrades the council's articulacy rather than collapsing four distinct
    positions into one.
    """
    shapes = {
        PlannerType.COST: StrategyChoice(
            strategy_summary="Minimum viable spend, accepting lower-priority slippage",
            reasoning="Language model unavailable; applying the cost objective directly.",
            use_safety_stock=False, allow_rescheduling=True, max_suppliers=2,
            prefer_partial_shipment=True,
            key_risk="Delayed production if the cheapest supplier slips",
        ),
        PlannerType.CONTINUITY: StrategyChoice(
            strategy_summary="Over-procure from reliable suppliers to protect production",
            reasoning="Language model unavailable; applying the continuity objective directly.",
            use_safety_stock=False, allow_rescheduling=True, max_suppliers=None,
            prefer_partial_shipment=True,
            key_risk="Cost may exceed the approval threshold",
        ),
        PlannerType.SUPPLIER_RISK: StrategyChoice(
            strategy_summary="Spread quantity across suppliers to avoid concentration",
            reasoning="Language model unavailable; applying the risk objective directly.",
            use_safety_stock=True, allow_rescheduling=True, max_suppliers=None,
            prefer_partial_shipment=False,
            key_risk="Coordination overhead across multiple suppliers",
        ),
        PlannerType.HYBRID: StrategyChoice(
            strategy_summary="Blend stock, partial shipment, alternate supply and a reschedule",
            reasoning="Language model unavailable; applying the hybrid objective directly.",
            use_safety_stock=True, allow_rescheduling=True, max_suppliers=3,
            prefer_partial_shipment=True,
            key_risk="Uses the safety buffer, requiring plant-manager approval",
        ),
    }
    return shapes[planner]


def choose_strategy(
    planner: PlannerType, snapshot: dict[str, object], *, incident_id: str
) -> StrategyChoice:
    """Ask one planner for the shape of its recovery strategy."""
    brief = PLANNER_BRIEFS[planner]
    try:
        choice = llm.structured(
            StrategyChoice,
            PLANNER_SYSTEM.format(**brief),
            _render_snapshot(snapshot),
            actor=f"{brief['role']}",
            incident_id=incident_id,
            heavy=True,
            # A little temperature: four planners at absolute zero on the same
            # snapshot converge more than they should.
            temperature=0.4,
            max_tokens=1500,
        )
    except LLMUnavailable:
        log_event(
            "agent", brief["role"],
            "model unavailable, using deterministic strategy shape",
            incident_id=incident_id, level="warning",
        )
        return _fallback_strategy(planner)

    log_event(
        "plan", brief["role"],
        f"strategy chosen: {choice.strategy_summary}",
        incident_id=incident_id,
        data={
            "safety_stock": choice.use_safety_stock,
            "rescheduling": choice.allow_rescheduling,
            "max_suppliers": choice.max_suppliers,
            "prefer_partial": choice.prefer_partial_shipment,
            "key_risk": choice.key_risk[:80],
        },
    )
    return choice


# Objective name the optimiser expects, per planner.
_OBJECTIVE_FOR: dict[PlannerType, Literal["cost", "continuity", "supplier_risk", "hybrid"]] = {
    PlannerType.COST: "cost",
    PlannerType.CONTINUITY: "continuity",
    PlannerType.SUPPLIER_RISK: "supplier_risk",
    PlannerType.HYBRID: "hybrid",
}


def run_planner(
    planner: PlannerType,
    snapshot: dict[str, object],
    base_problem: AllocationProblem,
    *,
    incident_id: str,
) -> tuple[StrategyChoice, AllocationSolution]:
    """Run one planner end to end: choose a shape, then solve it.

    Returns both, so the compiler can record what the planner intended
    alongside what the solver actually found — including the case where the
    intended shape turned out to be infeasible.
    """
    choice = choose_strategy(planner, snapshot, incident_id=incident_id)

    problem = AllocationProblem(
        options=base_problem.options,
        demands=base_problem.demands,
        deployable_stock=base_problem.deployable_stock,
        safety_stock=base_problem.safety_stock,
        budget_available=base_problem.budget_available,
        approval_threshold=base_problem.approval_threshold,
        allow_safety_stock=choice.use_safety_stock,
        allow_rescheduling=choice.allow_rescheduling,
        max_suppliers=choice.max_suppliers,
    )

    solution = solve_allocation(
        problem, _OBJECTIVE_FOR[planner],
        incident_id=incident_id,
        weights={"continuity": 0.45, "cost": 0.30, "risk": 0.25},
    )

    # One repair cycle, as the resource map specifies. If the planner's chosen
    # shape is infeasible, the binding constraint is relaxed once and the solve
    # retried — a planner that asked for something impossible should get a
    # feasible version of its intent rather than nothing at all.
    if not solution.feasible:
        log_event(
            "plan", PLANNER_BRIEFS[planner]["role"],
            "chosen strategy is infeasible; attempting one repair",
            incident_id=incident_id,
            data={"violations": solution.violations}, level="warning",
        )
        repaired = AllocationProblem(
            options=base_problem.options,
            demands=base_problem.demands,
            deployable_stock=base_problem.deployable_stock,
            safety_stock=base_problem.safety_stock,
            budget_available=base_problem.budget_available,
            approval_threshold=base_problem.approval_threshold,
            # Relax the two levers a planner most often over-restricts.
            allow_safety_stock=True,
            allow_rescheduling=True,
            max_suppliers=None,
        )
        solution = solve_allocation(
            repaired, _OBJECTIVE_FOR[planner], incident_id=incident_id
        )
        if solution.feasible:
            log_event(
                "plan", PLANNER_BRIEFS[planner]["role"],
                "repair succeeded by relaxing safety-stock and rescheduling limits",
                incident_id=incident_id,
            )

    return choice, solution
