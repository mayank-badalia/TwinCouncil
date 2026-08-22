"""Promise extraction and evidence-backed challenge — Feature 2, sub-features 2 and 3.

Two closely related jobs:

**Extraction** turns a supplier's prose into enforceable fields. The hard part
is not parsing a well-formed reply; it is refusing to fill in a well-formed
reply's missing pieces. "We should be able to dispatch most of the order soon"
must yield nulls and a populated `missing_fields`, because the alternative — an
agent quietly deciding "most of 1,000" means 600 — puts an invented number into
a plan that spends real money.

**Challenge** is what happens when extraction finds a claim the evidence
disproves, or too vague to plan against. The two cases get different letters:

* A supplier who *asserted* dispatch the carrier feed contradicts gets a
  specific, evidence-citing challenge with a deadline.
* A supplier who was merely *vague* gets a request for the exact fields
  missing. Accusing them of lying would be wrong and would cost the
  relationship for nothing.

That distinction was a real defect earlier in this build — the keyword check
treated "should be able to dispatch" as an assertion — and it is why
classification happens before drafting rather than inside it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import Field

from app.contracts import StrictModel, SupplierPromise
from app.llm.cerebras import LLMUnavailable, llm
from app.logging_setup import log_event
from app.ml.contradiction import classify_dispatch_assertion
from app.sandbox.supplier_sim import challenge_supplier, send_supplier_message


class ExtractedPromise(StrictModel):
    """What a language model may return when reading a supplier message.

    Every field is nullable and the model is told to prefer null. The contract
    is the guard rail: there is no field here into which an inferred quantity
    could be written without it being visibly a quantity, and `evidence_spans`
    forces the model to point at the words it read.
    """

    quantity: int | None = Field(
        description="Units explicitly committed. Null unless a number is stated."
    )
    dispatch_date_text: str | None = Field(
        description="Dispatch date exactly as written, or null if none is given"
    )
    delivery_date_text: str | None = Field(
        description="Delivery date exactly as written, or null if none is given"
    )
    shipment_mode: str | None = Field(description="Carrier or mode, if named")
    tracking_reference: str | None = Field(description="Tracking or pickup reference, if given")
    expedite_fee: float | None = Field(description="Expedite charge if a figure is stated")
    partial_shipment_offered: bool | None = Field(
        description="True only if a partial shipment is explicitly offered"
    )
    promise_specificity: float = Field(
        ge=0.0, le=1.0,
        description=(
            "0.0 = entirely vague with no commitment; "
            "1.0 = quantity, date and reference all explicitly stated"
        ),
    )
    missing_fields: list[str] = Field(
        description="Fields a planner needs that this message does not state"
    )
    conditions: list[str] = Field(
        description="Caveats the supplier attached, e.g. 'subject to packaging'"
    )
    evidence_spans: list[str] = Field(
        description="Verbatim quotes from the message supporting this extraction"
    )


EXTRACTION_SYSTEM = """\
You extract supplier commitments for an automated procurement system that will
place real purchase orders based on what you return.

Absolute rules:
- Use null for anything the message does not explicitly state. Null is the
  correct, expected answer for a vague message — it is never a failure.
- NEVER infer a quantity from the order size, from "most", from "part of", or
  from what would be reasonable. If the supplier did not write a number, the
  quantity is null.
- NEVER convert a relative time ("soon", "shortly", "next week") into a date.
  Put the supplier's own words in the *_text fields, or null.
- Every non-null field must be supported by a verbatim quote in evidence_spans.
- promise_specificity measures how much the SUPPLIER committed, not how
  confident you are in your reading. A confident reading of a totally vague
  message still scores 0.0.

List in missing_fields anything a planner would need but the message omits:
confirmed quantity, dispatch date, delivery date, tracking reference, carrier.\
"""


def extract_promise(
    message: dict[str, Any], *, po_id: str | None = None, incident_id: str | None = None
) -> SupplierPromise:
    """Convert one supplier message into a structured, enforceable promise.

    Args:
        message: a row from `supplier.messages`.
        po_id: the order under discussion, when known.
        incident_id: for the live log.

    Returns:
        A `SupplierPromise` citing the message it came from. On model failure a
        deliberately empty promise is returned with every field listed as
        missing — the safe direction, because it triggers a request for detail
        rather than letting an unread message look like a commitment.
    """
    try:
        extracted = llm.structured(
            ExtractedPromise,
            EXTRACTION_SYSTEM,
            (
                f"Supplier message from {message['supplier_id']}"
                + (f" regarding {po_id}" if po_id else "")
                + f", sent {message['sent_at']}:\n\n{message['body']}"
            ),
            actor="EvidenceAgent",
            incident_id=incident_id,
            max_tokens=1024,
        )
    except LLMUnavailable:
        log_event(
            "agent", "EvidenceAgent",
            "extraction unavailable; treating message as uncommitted",
            incident_id=incident_id,
            data={"message_id": message["message_id"]}, level="warning",
        )
        return SupplierPromise(
            supplier_id=message["supplier_id"], message_id=message["message_id"],
            po_id=po_id, confidence=0.0,
            missing_fields=[
                "confirmed quantity", "dispatch date", "delivery date",
                "tracking reference",
            ],
        )

    promise = SupplierPromise(
        supplier_id=message["supplier_id"],
        message_id=message["message_id"],
        po_id=po_id,
        quantity=extracted.quantity,
        # Dates stay as the supplier's own text rather than being parsed into
        # datetimes: "soon" has no timestamp, and inventing one would defeat the
        # entire point of the extraction contract.
        dispatch_date=None,
        delivery_date=None,
        shipment_mode=extracted.shipment_mode,
        partial_shipment_offered=extracted.partial_shipment_offered,
        tracking_reference=extracted.tracking_reference,
        expedite_fee=extracted.expedite_fee,
        confidence=extracted.promise_specificity,
        missing_fields=extracted.missing_fields,
        conditions=extracted.conditions,
        evidence_spans=extracted.evidence_spans,
    )

    log_event(
        "agent", "EvidenceAgent",
        f"promise extracted from {message['message_id']}: "
        f"{'vague' if promise.is_vague else 'specific'}",
        incident_id=incident_id,
        data={
            "supplier": promise.supplier_id,
            "quantity": promise.quantity,
            "specificity": promise.confidence,
            "missing": len(promise.missing_fields),
            "dates_stated": bool(extracted.dispatch_date_text or extracted.delivery_date_text),
        },
    )
    return promise


class ChallengeDraft(StrictModel):
    """A drafted message to a supplier."""

    subject: str = Field(description="Email subject line")
    body: str = Field(description="The message, under 120 words")
    deadline_hours: float = Field(
        gt=0, le=24, description="Hours the supplier is given to respond"
    )


CHALLENGE_SYSTEM = """\
You draft short, precise messages to suppliers on behalf of a procurement team
during a live production emergency.

Rules:
- State only facts you are given. Never invent a tracking event, a quantity or
  a date.
- Ask for specific, checkable things: a number, a timestamp, a reference.
- Give a firm deadline.
- Be direct and professional. Never threatening, never apologetic, never chatty.
- Under 120 words. A procurement manager will read this and it must be
  immediately actionable.

If you are told the supplier CONTRADICTED evidence: cite the specific evidence
and ask them to reconcile it. Do not accuse; state what the record shows.

If you are told the supplier was VAGUE: do not accuse them of anything. They
have not made a false statement. Ask precisely for the fields they omitted.\
"""


def draft_challenge(
    *,
    supplier_id: str,
    po_id: str,
    promise: SupplierPromise,
    message_body: str,
    tracking: dict[str, Any],
    shortage_quantity: int,
    hours_until_breach: float,
    incident_id: str | None = None,
) -> tuple[ChallengeDraft, bool]:
    """Draft the right message for what the supplier actually did.

    Chooses between a contradiction challenge and a request for specifics
    before drafting, so the letter matches the offence — or the absence of one.

    Classification runs on `message_body`, the supplier's original words. An
    earlier version classified the extracted evidence spans instead, which
    silently downgraded a contradiction to a generic request whenever the
    extractor happened not to quote the offending phrase — losing exactly the
    evidence-citing challenge this sub-feature exists to produce.

    Returns:
        The draft and whether it is a contradiction challenge, so the caller
        routes the send correctly.
    """
    assertion = classify_dispatch_assertion(message_body)
    contradicted = (
        assertion == "asserted" and not tracking.get("physically_moved", True)
    )

    if contradicted:
        situation = (
            f"The supplier ASSERTED the shipment has dispatched. Carrier tracking "
            f"for {po_id} shows latest event '{tracking.get('latest_event')}' with no "
            f"pickup scan, {tracking.get('hours_since_last_scan', 0):.0f} hours ago. "
            f"Their statement CONTRADICTS the carrier record."
        )
        ask = (
            "Ask them to reconcile this: collected quantity, pickup timestamp, and "
            "carrier reference. If it has not been collected, ask what quantity they "
            "can release today as a partial shipment."
        )
    else:
        missing = ", ".join(promise.missing_fields) or "quantity, date and reference"
        situation = (
            f"The supplier's reply was VAGUE. They did not commit to specifics. "
            f"Missing: {missing}. They have not made any false statement."
        )
        ask = (
            f"Ask for exactly the missing fields, and ask what quantity can be "
            f"collected today as a partial shipment."
        )

    context = f"""\
Supplier: {supplier_id}
Purchase order: {po_id}
Situation: {situation}

Operational pressure (use to justify the deadline, do not restate as numbers
to the supplier unless useful):
  Production stops in approximately {hours_until_breach:.0f} hours.
  We are short {shortage_quantity} units.

What to ask for: {ask}

Draft the message.\
"""

    try:
        draft = llm.structured(
            ChallengeDraft, CHALLENGE_SYSTEM, context,
            actor="SupplierDiplomat", incident_id=incident_id,
            heavy=True, temperature=0.3, max_tokens=800,
        )
    except LLMUnavailable:
        # A deterministic letter that still asks the right questions. Losing the
        # model must not mean losing the chance to get a partial shipment.
        deadline = min(4.0, max(1.0, hours_until_breach / 8))
        if contradicted:
            body = (
                f"Carrier tracking for {po_id} shows '{tracking.get('latest_event')}' "
                f"with no pickup scan. Please confirm collected quantity, pickup "
                f"timestamp and carrier reference within {deadline:.0f} hours. If the "
                f"consignment has not been collected, confirm what quantity can be "
                f"released today as a partial shipment, with the expedited cost."
            )
        else:
            body = (
                f"Regarding {po_id}: we need specific confirmation to plan production. "
                f"Please provide {', '.join(promise.missing_fields) or 'quantity, dispatch date and reference'} "
                f"within {deadline:.0f} hours, and confirm what quantity can be "
                f"collected today as a partial shipment."
            )
        draft = ChallengeDraft(
            subject=f"{po_id} — confirmation required",
            body=body, deadline_hours=deadline,
        )

    log_event(
        "agent", "SupplierDiplomat",
        f"challenge drafted for {supplier_id} "
        f"({'evidence-backed contradiction' if contradicted else 'request for specifics'})",
        incident_id=incident_id,
        data={
            "contradicted": contradicted,
            "deadline_hours": draft.deadline_hours,
            "words": len(draft.body.split()),
        },
    )
    return draft, contradicted


def send_challenge(
    *,
    supplier_id: str,
    po_id: str,
    draft: ChallengeDraft,
    contradicted: bool,
    incident_id: str | None = None,
) -> dict[str, Any]:
    """Send the drafted message and capture the supplier's reply.

    A contradiction challenge goes through `challenge_supplier`, which models a
    supplier confronted with evidence; a request for specifics goes through the
    ordinary message path.
    """
    if contradicted:
        return challenge_supplier(
            supplier_id=supplier_id, po_id=po_id,
            challenge_body=draft.body, incident_id=incident_id,
        )
    sent = send_supplier_message(
        supplier_id=supplier_id, body=draft.body, subject=draft.subject,
        po_id=po_id, incident_id=incident_id,
        reply_deadline_hours=draft.deadline_hours,
    )
    return {"responded": False, "awaiting_reply": True, **sent}


def promise_deadline(draft: ChallengeDraft) -> datetime:
    """Absolute deadline the watchdog will monitor this reply against."""
    return datetime.now(UTC) + timedelta(hours=draft.deadline_hours)
