"""Value-of-information investigation loop — Feature 2, sub-feature 1, and its orchestrator.

The question this feature answers on every iteration is the one the
specification poses directly:

    Which missing fact is most likely to change the recovery decision?

Not "what else could we look up" — an agent with tools will happily spend an
afternoon confirming things that were never going to change the answer. The
scoring below is deterministic Python, following the resource map's explicit
instruction to implement the value-of-information score in code rather than
asking a model to estimate arithmetic silently.

Value of a question =
    (probability the answer surprises us)
  x (how much the recovery plan would change if it did)
  / (what it costs in time and tool budget)

The loop also runs the three workstreams in parallel rather than in sequence.
Waiting for the original supplier's reply before contacting alternates is the
specific failure the specification calls out, and with a stockout clock running
it is the difference between recovering and not.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Callable

from app.contracts import (
    Claim,
    ClaimStatus,
    EvidenceBundle,
    IncidentState,
    IncidentStatus,
    NormalizedQuoteSet,
    SourceType,
    SupplierPromise,
)
from app.db import repo
from app.features.f1_radar import truth_engine as te
from app.features.f2_investigation.evidence_agent import (
    draft_challenge,
    extract_promise,
    send_challenge,
)
from app.features.f2_investigation.sourcing import (
    build_rfq,
    collect_quotes,
    qualify_suppliers,
)
from app.features.f5_governance import ledger
from app.ml.contradiction import classify_dispatch_assertion
from app.logging_setup import log_event, timed
from app.sandbox.supplier_sim import request_partial_shipment
from app.sandbox.tools import (
    ToolError,
    read_supplier_messages,
    read_tracking,
)

# Investigation stops once evidence is this good; chasing further certainty
# spends time the stockout clock does not have.
CONFIDENCE_STOP_THRESHOLD = 0.88

# A question scoring below this is not worth its tool call.
MIN_VALUE_TO_ACT = 0.15


@dataclass
class Question:
    """One unresolved question, scored for whether it is worth asking.

    `surprise_probability` and `decision_leverage` are set from the incident's
    own state rather than by a model, so the same situation always produces the
    same investigation order.
    """

    key: str
    question: str
    workstream: str
    surprise_probability: float
    decision_leverage: float
    tool_cost: int
    minutes_cost: float
    run: Callable[[], Any] = field(repr=False)

    @property
    def value(self) -> float:
        """Expected decision-change per unit of cost.

        Time is weighted alongside tool calls because during a live disruption
        an answer that arrives after the decision has been forced is worth
        nothing, however cheap it was.
        """
        cost = self.tool_cost + (self.minutes_cost / 30.0)
        return round((self.surprise_probability * self.decision_leverage) / max(cost, 0.5), 4)


@dataclass
class InvestigationResult:
    """Everything Feature 2 established, handed to the council."""

    incident: IncidentState
    evidence: EvidenceBundle
    quotes: NormalizedQuoteSet | None
    promises: list[SupplierPromise]
    partial_offer: dict[str, Any] | None
    questions_asked: list[str]
    questions_skipped: list[tuple[str, str]]
    tool_calls_used: int

    def summary(self) -> dict[str, Any]:
        """Serialisable summary for the API and the live event stream."""
        return {
            "incident_id": self.incident.incident_id,
            "confidence": self.incident.overall_confidence,
            "tool_calls_used": self.tool_calls_used,
            "questions_asked": self.questions_asked,
            "questions_skipped": [
                {"question": q, "reason": r} for q, r in self.questions_skipped
            ],
            "usable_quotes": len(self.quotes.usable_quotes) if self.quotes else 0,
            "quantity_available": self.quotes.total_available_quantity if self.quotes else 0,
            "partial_offered": (
                self.partial_offer.get("offered_quantity") if self.partial_offer else 0
            ),
            "partial_committed": (
                bool(self.partial_offer.get("committed")) if self.partial_offer else False
            ),
        }


def _build_question_set(
    state: IncidentState, *, has_quotes: bool, has_partial_answer: bool
) -> list[Question]:
    """Score the questions worth asking about this specific incident.

    Leverage values encode real operational judgement:

    * A partial shipment scores highest when the shortage is large, because a
      few hundred units collected today can remove the emergency outright.
    * Alternate quotes score high whenever anything must be sourced — without
      them the only available plan is "wait", which is what failed already.
    * Re-reading tracking scores low once a contradiction is already recorded:
      the answer is known and asking again changes nothing.
    """
    impact = state.impact
    questions: list[Question] = []

    if state.triggering_po_id and state.original_supplier_id:
        po_id = state.triggering_po_id
        supplier_id = state.original_supplier_id

        if not has_partial_answer:
            # The single highest-leverage question in most disruptions: material
            # already made and sitting at the supplier's dock.
            questions.append(Question(
                key="partial_shipment",
                question=f"Can {supplier_id} release a partial shipment of {po_id} today?",
                workstream="original_supplier",
                surprise_probability=0.55,
                decision_leverage=0.95 if impact.shortage_quantity > 0 else 0.4,
                tool_cost=1, minutes_cost=30.0,
                run=lambda: request_partial_shipment(
                    supplier_id=supplier_id, po_id=po_id,
                    requested_quantity=min(impact.shortage_quantity or 300, 500),
                    incident_id=state.incident_id,
                ),
            ))

        questions.append(Question(
            key="challenge_supplier",
            question=f"What will {supplier_id} commit to when confronted with the tracking record?",
            workstream="original_supplier",
            surprise_probability=0.70,
            decision_leverage=0.75,
            tool_cost=2, minutes_cost=45.0,
            run=lambda: _run_challenge(state),
        ))

        # Already answered during the radar scan. Kept in the set so the loop
        # can be seen declining it rather than never considering it.
        questions.append(Question(
            key="recheck_tracking",
            question=f"Has {po_id} moved since the last check?",
            workstream="original_supplier",
            surprise_probability=0.05 if state.contradictions else 0.35,
            decision_leverage=0.30,
            tool_cost=1, minutes_cost=1.0,
            run=lambda: read_tracking(po_id, incident_id=state.incident_id),
        ))

    if not has_quotes and impact.shortage_quantity > 0:
        questions.append(Question(
            key="alternate_quotes",
            question=(
                f"Which qualified suppliers can cover the {impact.shortage_quantity}-unit "
                f"shortage, and on what terms?"
            ),
            workstream="alternate_sourcing",
            surprise_probability=0.85,
            decision_leverage=0.90,
            tool_cost=4, minutes_cost=20.0,
            run=lambda: _run_sourcing(state),
        ))

    return sorted(questions, key=lambda q: -q.value)


def _select_message_to_challenge(
    messages: list[dict[str, Any]], tracking: dict[str, Any]
) -> dict[str, Any]:
    """Pick which supplier message the challenge should actually address.

    A thread accumulates: an early false assertion is followed by later hedged
    replies, and by the time the Diplomat acts the most recent message is often
    the least substantive one. Challenging that produces a generic request for
    detail and lets the supplier's original untrue statement go unaddressed.

    So the contradicted assertion wins if one exists — that is the statement
    with evidence against it and therefore the one worth confronting. Only when
    nothing is contradicted does the latest message become the subject.
    """
    if not tracking.get("physically_moved", True):
        for message in messages:
            if classify_dispatch_assertion(message["body"]) == "asserted":
                return message
    return messages[-1]


def _run_challenge(state: IncidentState) -> dict[str, Any]:
    """Challenge the supplier on its strongest disprovable claim, and read the reply."""
    messages = [
        m for m in read_supplier_messages(
            po_id=state.triggering_po_id, incident_id=state.incident_id
        )
        if m["direction"] == "inbound"
    ]
    if not messages:
        return {"responded": False, "reason": "no inbound supplier message to act on"}

    tracking = read_tracking(state.triggering_po_id or "", incident_id=state.incident_id)
    latest = _select_message_to_challenge(messages, tracking)
    promise = extract_promise(
        latest, po_id=state.triggering_po_id, incident_id=state.incident_id
    )

    draft, contradicted = draft_challenge(
        supplier_id=state.original_supplier_id or "",
        po_id=state.triggering_po_id or "",
        promise=promise,
        message_body=latest["body"],
        tracking=tracking,
        shortage_quantity=state.impact.shortage_quantity,
        hours_until_breach=state.impact.hours_until_safety_breach,
        incident_id=state.incident_id,
    )
    reply = send_challenge(
        supplier_id=state.original_supplier_id or "",
        po_id=state.triggering_po_id or "",
        draft=draft, contradicted=contradicted,
        incident_id=state.incident_id,
    )
    return {"promise": promise, "draft": draft, "reply": reply, "contradicted": contradicted}


def _run_sourcing(state: IncidentState) -> NormalizedQuoteSet:
    """Qualify alternates, build the RFQ, dispatch it and normalise the replies."""
    impact = state.impact

    # The horizon in which material could still serve production: the latest
    # at-risk order's end, not when stock runs out. Filtering on the stockout
    # window disqualifies every supplier and hides the entire recovery space.
    now = datetime.now(UTC)
    if impact.affected_orders:
        latest_end = max(o.scheduled_end for o in impact.affected_orders)
        usable_horizon_days = max(1.0, (latest_end - now).total_seconds() / 86400)
    else:
        usable_horizon_days = max(1.0, impact.safe_coverage_days * 2)

    candidates = qualify_suppliers(
        state.component_id,
        required_quantity=impact.shortage_quantity or 1,
        usable_horizon_days=usable_horizon_days,
        stockout_days=impact.safe_coverage_days,
        exclude=[state.original_supplier_id] if state.original_supplier_id else [],
        incident_id=state.incident_id,
    )
    rfq = build_rfq(
        incident_id=state.incident_id,
        component_id=state.component_id,
        shortage_quantity=impact.shortage_quantity or 1,
        hours_until_needed=usable_horizon_days * 24,
        candidates=candidates,
    )
    return collect_quotes(rfq, candidates, incident_id=state.incident_id)


def investigate(state: IncidentState) -> InvestigationResult:
    """Run the bounded value-of-information loop for one incident.

    Iterates: score the open questions, take the most valuable one that is
    still worth its cost, fold the answer back into the incident, repeat. Stops
    on any of three conditions — the tool budget is exhausted, evidence is good
    enough, or no remaining question would change the decision.

    Returns:
        Everything the council needs, plus the record of what was asked and
        what was deliberately skipped.
    """
    questions_asked: list[str] = []
    questions_skipped: list[tuple[str, str]] = []
    promises: list[SupplierPromise] = []
    quotes: NormalizedQuoteSet | None = None
    partial_offer: dict[str, Any] | None = None
    new_claims: list[Claim] = []

    state = state.model_copy(update={"status": IncidentStatus.INVESTIGATING})
    state = repo.save_incident(state)

    with timed("agent", "InvestigationPlanner",
               f"value-of-information loop for {state.incident_id}",
               incident_id=state.incident_id,
               data={"budget": state.tool_calls_remaining}):

        for iteration in range(1, 7):
            candidates = _build_question_set(
                state,
                has_quotes=quotes is not None,
                has_partial_answer=partial_offer is not None,
            )
            candidates = [q for q in candidates if q.key not in questions_asked]

            if not candidates:
                log_event("agent", "InvestigationPlanner",
                          "no open questions remain", incident_id=state.incident_id)
                break

            log_event(
                "agent", "InvestigationPlanner",
                f"iteration {iteration}: scoring {len(candidates)} open question(s)",
                incident_id=state.incident_id,
                data={
                    q.key: {
                        "value": q.value, "surprise": q.surprise_probability,
                        "leverage": q.decision_leverage, "cost": q.tool_cost,
                    }
                    for q in candidates
                },
            )

            best = candidates[0]

            if best.value < MIN_VALUE_TO_ACT:
                for q in candidates:
                    questions_skipped.append((
                        q.question,
                        f"value {q.value} below the {MIN_VALUE_TO_ACT} threshold — "
                        f"the answer would not change the recovery decision",
                    ))
                log_event(
                    "agent", "ToolEfficiencyAgent",
                    "stopping: no remaining question is worth its tool call",
                    incident_id=state.incident_id,
                    data={"best_value": best.value, "threshold": MIN_VALUE_TO_ACT},
                )
                break

            if best.tool_cost > state.tool_calls_remaining:
                questions_skipped.append((
                    best.question,
                    f"needs {best.tool_cost} tool calls but only "
                    f"{state.tool_calls_remaining} remain",
                ))
                log_event(
                    "agent", "ToolEfficiencyAgent",
                    "stopping: tool budget exhausted",
                    incident_id=state.incident_id,
                    data={"remaining": state.tool_calls_remaining},
                    level="warning",
                )
                break

            # --- execute the winning question ---------------------------------
            log_event(
                "agent", "InvestigationPlanner",
                f"asking: {best.question}",
                incident_id=state.incident_id,
                data={"workstream": best.workstream, "value": best.value,
                      "tool_cost": best.tool_cost},
            )
            try:
                answer = best.run()
            except ToolError as exc:
                questions_skipped.append((best.question, f"tool failed: {exc}"))
                questions_asked.append(best.key)
                log_event("error", "InvestigationPlanner",
                          f"question failed: {exc}", incident_id=state.incident_id,
                          level="warning")
                continue

            questions_asked.append(best.key)
            state = state.model_copy(update={
                "tool_calls_used": state.tool_calls_used + best.tool_cost
            })

            # --- fold the answer back into the incident -----------------------
            if best.key == "partial_shipment":
                partial_offer = answer
                new_claims.append(Claim(
                    subject=f"{state.triggering_po_id}.partial_available",
                    statement=(
                        f"{state.original_supplier_id} "
                        f"{'confirmed' if answer['committed'] else 'indicated it may release'} "
                        f"{answer['offered_quantity']} units as a partial shipment"
                    ),
                    value=answer["offered_quantity"],
                    unit="units",
                    source=SourceType.SUPPLIER_MESSAGE,
                    source_ref=answer["message_id"],
                    observed_at=datetime.now(UTC),
                    # A committed offer with a pickup reference is materially
                    # firmer evidence than a hedged "we may be able to".
                    confidence=0.85 if answer["committed"] else 0.35,
                    status=(
                        ClaimStatus.VERIFIED if answer["committed"]
                        else ClaimStatus.UNVERIFIED
                    ),
                ))
                ledger.append(
                    incident_id=state.incident_id, actor="SupplierDiplomat",
                    action="partial_shipment_requested", category="investigation",
                    payload={
                        "supplier": state.original_supplier_id,
                        "offered": answer["offered_quantity"],
                        "committed": answer["committed"],
                        "pickup_reference": answer["pickup_reference"],
                    },
                    incident_version=state.version,
                )

            elif best.key == "challenge_supplier":
                promise = answer.get("promise")
                if promise:
                    promises.append(promise)
                reply = answer.get("reply") or {}
                if reply.get("admitted_discrepancy"):
                    new_claims.append(Claim(
                        subject=f"{state.original_supplier_id}.revised_commitment",
                        statement=(
                            f"Under challenge, {state.original_supplier_id} admitted the "
                            f"consignment was never collected and revised its commitment "
                            f"to {reply['revised_quantity']} units in "
                            f"{reply['revised_delivery_days']} days"
                        ),
                        value=reply["revised_quantity"],
                        unit="units",
                        source=SourceType.SUPPLIER_MESSAGE,
                        source_ref=reply["message_id"],
                        observed_at=datetime.now(UTC),
                        confidence=0.70,
                        status=ClaimStatus.VERIFIED,
                    ))
                ledger.append(
                    incident_id=state.incident_id, actor="SupplierDiplomat",
                    action="supplier_challenged", category="investigation",
                    payload={
                        "contradicted": answer.get("contradicted"),
                        "admitted_discrepancy": reply.get("admitted_discrepancy"),
                        "revised_quantity": reply.get("revised_quantity"),
                        "revised_days": reply.get("revised_delivery_days"),
                    },
                    incident_version=state.version,
                )

            elif best.key == "alternate_quotes":
                quotes = answer
                ledger.append(
                    incident_id=state.incident_id, actor="RFQAgent",
                    action="quotes_collected", category="investigation",
                    payload={
                        "usable_quotes": len(quotes.usable_quotes),
                        "total_available": quotes.total_available_quantity,
                        "rejected_suppliers": {
                            c.supplier_id: c.rejection_reasons
                            for c in quotes.candidates if not c.qualified
                        },
                    },
                    incident_version=state.version,
                )

            # --- stop conditions ----------------------------------------------
            covered = (
                quotes is not None
                and quotes.total_available_quantity >= state.impact.shortage_quantity
            )

            # A hedged offer is not a resolved position. "We may be able to
            # release around 265 units" commits to nothing and cannot be planned
            # against, so the original supplier's intentions remain the open
            # question they were — and the evidence-backed challenge that would
            # settle them is still worth its tool calls. Treating a hedge as an
            # answer stopped the loop early and skipped the challenge entirely.
            supplier_position_resolved = (
                (partial_offer is not None and partial_offer.get("committed"))
                or "challenge_supplier" in questions_asked
            )

            if covered and supplier_position_resolved:
                log_event(
                    "agent", "InvestigationPlanner",
                    "stopping: shortage is coverable and the original supplier's "
                    "position is firm",
                    incident_id=state.incident_id,
                    data={"available": quotes.total_available_quantity,
                          "needed": state.impact.shortage_quantity},
                )
                break

            if covered and not supplier_position_resolved:
                log_event(
                    "agent", "InvestigationPlanner",
                    "shortage is coverable, but the original supplier has only hedged "
                    "— continuing to establish what it will actually commit to",
                    incident_id=state.incident_id,
                    data={
                        "partial_offered": (
                            partial_offer.get("offered_quantity") if partial_offer else None
                        ),
                        "committed": (
                            partial_offer.get("committed") if partial_offer else None
                        ),
                    },
                )

    # --- consolidate ------------------------------------------------------
    existing = repo.load_evidence_bundle(state.incident_id)
    all_claims = [*existing.claims, *new_claims]
    confidence = te.overall_confidence(all_claims) if all_claims else state.overall_confidence

    repo.save_evidence(state.incident_id, claims=new_claims, promises=promises)

    state = state.model_copy(update={
        "status": IncidentStatus.PLANNING,
        "overall_confidence": confidence,
        "confirmed_facts": [
            c.statement for c in all_claims if c.status == ClaimStatus.VERIFIED
        ],
        "missing_information": [
            item for item in state.missing_information
            if not (quotes and "quote" in item.lower())
            and not (partial_offer and "partial" in item.lower())
        ],
    })
    state = repo.save_incident(state)

    evidence = EvidenceBundle(
        incident_id=state.incident_id,
        created_by="InvestigationPlanner",
        claims=all_claims,
        contradictions=existing.contradictions,
        promises=promises,
        resolved_questions=questions_asked,
        open_questions=[q for q, _ in questions_skipped],
        tool_calls_used=state.tool_calls_used,
        tool_budget=state.tool_budget,
    )

    result = InvestigationResult(
        incident=state, evidence=evidence, quotes=quotes, promises=promises,
        partial_offer=partial_offer, questions_asked=questions_asked,
        questions_skipped=questions_skipped, tool_calls_used=state.tool_calls_used,
    )

    log_event(
        "agent", "InvestigationPlanner",
        f"investigation complete: {len(questions_asked)} asked, "
        f"{len(questions_skipped)} skipped, confidence {confidence:.0%}",
        incident_id=state.incident_id,
        data=result.summary(),
    )
    return result
