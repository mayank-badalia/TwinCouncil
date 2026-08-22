"""Transactional execution — Feature 5, sub-feature 3.

Turns an approved plan into ordered, idempotent tool calls against the
simulated ERP, and refuses to pretend a partial execution was a whole one.

Three guarantees, in the order they matter:

1. **Nothing runs without a policy decision.** `execute` requires a
   `PolicyDecision` that permits execution, and re-checks the plan hash against
   it. A plan edited after approval will not run under that approval.
2. **Every command is idempotent.** Each carries a key derived from the plan
   and action, unique in the database, so a retry after a network failure
   returns the original result instead of placing a second order.
3. **A failure stops what depends on it.** The Transaction Monitor halts
   dependent actions rather than continuing and leaving the incident in a state
   nobody chose. Irreversible actions already committed are reported, not
   silently rolled back — an emergency purchase order that a supplier has
   already acknowledged is not undone by deleting a row.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

from app.contracts import (
    ExecutionCommand,
    ExecutionReport,
    ExecutionResult,
    PolicyDecision,
    PolicyOutcome,
    RecoveryPlan,
)
from app.db.models import ExecutedAction
from app.db.session import session_scope
from app.features.f5_governance import ledger
from app.logging_setup import log_error, log_event, timed
from app.sandbox.tools import TOOL_REGISTRY, ToolError


class ExecutionRefused(RuntimeError):
    """Execution was not permitted. Carries the reason for the audit trail."""


def _idempotency_key(plan: RecoveryPlan, action_id: str) -> str:
    """Stable key for one action of one plan version.

    Derived from the plan's content hash, so a re-planned incident produces
    different keys and its actions are genuinely new — while a retry of the
    same plan produces the same key and is recognised as a repeat.
    """
    digest = hashlib.sha256(
        f"{plan.plan_id}:{plan.content_hash()}:{action_id}".encode()
    ).hexdigest()
    return f"idem-{digest[:32]}"


def compile_commands(plan: RecoveryPlan) -> list[ExecutionCommand]:
    """Turn a plan's actions into ordered, idempotent commands."""
    commands = [
        ExecutionCommand(
            action_id=action.action_id,
            plan_id=plan.plan_id,
            tool_name=action.tool_name,
            parameters=dict(action.parameters),
            sequence=action.sequence,
            idempotency_key=_idempotency_key(plan, action.action_id),
            depends_on=list(action.depends_on),
            reversible=action.reversible,
        )
        for action in sorted(plan.actions, key=lambda a: a.sequence)
    ]
    return commands


def execute(
    plan: RecoveryPlan,
    decision: PolicyDecision,
    *,
    incident_id: str,
    approved: bool = False,
) -> ExecutionReport:
    """Execute an authorised plan against the simulated ERP.

    Args:
        plan: the plan to execute.
        decision: the policy verdict authorising it.
        incident_id: for the ledger and the live log.
        approved: whether a human approved, when policy required it.

    Returns:
        An `ExecutionReport` recording every command and its result.

    Raises:
        ExecutionRefused: the plan is blocked, unapproved, or has been modified
            since the policy decision was taken.
    """
    if decision.outcome is PolicyOutcome.BLOCKED:
        raise ExecutionRefused(
            f"policy blocked this plan: {'; '.join(decision.blocked_actions)}"
        )
    if decision.outcome is PolicyOutcome.APPROVAL_REQUIRED and not approved:
        raise ExecutionRefused(
            f"plan requires approval from "
            f"{', '.join(decision.required_approver_roles)} and none was recorded"
        )
    # The hash check is what makes the approval specific to *this* plan. Without
    # it, an approval granted for a INR 64,000 plan could be used to execute a
    # different one.
    if decision.plan_hash != plan.content_hash():
        raise ExecutionRefused(
            "the plan has been modified since the policy decision was taken; "
            "re-run the gate before executing"
        )

    commands = compile_commands(plan)
    results: list[ExecutionResult] = []
    succeeded: set[str] = set()
    halted_at: str | None = None

    log_event(
        "execution", "ExecutionAgent",
        f"executing {len(commands)} command(s) for the "
        f"{plan.planner.value} plan",
        incident_id=incident_id,
        data={"plan_id": plan.plan_id, "cost": plan.estimated_cost,
              "approved": approved},
    )

    for command in commands:
        # The Transaction Monitor's rule: an action whose prerequisite failed
        # must not run. Continuing would build on state that does not exist.
        unmet = [d for d in command.depends_on if d not in succeeded]
        if halted_at is not None or unmet:
            reason = (
                f"halted after {halted_at} failed"
                if halted_at
                else f"prerequisite action(s) did not succeed: {', '.join(unmet)}"
            )
            results.append(ExecutionResult(
                command_id=command.command_id,
                status="skipped",
                tool_name=command.tool_name,
                error=reason,
            ))
            log_event(
                "execution", "TransactionMonitor",
                f"skipping {command.tool_name}: {reason}",
                incident_id=incident_id, level="warning",
            )
            continue

        tool = TOOL_REGISTRY.get(command.tool_name)
        if tool is None:
            results.append(ExecutionResult(
                command_id=command.command_id, status="failed",
                tool_name=command.tool_name,
                error=f"no registered tool named '{command.tool_name}'",
            ))
            halted_at = command.command_id
            continue

        started = time.perf_counter()
        try:
            outcome = tool(
                **command.parameters,
                idempotency_key=command.idempotency_key,
                incident_id=incident_id,
            )
            duration_ms = (time.perf_counter() - started) * 1000

            detail = getattr(outcome, "detail", None)
            ok = getattr(outcome, "ok", True)
            response = detail if isinstance(detail, dict) else (
                outcome if isinstance(outcome, dict) else {"result": str(outcome)[:400]}
            )

            result = ExecutionResult(
                command_id=command.command_id,
                status="succeeded" if ok else "failed",
                tool_name=command.tool_name,
                response=response,
                error=None if ok else getattr(outcome, "error", "tool reported failure"),
                duration_ms=duration_ms,
            )
            if ok:
                succeeded.add(command.action_id)
            else:
                halted_at = command.command_id

        except ToolError as exc:
            duration_ms = (time.perf_counter() - started) * 1000
            result = ExecutionResult(
                command_id=command.command_id, status="failed",
                tool_name=command.tool_name, error=str(exc),
                duration_ms=duration_ms,
            )
            halted_at = command.command_id
            log_error(
                "ExecutionAgent", f"{command.tool_name} failed", exc,
                incident_id=incident_id,
                data={"parameters": command.parameters},
            )
        except Exception as exc:  # noqa: BLE001 — an unexpected failure must halt, not crash
            duration_ms = (time.perf_counter() - started) * 1000
            result = ExecutionResult(
                command_id=command.command_id, status="failed",
                tool_name=command.tool_name,
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=duration_ms,
            )
            halted_at = command.command_id
            log_error(
                "ExecutionAgent", f"{command.tool_name} raised unexpectedly", exc,
                incident_id=incident_id,
            )

        results.append(result)

        # Recorded immediately rather than in a batch at the end: if the process
        # dies mid-execution the ledger must still show what was committed.
        with session_scope() as session:
            session.add(ExecutedAction(
                id=command.command_id,
                incident_id=incident_id,
                plan_id=plan.plan_id,
                action_id=command.action_id,
                tool_name=command.tool_name,
                idempotency_key=command.idempotency_key,
                status=result.status,
                parameters=command.parameters,
                response=result.response,
                error=result.error,
                duration_ms=result.duration_ms,
            ))

        ledger.append(
            incident_id=incident_id, actor="ExecutionAgent",
            action=f"action_{result.status}", category="execution",
            payload={
                "tool": command.tool_name,
                "parameters": command.parameters,
                "status": result.status,
                "response": result.response,
                "error": result.error,
                "reversible": command.reversible,
            },
        )

    all_succeeded = all(r.status == "succeeded" for r in results)

    if halted_at is not None:
        irreversible = [
            c.command_id for c in commands
            if not c.reversible and c.action_id in succeeded
        ]
        log_event(
            "execution", "TransactionMonitor",
            f"execution halted; {len(succeeded)} action(s) committed, "
            f"{sum(1 for r in results if r.status == 'skipped')} skipped",
            incident_id=incident_id,
            data={
                "halted_at": halted_at,
                "irreversible_committed": irreversible,
                "note": (
                    "committed irreversible actions are reported, not rolled back — "
                    "an acknowledged purchase order is not undone by deleting a row"
                ) if irreversible else "no irreversible action was committed",
            },
            level="error",
        )

    report = ExecutionReport(
        incident_id=incident_id,
        created_by="ExecutionAgent",
        plan_id=plan.plan_id,
        decision_id=decision.decision_id,
        commands=commands,
        results=results,
        all_succeeded=all_succeeded,
        halted_at_command=halted_at,
    )

    log_event(
        "execution", "ExecutionAgent",
        f"execution {'complete' if all_succeeded else 'INCOMPLETE'}: "
        f"{report.succeeded_count}/{len(commands)} committed",
        incident_id=incident_id,
        data={
            "succeeded": report.succeeded_count,
            "failed": sum(1 for r in results if r.status == "failed"),
            "skipped": sum(1 for r in results if r.status == "skipped"),
        },
        level="info" if all_succeeded else "error",
    )
    return report


def already_executed(plan: RecoveryPlan) -> bool:
    """Whether any action of this exact plan version has already committed.

    Checked before execution so a duplicated trigger — a retried API call, a
    double-clicked button — does not start a second run.
    """
    keys = [_idempotency_key(plan, a.action_id) for a in plan.actions]
    if not keys:
        return False
    with session_scope() as session:
        from sqlalchemy import select

        found = session.scalars(
            select(ExecutedAction.idempotency_key).where(
                ExecutedAction.idempotency_key.in_(keys)
            )
        ).first()
        return found is not None
