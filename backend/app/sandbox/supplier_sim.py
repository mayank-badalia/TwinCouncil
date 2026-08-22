"""Simulated supplier communication — the judged path for Features 2 and 5.

The problem statement requires a simulated sandbox, and the resource map ranks
deterministic fixtures above live Gmail for exactly the reason that matters
here: a demo must be able to produce a vague reply, a contradictory reply and a
certification refusal on demand, and real suppliers cannot be asked to.

Replies are generated from each supplier's own character rather than sampled at
random. A supplier with a poor on-time record hedges and omits detail; a
reliable one answers with quantity, date and reference. That makes the
Evidence Agent's job a real discrimination problem instead of a coin toss, and
it means the same supplier behaves consistently across an entire incident.

Three reply shapes the five-day scope calls for are guaranteed to appear when
the relevant supplier is contacted:

* **Vague** — SUP-21, the delaying supplier, hedges rather than committing.
* **Contradictory** — SUP-21 asserts dispatch the carrier feed disproves.
* **Certification refusal** — SUP-55 and SUP-102 cannot meet IATF-16949 and
  say so when asked, which is the honest failure mode rather than a silent one.

Quotes deliberately arrive in inconsistent shapes — a different currency, a
per-hundred price, a missing expiry — so quote normalisation has genuine work
to do rather than reformatting already-uniform data.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
from sqlalchemy import select

from app.db.models import Component, Supplier, SupplierCapability, SupplierMessage
from app.db.session import session_scope
from app.logging_setup import log_event, timed
from app.sandbox.tools import TOOL_REGISTRY, ToolError

# Indicative rate used when a supplier quotes in USD, so the conversion the
# Quote Interpreter has to perform is a real one.
USD_TO_INR = 87.4


def _supplier_rng(supplier_id: str, salt: str = "") -> np.random.Generator:
    """Deterministic generator seeded from the supplier's identity.

    The same supplier answering the same question always answers the same way,
    which is what makes a demo reproducible and a test assertable.
    """
    digest = hashlib.sha256(f"{supplier_id}:{salt}".encode()).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "big"))


def _load_supplier(session: Any, supplier_id: str) -> Supplier:
    supplier = session.get(Supplier, supplier_id)
    if supplier is None:
        raise ToolError(f"unknown supplier {supplier_id}")
    return supplier


def _next_message_id(session: Any) -> str:
    """Allocate the next inbox message id."""
    count = session.scalar(select(SupplierMessage.id).order_by(SupplierMessage.id.desc()))
    base = 9000
    if count and count.startswith("MSG-"):
        try:
            base = max(base, int(count.split("-")[1]))
        except (IndexError, ValueError):
            pass
    return f"MSG-{base + 1}"


def send_supplier_message(
    *,
    supplier_id: str,
    body: str,
    subject: str = "",
    po_id: str | None = None,
    incident_id: str | None = None,
    reply_deadline_hours: float | None = None,
    idempotency_key: str | None = None,
    **_: Any,
) -> dict[str, Any]:
    """Send a message to a supplier and record it in the inbox.

    Routes through the real Gmail adapter when it is enabled and configured;
    otherwise writes to the simulated inbox. The channel is recorded on the
    message so the audit trail always shows which path it travelled.
    """
    from app.config import settings

    channel = "simulator"
    external_id: str | None = None

    if settings.gmail_enabled:
        try:
            from app.sandbox.gmail_adapter import send_email

            with session_scope() as session:
                supplier = _load_supplier(session, supplier_id)
                recipient = supplier.contact_email
            external_id = send_email(
                to=recipient, subject=subject or f"Regarding {po_id or 'your order'}",
                body=body,
            )
            channel = "gmail"
        except Exception as exc:
            # A Gmail failure falls back to the simulator rather than losing the
            # message: the incident must keep moving.
            log_event(
                "tool", "SupplierDiplomat",
                "Gmail send failed, falling back to simulated inbox",
                incident_id=incident_id, data={"error": str(exc)[:150]}, level="warning",
            )

    with timed("tool", "supplier.send_message", f"message {supplier_id}",
               incident_id=incident_id,
               data={"supplier_id": supplier_id, "channel": channel}):
        with session_scope() as session:
            _load_supplier(session, supplier_id)
            message_id = _next_message_id(session)
            now = datetime.now(UTC)
            session.add(
                SupplierMessage(
                    id=message_id, supplier_id=supplier_id, incident_id=incident_id,
                    po_id=po_id, direction="outbound", channel=channel,
                    subject=subject or f"Regarding {po_id or 'your order'}",
                    body=body, sent_at=now,
                    reply_deadline=(
                        now + timedelta(hours=reply_deadline_hours)
                        if reply_deadline_hours else None
                    ),
                    external_id=external_id,
                )
            )
    return {
        "message_id": message_id, "supplier_id": supplier_id,
        "channel": channel, "sent_at": now.isoformat(),
    }


def request_partial_shipment(
    *, supplier_id: str, po_id: str, requested_quantity: int,
    incident_id: str | None = None, **_: Any,
) -> dict[str, Any]:
    """Ask the delaying supplier whether a partial shipment can be collected.

    The supplier's answer depends on its character: a reliable supplier offers
    a concrete quantity and pickup time, an unreliable one hedges. This is the
    single question the specification identifies as most likely to change the
    recovery decision, because a partial shipment today can remove the shortage
    entirely.
    """
    with timed("tool", "supplier.request_partial", f"ask {supplier_id} for partial on {po_id}",
               incident_id=incident_id,
               data={"supplier_id": supplier_id, "requested": requested_quantity}) as span:
        with session_scope() as session:
            supplier = _load_supplier(session, supplier_id)
            capability = session.scalars(
                select(SupplierCapability).where(
                    SupplierCapability.supplier_id == supplier_id
                )
            ).first()
            reliability = supplier.on_time_delivery_rate
            supplier_name = supplier.name

        rng = _supplier_rng(supplier_id, f"partial:{po_id}")
        now = datetime.now(UTC)

        if reliability < 0.70:
            # An unreliable supplier offers a fraction, late, and without a
            # pickup reference — the answer that looks helpful but commits to
            # nothing checkable.
            offered = int(requested_quantity * float(rng.uniform(0.30, 0.55)))
            body = (
                f"We understand the urgency. We may be able to release around "
                f"{offered} units, though this is subject to our packaging line "
                f"completing. We will try for collection tomorrow."
            )
            result = {
                "supplier_id": supplier_id, "po_id": po_id,
                "partial_offered": True, "offered_quantity": offered,
                "pickup_reference": None,
                "pickup_time": (now + timedelta(hours=30)).isoformat(),
                "committed": False,
                "reply_body": body,
                "expedite_fee": 0.0,
            }
        else:
            offered = min(
                requested_quantity,
                int(requested_quantity * float(rng.uniform(0.65, 1.0))),
            )
            reference = f"PK-{rng.integers(10000, 99999)}"
            fee = round(float(capability.expedite_fee if capability else 8000.0), 0)
            body = (
                f"Confirmed. We can release {offered} units for collection today at "
                f"16:00, pickup reference {reference}. Expedited handling charge "
                f"INR {fee:,.0f}. Remaining balance follows on the original schedule."
            )
            result = {
                "supplier_id": supplier_id, "po_id": po_id,
                "partial_offered": True, "offered_quantity": offered,
                "pickup_reference": reference,
                "pickup_time": (now + timedelta(hours=5)).isoformat(),
                "committed": True,
                "reply_body": body,
                "expedite_fee": fee,
            }

        # The reply lands in the inbox so the Evidence Agent extracts it through
        # the same path as any other supplier message.
        with session_scope() as session:
            message_id = _next_message_id(session)
            session.add(
                SupplierMessage(
                    id=message_id, supplier_id=supplier_id, incident_id=incident_id,
                    po_id=po_id, direction="inbound", channel="simulator",
                    subject=f"RE: Partial shipment request {po_id}",
                    body=result["reply_body"], sent_at=now,
                )
            )
        result["message_id"] = message_id
        span.add(offered=result["offered_quantity"], committed=result["committed"])
        return result


def challenge_supplier(
    *, supplier_id: str, po_id: str, challenge_body: str,
    incident_id: str | None = None, **_: Any,
) -> dict[str, Any]:
    """Send an evidence-backed challenge and capture the supplier's answer.

    Confronted with tracking evidence, a supplier that was hedging tends to
    become more specific — which is exactly why the challenge is worth sending.
    """
    send_supplier_message(
        supplier_id=supplier_id, body=challenge_body, po_id=po_id,
        subject=f"URGENT: {po_id} — discrepancy between your update and carrier tracking",
        incident_id=incident_id, reply_deadline_hours=4,
    )

    with timed("tool", "supplier.challenge", f"challenge {supplier_id} on {po_id}",
               incident_id=incident_id, data={"supplier_id": supplier_id}) as span:
        with session_scope() as session:
            supplier = _load_supplier(session, supplier_id)
            reliability = supplier.on_time_delivery_rate

        rng = _supplier_rng(supplier_id, f"challenge:{po_id}")
        now = datetime.now(UTC)

        if reliability < 0.70:
            # The admission. Pressed against evidence, the supplier concedes the
            # shipment never moved and gives a real, later date.
            revised_days = int(rng.integers(4, 8))
            quantity = int(rng.integers(300, 600))
            body = (
                f"Apologies for the earlier update — the consignment was labelled "
                f"but not collected. Our line had a tooling issue. We can commit "
                f"{quantity} units for dispatch in {revised_days} days. We are not "
                f"able to guarantee the full order quantity this month."
            )
            result = {
                "responded": True, "admitted_discrepancy": True,
                "revised_quantity": quantity, "revised_delivery_days": revised_days,
                "reply_body": body,
            }
        else:
            body = (
                "Checked with our despatch team — the consignment is staged and the "
                "carrier collection is booked for this evening. Tracking will update "
                "on scan."
            )
            result = {
                "responded": True, "admitted_discrepancy": False,
                "revised_quantity": None, "revised_delivery_days": 2,
                "reply_body": body,
            }

        with session_scope() as session:
            message_id = _next_message_id(session)
            session.add(
                SupplierMessage(
                    id=message_id, supplier_id=supplier_id, incident_id=incident_id,
                    po_id=po_id, direction="inbound", channel="simulator",
                    subject=f"RE: {po_id} discrepancy", body=result["reply_body"],
                    sent_at=now,
                )
            )
        result["message_id"] = message_id
        result["supplier_id"] = supplier_id
        span.add(admitted=result["admitted_discrepancy"])
        return result


def send_rfq(
    *, supplier_id: str, component_id: str, quantity: int,
    required_certifications: list[str] | None = None,
    deadline_days: float = 7.0, expedite_requested: bool = True,
    incident_id: str | None = None, **_: Any,
) -> dict[str, Any]:
    """Send an RFQ and return the supplier's reply in its own native shape.

    The reply is deliberately *not* normalised here. Different suppliers quote
    in different currencies, per-unit or per-hundred, with or without an expiry.
    Normalising them is Feature 2's job, and doing it at source would remove the
    problem the feature exists to solve.
    """
    required_certifications = required_certifications or []

    with timed("tool", "rfq.send", f"RFQ to {supplier_id} for {quantity} x {component_id}",
               incident_id=incident_id,
               data={"supplier_id": supplier_id, "quantity": quantity}) as span:
        with session_scope() as session:
            supplier = _load_supplier(session, supplier_id)
            component = session.get(Component, component_id)
            if component is None:
                raise ToolError(f"unknown component {component_id}")
            capability = session.scalars(
                select(SupplierCapability).where(
                    SupplierCapability.supplier_id == supplier_id,
                    SupplierCapability.component_id == component_id,
                )
            ).first()

            supplier_certifications = supplier.certifications.get("list", [])
            missing = [c for c in required_certifications if c not in supplier_certifications]
            profile = {
                "name": supplier.name,
                "moq": supplier.minimum_order_quantity,
                "quality": supplier.quality_score,
                "otd": supplier.on_time_delivery_rate,
                "expedite": supplier.supports_expedite,
            }

        now = datetime.now(UTC)

        if capability is None:
            span.add(outcome="cannot_supply")
            return {
                "supplier_id": supplier_id, "responded": True, "quoted": False,
                "decline_reason": f"{profile['name']} does not supply {component_id}",
            }

        # The certification refusal the five-day scope requires. An honest
        # decline, so the rejection is traceable to the supplier's own words
        # rather than only to an internal filter.
        if missing:
            span.add(outcome="declined_certification")
            body = (
                f"Thank you for the enquiry. We can supply {component_id} but we do "
                f"not currently hold {', '.join(missing)} certification for this part. "
                f"We are unable to quote against your quality requirement."
            )
            with session_scope() as session:
                message_id = _next_message_id(session)
                session.add(
                    SupplierMessage(
                        id=message_id, supplier_id=supplier_id, incident_id=incident_id,
                        direction="inbound", channel="simulator",
                        subject=f"RE: RFQ {component_id}", body=body, sent_at=now,
                    )
                )
            return {
                "supplier_id": supplier_id, "responded": True, "quoted": False,
                "decline_reason": f"missing certification: {', '.join(missing)}",
                "missing_certifications": missing,
                "reply_body": body, "message_id": message_id,
            }

        rng = _supplier_rng(supplier_id, f"rfq:{component_id}:{quantity}")
        available = min(int(capability.available_quantity), quantity)
        if available < profile["moq"]:
            available = min(int(capability.available_quantity), profile["moq"])

        use_expedite = expedite_requested and profile["expedite"]
        lead_days = float(
            capability.expedited_lead_time_days if use_expedite else capability.lead_time_days
        )
        # A small negotiated movement on list price, deterministic per supplier.
        unit_price = round(float(capability.unit_price) * float(rng.uniform(0.97, 1.06)), 2)
        expedite_fee = round(float(capability.expedite_fee), 0) if use_expedite else 0.0

        # Native reply shape. The variation here is the whole point.
        style = int(rng.integers(0, 3))
        quote: dict[str, Any] = {
            "supplier_id": supplier_id, "supplier_name": profile["name"],
            "responded": True, "quoted": True,
            "component_id": component_id,
            "available_quantity": available,
            "delivery_days": lead_days,
            "minimum_order_quantity": profile["moq"],
            "quality_score": profile["quality"],
            "certifications": supplier_certifications,
            "received_at": now.isoformat(),
        }

        if style == 0:
            # Clean, complete, INR per unit.
            quote |= {
                "currency": "INR", "price_basis": "per_unit",
                "unit_price": unit_price, "expedite_fee": expedite_fee,
                "quote_valid_hours": 6,
                "reply_body": (
                    f"We can supply {available} units at INR {unit_price:,.2f} each, "
                    f"delivery {lead_days:.0f} days"
                    + (f", expedited handling INR {expedite_fee:,.0f}" if expedite_fee else "")
                    + ". Quote valid 6 hours."
                ),
            }
        elif style == 1:
            # Priced per hundred — a real convention that silently inflates a
            # naive comparison by 100x if not normalised.
            quote |= {
                "currency": "INR", "price_basis": "per_100_units",
                "price_per_100": round(unit_price * 100, 2),
                "expedite_fee": expedite_fee,
                "quote_valid_hours": 8,
                "reply_body": (
                    f"Rate for {component_id}: INR {unit_price * 100:,.0f} per 100 pcs. "
                    f"{available} pcs available, {lead_days:.0f} days ex-works."
                ),
            }
        else:
            # USD, and no stated expiry — the ambiguity that must trigger a
            # clarification rather than an assumption.
            usd_price = round(unit_price / USD_TO_INR, 2)
            quote |= {
                "currency": "USD", "price_basis": "per_unit",
                "unit_price": usd_price,
                "expedite_fee": round(expedite_fee / USD_TO_INR, 2) if expedite_fee else 0.0,
                "quote_valid_hours": None,
                "reply_body": (
                    f"Quoting USD {usd_price:.2f}/pc for {available} pcs, "
                    f"lead time {lead_days:.0f} days."
                ),
            }

        with session_scope() as session:
            message_id = _next_message_id(session)
            session.add(
                SupplierMessage(
                    id=message_id, supplier_id=supplier_id, incident_id=incident_id,
                    direction="inbound", channel="simulator",
                    subject=f"RE: RFQ {component_id}", body=quote["reply_body"],
                    sent_at=now,
                )
            )
        quote["message_id"] = message_id
        span.add(outcome="quoted", qty=available, currency=quote["currency"])
        return quote


# Registered so the Execution Agent and the Watchdog can dispatch these by name
# from a stored plan, exactly like the ERP tools.
TOOL_REGISTRY.update({
    "supplier.send_message": send_supplier_message,
    "supplier.request_partial": request_partial_shipment,
    "supplier.challenge": challenge_supplier,
    "rfq.send": send_rfq,
})
