"""Feature 1 orchestrator — Supply-Chain Truth and Impact Radar.

Runs the documented sequence end to end:

    Operational event received -> normalise -> compare with existing records
    -> detect stale or contradictory information -> build the dependency graph
    -> calculate stock coverage -> calculate production consequences
    -> assign severity -> create verified incident state -> trigger investigation

The Sentinel scans; the Truth Engine reconciles; the graph supplies the blast
radius; the impact calculator produces the clock; the rule score sets severity;
and only then does the Incident Commander decide what to investigate.

The ordering is the point. Severity is computed from reconciled evidence rather
than from raw records, which is why a stale ERP figure of 800 units cannot
quietly downgrade an incident that is genuinely 55 hours from a buffer breach.
"""

from __future__ import annotations

from typing import Any

from app.contracts import (
    ClaimStatus,
    IncidentState,
    IncidentStatus,
    Severity,
    new_id,
)
from app.db import repo
from app.features.f1_radar import truth_engine as te
from app.features.f1_radar.commander import decompose_incident
from app.features.f1_radar.impact import (
    calculate_impact,
    classify_severity,
    response_deadline,
    warrants_incident,
)
from app.features.f5_governance import ledger
from app.graph import dependency_graph as graph
from app.logging_setup import log_event, timed
from app.sandbox.tools import (
    ToolError,
    list_open_purchase_orders,
    read_budget,
    read_consumption_history,
    read_inventory,
    read_production_schedule,
    read_purchase_order,
    read_supplier_messages,
    read_tracking,
)

# Investigation is allowed this many tool calls per incident by default. Bounded
# because an unbounded investigation loop is how an agent spends an afternoon
# confirming things that were never going to change the answer.
DEFAULT_TOOL_BUDGET = 25


class RadarResult:
    """Outcome of scanning one component.

    Carries the incident when one was opened, and the reason when one was not —
    the negative case is a real result the Control Room needs to display, not an
    absence.
    """

    def __init__(
        self,
        *,
        component_id: str,
        incident: IncidentState | None,
        raised: bool,
        reason: str,
        severity: Severity,
        severity_reasons: list[str],
        commander_decision: Any = None,
    ) -> None:
        self.component_id = component_id
        self.incident = incident
        self.raised = raised
        self.reason = reason
        self.severity = severity
        self.severity_reasons = severity_reasons
        self.commander_decision = commander_decision

    def to_dict(self) -> dict[str, Any]:
        """Serialisable summary for the API and the live event stream."""
        return {
            "component_id": self.component_id,
            "raised": self.raised,
            "reason": self.reason,
            "severity": self.severity.value,
            "severity_reasons": self.severity_reasons,
            "incident_id": self.incident.incident_id if self.incident else None,
            "route": getattr(self.commander_decision, "route", None),
        }


def scan_component(
    component_id: str,
    *,
    triggering_po_id: str | None = None,
    user_id: str | None = None,
    run_commander: bool = True,
) -> RadarResult:
    """Assess one component and open an incident if the delay genuinely warrants it.

    Args:
        component_id: the component to assess.
        triggering_po_id: the delayed order, when the scan was event-driven.
        user_id: account the incident belongs to.
        run_commander: set False to skip the LLM step in tests that only
            exercise the deterministic pipeline.

    Returns:
        A `RadarResult`. `raised` is False for delays with no real consequence,
        which is a success of the feature rather than a failure of it.
    """
    with timed("agent", "SentinelAgent", f"scanning {component_id}",
               data={"component_id": component_id}):
        inventory = read_inventory(component_id)
        production = read_production_schedule(component_id)
        consumption = read_consumption_history(component_id)
        open_orders = list_open_purchase_orders(component_id)

    # Identify the delayed order if the caller did not name one.
    if triggering_po_id is None:
        delayed = [o for o in open_orders if o["status"] == "delayed"]
        triggering_po_id = delayed[0]["po_id"] if delayed else None

    purchase_order: dict[str, Any] | None = None
    tracking: dict[str, Any] = {}
    messages: list[dict[str, Any]] = []
    if triggering_po_id:
        try:
            purchase_order = read_purchase_order(triggering_po_id)
            tracking = read_tracking(triggering_po_id)
            messages = read_supplier_messages(po_id=triggering_po_id)
        except ToolError as exc:
            log_event(
                "error", "SentinelAgent",
                f"could not read {triggering_po_id}: {exc}",
                data={"po_id": triggering_po_id}, level="warning",
            )

    # --- Truth reconciliation -------------------------------------------------
    claims = te.claims_from_inventory(inventory, component_id)
    if tracking:
        claims += te.claims_from_tracking(tracking, triggering_po_id or "")
    if messages:
        claims += te.claims_from_messages(messages)

    claims, contradictions = te.reconcile_by_precedence(claims)
    if tracking and triggering_po_id:
        contradictions += te.check_supplier_claims_against_evidence(
            claims, tracking, triggering_po_id
        )

    usable_stock = te.operative_value(claims, f"{component_id}.usable_stock")
    if usable_stock is None:
        # No trustworthy reading at all. Falling back to the freshest available
        # is better than refusing to assess, but it lowers confidence sharply.
        usable_stock = inventory["readings"][0]["usable_quantity"] if inventory["readings"] else 0

    erp_reading = next(
        (r["usable_quantity"] for r in inventory["readings"] if r["source"] == "erp"), None
    )
    confidence = te.overall_confidence(claims)

    # --- Dependency graph -----------------------------------------------------
    # Traversed for the blast radius; the schedule read above is the fallback if
    # Neo4j is unreachable, so a graph outage degrades rather than blocks.
    graph_orders = graph.affected_production_orders(component_id)
    if graph_orders:
        known = {o["production_order_id"] for o in production}
        for row in graph_orders:
            if row["production_order_id"] not in known:
                log_event(
                    "graph", "DependencyGraphAgent",
                    f"graph surfaced {row['production_order_id']} not in the direct schedule",
                    data={"component_id": component_id},
                )

    alternates = [
        s for s in graph.alternate_suppliers_for(
            component_id,
            exclude_supplier=purchase_order["supplier_id"] if purchase_order else None,
        )
        if not s["missing_certifications"]
    ]

    # --- Impact and severity --------------------------------------------------
    impact = calculate_impact(
        component_id=component_id,
        usable_stock=int(usable_stock),
        erp_stock=erp_reading,
        safety_stock=inventory["safety_stock"],
        daily_consumption=inventory["daily_consumption"],
        production_schedule=production,
        delayed_quantity=purchase_order["outstanding_quantity"] if purchase_order else 0,
        delay_days=purchase_order["delay_days"] if purchase_order else 0.0,
        consumption_history=consumption,
    )

    severity, severity_reasons = classify_severity(
        impact,
        component_criticality=inventory["criticality"],
        overall_confidence=confidence,
        alternate_suppliers_available=len(alternates),
    )

    raise_it, reason = warrants_incident(severity, impact)
    if not raise_it:
        log_event(
            "agent", "SentinelAgent",
            f"{component_id}: no incident — {reason}",
            data={"severity": severity.value,
                  "safe_coverage_days": impact.safe_coverage_days},
        )
        return RadarResult(
            component_id=component_id, incident=None, raised=False, reason=reason,
            severity=severity, severity_reasons=severity_reasons,
        )

    # --- Incident construction ------------------------------------------------
    budget = read_budget()

    # Reuse the incident already tracking this disruption. A monitoring loop
    # must refresh the existing incident's impact and evidence, not open a
    # second chain for the same problem.
    existing = repo.find_open_incident(component_id, triggering_po_id)
    incident_id = existing.incident_id if existing else new_id("INC")
    is_update = existing is not None

    state = IncidentState(
        incident_id=incident_id,
        created_by="IncidentCommander",
        component_id=component_id,
        component_name=inventory["component_name"],
        triggering_po_id=triggering_po_id,
        original_supplier_id=purchase_order["supplier_id"] if purchase_order else None,
        severity=severity,
        status=IncidentStatus.DETECTED,
        impact=impact,
        overall_confidence=confidence,
        confirmed_facts=[
            c.statement for c in claims if c.status == ClaimStatus.VERIFIED
        ],
        unverified_claims=[
            c.statement[:200] for c in claims if c.status == ClaimStatus.UNVERIFIED
        ],
        contradictions=[c.resolution_reason for c in contradictions],
        missing_information=_derive_missing_information(
            impact, tracking, messages, alternates
        ),
        current_risks=severity_reasons,
        tool_budget=DEFAULT_TOOL_BUDGET,
        approval_threshold=budget["approval_threshold"],
        budget_remaining=budget["available"],
        response_deadline=response_deadline(impact, severity),
        evidence_ids=[c.claim_id for c in claims],
        owner_user_id=user_id,
    )

    if existing is not None:
        # Preserve everything the incident has accumulated: an updated impact
        # reading must not erase spent tool budget, recorded decisions, pending
        # approvals or the assumptions the watchdog is already monitoring.
        state = state.model_copy(update={
            "opened_at": existing.opened_at,
            "status": existing.status,
            "tool_calls_used": existing.tool_calls_used,
            "tool_budget": existing.tool_budget,
            "decisions_made": existing.decisions_made,
            "pending_approvals": existing.pending_approvals,
            "watched_assumption_ids": existing.watched_assumption_ids,
            "replan_count": existing.replan_count,
            "owner_user_id": existing.owner_user_id or user_id,
        })

    state = repo.save_incident(state, user_id=user_id)
    repo.save_evidence(incident_id, claims=claims, contradictions=contradictions)

    ledger.append(
        incident_id=incident_id,
        actor="SentinelAgent",
        action="incident_updated" if is_update else "incident_opened",
        category="incident",
        payload={
            "component_id": component_id,
            "severity": severity.value,
            "hours_until_safety_breach": impact.hours_until_safety_breach,
            "usable_stock": impact.usable_stock,
            "erp_stock": impact.erp_stock,
            "shortage_quantity": impact.shortage_quantity,
            "value_at_risk": impact.value_at_risk,
            "severity_reasons": severity_reasons,
        },
        output_hash=state.content_hash(),
        evidence_ids=[c.claim_id for c in claims],
        incident_version=state.version,
    )
    for contradiction in contradictions:
        ledger.append(
            incident_id=incident_id,
            actor="TruthAgent",
            action="contradiction_recorded",
            category="evidence",
            payload={
                "detected_by": contradiction.detected_by,
                "resolution": contradiction.resolution_reason,
                "operational_impact": contradiction.operational_impact,
            },
            incident_version=state.version,
        )

    log_event(
        "observation", "SentinelAgent",
        f"INCIDENT {'UPDATED' if is_update else 'OPENED'} — "
        f"{severity.value.upper()} on {component_id}",
        incident_id=incident_id,
        data={
            "hours_to_breach": impact.hours_until_safety_breach,
            "units_at_risk": impact.units_at_risk,
            "value_at_risk": impact.value_at_risk,
            "confidence": confidence,
        },
        level="warning",
    )

    # --- Commander routing ----------------------------------------------------
    decision = None
    already_past_investigation = is_update and existing.status not in (
        IncidentStatus.DETECTED,
        IncidentStatus.INVESTIGATING,
    )
    if run_commander and not already_past_investigation:
        decision = decompose_incident(state, severity_reasons)
        state = state.model_copy(
            update={
                "status": (
                    IncidentStatus.PLANNING
                    if decision.route == "urgent_council"
                    else IncidentStatus.INVESTIGATING
                ),
                "missing_information": decision.missing_information or state.missing_information,
                "current_risks": decision.current_risks or state.current_risks,
            }
        )
        state = repo.save_incident(state)
        ledger.append(
            incident_id=incident_id,
            actor="IncidentCommander",
            action="investigation_planned",
            category="incident",
            payload={
                "route": decision.route,
                "reasoning": decision.reasoning,
                "tasks": [
                    {
                        "question": t.question,
                        "tool": t.tool_name,
                        "target": t.target,
                        "impact": t.decision_impact,
                    }
                    for t in decision.tasks
                ],
            },
            incident_version=state.version,
        )

    elif already_past_investigation:
        log_event(
            "agent", "IncidentCommander",
            f"incident already at status '{existing.status.value}'; refreshed impact "
            f"without re-planning the investigation",
            incident_id=incident_id,
        )

    return RadarResult(
        component_id=component_id, incident=state, raised=True, reason=reason,
        severity=severity, severity_reasons=severity_reasons,
        commander_decision=decision,
    )


def _derive_missing_information(
    impact: Any, tracking: dict[str, Any], messages: list[dict[str, Any]],
    alternates: list[dict[str, Any]],
) -> list[str]:
    """List what a planner would need but the evidence does not yet supply."""
    missing: list[str] = []
    if tracking and not tracking.get("physically_moved"):
        missing.append(
            "whether the original supplier can still deliver, and by when"
        )
    if not any(m["direction"] == "inbound" for m in messages):
        missing.append("the supplier's response to the delay")
    else:
        missing.append(
            "a specific committed quantity and date from the original supplier"
        )
    if impact.shortage_quantity > 0:
        missing.append(
            f"firm quotes covering the {impact.shortage_quantity}-unit shortage"
        )
    if not alternates:
        missing.append("whether any certified alternate supplier exists")
    missing.append("whether a partial shipment can be collected today")
    return missing


def scan_all(*, user_id: str | None = None, run_commander: bool = True) -> list[RadarResult]:
    """Scan every component that has a delayed inbound order.

    The Sentinel's monitoring pass. Only components with an actual delay are
    assessed; scanning all twenty on every tick would spend budget confirming
    that nothing is wrong.
    """
    from sqlalchemy import select

    from app.db.models import PurchaseOrder
    from app.db.session import session_scope

    with session_scope() as session:
        delayed = session.execute(
            select(PurchaseOrder.component_id, PurchaseOrder.id).where(
                PurchaseOrder.status == "delayed"
            )
        ).all()

    log_event(
        "agent", "SentinelAgent",
        f"monitoring pass: {len(delayed)} delayed order(s) to assess",
        data={"orders": [row[1] for row in delayed]},
    )

    results = []
    for component_id, po_id in delayed:
        results.append(
            scan_component(
                component_id, triggering_po_id=po_id,
                user_id=user_id, run_commander=run_commander,
            )
        )
    return results
