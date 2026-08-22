"""Incident Commander — Feature 1, sub-feature 5.

The first genuinely agentic step in the system. Everything before it is
deterministic: the Truth Engine reconciled the evidence, the impact calculator
produced the clock, the rule score set the severity. The Commander's job is the
one that actually benefits from a language model — deciding *what to find out
next*, given a specific and messy situation.

Three constraints keep it useful rather than decorative:

1. **It cannot invent facts.** The prompt carries only tool-returned values and
   says so explicitly; the output contract has no field for a stock figure or a
   date, so there is nothing for a hallucination to land in.
2. **It cannot invent tools.** Proposed tasks name a tool, and any task naming
   a tool outside the registry is dropped before it can be scheduled.
3. **It cannot overrule the arithmetic.** Severity and the stockout clock are
   inputs to its prompt, not outputs of it. The Commander chooses a route and a
   line of enquiry; it does not get to decide how urgent the incident is.

If the model is unavailable the function falls back to a deterministic task
list derived from what the incident is actually missing. A degraded
investigation plan is far better than a stalled incident.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.contracts import IncidentState, Severity, StrictModel
from app.llm.cerebras import LLMUnavailable, llm
from app.logging_setup import log_event
from app.sandbox.tools import READ_TOOLS

# Tools the Commander may schedule. Action tools are deliberately excluded:
# investigation observes, it does not change the world.
INVESTIGATION_TOOLS = sorted(READ_TOOLS.keys())


class InvestigationTask(StrictModel):
    """One question worth answering, bound to the tool that can answer it."""

    question: str = Field(description="The specific unknown to resolve")
    tool_name: str = Field(description="Which tool answers it; must be from the allowed list")
    target: str = Field(description="The id the tool should be called on, e.g. PO-7712")
    rationale: str = Field(description="Why the answer could change the recovery decision")
    decision_impact: Literal["high", "medium", "low"] = Field(
        description="How much the recovery plan would change if the answer surprises us"
    )


class CommanderDecision(StrictModel):
    """The Commander's routing decision and investigation plan."""

    route: Literal["watch", "investigate", "urgent_council"] = Field(
        description=(
            "watch = no action needed yet; investigate = resolve unknowns first; "
            "urgent_council = too little time to investigate, plan immediately"
        )
    )
    reasoning: str = Field(description="Why this route, in one or two sentences")
    tasks: list[InvestigationTask] = Field(
        description="Investigation tasks, most decision-changing first"
    )
    missing_information: list[str] = Field(
        description="What is not known that a planner would need"
    )
    current_risks: list[str] = Field(
        description="Risks a human should be aware of right now"
    )


SYSTEM_PROMPT = """\
You are the Incident Commander of an autonomous supply-chain disruption controller.

An incident has already been detected, verified and scored by deterministic code.
Your only job is to decide what to investigate next and how urgently to proceed.

Hard rules:
- Every number you are given came from a tool. You must not invent, adjust or
  estimate any quantity, date, price or duration. Do not restate numbers you were
  not given.
- You must not re-judge the severity or the stockout clock. They are computed and
  are not open to your opinion.
- Each task must name a tool from the allowed list exactly. Never invent a tool.
- NEVER propose a task that re-checks something in ALREADY ESTABLISHED. Those
  questions are answered. Re-asking them wastes budget and advances nothing.
- If time until the safety buffer is breached is very short, prefer
  'urgent_council': investigating perfectly while the line stops is a failure.

How to choose tasks:

Recovery has three workstreams that must run IN PARALLEL, not in sequence. When a
shortage must be sourced, your plan should open more than one of them. Waiting for
the original supplier to reply before looking for alternatives is the specific
failure this system exists to prevent.

  A. Establish what the original supplier can still deliver, and by when.
  B. Find and qualify alternate suppliers for the shortage.
  C. Establish the commercial envelope: budget, approval threshold, priorities.

Propose 3 to 5 tasks. Each must resolve an unknown that could change WHICH
recovery plan wins — not merely add detail to one already known. Order them so
the most decision-changing comes first.\
"""


def _fallback_decision(state: IncidentState) -> CommanderDecision:
    """Deterministic investigation plan used when the model is unavailable.

    Derived from what the incident already knows it is missing, so the system
    keeps making sensible progress rather than stopping because an API is down.
    """
    tasks: list[InvestigationTask] = []
    if state.triggering_po_id:
        tasks.append(
            InvestigationTask(
                question=f"Has {state.triggering_po_id} physically moved?",
                tool_name="tracking.read",
                target=state.triggering_po_id,
                rationale="Physical movement decides whether waiting is viable at all",
                decision_impact="high",
            )
        )
    tasks.append(
        InvestigationTask(
            question=f"Which alternate suppliers can supply {state.component_id}?",
            tool_name="supplier.search",
            target=state.component_id,
            rationale="Without alternatives no recovery plan except waiting exists",
            decision_impact="high",
        )
    )
    tasks.append(
        InvestigationTask(
            question="What emergency spend is available before approval is required?",
            tool_name="budget.read",
            target="current",
            rationale="Bounds which plans can execute autonomously",
            decision_impact="medium",
        )
    )

    route: Literal["watch", "investigate", "urgent_council"] = (
        "urgent_council"
        if state.impact.hours_until_safety_breach < 12
        else "investigate"
    )
    return CommanderDecision(
        route=route,
        reasoning=(
            "Language model unavailable; proceeding with the standard investigation "
            "sequence derived from the incident's own missing information."
        ),
        tasks=tasks,
        missing_information=list(state.missing_information)
        or ["supplier's revised commitment", "alternate supplier availability"],
        current_risks=list(state.current_risks)
        or [f"{state.impact.units_at_risk} units of production at risk"],
    )


def _already_established(state: IncidentState) -> list[str]:
    """What the radar has already resolved, so the Commander does not re-ask.

    Without this the model proposes re-reading evidence the radar consumed
    moments earlier — an investigation plan that spends budget re-confirming a
    settled question and moves the incident no closer to a decision.
    """
    established: list[str] = []
    established.extend(state.confirmed_facts)
    established.extend(state.contradictions)
    if state.triggering_po_id:
        established.append(
            f"The supplier inbox for {state.triggering_po_id} has been read and its "
            f"claims already reconciled against carrier tracking"
        )
    established.append(
        f"Current stock, safety stock, consumption rate and the production "
        f"schedule for {state.component_id} have all been read"
    )
    return established


def _render_incident_brief(state: IncidentState, severity_reasons: list[str]) -> str:
    """Build the prompt body from tool-returned values only."""
    impact = state.impact
    orders = "\n".join(
        f"  - {o.production_order_id} (priority {o.priority}, {o.required_quantity} units, "
        f"value INR {o.value:,.0f}, commitment: {o.customer_commitment or 'none'})"
        for o in impact.affected_orders
    ) or "  - none"

    established = "\n".join(f"  - {f}" for f in _already_established(state))
    unverified = "\n".join(f"  - {c}" for c in state.unverified_claims) or "  - none"
    reasons = "\n".join(f"  - {r}" for r in severity_reasons)

    return f"""\
INCIDENT {state.incident_id}
Component: {state.component_id} ({state.component_name})
Triggering purchase order: {state.triggering_po_id or 'none'}
Original supplier: {state.original_supplier_id or 'unknown'}

COMPUTED IMPACT (deterministic — do not re-derive):
  Usable stock: {impact.usable_stock} units
  Safety stock: {impact.safety_stock} units
  Deployable without touching the buffer: {impact.safe_deployable_stock} units
  Consumption: {impact.daily_consumption:.0f} units/day
  Hours until the safety buffer is breached: {impact.hours_until_safety_breach:.1f}
  Hours until total stockout: {impact.hours_until_stockout:.1f}
  Units that must be sourced: {impact.shortage_quantity}
  Value at risk: INR {impact.value_at_risk:,.0f}
  Demand anomaly: {impact.demand_anomaly_note or 'none detected'}

SEVERITY: {state.severity.value.upper()} — assigned because:
{reasons}

AFFECTED PRODUCTION:
{orders}

ALREADY ESTABLISHED (do not propose re-checking any of these):
{established}

STILL UNVERIFIED:
{unverified}

EVIDENCE CONFIDENCE: {state.overall_confidence:.0%}
TOOL CALLS REMAINING: {state.tool_calls_remaining} of {state.tool_budget}

ALLOWED TOOLS (use these names exactly):
{chr(10).join('  - ' + name for name in INVESTIGATION_TOOLS)}

Decide the route and produce the investigation plan.\
"""


def decompose_incident(
    state: IncidentState, severity_reasons: list[str]
) -> CommanderDecision:
    """Decide how to proceed and what to investigate.

    Args:
        state: the verified incident produced by the radar.
        severity_reasons: the rule-score explanations, so the model can reason
            about *why* it is urgent without recomputing urgency.

    Returns:
        A `CommanderDecision` whose tasks are guaranteed to name real tools.
    """
    try:
        decision = llm.structured(
            CommanderDecision,
            SYSTEM_PROMPT,
            _render_incident_brief(state, severity_reasons),
            actor="IncidentCommander",
            incident_id=state.incident_id,
            heavy=True,
            max_tokens=2048,
        )
    except LLMUnavailable:
        log_event(
            "agent",
            "IncidentCommander",
            "model unavailable, using deterministic investigation plan",
            incident_id=state.incident_id,
            level="warning",
        )
        return _fallback_decision(state)

    # Drop any task naming a tool that does not exist. The model is instructed
    # not to invent tools, but a dropped task is recoverable and a scheduled
    # call to a nonexistent tool is not.
    valid_tasks = []
    for task in decision.tasks:
        if task.tool_name in INVESTIGATION_TOOLS:
            valid_tasks.append(task)
        else:
            log_event(
                "agent",
                "IncidentCommander",
                f"dropped task naming unknown tool '{task.tool_name}'",
                incident_id=state.incident_id,
                data={"question": task.question},
                level="warning",
            )

    if not valid_tasks and decision.route == "investigate":
        # An investigation route with no runnable tasks would stall the
        # incident, so fall back rather than proceed with an empty plan.
        log_event(
            "agent",
            "IncidentCommander",
            "no valid tasks survived validation, using deterministic plan",
            incident_id=state.incident_id,
            level="warning",
        )
        fallback = _fallback_decision(state)
        decision = decision.model_copy(update={"tasks": fallback.tasks})
    else:
        decision = decision.model_copy(update={"tasks": valid_tasks})

    log_event(
        "agent",
        "IncidentCommander",
        f"route: {decision.route} with {len(decision.tasks)} investigation task(s)",
        incident_id=state.incident_id,
        data={
            "route": decision.route,
            "high_impact_tasks": sum(
                1 for t in decision.tasks if t.decision_impact == "high"
            ),
            "missing": len(decision.missing_information),
        },
    )
    return decision


def should_escalate_immediately(state: IncidentState) -> bool:
    """Whether there is no time to investigate before planning.

    A deterministic guard that runs regardless of the model's route choice: if
    the buffer breaches within a few hours, investigation is a luxury the
    incident cannot afford.
    """
    return (
        state.severity == Severity.CRITICAL
        and state.impact.hours_until_safety_breach < 8.0
    )
