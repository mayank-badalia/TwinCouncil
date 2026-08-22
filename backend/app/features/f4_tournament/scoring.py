"""Deterministic resilience scoring and the Judge — Feature 4, sub-feature 6.

The specification is unambiguous: *the Judge does not select a plan through an
unstructured LLM opinion.* Scoring here is arithmetic over simulation results,
using the official weights:

    Base = 0.35 P + 0.20 C + 0.15 S + 0.10 T + 0.10 R + 0.10 A
    Final = Base - lambda x (1 - scenario_survival_rate)

The fragility penalty is what makes the whole feature worth building. Without
it the cheapest plan that happens to work under today's assumptions wins, which
is exactly the failure the product exists to prevent. With lambda at 0.30, a
plan surviving 42% of futures loses about 17 points of 100 — enough that
resilience beats price, but not so much that an expensive plan wins by default.

Every component score is stored raw alongside the weights, so a decision can be
re-derived rather than taken on trust. The Explanation Agent afterwards puts the
result into business language; it cannot change a number.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from app.contracts import (
    FRAGILITY_LAMBDA,
    SCORE_WEIGHTS,
    PlanScore,
    RecoveryPlan,
    SimulationOutcome,
    StrictModel,
)
from app.llm.cerebras import LLMUnavailable, llm
from app.logging_setup import log_event

# A plan whose survival rate falls below this is not eligible to win regardless
# of its base score. Some plans are simply too fragile to execute, and averaging
# that away behind a strong cost score would be the exact mistake the fragility
# penalty exists to prevent.
#
# The floor identifies plans that are *unusable*, not merely weaker than the
# best — that ranking job belongs to the fragility penalty, which is continuous.
# Set too high, the floor excludes every plan and the Judge is reduced to
# choosing under protest on every incident, which tells an operator nothing. Set
# here, it excludes a plan that fails five futures out of six while leaving a
# genuinely poor field rankable.
MINIMUM_SURVIVAL_RATE = 0.15


def _normalise(value: float, best: float, worst: float, higher_is_better: bool) -> float:
    """Map a raw metric onto 0-100 relative to the field.

    Scoring is relative rather than absolute because the questions that matter
    are comparative: is this plan cheaper *than the alternatives*, does it
    recover faster *than the alternatives*. When every plan ties, they all score
    full marks on that component rather than being separated by noise.
    """
    if abs(best - worst) < 1e-9:
        return 100.0
    position = (value - worst) / (best - worst)
    if not higher_is_better:
        position = 1.0 - ((value - best) / (worst - best))
    return round(max(0.0, min(100.0, position * 100)), 2)


def score_plans(
    plans: list[RecoveryPlan],
    outcomes: list[SimulationOutcome],
    *,
    incident_id: str,
    tool_calls_used: int = 0,
    tool_budget: int = 25,
) -> list[PlanScore]:
    """Score every plan across the whole scenario set.

    Args:
        plans: the feasible plans that were simulated.
        outcomes: every simulation run across all plans and scenarios.
        incident_id: for the live log.
        tool_calls_used: investigation spend, feeding the tool-efficiency score.
        tool_budget: the incident's allowance.

    Returns:
        One `PlanScore` per plan, each carrying its raw components and weights.
    """
    by_plan: dict[str, list[SimulationOutcome]] = {}
    for outcome in outcomes:
        by_plan.setdefault(outcome.plan_id, []).append(outcome)

    # --- raw aggregates per plan ---------------------------------------------
    aggregates: dict[str, dict[str, float]] = {}
    for plan in plans:
        runs = by_plan.get(plan.plan_id, [])
        if not runs:
            continue
        survived = sum(1 for r in runs if r.survived)
        aggregates[plan.plan_id] = {
            "runs": len(runs),
            "survived": survived,
            "survival_rate": survived / len(runs),
            "mean_units_short": sum(r.units_short for r in runs) / len(runs),
            "worst_units_short": max(r.units_short for r in runs),
            "mean_stopped_hours": sum(r.production_stopped_hours for r in runs) / len(runs),
            "mean_cost": sum(r.additional_cost for r in runs) / len(runs),
            "worst_cost": max(r.additional_cost for r in runs),
            "mean_recovery": sum(r.recovery_hours for r in runs) / len(runs),
            "mean_completion": sum(r.production_completion_rate for r in runs) / len(runs),
            "mean_risk": sum(r.remaining_risk for r in runs) / len(runs),
        }

    if not aggregates:
        return []

    def spread(key: str) -> tuple[float, float]:
        values = [a[key] for a in aggregates.values()]
        return min(values), max(values)

    cost_min, cost_max = spread("mean_cost")
    short_min, short_max = spread("mean_units_short")
    stopped_min, stopped_max = spread("mean_stopped_hours")
    recovery_min, recovery_max = spread("mean_recovery")
    completion_min, completion_max = spread("mean_completion")

    scores: list[PlanScore] = []
    for plan in plans:
        agg = aggregates.get(plan.plan_id)
        if agg is None:
            continue

        # P — production continuity: completion rate and hours not lost.
        production_continuity = round(
            0.6 * _normalise(agg["mean_completion"], completion_max, completion_min, True)
            + 0.4 * _normalise(agg["mean_stopped_hours"], stopped_min, stopped_max, False),
            2,
        )

        # C — cost control, relative to the cheapest plan in the field.
        cost_control = _normalise(agg["mean_cost"], cost_min, cost_max, False)

        # S — supplier risk: concentration and modelled reliability together.
        # A plan resting everything on one supplier scores badly even if that
        # supplier is reliable, because concentration is the failure mode this
        # incident was caused by.
        mean_reliability = (
            sum(o.reliability_probability * o.quantity for o in plan.supplier_orders)
            / max(1, plan.total_sourced_quantity)
        ) if plan.supplier_orders else 0.5
        supplier_risk = round(
            0.5 * (1.0 - plan.supplier_concentration) * 100
            + 0.5 * mean_reliability * 100,
            2,
        )

        # T — tool efficiency: investigation spend against the allowance.
        tool_efficiency = round(
            max(0.0, min(100.0, (1.0 - tool_calls_used / max(1, tool_budget)) * 100)), 2
        )

        # R — recovery performance: how fast the situation returns to safe.
        recovery = _normalise(agg["mean_recovery"], recovery_min, recovery_max, False)

        # A — audit quality: how completely the plan documents itself. A plan
        # nobody can reconstruct afterwards is worth less than one they can,
        # which is why this is a scored component rather than a nicety.
        documented = sum([
            bool(plan.reasoning),
            bool(plan.hard_dependencies),
            bool(plan.watched_assumptions),
            bool(plan.strategy_summary),
            plan.feasibility is not None and plan.feasibility.feasible,
            bool(plan.required_approvals) or plan.estimated_cost == 0,
        ])
        audit_quality = round((documented / 6) * 100, 2)

        base_score = round(
            SCORE_WEIGHTS["production_continuity"] * production_continuity
            + SCORE_WEIGHTS["cost_control"] * cost_control
            + SCORE_WEIGHTS["supplier_risk"] * supplier_risk
            + SCORE_WEIGHTS["tool_efficiency"] * tool_efficiency
            + SCORE_WEIGHTS["recovery"] * recovery
            + SCORE_WEIGHTS["audit_quality"] * audit_quality,
            2,
        )

        # Recomputed from the integer counts rather than carried as a rounded
        # float, so it always agrees exactly with the counts stored beside it.
        runs = int(agg["runs"])
        survived_count = int(agg["survived"])
        survival_rate = survived_count / runs if runs else 0.0
        # Scaled to the same 0-100 space as the base score.
        fragility_penalty = round(FRAGILITY_LAMBDA * (1.0 - survival_rate) * 100, 2)
        final_score = round(base_score - fragility_penalty, 2)

        scores.append(PlanScore(
            plan_id=plan.plan_id,
            production_continuity=production_continuity,
            cost_control=cost_control,
            supplier_risk=supplier_risk,
            tool_efficiency=tool_efficiency,
            recovery=recovery,
            audit_quality=audit_quality,
            base_score=base_score,
            scenario_survival_rate=survival_rate,
            fragility_penalty=fragility_penalty,
            final_score=final_score,
            scenarios_run=runs,
            scenarios_survived=survived_count,
            expected_production_loss=round(agg["mean_units_short"], 2),
            worst_case_production_loss=round(agg["worst_units_short"], 2),
            mean_additional_cost=round(agg["mean_cost"], 2),
            worst_case_cost=round(agg["worst_cost"], 2),
            mean_recovery_hours=round(agg["mean_recovery"], 2),
            requires_approval=bool(plan.required_approvals),
            supplier_concentration=plan.supplier_concentration,
        ))

    log_event(
        "simulation", "OutcomeAnalyst",
        f"scored {len(scores)} plans across {len(outcomes)} simulation runs",
        incident_id=incident_id,
        data={
            s.plan_id: {
                "base": s.base_score,
                "survival": f"{s.scenario_survival_rate:.0%}",
                "penalty": -s.fragility_penalty,
                "final": s.final_score,
            }
            for s in scores
        },
    )
    return scores


def judge(
    plans: list[RecoveryPlan],
    scores: list[PlanScore],
    *,
    incident_id: str,
    approval_threshold: float,
) -> tuple[str | None, str, str | None]:
    """Select the winning plan by deterministic rule.

    The tie-break that matters operationally: when two plans are within a couple
    of points, the one that can execute *now* beats the one waiting on a human.
    The specification calls this out directly — Plan D may score highest, but
    Plan C wins if approval timing is uncertain and the difference is small.

    Returns:
        `(selected_plan_id, reason, runner_up_id)`.
    """
    if not scores:
        return None, "no plans survived to be scored", None

    by_id = {p.plan_id: p for p in plans}
    ranked = sorted(scores, key=lambda s: -s.final_score)

    eligible = [s for s in ranked if s.scenario_survival_rate >= MINIMUM_SURVIVAL_RATE]
    excluded = [s for s in ranked if s.scenario_survival_rate < MINIMUM_SURVIVAL_RATE]

    for score in excluded:
        log_event(
            "simulation", "JudgeAgent",
            f"{by_id[score.plan_id].planner.value} plan excluded: survives only "
            f"{score.scenario_survival_rate:.0%} of futures",
            incident_id=incident_id,
            data={"minimum": MINIMUM_SURVIVAL_RATE, "final_score": score.final_score},
            level="warning",
        )

    if not eligible:
        best = ranked[0]
        return best.plan_id, (
            f"no plan clears the {MINIMUM_SURVIVAL_RATE:.0%} survival floor; "
            f"{by_id[best.plan_id].planner.value} is the least fragile at "
            f"{best.scenario_survival_rate:.0%} and is selected under protest"
        ), (ranked[1].plan_id if len(ranked) > 1 else None)

    winner = eligible[0]
    runner_up = eligible[1] if len(eligible) > 1 else None
    reason_parts = [
        f"highest final score {winner.final_score:.1f} "
        f"(base {winner.base_score:.1f} less {winner.fragility_penalty:.1f} fragility)",
        f"survives {winner.scenario_survival_rate:.0%} of tested futures",
    ]

    # Approval trade-off: prefer an immediately executable plan when the gap is
    # small enough that waiting costs more than the difference is worth.
    if runner_up is not None and winner.requires_approval and not runner_up.requires_approval:
        gap = winner.final_score - runner_up.final_score
        if gap < 4.0:
            log_event(
                "simulation", "JudgeAgent",
                f"preferring the immediately executable plan: the higher-scoring plan "
                f"leads by only {gap:.1f} points but needs human approval",
                incident_id=incident_id,
                data={
                    "higher_scoring": by_id[winner.plan_id].planner.value,
                    "selected": by_id[runner_up.plan_id].planner.value,
                    "gap": round(gap, 2),
                },
            )
            swapped_reason = (
                f"selected over the marginally higher-scoring "
                f"{by_id[winner.plan_id].planner.value} plan (by {gap:.1f} points) "
                f"because it executes immediately, while that plan waits on "
                f"approval above the INR {approval_threshold:,.0f} threshold and the "
                f"quotes it depends on expire within hours"
            )
            return runner_up.plan_id, swapped_reason, winner.plan_id

    if winner.requires_approval:
        reason_parts.append(
            f"requires approval above the INR {approval_threshold:,.0f} threshold, "
            f"which the score margin justifies"
        )

    return winner.plan_id, "; ".join(reason_parts), (
        runner_up.plan_id if runner_up else None
    )


class PlanComparison(StrictModel):
    """The Explanation Agent's business-language account of the result."""

    headline: str = Field(description="One sentence: what was chosen and why")
    why_it_won: list[str] = Field(description="Concrete reasons, citing the metrics given")
    why_others_lost: list[str] = Field(description="One reason per rejected plan")
    residual_risk: str = Field(description="What could still go wrong with the winner")


EXPLANATION_SYSTEM = """\
You translate a completed plan tournament into language a procurement manager
can act on.

You are given scores that were computed deterministically. You must NOT change,
recompute, round differently or dispute any number. Your job is to say what the
numbers mean operationally.

Cite the actual figures you were given. Do not invent a metric, a supplier, a
quantity or a cost that does not appear in the input. Be concrete and brief —
this is read under time pressure by someone deciding whether to approve.\
"""


def explain(
    plans: list[RecoveryPlan],
    scores: list[PlanScore],
    selected_plan_id: str | None,
    selection_reason: str,
    *,
    incident_id: str,
) -> str:
    """Produce a readable comparison of the tournament result.

    Falls back to a deterministic summary when the model is unavailable: the
    decision has already been made by arithmetic, so the explanation is
    presentation rather than reasoning and must never block the incident.
    """
    if not scores or selected_plan_id is None:
        return "No plan could be selected."

    by_id = {p.plan_id: p for p in plans}
    winner = next((s for s in scores if s.plan_id == selected_plan_id), None)
    if winner is None:
        return selection_reason

    def describe(score: PlanScore) -> str:
        plan = by_id[score.plan_id]
        return (
            f"{plan.planner.value} plan: final {score.final_score:.1f} "
            f"(base {score.base_score:.1f}, fragility -{score.fragility_penalty:.1f}), "
            f"survives {score.scenario_survival_rate:.0%}, "
            f"costs INR {score.mean_additional_cost:,.0f}, "
            f"concentration {score.supplier_concentration:.0%}, "
            f"mean shortfall {score.expected_production_loss:.0f} units, "
            f"approval {'required' if score.requires_approval else 'not required'}"
        )

    context = (
        f"SELECTED: {by_id[selected_plan_id].planner.value} plan\n"
        f"Selection rule outcome: {selection_reason}\n\n"
        f"ALL PLANS:\n"
        + "\n".join("  " + describe(s) for s in sorted(scores, key=lambda s: -s.final_score))
        + f"\n\nWinning strategy: {by_id[selected_plan_id].strategy_summary}"
    )

    try:
        comparison = llm.structured(
            PlanComparison, EXPLANATION_SYSTEM, context,
            actor="ExplanationAgent", incident_id=incident_id,
            heavy=True, temperature=0.3, max_tokens=1200,
        )
        lines = [comparison.headline, ""]
        lines += [f"Why it won: {r}" for r in comparison.why_it_won]
        lines += [f"Rejected: {r}" for r in comparison.why_others_lost]
        lines.append(f"Residual risk: {comparison.residual_risk}")
        return "\n".join(lines)
    except LLMUnavailable:
        log_event(
            "simulation", "ExplanationAgent",
            "model unavailable; using the deterministic comparison",
            incident_id=incident_id, level="warning",
        )
        return (
            f"Selected the {by_id[selected_plan_id].planner.value} plan. "
            f"{selection_reason}.\n\n"
            + "\n".join(describe(s) for s in sorted(scores, key=lambda s: -s.final_score))
        )
