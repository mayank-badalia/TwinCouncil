"""Assumption extraction — Feature 4, sub-feature 1.

Turns each plan's implicit dependencies into predicates that can actually be
checked. The test the validator applies is simple and strict: could a tool
verify this, and by when? "SUP-42 is reliable" fails; "SUP-42 delivers 400
units within 96 hours" passes, because a purchase-order read at hour 96 settles
it either way.

The distinction matters twice over. In Feature 4 an assumption is what the
Red-Team attacks — a vague one cannot be attacked meaningfully. In Feature 5
the same assumption becomes a scheduled watchdog check, and a predicate with no
observable measure cannot be scheduled at all.

Most assumptions are derived structurally from the plan rather than asked of a
model: a supplier order *is* a delivery assumption, a quote *is* a validity
assumption. The language model is used only to surface the non-obvious ones a
structural pass would miss.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pydantic import Field

from app.contracts import Assumption, RecoveryPlan, StrictModel
from app.llm.cerebras import LLMUnavailable, llm
from app.logging_setup import log_event


class ExtraAssumption(StrictModel):
    """A dependency the structural pass would not have found."""

    claim: str = Field(
        min_length=8,
        description="What must remain true, stated so a tool could check it",
    )
    subject_entity: str = Field(description="Supplier, PO, component or production order")
    measure: str = Field(description="The observable quantity or event that settles it")
    probability: float = Field(ge=0.0, le=1.0, description="Chance it holds")
    criticality: str = Field(description="low, medium or high")
    failure_effect: str = Field(description="What breaks in the plan if it fails")
    verification_tool: str = Field(description="Tool that could check it")
    deadline_hours: float = Field(gt=0, description="Hours from execution to verify by")


class MinedAssumptions(StrictModel):
    """The model's contribution to a plan's assumption set."""

    assumptions: list[ExtraAssumption] = Field(
        description="Non-obvious dependencies not already captured structurally"
    )


MINER_SYSTEM = """\
You find the hidden assumptions in a supply-chain recovery plan — the things
that must stay true for it to work, which nobody wrote down.

The obvious ones are already captured: every supplier order implies a delivery
assumption, every quote implies a validity assumption. Do not repeat those.

Look for the assumptions buried in the plan's STRUCTURE:
- Does one action depend on another having succeeded first?
- Does the plan assume demand stays flat while it executes?
- Does it assume the inventory figure it was built on is still accurate?
- Does it assume approval arrives fast enough to matter?
- Does it assume the delaying supplier does not get WORSE?
- Does it assume capacity, storage or handling exists to receive the goods?

Every assumption you return must be checkable by a tool. If nobody could write
a query that settles it, it is an opinion, not an assumption — leave it out.
State each one so that a specific observation would prove it false.

Return at most four. Quality over quantity: four sharp assumptions are worth
more than a dozen restatements of the plan.\
"""

# Tools that can actually verify an assumption at watch time. A predicate
# naming anything else cannot be monitored, so it is rejected.
VERIFIABLE_TOOLS = {
    "purchase_order.read",
    "tracking.read",
    "inventory.read",
    "supplier.messages",
    "supplier.profile",
    "production.schedule",
    "budget.read",
    "consumption.history",
}


def _structural_assumptions(plan: RecoveryPlan) -> list[Assumption]:
    """Derive the assumptions implied by the plan's own structure.

    Deterministic and exhaustive over the plan's commitments, so the assumption
    set never depends on a model remembering to mention a supplier order.
    """
    now = datetime.now(UTC)
    assumptions: list[Assumption] = []

    for order in plan.supplier_orders:
        hours = max(1.0, order.expected_delivery_days * 24.0)
        if order.is_partial_from_original:
            assumptions.append(Assumption(
                plan_id=plan.plan_id,
                claim=(
                    f"{order.supplier_id} physically releases {order.quantity} units "
                    f"for collection within {hours:.0f} hours"
                ),
                subject_entity=order.supplier_id,
                measure="units collected against the original purchase order",
                threshold=float(order.quantity),
                comparator="gte",
                probability=order.reliability_probability,
                # The partial shipment is usually the only supply that can reach
                # the earliest production order, so its failure is never minor.
                criticality="high",
                failure_effect=(
                    f"the {order.quantity} units nearest to hand disappear and the "
                    f"earliest production order loses its only in-time supply"
                ),
                verification_tool="tracking.read",
                verification_deadline=now + timedelta(hours=hours),
            ))
        else:
            assumptions.append(Assumption(
                plan_id=plan.plan_id,
                claim=(
                    f"{order.supplier_id} delivers {order.quantity} units within "
                    f"{order.expected_delivery_days:.0f} days"
                ),
                subject_entity=order.supplier_id,
                measure="units received against the recovery purchase order",
                threshold=float(order.quantity),
                comparator="gte",
                probability=order.reliability_probability,
                criticality="high" if order.quantity >= 250 else "medium",
                failure_effect=(
                    f"a {order.quantity}-unit shortfall reopens the gap this plan closes"
                ),
                verification_tool="purchase_order.read",
                verification_deadline=now + timedelta(hours=hours),
            ))

    for allocation in plan.inventory_allocations:
        if allocation.from_safety_stock > 0:
            assumptions.append(Assumption(
                plan_id=plan.plan_id,
                claim=(
                    f"usable stock remains at least {allocation.from_safety_stock} units "
                    f"above zero after the safety buffer is drawn down"
                ),
                subject_entity=plan.incident_id,
                measure="usable stock reported by the warehouse",
                threshold=float(allocation.from_safety_stock),
                comparator="gte",
                probability=0.80,
                criticality="high",
                failure_effect=(
                    "the buffer is spent and nothing absorbs a further correction"
                ),
                verification_tool="inventory.read",
                verification_deadline=now + timedelta(hours=24),
            ))

    if plan.required_approvals:
        assumptions.append(Assumption(
            plan_id=plan.plan_id,
            claim=(
                f"approval from {' and '.join(plan.required_approvals)} arrives before "
                f"the quotes this plan rests on expire"
            ),
            subject_entity=plan.plan_id,
            measure="approval decision recorded",
            comparator="event_occurs",
            probability=0.70,
            criticality="high",
            failure_effect=(
                "quotes lapse while the plan waits, and the council must re-run "
                "against worse prices"
            ),
            verification_tool="supplier.messages",
            verification_deadline=now + timedelta(hours=4),
        ))

    for change in plan.production_changes:
        assumptions.append(Assumption(
            plan_id=plan.plan_id,
            claim=(
                f"{change.production_order_id} can absorb a {change.delay_hours:.0f}-hour "
                f"delay without breaching its customer commitment"
            ),
            subject_entity=change.production_order_id,
            measure="production order status and committed ship date",
            comparator="event_absent",
            probability=0.75,
            criticality="medium",
            failure_effect="a delivery commitment is missed and a penalty applies",
            verification_tool="production.schedule",
            verification_deadline=now + timedelta(hours=max(1.0, change.delay_hours)),
        ))

    return assumptions


def mine_assumptions(
    plan: RecoveryPlan, *, incident_id: str, use_model: bool = True
) -> list[Assumption]:
    """Produce the full, checkable assumption set for one plan.

    Structural assumptions first, then the model's additions — validated and
    de-duplicated. A model assumption naming an unverifiable tool is dropped
    rather than kept as decoration, because Feature 5 would be unable to watch
    it and the plan would carry a dependency nobody is monitoring.
    """
    assumptions = _structural_assumptions(plan)

    if not use_model:
        return assumptions

    existing_claims = " | ".join(a.claim for a in assumptions)
    plan_description = "\n".join([
        f"Strategy: {plan.strategy_summary}",
        f"Cost: INR {plan.estimated_cost:,.0f}",
        f"Supplier orders: " + (", ".join(
            f"{o.supplier_id} {o.quantity} units in {o.expected_delivery_days:.0f}d "
            f"(reliability {o.reliability_probability:.0%})"
            for o in plan.supplier_orders
        ) or "none"),
        f"Production changes: " + (", ".join(
            f"{c.production_order_id} delayed {c.delay_hours:.0f}h"
            for c in plan.production_changes
        ) or "none"),
        f"Safety stock used: {sum(a.from_safety_stock for a in plan.inventory_allocations)} units",
        f"Approvals required: {plan.required_approvals or 'none'}",
        f"Actions in sequence: " + ", ".join(
            f"{a.sequence}:{a.action_type.value}" for a in plan.actions
        ),
        "",
        f"ALREADY CAPTURED (do not repeat): {existing_claims}",
        "",
        f"Verification tools available: {', '.join(sorted(VERIFIABLE_TOOLS))}",
    ])

    try:
        mined = llm.structured(
            MinedAssumptions, MINER_SYSTEM, plan_description,
            actor="AssumptionMiner", incident_id=incident_id,
            heavy=True, max_tokens=4000,
        )
    except LLMUnavailable:
        log_event(
            "agent", "AssumptionMiner",
            "model unavailable; using structural assumptions only",
            incident_id=incident_id, data={"count": len(assumptions)}, level="warning",
        )
        return assumptions

    now = datetime.now(UTC)
    seen = {a.claim.lower()[:60] for a in assumptions}
    added = 0
    dropped: list[str] = []

    for extra in mined.assumptions:
        if extra.verification_tool not in VERIFIABLE_TOOLS:
            dropped.append(f"{extra.claim[:50]} (unverifiable tool '{extra.verification_tool}')")
            continue
        if extra.claim.lower()[:60] in seen:
            dropped.append(f"{extra.claim[:50]} (duplicate)")
            continue

        criticality = extra.criticality.lower()
        if criticality not in ("low", "medium", "high"):
            criticality = "medium"

        assumptions.append(Assumption(
            plan_id=plan.plan_id,
            claim=extra.claim,
            subject_entity=extra.subject_entity,
            measure=extra.measure,
            comparator="event_occurs",
            probability=extra.probability,
            criticality=criticality,  # type: ignore[arg-type]
            failure_effect=extra.failure_effect,
            verification_tool=extra.verification_tool,
            verification_deadline=now + timedelta(hours=max(1.0, extra.deadline_hours)),
        ))
        seen.add(extra.claim.lower()[:60])
        added += 1

    log_event(
        "agent", "AssumptionMiner",
        f"{plan.planner.value} plan: {len(assumptions)} assumptions "
        f"({len(assumptions) - added} structural, {added} mined)",
        incident_id=incident_id,
        data={
            "plan_id": plan.plan_id,
            "high_criticality": sum(1 for a in assumptions if a.criticality == "high"),
            "dropped": dropped,
        },
    )
    return assumptions
