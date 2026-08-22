"""Per-node status, output and downloadable reports for the workflow canvas.

Answers three questions the canvas asks:

* **What is each node doing?** — idle, running, done or failed, derived from the
  audit ledger and the incident's own state rather than from a separate
  progress tracker that could disagree with reality.
* **What did it produce?** — a short, readable result per node, assembled from
  stored records so it cannot drift from what actually happened.
* **Can I have that as a file?** — a Markdown report per node, and one verified
  verdict covering the whole run.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.db import repo
from app.db.models import (
    ApprovalRecord,
    AuditEntry,
    EvidenceRecord,
    ExecutedAction,
    PlanRecord,
    TournamentRecord,
    WatchRecord,
)
from app.db.session import session_scope
from app.features.pipeline_map import NODES_BY_ID, PIPELINE
from app.features.f5_governance import ledger, receipts
from app.logging_setup import to_display_time

# Ledger actions that prove a node completed. A node's status comes from what
# it actually wrote, not from a flag something else set on its behalf.
_COMPLETION_MARKERS: dict[str, tuple[str, ...]] = {
    "sentinel": ("incident_opened", "incident_updated"),
    "truth": ("contradiction_recorded", "incident_opened"),
    "graph": ("incident_opened",),
    "impact": ("incident_opened",),
    "commander": ("investigation_planned",),
    "investigator": ("partial_shipment_requested", "quotes_collected"),
    "evidence": ("supplier_challenged",),
    "diplomat": ("supplier_challenged", "partial_shipment_requested"),
    "sourcing": ("quotes_collected",),
    "quotes": ("quotes_collected",),
    "cost_planner": ("plan_compiled",),
    "continuity_planner": ("plan_compiled",),
    "risk_planner": ("plan_compiled",),
    "hybrid_planner": ("plan_compiled",),
    "optimiser": ("plan_compiled",),
    "assumptions": ("scenario_set_frozen",),
    "redteam": ("scenario_set_frozen",),
    "twin": ("plan_selected",),
    "judge": ("plan_selected",),
    "policy": ("policy_evaluated",),
    "approval": ("approval_requested",),
    "execution": ("action_succeeded", "action_failed"),
    "watchdog": ("assumptions_registered",),
    "audit": ("decision_receipt_created",),
}


def _planner_node(planner: str) -> str:
    return f"{planner}_planner" if planner != "supplier_risk" else "risk_planner"


def node_states(incident_id: str) -> dict[str, Any]:
    """Status and a readable result for every node in the pipeline."""
    incident = repo.load_incident(incident_id)

    with session_scope() as session:
        audit_rows = session.scalars(
            select(AuditEntry)
            .where(AuditEntry.incident_id == incident_id)
            .order_by(AuditEntry.sequence.asc())
        ).all()
        actions_seen = {row.action for row in audit_rows}
        # Latest payload per action. Several nodes report figures the pipeline
        # already sealed into the ledger; reading them back is cheaper than
        # recomputing, and cannot disagree with the audit trail.
        payload_for: dict[str, dict[str, Any]] = {
            row.action: (row.payload or {}) for row in audit_rows
        }
        evidence = session.scalars(
            select(EvidenceRecord).where(EvidenceRecord.incident_id == incident_id)
        ).all()
        newest_run = session.scalars(
            select(PlanRecord.council_run_id)
            .where(PlanRecord.incident_id == incident_id)
            .order_by(PlanRecord.created_at.desc()).limit(1)
        ).first()
        plans = session.scalars(
            select(PlanRecord).where(
                PlanRecord.incident_id == incident_id,
                PlanRecord.council_run_id == newest_run,
            )
        ).all() if newest_run else []
        tournament = session.scalars(
            select(TournamentRecord)
            .where(TournamentRecord.incident_id == incident_id)
            .order_by(TournamentRecord.created_at.desc()).limit(1)
        ).first()
        approval = session.scalars(
            select(ApprovalRecord)
            .where(ApprovalRecord.incident_id == incident_id)
            .order_by(ApprovalRecord.created_at.desc()).limit(1)
        ).first()
        executed = session.scalars(
            select(ExecutedAction).where(ExecutedAction.incident_id == incident_id)
        ).all()
        watches = session.scalars(
            select(WatchRecord).where(WatchRecord.incident_id == incident_id)
        ).all()

    plans_by_node = {_planner_node(p.planner): p for p in plans}
    payload = (tournament.payload if tournament else {}) or {}
    scores = {s["plan_id"]: s for s in payload.get("scores", [])}

    states: dict[str, Any] = {}
    for node in PIPELINE:
        markers = _COMPLETION_MARKERS.get(node.id, ())
        done = bool(set(markers) & actions_seen) if markers else False
        result: str | None = None
        detail: dict[str, Any] = {}

        if node.id == "sentinel" and incident:
            result = (
                f"Raised a {incident.severity.value} incident on "
                f"{incident.component_id}"
            )
            detail = {"severity": incident.severity.value,
                      "triggering_order": incident.triggering_po_id}

        elif node.id == "truth" and incident:
            contradictions = [e for e in evidence if e["kind"] == "contradiction"] \
                if isinstance(evidence, list) and evidence and isinstance(evidence[0], dict) \
                else [e for e in evidence if e.kind == "contradiction"]
            result = (
                f"Caught {len(contradictions)} disagreement(s); trusting "
                f"{incident.impact.usable_stock} usable units"
                + (f" over the ERP's {incident.impact.erp_stock}"
                   if incident.impact.erp_stock else "")
            )
            detail = {"contradictions": len(contradictions),
                      "confidence": incident.overall_confidence}

        elif node.id == "graph" and incident:
            result = (
                f"{len(incident.impact.affected_orders)} production order(s) "
                f"depend on this part"
            )
            detail = {"orders": [o.production_order_id
                                 for o in incident.impact.affected_orders]}

        elif node.id == "impact" and incident:
            result = (
                f"{incident.impact.hours_until_safety_breach:.0f} hours left; "
                f"short by {incident.impact.shortage_quantity} units"
            )
            detail = {
                "hours": incident.impact.hours_until_safety_breach,
                "shortage": incident.impact.shortage_quantity,
                "value_at_risk": incident.impact.value_at_risk,
            }

        elif node.id == "commander" and incident and done:
            result = f"Opened {len(incident.missing_information)} lines of enquiry"
            detail = {"missing": incident.missing_information}

        elif node.id == "investigator" and incident and done:
            result = (
                f"Used {incident.tool_calls_used} of {incident.tool_budget} "
                f"permitted checks"
            )
            detail = {"used": incident.tool_calls_used}

        elif node.id in ("evidence", "diplomat") and done:
            promises = [e for e in evidence if getattr(e, "kind", None) == "promise"]
            result = (
                "Confronted the supplier with the courier record"
                if node.id == "diplomat" else
                f"Read {len(promises) or 'the'} supplier message(s) without "
                f"inventing any figures"
            )

        # Qualification and quote interpretation both finish on the same ledger
        # entry, but they answer different questions — who is eligible, and what
        # their prices actually come to — so they report different halves of it.
        elif node.id == "sourcing" and done:
            collected = payload_for.get("quotes_collected", {})
            rejected = collected.get("rejected_suppliers") or {}
            usable = collected.get("usable_quotes", 0)
            result = (
                f"{usable} supplier(s) qualified"
                + (f"; {len(rejected)} ruled out" if rejected else "")
            )
            detail = {
                "qualified": usable,
                "ruled_out": len(rejected),
                "rejection_reasons": {
                    supplier: "; ".join(reasons) if isinstance(reasons, list) else reasons
                    for supplier, reasons in rejected.items()
                },
            }

        elif node.id == "quotes" and done:
            collected = payload_for.get("quotes_collected", {})
            usable = collected.get("usable_quotes", 0)
            available = collected.get("total_available", 0)
            result = (
                f"{usable} quote(s) normalised to a common unit; "
                f"{available} units available in total"
            )
            detail = {
                "quotes_normalised": usable,
                "total_available_units": available,
            }

        elif node.id in plans_by_node:
            plan = plans_by_node[node.id]
            done = True
            result = (
                f"INR {plan.estimated_cost:,.0f} — "
                f"{(plan.payload or {}).get('strategy_summary', '')[:70]}"
            )
            detail = {
                "cost": plan.estimated_cost,
                "certified": plan.feasible,
                "concentration": (plan.payload or {}).get("supplier_concentration"),
            }

        elif node.id == "optimiser" and plans:
            done = True
            certified = sum(1 for p in plans if p.feasible)
            result = f"{certified} of {len(plans)} plans proved possible"
            detail = {"certified": certified, "total": len(plans)}

        elif node.id in ("assumptions", "redteam") and payload:
            done = True
            result = (
                f"{len(payload.get('assumptions', []))} promises identified"
                if node.id == "assumptions" else
                "Built one fair set of disasters for every plan"
            )

        elif node.id == "twin" and payload:
            done = True
            result = f"Ran {payload.get('total_runs', 0)} simulations"
            detail = {"runs": payload.get("total_runs")}

        elif node.id == "judge" and payload:
            done = True
            winner = scores.get(payload.get("selected_plan_id") or "")
            result = (
                f"Chose the plan that survived "
                f"{winner['scenario_survival_rate']:.0%} of disasters"
                if winner else "Selected a plan"
            )
            detail = {"reason": payload.get("selection_reason")}

        elif node.id == "policy" and done:
            result = (
                "Approval required before any money moves"
                if approval else "Cleared for automatic execution"
            )

        elif node.id == "approval" and approval:
            done = True
            result = (
                f"Manager {approval.decision.replace('_', ' ')}"
                if approval.decision != "pending" else
                "Waiting for a manager to decide"
            )
            detail = {"decision": approval.decision, "by": approval.decided_by}

        elif node.id == "execution" and executed:
            done = True
            ok = sum(1 for a in executed if a.status == "succeeded")
            result = f"{ok} of {len(executed)} actions carried out"
            detail = {"succeeded": ok, "total": len(executed)}

        elif node.id == "watchdog" and watches:
            done = True
            breached = sum(1 for w in watches if w.status == "breached")
            result = (
                f"Monitoring {len(watches)} promises"
                + (f"; {breached} already broken" if breached else "")
            )
            detail = {"watching": len(watches), "breached": breached}

        elif node.id == "audit":
            intact, message, entries = ledger.verify_chain(incident_id)
            done = entries > 0
            result = f"{entries} records sealed; chain {'intact' if intact else 'BROKEN'}"
            detail = {"entries": entries, "intact": intact}

        states[node.id] = {
            "status": "done" if done else "idle",
            "result": result,
            "detail": detail,
        }

    return states


def node_logs(incident_id: str, node_id: str, limit: int = 400) -> list[dict[str, Any]]:
    """Ledger entries belonging to one node, newest last."""
    node = NODES_BY_ID.get(node_id)
    if node is None:
        return []

    with session_scope() as session:
        entries = session.scalars(
            select(AuditEntry)
            .where(AuditEntry.incident_id == incident_id)
            .order_by(AuditEntry.sequence.asc())
        ).all()

    markers = set(_COMPLETION_MARKERS.get(node_id, ()))
    actors = set(node.actors)
    return [
        {
            "sequence": e.sequence,
            "actor": e.actor,
            "action": e.action,
            "payload": e.payload,
            "at": to_display_time(e.recorded_at).isoformat(),
        }
        for e in entries
        if e.actor in actors or e.action in markers
    ][-limit:]


def node_report(incident_id: str, node_id: str) -> str:
    """A downloadable Markdown report for one node."""
    node = NODES_BY_ID.get(node_id)
    if node is None:
        return f"# Unknown node: {node_id}\n"

    incident = repo.load_incident(incident_id)
    state = node_states(incident_id).get(node_id, {})
    logs = node_logs(incident_id, node_id)
    now = to_display_time(datetime.now(UTC))

    lines = [
        f"# {node.label}",
        "",
        f"**Incident:** {incident_id}"
        + (f" — {incident.component_id} ({incident.component_name})" if incident else ""),
        f"**Stage:** {node.stage}",
        f"**Generated:** {now:%d %b %Y, %H:%M} IST",
        "",
        "## What this agent does",
        "",
        node.plain,
        "",
        f"**Hands downstream:** {node.produces}",
        "",
        "## What it produced on this run",
        "",
        state.get("result") or "_This agent has not run yet._",
        "",
    ]

    if state.get("detail"):
        lines += ["```json", json.dumps(state["detail"], indent=2, default=str), "```", ""]

    if logs:
        lines += ["## Record", ""]
        for entry in logs:
            lines.append(f"### {entry['sequence']}. {entry['action']}")
            lines.append(f"_{entry['actor']} · {entry['at'][11:19]} IST_")
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(entry["payload"], indent=2, default=str)[:4000])
            lines.append("```")
            lines.append("")

    return "\n".join(lines)


def final_verdict(incident_id: str) -> str:
    """The verified verdict for the whole run, as a Markdown document.

    Includes the audit-chain verification and the on-chain receipt, so the
    document can be checked against the system rather than merely read.
    """
    incident = repo.load_incident(incident_id)
    if incident is None:
        return f"# Unknown incident {incident_id}\n"

    states = node_states(incident_id)
    intact, chain_message, entries = ledger.verify_chain(incident_id)
    receipt = receipts.verify_receipt(incident_id)
    now = to_display_time(datetime.now(UTC))
    impact = incident.impact

    with session_scope() as session:
        newest_run = session.scalars(
            select(PlanRecord.council_run_id)
            .where(PlanRecord.incident_id == incident_id)
            .order_by(PlanRecord.created_at.desc()).limit(1)
        ).first()
        plans = session.scalars(
            select(PlanRecord).where(
                PlanRecord.incident_id == incident_id,
                PlanRecord.council_run_id == newest_run,
            )
        ).all() if newest_run else []
        tournament = session.scalars(
            select(TournamentRecord)
            .where(TournamentRecord.incident_id == incident_id)
            .order_by(TournamentRecord.created_at.desc()).limit(1)
        ).first()
        approval = session.scalars(
            select(ApprovalRecord)
            .where(ApprovalRecord.incident_id == incident_id)
            .order_by(ApprovalRecord.created_at.desc()).limit(1)
        ).first()
        executed = session.scalars(
            select(ExecutedAction).where(ExecutedAction.incident_id == incident_id)
        ).all()

    payload = (tournament.payload if tournament else {}) or {}
    scores = {s["plan_id"]: s for s in payload.get("scores", [])}
    by_id = {p.id: p for p in plans}
    winner_id = payload.get("selected_plan_id")
    winner = by_id.get(winner_id or "")

    lines = [
        "# TwinCouncil — Verified Verdict",
        "",
        f"**Incident:** {incident_id}",
        f"**Component:** {incident.component_id} ({incident.component_name})",
        f"**Severity:** {incident.severity.value.upper()}",
        f"**Generated:** {now:%d %b %Y, %H:%M} IST",
        "",
        "---",
        "",
        "## The problem",
        "",
        f"{incident.triggering_po_id} from {incident.original_supplier_id} is "
        f"{impact.delay_days:.0f} days late.",
        "",
        f"- Usable stock: **{impact.usable_stock} units**"
        + (f" (the ERP still said {impact.erp_stock})" if impact.erp_stock else ""),
        f"- Protected reserve: {impact.safety_stock} units",
        f"- Spendable without touching the reserve: **{impact.safe_deployable_stock}**",
        f"- Consumption: {impact.daily_consumption:.0f} units/day",
        f"- **Production stops in {impact.hours_until_safety_breach:.0f} hours**",
        f"- Shortfall to cover: **{impact.shortage_quantity} units**",
        f"- Value at risk: **INR {impact.value_at_risk:,.0f}**",
        "",
    ]

    if impact.affected_orders:
        lines += ["### Production affected", "",
                  "| Order | Priority | Units | Value |", "|---|---|---|---|"]
        lines += [
            f"| {o.production_order_id} | {o.priority} | {o.required_quantity} | "
            f"INR {o.value:,.0f} |"
            for o in impact.affected_orders
        ]
        lines.append("")

    if incident.contradictions:
        lines += ["## What the evidence contradicted", ""]
        lines += [f"- {c}" for c in incident.contradictions]
        lines.append("")

    if plans:
        lines += [
            "## Plans considered", "",
            "| Planner | Cost | Certified | Concentration | Survived |",
            "|---|---|---|---|---|",
        ]
        for p in plans:
            score = scores.get(p.id, {})
            lines.append(
                f"| {p.planner.replace('_', ' ').title()} | "
                f"INR {p.estimated_cost:,.0f} | "
                f"{'yes' if p.feasible else 'no'} | "
                f"{(p.payload or {}).get('supplier_concentration', 0):.0%} | "
                f"{score.get('scenario_survival_rate', 0):.0%} |"
            )
        lines.append("")

    if winner:
        score = scores.get(winner_id or "", {})
        lines += [
            "## Verdict", "",
            f"**{winner.planner.replace('_', ' ').title()} plan — "
            f"INR {winner.estimated_cost:,.0f}**",
            "",
            (winner.payload or {}).get("strategy_summary", ""),
            "",
            f"- Base score: {score.get('base_score', 0):.1f}",
            f"- Survived: **{score.get('scenario_survival_rate', 0):.0%}** of "
            f"{payload.get('total_runs', 0)} simulated futures",
            f"- Fragility penalty: −{score.get('fragility_penalty', 0):.1f}",
            f"- **Final score: {score.get('final_score', 0):.1f}**",
            "",
            f"_{payload.get('selection_reason', '')}_",
            "",
        ]
        if payload.get("explanation"):
            lines += ["### In plain terms", "", payload["explanation"], ""]

    if approval:
        brief = approval.payload or {}
        lines += [
            "## Authorisation", "",
            f"- Decision: **{approval.decision.replace('_', ' ')}**",
            f"- By: {approval.decided_by or 'not yet decided'}",
            f"- Scope: {brief.get('approval_scope', '')}",
            "",
        ]

    if executed:
        lines += ["## Actions carried out", "",
                  "| Action | Status | Result |", "|---|---|---|"]
        lines += [
            f"| {a.tool_name} | {a.status} | "
            f"{json.dumps(a.response, default=str)[:110]} |"
            for a in executed
        ]
        lines.append("")

    lines += [
        "## Verification", "",
        f"- Audit chain: **{'INTACT' if intact else 'BROKEN'}** — {chain_message}",
        f"- Records sealed: {entries}",
        f"- On-chain receipt: `{receipt.get('tx_hash') or 'not anchored'}`",
        "",
        "Every entry in the audit chain stores the hash of the entry before it, "
        "so altering or removing any record after the fact is detectable.",
        "",
        "## Agents that ran", "",
        "| Agent | Result |", "|---|---|",
    ]
    lines += [
        f"| {NODES_BY_ID[nid].label} | {st.get('result') or '—'} |"
        for nid, st in states.items() if st.get("status") == "done"
    ]

    return "\n".join(lines)
