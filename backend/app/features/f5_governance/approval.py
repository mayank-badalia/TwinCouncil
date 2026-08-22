"""Approval-ready decision brief — Feature 5, sub-feature 2.

Puts a concise, evidence-linked case to a human and waits. The specification
enumerates exactly what the brief must contain: what happened, hours until
stockout, production at risk, the recommendation, its cost, the alternatives
considered, why they were rejected, the consequence of no action, and a
deadline. Those are fields on the contract rather than prose the model might
forget, so a brief cannot be incomplete.

The important behavioural rule is that the agent does not purchase first and
request permission afterward. Nothing in `execution.py` runs until a brief with
a recorded decision comes back through here.

Three answers other than yes are supported, because a manager who thinks the
plan is too expensive should be able to say so without rejecting the recovery
outright: `request_cheaper` and `request_safer` reopen the council with an
added constraint rather than abandoning the incident.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import Field
from sqlalchemy import select

from app.contracts import (
    ApprovalBrief,
    ApprovalDecision,
    PlanScore,
    PolicyDecision,
    RecoveryPlan,
    StrictModel,
)
from app.db.models import ApprovalRecord, User, UserActivity
from app.db.session import serializable_scope, session_scope
from app.features.f5_governance import ledger
from app.llm.cerebras import LLMUnavailable, llm
from app.logging_setup import log_event


class BriefNarrative(StrictModel):
    """The prose parts of a decision brief, written by the Approval Agent."""

    what_happened: str = Field(
        description="Two sentences a manager can read cold, stating only given facts"
    )
    recommended_action: str = Field(description="What approving actually authorises")
    consequence_of_no_action: str = Field(
        description="What happens to production if this is rejected or ignored"
    )
    why_alternatives_rejected: list[str] = Field(
        description="One line per rejected plan, citing its actual metrics"
    )
    remaining_risks: list[str] = Field(
        description="What could still go wrong even if this is approved"
    )


BRIEF_SYSTEM = """\
You write decision briefs for a procurement manager during a live production
emergency. They will read this in under a minute and decide whether to commit
company money.

Rules:
- State ONLY the facts you are given. Never invent a figure, a supplier, a date
  or a consequence.
- Be specific and quantitative. "Production is at risk" is useless; "PROD-882,
  worth INR 2.4 million, loses its component supply in 50 hours" is actionable.
- No hedging, no filler, no reassurance. This person needs to decide, not be
  comforted.
- When you say an alternative was rejected, give the number that rejected it.
- Two sentences means two sentences.\
"""


def _deterministic_narrative(
    plan: RecoveryPlan, context: dict[str, Any], rejected: list[tuple[str, PlanScore]]
) -> BriefNarrative:
    """Brief text assembled without a model.

    An approval that cannot be requested because a language model is slow would
    stall the incident at exactly the wrong moment, so this path is always
    available and always complete.
    """
    return BriefNarrative(
        what_happened=(
            f"{context['triggering_po_id']} from {context['original_supplier_id']} is "
            f"{context['delay_days']:.0f} days late and the carrier record shows it was "
            f"never collected. Usable stock is {context['usable_stock']} units against a "
            f"{context['shortage_quantity']}-unit shortfall."
        ),
        recommended_action=(
            f"Approve INR {plan.estimated_cost:,.0f} of emergency procurement across "
            f"{len(plan.supplier_orders)} supplier(s): {plan.strategy_summary}"
        ),
        consequence_of_no_action=(
            f"{context['high_priority_units']} units of high-priority production lose "
            f"their component supply within {context['hours_until_breach']:.0f} hours, "
            f"placing INR {context['value_at_risk']:,.0f} of committed revenue at risk."
        ),
        why_alternatives_rejected=[
            f"{name} plan: final score {score.final_score:.1f} against the selected "
            f"plan, surviving {score.scenario_survival_rate:.0%} of tested futures"
            for name, score in rejected
        ],
        remaining_risks=[
            f"{a.claim}" for a in plan.watched_assumptions[:3]
        ] or ["supplier delivery timing remains the principal dependency"],
    )


def build_brief(
    plan: RecoveryPlan,
    decision: PolicyDecision,
    context: dict[str, Any],
    *,
    incident_id: str,
    winning_score: PlanScore | None = None,
    rejected: list[tuple[str, PlanScore]] | None = None,
    deadline_hours: float = 4.0,
) -> ApprovalBrief:
    """Compose the decision brief and persist it as pending.

    Args:
        plan: the plan awaiting authorisation.
        decision: the policy verdict that demanded approval.
        context: incident facts the narrative may cite.
        incident_id: for the ledger.
        winning_score: the selected plan's tournament score.
        rejected: (planner name, score) for each plan not selected.
        deadline_hours: how long the approver has.

    Returns:
        A persisted `ApprovalBrief` in the pending state.
    """
    rejected = rejected or []

    facts = "\n".join([
        f"Incident: {incident_id}, component {context['component_id']}",
        f"Delayed order: {context['triggering_po_id']} from "
        f"{context['original_supplier_id']}, {context['delay_days']:.0f} days late",
        f"Carrier record: shipment was never collected despite the supplier "
        f"claiming dispatch",
        f"Usable stock: {context['usable_stock']} units "
        f"(safety buffer {context['safety_stock']})",
        f"Shortfall to source: {context['shortage_quantity']} units",
        f"Hours until the safety buffer is breached: {context['hours_until_breach']:.0f}",
        f"High-priority production at risk: {context['high_priority_units']} units, "
        f"INR {context['value_at_risk']:,.0f}",
        "",
        f"RECOMMENDED PLAN ({plan.planner.value}): {plan.strategy_summary}",
        f"  Cost: INR {plan.estimated_cost:,.0f}",
        f"  Suppliers: " + ", ".join(
            f"{o.supplier_id} {o.quantity} units in {o.expected_delivery_days:.0f}d"
            for o in plan.supplier_orders
        ),
        f"  Safety stock used: "
        f"{sum(a.from_safety_stock for a in plan.inventory_allocations)} units",
        f"  Production changes: " + (", ".join(
            f"{c.production_order_id} delayed {c.delay_hours:.0f}h"
            for c in plan.production_changes
        ) or "none"),
        (
            f"  Tournament: survived {winning_score.scenario_survival_rate:.0%} of "
            f"{winning_score.scenarios_run} tested futures, final score "
            f"{winning_score.final_score:.1f}"
            if winning_score else ""
        ),
        "",
        "REJECTED ALTERNATIVES:",
        *[
            f"  {name}: cost INR {score.mean_additional_cost:,.0f}, survived "
            f"{score.scenario_survival_rate:.0%}, final score {score.final_score:.1f}"
            for name, score in rejected
        ],
        "",
        f"Policy requires approval because: "
        + "; ".join(m.description for m in decision.matched_rules),
    ])

    try:
        narrative = llm.structured(
            BriefNarrative, BRIEF_SYSTEM, facts,
            actor="ApprovalAgent", incident_id=incident_id,
            heavy=True, temperature=0.2, max_tokens=1500,
        )
    except LLMUnavailable:
        log_event(
            "approval", "ApprovalAgent",
            "model unavailable; using the deterministic brief",
            incident_id=incident_id, level="warning",
        )
        narrative = _deterministic_narrative(plan, context, rejected)

    brief = ApprovalBrief(
        incident_id=incident_id,
        created_by="ApprovalAgent",
        plan_id=plan.plan_id,
        decision_id=decision.decision_id,
        what_happened=narrative.what_happened,
        hours_until_stockout=float(context["hours_until_breach"]),
        production_at_risk=(
            f"{context['high_priority_units']} units of high-priority production "
            f"across {len(context.get('orders', []))} order(s)"
        ),
        value_at_risk=float(context["value_at_risk"]),
        recommended_action=narrative.recommended_action,
        additional_cost=plan.estimated_cost,
        alternatives_considered=[name for name, _ in rejected],
        why_alternatives_rejected=narrative.why_alternatives_rejected,
        consequence_of_no_action=narrative.consequence_of_no_action,
        remaining_risks=narrative.remaining_risks,
        approval_deadline=datetime.now(UTC) + timedelta(hours=deadline_hours),
        required_roles=decision.required_approver_roles,
        approval_scope=(
            f"Authorises INR {plan.estimated_cost:,.0f} of emergency procurement, "
            + (
                f"{sum(a.from_safety_stock for a in plan.inventory_allocations)} units of "
                f"safety-stock consumption, "
                if plan.uses_safety_stock else ""
            )
            + f"and {len(plan.production_changes)} production reschedule(s). "
            f"It does not authorise any further spend."
        ),
    )

    with session_scope() as session:
        # A re-plan supersedes any brief still awaiting a decision on this
        # incident. Without this, every pipeline re-run stacked another brief
        # on the console and an operator could approve a plan built from
        # evidence that has since been replaced.
        superseded = session.scalars(
            select(ApprovalRecord).where(
                ApprovalRecord.incident_id == incident_id,
                ApprovalRecord.decision == ApprovalDecision.PENDING.value,
            )
        ).all()
        for stale in superseded:
            stale.decision = ApprovalDecision.EXPIRED.value
        if superseded:
            log_event(
                "approval", "ApprovalAgent",
                f"superseded {len(superseded)} earlier brief(s) for this incident",
                incident_id=incident_id,
                data={"superseded": [b.id for b in superseded]},
            )

        session.add(ApprovalRecord(
            id=brief.brief_id,
            incident_id=incident_id,
            plan_id=plan.plan_id,
            decision_id=decision.decision_id,
            decision=ApprovalDecision.PENDING.value,
            deadline=brief.approval_deadline,
            payload=brief.model_dump(mode="json"),
        ))

    ledger.append(
        incident_id=incident_id, actor="ApprovalAgent",
        action="approval_requested", category="approval",
        payload={
            "brief_id": brief.brief_id,
            "plan_id": plan.plan_id,
            "cost": plan.estimated_cost,
            "roles": brief.required_roles,
            "deadline": brief.approval_deadline.isoformat(),
            "rules": [m.rule_id for m in decision.matched_rules],
        },
        output_hash=brief.content_hash(),
    )

    log_event(
        "approval", "ApprovalAgent",
        f"decision brief {brief.brief_id} awaiting {', '.join(brief.required_roles)}",
        incident_id=incident_id,
        data={
            "cost": plan.estimated_cost,
            "deadline_hours": deadline_hours,
            "alternatives": len(rejected),
        },
    )
    return brief


class ApprovalOutcome(StrictModel):
    """Result of recording a human decision."""

    brief_id: str
    decision: ApprovalDecision
    decided_by: str | None = None
    note: str | None = None
    may_execute: bool = False
    reopen_council: bool = False
    added_constraint: str | None = None


def record_decision(
    brief_id: str,
    decision: ApprovalDecision,
    *,
    user_id: str,
    note: str | None = None,
) -> ApprovalOutcome:
    """Record a human's decision on a brief, checking authority and freshness.

    Runs at SERIALIZABLE isolation: two approvers acting simultaneously must
    not both succeed, and an expired brief must not be approvable at all.

    Raises:
        ValueError: unknown brief, expired deadline, already-decided brief, or
            an approver whose role does not satisfy the policy requirement.
    """
    now = datetime.now(UTC)

    with serializable_scope() as session:
        record = session.get(ApprovalRecord, brief_id)
        if record is None:
            raise ValueError(f"unknown approval brief {brief_id}")
        if record.decision != ApprovalDecision.PENDING.value:
            raise ValueError(
                f"brief {brief_id} was already decided: {record.decision}"
            )
        if record.deadline < now:
            record.decision = ApprovalDecision.EXPIRED.value
            raise ValueError(
                f"brief {brief_id} expired at {record.deadline:%H:%M UTC} and can no "
                f"longer be approved"
            )

        user = session.get(User, user_id)
        if user is None:
            raise ValueError(f"unknown user {user_id}")

        required = list(record.payload.get("required_roles") or [])
        # A single approver satisfying any one required role is enough for the
        # demo; requiring every named role would deadlock a one-person team.
        if required and user.role not in required:
            raise ValueError(
                f"{user.email} has role '{user.role}' but this decision requires "
                f"one of: {', '.join(required)}"
            )

        record.decision = decision.value
        record.decided_by = user_id
        record.decided_at = now
        payload = dict(record.payload)
        payload.update({
            "decision": decision.value,
            "decided_by": user_id,
            "decided_at": now.isoformat(),
            "decision_note": note,
        })
        record.payload = payload

        incident_id = record.incident_id
        plan_id = record.plan_id
        approver_email = user.email

        session.add(UserActivity(
            user_id=user_id,
            action=f"approval.{decision.value}",
            incident_id=incident_id,
            detail={"brief_id": brief_id, "plan_id": plan_id, "note": note},
        ))

    ledger.append(
        incident_id=incident_id, actor=f"human:{approver_email}",
        action=f"approval_{decision.value}", category="approval",
        payload={
            "brief_id": brief_id, "plan_id": plan_id,
            "decision": decision.value, "note": note,
            "decided_at": now.isoformat(),
        },
    )

    outcome = ApprovalOutcome(
        brief_id=brief_id,
        decision=decision,
        decided_by=approver_email,
        note=note,
        may_execute=decision is ApprovalDecision.APPROVED,
        reopen_council=decision in (
            ApprovalDecision.REQUEST_CHEAPER, ApprovalDecision.REQUEST_SAFER
        ),
        added_constraint=(
            "minimise cost; the previous plan was rejected as too expensive"
            if decision is ApprovalDecision.REQUEST_CHEAPER
            else "minimise supplier risk and concentration; the previous plan was "
                 "rejected as too risky"
            if decision is ApprovalDecision.REQUEST_SAFER
            else None
        ),
    )

    log_event(
        "approval", "ApprovalAgent",
        f"{approver_email} recorded: {decision.value.upper()}",
        incident_id=incident_id,
        data={"brief_id": brief_id, "may_execute": outcome.may_execute,
              "reopen_council": outcome.reopen_council},
        level="warning" if not outcome.may_execute else "info",
    )
    return outcome


def expire_overdue(*, incident_id: str | None = None) -> list[str]:
    """Mark briefs past their deadline as expired.

    An approval that silently stays pending forever is indistinguishable from
    one nobody saw. Expiring it turns a non-decision into a breached assumption
    the watchdog can act on.
    """
    now = datetime.now(UTC)
    expired: list[str] = []

    with session_scope() as session:
        query = select(ApprovalRecord).where(
            ApprovalRecord.decision == ApprovalDecision.PENDING.value,
            ApprovalRecord.deadline < now,
        )
        if incident_id:
            query = query.where(ApprovalRecord.incident_id == incident_id)
        for record in session.scalars(query).all():
            record.decision = ApprovalDecision.EXPIRED.value
            expired.append(record.id)

    for brief_id in expired:
        log_event(
            "approval", "ApprovalAgent",
            f"brief {brief_id} expired without a decision",
            incident_id=incident_id, level="warning",
        )
    return expired
