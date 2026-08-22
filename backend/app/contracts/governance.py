"""Governance contracts — Feature 5 policy, approval, execution, watchdog, ledger.

These models carry the system's authority limits. The rule the brief states
plainly is that the agent does not purchase first and request permission
afterward, so a `PolicyDecision` always precedes an `ExecutionResult`, and the
execution layer refuses to act without one.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, computed_field, model_validator

from app.contracts.base import (
    ApprovalDecision,
    AssumptionStatus,
    Contract,
    PolicyOutcome,
    StrictModel,
    new_id,
    utc_now,
)


class PolicyRuleMatch(StrictModel):
    """One business rule that fired, and what it decided.

    Recorded individually so an approval requirement can be traced to the exact
    rule that caused it rather than to an opaque overall verdict.
    """

    rule_id: str
    description: str
    outcome: PolicyOutcome
    matched_on: dict[str, Any] = Field(default_factory=dict)
    required_role: str | None = Field(
        default=None, description="Who must approve, when approval is required"
    )


class PolicyDecision(Contract):
    """The deterministic gate's verdict on a selected plan.

    Signed with a hash of the plan and the rule table so that a decision cannot
    later be attributed to a different plan or a different policy version.
    """

    decision_id: str = Field(default_factory=lambda: new_id("POL"))
    plan_id: str
    outcome: PolicyOutcome
    matched_rules: list[PolicyRuleMatch] = Field(default_factory=list)
    blocked_actions: list[str] = Field(default_factory=list)
    required_approver_roles: list[str] = Field(default_factory=list)
    plan_hash: str
    policy_version: str = Field(default="1.0")
    rationale: str = ""

    @model_validator(mode="after")
    def _blocking_is_explained(self) -> PolicyDecision:
        """A blocked plan must name what was prohibited."""
        if self.outcome == PolicyOutcome.BLOCKED and not self.blocked_actions:
            raise ValueError("a blocked decision must list the prohibited actions")
        if self.outcome == PolicyOutcome.APPROVAL_REQUIRED and not self.required_approver_roles:
            raise ValueError("approval_required must name at least one approver role")
        return self


class ApprovalBrief(Contract):
    """The concise, evidence-linked case put to a human.

    Field-for-field this is the brief the idea document specifies: what
    happened, time remaining, production at risk, the recommendation, its cost,
    the alternatives and why they lost, the cost of doing nothing, and a
    deadline.
    """

    brief_id: str = Field(default_factory=lambda: new_id("BRF"))
    plan_id: str
    decision_id: str
    what_happened: str
    hours_until_stockout: float
    production_at_risk: str
    value_at_risk: float = Field(ge=0)
    recommended_action: str
    additional_cost: float = Field(ge=0)
    alternatives_considered: list[str] = Field(default_factory=list)
    why_alternatives_rejected: list[str] = Field(default_factory=list)
    consequence_of_no_action: str
    remaining_risks: list[str] = Field(default_factory=list)
    approval_deadline: datetime
    required_roles: list[str] = Field(default_factory=list)
    approval_scope: str = Field(description="Exactly what approving authorises")

    decision: ApprovalDecision = ApprovalDecision.PENDING
    decided_by: str | None = None
    decided_at: datetime | None = None
    decision_note: str | None = None

    @model_validator(mode="after")
    def _decisions_are_attributed(self) -> ApprovalBrief:
        """A settled brief must record who settled it and when.

        Anonymous approvals would make the audit trail unusable for exactly the
        question it exists to answer.
        """
        settled = self.decision not in (ApprovalDecision.PENDING, ApprovalDecision.EXPIRED)
        if settled and not (self.decided_by and self.decided_at):
            raise ValueError("a settled approval must record decided_by and decided_at")
        return self


class ExecutionCommand(StrictModel):
    """One ordered, idempotent instruction derived from an approved plan.

    `idempotency_key` is unique in the database, so a retry after a network
    failure cannot create the same purchase order twice.
    """

    command_id: str = Field(default_factory=lambda: new_id("CMD"))
    action_id: str
    plan_id: str
    tool_name: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    sequence: int = Field(ge=0)
    idempotency_key: str
    depends_on: list[str] = Field(default_factory=list)
    reversible: bool = True


class ExecutionResult(StrictModel):
    """Outcome of one command. A partial execution is never treated as complete."""

    command_id: str
    status: Literal["succeeded", "failed", "skipped", "rolled_back"]
    tool_name: str
    response: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    executed_at: datetime = Field(default_factory=utc_now)
    duration_ms: float = Field(default=0.0, ge=0)

    @model_validator(mode="after")
    def _failures_carry_reasons(self) -> ExecutionResult:
        if self.status == "failed" and not self.error:
            raise ValueError("a failed command must record its error")
        return self


class ExecutionReport(Contract):
    """What actually happened when the approved plan was run."""

    plan_id: str
    decision_id: str
    commands: list[ExecutionCommand] = Field(default_factory=list)
    results: list[ExecutionResult] = Field(default_factory=list)
    all_succeeded: bool = False
    halted_at_command: str | None = Field(
        default=None, description="Set when a failure stopped dependent actions"
    )

    @computed_field
    @property
    def succeeded_count(self) -> int:
        """How many commands committed successfully."""
        return sum(1 for r in self.results if r.status == "succeeded")


class WatchedAssumption(StrictModel):
    """A live monitoring rule derived from the executed plan's assumptions."""

    watch_id: str = Field(default_factory=lambda: new_id("WCH"))
    incident_id: str
    plan_id: str
    assumption_id: str
    claim: str
    verification_tool: str
    check_parameters: dict[str, Any] = Field(default_factory=dict)
    comparator: Literal["gte", "lte", "eq", "event_occurs", "event_absent"]
    threshold: float | None = None
    deadline: datetime
    next_check_at: datetime
    check_interval_seconds: int = Field(default=60, gt=0)
    status: AssumptionStatus = AssumptionStatus.PENDING
    checks_performed: int = Field(default=0, ge=0)
    breach_detected_at: datetime | None = None
    breach_evidence: dict[str, Any] | None = None
    failure_action: Literal[
        "reopen_plan_tournament", "reopen_investigation", "escalate", "use_fallback"
    ] = "reopen_plan_tournament"


class AuditEvent(StrictModel):
    """One link in the append-only, hash-chained decision ledger.

    `previous_hash` chains records together: altering an earlier explanation
    invalidates every hash after it, which is what makes the trail tamper
    evident even before anything is anchored on chain.
    """

    sequence: int = Field(ge=0)
    event_id: str = Field(default_factory=lambda: new_id("AUD"))
    incident_id: str
    actor: str
    action: str
    category: str
    payload: dict[str, Any] = Field(default_factory=dict)
    input_hash: str | None = None
    output_hash: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    incident_version: int = Field(ge=1)
    previous_hash: str
    entry_hash: str
    recorded_at: datetime = Field(default_factory=utc_now)


class DecisionReceipt(StrictModel):
    """Hashes anchored on the local chain to prove the record was not rewritten.

    The chain deliberately stores no operational data — only hashes. PostgreSQL
    remains the queryable, authoritative ledger.
    """

    incident_id: str
    input_snapshot_hash: str
    selected_plan_hash: str
    approval_hash: str
    audit_log_hash: str
    anchored_at: datetime = Field(default_factory=utc_now)
    tx_hash: str | None = None
    block_number: int | None = None
    contract_address: str | None = None
    chain_error: str | None = Field(
        default=None, description="Set when anchoring failed; the ledger still stands"
    )
