"""Feature 5 orchestrator — governed execution end to end.

Runs the documented sequence:

    receive selected plan -> check every action against policy
    -> reject prohibited actions -> create an approval brief when required
    -> wait for approval -> execute authorised actions -> verify results
    -> register watched assumptions -> monitor -> detect a failed assumption
    -> recalculate -> replan -> close only when production risk is controlled

The function deliberately stops at the approval gate rather than blocking on a
human. `govern` returns a state describing what it is waiting for; the caller —
an API request, or the Celery worker — resumes through `resume_after_approval`
once a decision exists. Blocking a worker thread on a four-hour approval
deadline would be the wrong shape entirely.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.contracts import (
    ApprovalBrief,
    ApprovalDecision,
    CouncilResult,
    DecisionReceipt,
    ExecutionReport,
    IncidentStatus,
    PolicyDecision,
    PolicyOutcome,
    RecoveryPlan,
    TournamentResult,
)
from app.db import repo
from app.features.f5_governance import approval, ledger, policy, receipts, watchdog
from app.features.f5_governance.execution import (
    ExecutionRefused,
    already_executed,
    execute,
)
from app.logging_setup import log_event


@dataclass
class GovernanceState:
    """Where an incident has reached in the governance loop."""

    incident_id: str
    plan: RecoveryPlan | None
    decision: PolicyDecision | None = None
    brief: ApprovalBrief | None = None
    report: ExecutionReport | None = None
    receipt: DecisionReceipt | None = None
    watches: list[Any] = field(default_factory=list)
    awaiting: str | None = None
    blocked_reason: str | None = None

    def summary(self) -> dict[str, Any]:
        """Serialisable view for the API and the live event stream."""
        return {
            "incident_id": self.incident_id,
            "plan_id": self.plan.plan_id if self.plan else None,
            "policy_outcome": self.decision.outcome.value if self.decision else None,
            "awaiting": self.awaiting,
            "blocked_reason": self.blocked_reason,
            "brief_id": self.brief.brief_id if self.brief else None,
            "executed": self.report.succeeded_count if self.report else 0,
            "execution_complete": self.report.all_succeeded if self.report else False,
            "watches": len(self.watches),
            "receipt_tx": self.receipt.tx_hash if self.receipt else None,
        }


def govern(
    tournament: TournamentResult,
    council: CouncilResult,
    snapshot: dict[str, Any],
    *,
    incident_id: str,
) -> GovernanceState:
    """Take the tournament's winner through the policy gate and as far as allowed.

    Executes immediately when policy permits; otherwise raises an approval brief
    and stops. The one thing it never does is act first and ask afterwards.
    """
    selected = next(
        (p for p in council.valid_plans if p.plan_id == tournament.selected_plan_id),
        None,
    )
    if selected is None:
        return GovernanceState(
            incident_id=incident_id, plan=None,
            blocked_reason="the tournament selected no plan",
        )

    winning_score = next(
        (s for s in tournament.scores if s.plan_id == selected.plan_id), None
    )
    context = policy.build_context(snapshot, winning_score)
    # Facts the approval brief may cite, all tool-derived.
    incident = repo.load_incident(incident_id)
    if incident is not None:
        context.update({
            "component_id": incident.component_id,
            "triggering_po_id": incident.triggering_po_id,
            "original_supplier_id": incident.original_supplier_id,
            "usable_stock": incident.impact.usable_stock,
            "safety_stock": incident.impact.safety_stock,
            "shortage_quantity": incident.impact.shortage_quantity,
            "hours_until_breach": incident.impact.hours_until_safety_breach,
            "value_at_risk": incident.impact.value_at_risk,
            "delay_days": incident.impact.delay_days,
            "orders": snapshot.get("orders", []),
        })

    decision = policy.evaluate(selected, context, incident_id=incident_id)
    state = GovernanceState(incident_id=incident_id, plan=selected, decision=decision)

    ledger.append(
        incident_id=incident_id, actor="PolicyAgent",
        action="policy_evaluated", category="policy",
        payload={
            "plan_id": selected.plan_id,
            "outcome": decision.outcome.value,
            "rules": [
                {"id": m.rule_id, "outcome": m.outcome.value, "role": m.required_role}
                for m in decision.matched_rules
            ],
            "blocked": decision.blocked_actions,
        },
        input_hash=decision.plan_hash,
    )

    if decision.outcome is PolicyOutcome.BLOCKED:
        state.blocked_reason = "; ".join(decision.blocked_actions)
        if incident is not None:
            repo.save_incident(incident.model_copy(update={
                "status": IncidentStatus.FAILED,
                "current_risks": [
                    *incident.current_risks,
                    f"selected plan blocked by policy: {state.blocked_reason}",
                ],
            }))
        log_event(
            "policy", "PolicyAgent",
            f"plan BLOCKED — no approval can authorise it: {state.blocked_reason}",
            incident_id=incident_id, level="error",
        )
        return state

    if decision.outcome is PolicyOutcome.APPROVAL_REQUIRED:
        rejected = [
            (p.planner.value, s)
            for p in council.valid_plans
            for s in tournament.scores
            if s.plan_id == p.plan_id and p.plan_id != selected.plan_id
        ]
        state.brief = approval.build_brief(
            selected, decision, context,
            incident_id=incident_id,
            winning_score=winning_score,
            rejected=rejected,
        )
        state.awaiting = "approval"
        if incident is not None:
            repo.save_incident(incident.model_copy(update={
                "status": IncidentStatus.AWAITING_APPROVAL,
                "pending_approvals": [state.brief.brief_id],
            }))
        return state

    return _execute_and_watch(state, tournament, approved=False)


def resume_after_approval(
    outcome: approval.ApprovalOutcome,
    tournament: TournamentResult,
    council: CouncilResult,
    *,
    incident_id: str,
) -> GovernanceState:
    """Continue the loop once a human has decided.

    Approve executes; reject fails the incident; a request for a cheaper or
    safer plan hands back to the council with the new constraint rather than
    abandoning the recovery.
    """
    selected = next(
        (p for p in council.valid_plans if p.plan_id == tournament.selected_plan_id),
        None,
    )
    state = GovernanceState(incident_id=incident_id, plan=selected)
    incident = repo.load_incident(incident_id)

    if outcome.reopen_council:
        state.awaiting = "council_rerun"
        state.blocked_reason = outcome.added_constraint
        if incident is not None:
            repo.save_incident(incident.model_copy(update={
                "status": IncidentStatus.REPLANNING,
                "replan_count": incident.replan_count + 1,
                "current_risks": [
                    *incident.current_risks,
                    f"approver requested a revised plan: {outcome.added_constraint}",
                ],
            }))
        log_event(
            "approval", "ReplanningAgent",
            f"approver asked for a revised plan — reopening the council with an "
            f"added constraint",
            incident_id=incident_id,
            data={"constraint": outcome.added_constraint}, level="warning",
        )
        return state

    if not outcome.may_execute:
        state.blocked_reason = f"approval {outcome.decision.value}"
        if incident is not None:
            repo.save_incident(incident.model_copy(update={
                "status": IncidentStatus.FAILED,
                "current_risks": [
                    *incident.current_risks,
                    f"recovery plan {outcome.decision.value} by {outcome.decided_by}",
                ],
            }))
        return state

    if selected is None:
        state.blocked_reason = "approved plan is no longer available"
        return state

    # Re-run the gate. The plan is executing under this decision, and the
    # decision must be the one the approval was granted against.
    winning_score = next(
        (s for s in tournament.scores if s.plan_id == selected.plan_id), None
    )
    snapshot_context = policy.build_context(
        {"budget_available": incident.budget_remaining if incident else 0,
         "approval_threshold": incident.approval_threshold if incident else 0,
         "required_certifications": [], "quotes": [], "orders": []},
        winning_score,
    )
    state.decision = policy.evaluate(selected, snapshot_context, incident_id=incident_id)
    return _execute_and_watch(state, tournament, approved=True)


def _execute_and_watch(
    state: GovernanceState, tournament: TournamentResult, *, approved: bool
) -> GovernanceState:
    """Execute the plan, register its assumptions, and anchor the decision."""
    plan = state.plan
    decision = state.decision
    if plan is None or decision is None:
        return state

    if already_executed(plan):
        state.blocked_reason = "this plan version has already been executed"
        log_event(
            "execution", "ExecutionAgent",
            "refusing to execute: this plan version is already committed",
            incident_id=state.incident_id, level="warning",
        )
        return state

    incident = repo.load_incident(state.incident_id)
    if incident is not None:
        repo.save_incident(incident.model_copy(update={
            "status": IncidentStatus.EXECUTING
        }))

    try:
        state.report = execute(
            plan, decision, incident_id=state.incident_id, approved=approved
        )
    except ExecutionRefused as exc:
        state.blocked_reason = str(exc)
        log_event(
            "execution", "ExecutionAgent", f"execution refused: {exc}",
            incident_id=state.incident_id, level="error",
        )
        return state

    # Assumptions become live monitoring rules whether or not every action
    # committed: a partially executed plan still has dependencies, and those are
    # exactly the ones most worth watching.
    state.watches = watchdog.register_watches(
        plan, tournament.assumptions, incident_id=state.incident_id
    )

    state.receipt = receipts.anchor_decision(
        incident_id=state.incident_id,
        plan=plan,
        tournament=tournament,
        approved=approved,
    )

    state.awaiting = "assumption_verification"
    log_event(
        "execution", "Governor",
        f"governance complete: plan executed, {len(state.watches)} assumption(s) "
        f"now monitored",
        incident_id=state.incident_id,
        data=state.summary(),
    )
    return state
