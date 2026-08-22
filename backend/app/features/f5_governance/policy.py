"""Deterministic policy gate — Feature 5, sub-feature 1.

Decides whether the selected plan may execute autonomously, needs a human, or
is prohibited outright. Nothing here consults a language model. The
specification's list of things a company cannot allow an AI system to do —
exceed purchasing authority, use uncertified suppliers, consume safety stock
silently, change production without permission — becomes a table of rules
evaluated in order, and every rule that fires is recorded with what it matched.

The rule table is held as data rather than as branching code. The resource map
notes that OPA/Rego is the better long-term home for this; keeping the rules as
a list of predicates means moving them later is a translation exercise rather
than a rewrite, and in the meantime every decision can name the exact rule that
caused it instead of pointing at an opaque verdict.

Ordering matters: prohibitions are evaluated before approvals. A plan using an
uncertified supplier is not "allowed with approval" — no one may authorise it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.contracts import (
    PolicyDecision,
    PolicyOutcome,
    PolicyRuleMatch,
    RecoveryPlan,
)
from app.logging_setup import log_event

POLICY_VERSION = "1.0"


@dataclass(frozen=True)
class PolicyRule:
    """One business rule, its verdict, and who can authorise the exception."""

    rule_id: str
    description: str
    outcome: PolicyOutcome
    required_role: str | None
    # Returns the matched facts when the rule fires, or None when it does not.
    predicate: Callable[[RecoveryPlan, dict[str, Any]], dict[str, Any] | None]


def _uncertified_supplier(
    plan: RecoveryPlan, context: dict[str, Any]
) -> dict[str, Any] | None:
    """Prohibited: sourcing from a supplier lacking a required certification.

    The last line of defence. Feature 2 filters these suppliers out and Feature
    3's validator rejects plans containing them, but this gate runs immediately
    before money moves, so it checks again rather than trusting that the earlier
    checks ran.
    """
    required = set(context.get("required_certifications") or [])
    if not required:
        return None
    held_by = context.get("supplier_certifications") or {}
    offenders = {}
    for order in plan.supplier_orders:
        if order.is_partial_from_original:
            continue
        missing = required - set(held_by.get(order.supplier_id, []))
        if missing:
            offenders[order.supplier_id] = sorted(missing)
    return {"suppliers": offenders} if offenders else None


def _unavoidable_shutdown(
    plan: RecoveryPlan, context: dict[str, Any]
) -> dict[str, Any] | None:
    """Escalate: production will stop whatever is done."""
    if plan.expected_production_saved < 0.5 and context.get("high_priority_units", 0) > 0:
        return {
            "expected_production_saved": plan.expected_production_saved,
            "high_priority_units_at_risk": context.get("high_priority_units"),
        }
    return None


def _over_budget(plan: RecoveryPlan, context: dict[str, Any]) -> dict[str, Any] | None:
    """Prohibited: committing more than the budget actually holds."""
    available = float(context.get("budget_available", 0.0))
    if plan.estimated_cost > available:
        return {"cost": plan.estimated_cost, "available": available}
    return None


def _above_approval_threshold(
    plan: RecoveryPlan, context: dict[str, Any]
) -> dict[str, Any] | None:
    """Approval: emergency spend above the procurement authority limit."""
    threshold = float(context.get("approval_threshold", 0.0))
    if plan.estimated_cost > threshold:
        return {"cost": plan.estimated_cost, "threshold": threshold}
    return None


def _consumes_safety_stock(
    plan: RecoveryPlan, _context: dict[str, Any]
) -> dict[str, Any] | None:
    """Approval: drawing down the protective buffer."""
    units = sum(a.from_safety_stock for a in plan.inventory_allocations)
    if units > 0:
        justifications = [
            a.justification for a in plan.inventory_allocations
            if a.from_safety_stock > 0 and a.justification
        ]
        return {"units": units, "justifications": justifications}
    return None


def _unreliable_sole_source(
    plan: RecoveryPlan, _context: dict[str, Any]
) -> dict[str, Any] | None:
    """Escalate: the recovery rebuilds a fragile single-source dependency.

    The specification names this directly — supplier reliability below 0.60 with
    no secondary source. Recovering from a single-supplier failure by creating
    another one is the mistake worth stopping a human to look at.
    """
    if plan.supplier_concentration < 0.90:
        return None
    weakest = min(
        (o for o in plan.supplier_orders), key=lambda o: o.reliability_probability,
        default=None,
    )
    if weakest is None or weakest.reliability_probability >= 0.60:
        return None
    return {
        "supplier": weakest.supplier_id,
        "reliability": round(weakest.reliability_probability, 3),
        "concentration": plan.supplier_concentration,
    }


def _fragile_plan(plan: RecoveryPlan, context: dict[str, Any]) -> dict[str, Any] | None:
    """Approval: the tournament found this plan survives few futures.

    A plan the digital twin broke in most scenarios may still be the best
    available, but committing to it autonomously is not a decision an agent
    should take alone.
    """
    survival = context.get("scenario_survival_rate")
    if survival is None or survival >= 0.50:
        return None
    return {
        "scenario_survival_rate": round(float(survival), 3),
        "scenarios_run": context.get("scenarios_run"),
    }


def _production_reschedule(
    plan: RecoveryPlan, _context: dict[str, Any]
) -> dict[str, Any] | None:
    """Approval: delaying a customer-committed production order."""
    significant = [
        c for c in plan.production_changes
        if c.change_type == "delay" and c.delay_hours >= 24.0
    ]
    if not significant:
        return None
    return {
        "orders": {c.production_order_id: c.delay_hours for c in significant},
        "revenue_impact": sum(c.revenue_impact for c in significant),
    }


# Evaluated in this order. Prohibitions first: a plan nobody may authorise must
# not be presented to a human as an approval request.
RULES: list[PolicyRule] = [
    PolicyRule(
        rule_id="PROHIBIT-CERT",
        description="Supplier certification does not match the component requirement",
        outcome=PolicyOutcome.BLOCKED,
        required_role=None,
        predicate=_uncertified_supplier,
    ),
    PolicyRule(
        rule_id="PROHIBIT-BUDGET",
        description="Plan commits more than the available procurement budget",
        outcome=PolicyOutcome.BLOCKED,
        required_role=None,
        predicate=_over_budget,
    ),
    PolicyRule(
        rule_id="ESCALATE-SHUTDOWN",
        description="Production shutdown is unavoidable under this plan",
        outcome=PolicyOutcome.APPROVAL_REQUIRED,
        required_role="operations_manager",
        predicate=_unavoidable_shutdown,
    ),
    PolicyRule(
        rule_id="ESCALATE-SOLE-SOURCE",
        description=(
            "Recovery depends on a single supplier with reliability below 0.60 "
            "and no secondary source"
        ),
        outcome=PolicyOutcome.APPROVAL_REQUIRED,
        required_role="operations_manager",
        predicate=_unreliable_sole_source,
    ),
    PolicyRule(
        rule_id="APPROVE-SPEND",
        description="Emergency purchase exceeds the procurement authority limit",
        outcome=PolicyOutcome.APPROVAL_REQUIRED,
        required_role="procurement_manager",
        predicate=_above_approval_threshold,
    ),
    PolicyRule(
        rule_id="APPROVE-SAFETY-STOCK",
        description="Plan consumes protected safety stock",
        outcome=PolicyOutcome.APPROVAL_REQUIRED,
        required_role="plant_manager",
        predicate=_consumes_safety_stock,
    ),
    PolicyRule(
        rule_id="APPROVE-RESCHEDULE",
        description="Plan delays a production order by 24 hours or more",
        outcome=PolicyOutcome.APPROVAL_REQUIRED,
        required_role="operations_manager",
        predicate=_production_reschedule,
    ),
    PolicyRule(
        rule_id="APPROVE-FRAGILE",
        description="Plan survived fewer than half of the tested futures",
        outcome=PolicyOutcome.APPROVAL_REQUIRED,
        required_role="operations_manager",
        predicate=_fragile_plan,
    ),
]


def evaluate(
    plan: RecoveryPlan, context: dict[str, Any], *, incident_id: str
) -> PolicyDecision:
    """Run the rule table over a plan and return the gate's verdict.

    Args:
        plan: the plan selected by the tournament.
        context: budget, threshold, certifications and tournament metrics.
        incident_id: for the live log and the ledger.

    Returns:
        A `PolicyDecision` naming every rule that fired and what it matched.
        The verdict is the strictest outcome across all matches.
    """
    matches: list[PolicyRuleMatch] = []
    blocked_actions: list[str] = []
    roles: list[str] = []

    for rule in RULES:
        matched = rule.predicate(plan, context)
        if matched is None:
            continue

        matches.append(PolicyRuleMatch(
            rule_id=rule.rule_id,
            description=rule.description,
            outcome=rule.outcome,
            matched_on=matched,
            required_role=rule.required_role,
        ))

        if rule.outcome is PolicyOutcome.BLOCKED:
            if rule.rule_id == "PROHIBIT-CERT":
                blocked_actions.extend(
                    f"order from {supplier} (missing {', '.join(missing)})"
                    for supplier, missing in matched.get("suppliers", {}).items()
                )
            else:
                blocked_actions.append(rule.description)
        elif rule.required_role:
            roles.append(rule.required_role)

    if any(m.outcome is PolicyOutcome.BLOCKED for m in matches):
        outcome = PolicyOutcome.BLOCKED
        rationale = (
            f"blocked by {sum(1 for m in matches if m.outcome is PolicyOutcome.BLOCKED)} "
            f"prohibition rule(s); no approval can authorise this plan"
        )
        roles = []
    elif matches:
        outcome = PolicyOutcome.APPROVAL_REQUIRED
        rationale = (
            f"{len(matches)} rule(s) require authorisation from "
            f"{', '.join(sorted(set(roles)))}"
        )
    else:
        outcome = PolicyOutcome.AUTO_EXECUTE
        rationale = "no policy rule restricts this plan; it may execute autonomously"

    decision = PolicyDecision(
        incident_id=incident_id,
        created_by="PolicyAgent",
        plan_id=plan.plan_id,
        outcome=outcome,
        matched_rules=matches,
        blocked_actions=blocked_actions,
        required_approver_roles=sorted(set(roles)),
        plan_hash=plan.content_hash(),
        policy_version=POLICY_VERSION,
        rationale=rationale,
    )

    log_event(
        "policy", "PolicyAgent",
        f"gate verdict: {outcome.value.upper()}",
        incident_id=incident_id,
        data={
            "plan_id": plan.plan_id,
            "rules_fired": [m.rule_id for m in matches],
            "roles": decision.required_approver_roles,
            "blocked": blocked_actions,
        },
        level="warning" if outcome is not PolicyOutcome.AUTO_EXECUTE else "info",
    )
    return decision


def build_context(
    snapshot: dict[str, Any], tournament_score: Any | None = None
) -> dict[str, Any]:
    """Assemble the facts the rule table evaluates against."""
    context: dict[str, Any] = {
        "budget_available": snapshot.get("budget_available", 0.0),
        "approval_threshold": snapshot.get("approval_threshold", 0.0),
        "required_certifications": snapshot.get("required_certifications", []),
        "supplier_certifications": {
            q["supplier_id"]: q.get("certifications", [])
            for q in snapshot.get("quotes", [])
        },
        "high_priority_units": sum(
            o["required_quantity"] for o in snapshot.get("orders", [])
            if o.get("priority", 5) <= 2
        ),
    }
    if tournament_score is not None:
        context["scenario_survival_rate"] = tournament_score.scenario_survival_rate
        context["scenarios_run"] = tournament_score.scenarios_run
    return context
