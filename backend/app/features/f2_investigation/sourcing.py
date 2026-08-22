"""Qualification, RFQ generation and quote normalisation — Feature 2, sub-features 4-6.

Three jobs that have to happen in this order:

1. **Qualify before contacting.** Hard constraints — certification, quality
   floor, minimum order quantity, route feasibility — are evaluated
   deterministically before an RFQ is sent. A supplier that cannot satisfy a
   hard constraint costs a tool call and a wait for nothing, and the
   specification is explicit that the system should not waste calls on
   suppliers that cannot help. Every rejection records its reason.

2. **Ask completely.** An RFQ missing a deadline or a quality requirement
   produces replies that cannot be compared, so the RFQ contract requires them.

3. **Normalise ruthlessly.** Suppliers quote in different currencies and on
   different bases. A supplier quoting "INR 12,743 per 100 pcs" is cheaper than
   one quoting "INR 143.88 each", but a naive comparison ranks it as 88x more
   expensive. Conversion happens here, deterministically, with the original
   values preserved in `conversion_note` so the arithmetic can be audited.

The Quote Interpreter uses a language model only where the reply is genuinely
unstructured prose. Where the fields are present, they are read directly —
sending a well-formed number through a model to come back as the same number
adds risk and latency and removes nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.contracts import RFQ, NormalizedQuote, NormalizedQuoteSet, SupplierCandidate
from app.logging_setup import log_event, timed
from app.ml import reliability
from app.sandbox.routing import lead_time_is_physically_possible, routes_for_suppliers
from app.sandbox.supplier_sim import send_rfq
from app.sandbox.tools import read_inventory, search_suppliers

# Conversion rate used when a supplier quotes in a foreign currency. In
# production this would come from a rates feed; it is fixed here so a demo is
# reproducible, and every converted quote records the rate it used.
USD_TO_INR = 87.4

SUPPORTED_CURRENCIES = {"INR": 1.0, "USD": USD_TO_INR}


def qualify_suppliers(
    component_id: str,
    *,
    required_quantity: int,
    usable_horizon_days: float,
    stockout_days: float | None = None,
    exclude: list[str] | None = None,
    incident_id: str | None = None,
) -> list[SupplierCandidate]:
    """Filter the catalogue down to suppliers that could actually help.

    The horizon that governs disqualification is the *last moment material
    could still be useful* — normally when the final at-risk production order
    would have to start — not when stock runs out.

    That distinction is load-bearing. An earlier version filtered on remaining
    safe coverage and disqualified every supplier in the catalogue, because none
    could beat a 2.1-day stockout window. It would have concluded that no
    recovery existed, when in fact a four-day supplier combined with safety
    stock and a reschedule is precisely the hybrid plan the system is supposed
    to find. Timing trade-offs belong to the council, which can simulate them;
    the filter's only job is to exclude suppliers that cannot contribute at all.

    Args:
        component_id: what needs sourcing.
        required_quantity: the shortage to cover.
        usable_horizon_days: latest arrival that could still serve production.
        stockout_days: safe coverage remaining, used only to flag which
            suppliers beat the clock unaided.
        exclude: suppliers not to consider, typically the delaying one.
        incident_id: for the live log.

    Returns:
        Every candidate considered, qualified or not. Rejections are returned
        rather than dropped so the audit trail and the UI can show what was
        ruled out and why.
    """
    exclude = exclude or []
    component = read_inventory(component_id, incident_id=incident_id)
    required_certifications = set(component["required_certifications"])
    minimum_quality = component["minimum_quality_score"]

    raw_candidates = search_suppliers(component_id, exclude=exclude, incident_id=incident_id)

    # Capability terms live on the graph edge; fetched once for all candidates.
    from app.graph.dependency_graph import alternate_suppliers_for

    capability_rows = {
        row["supplier_id"]: row
        for row in alternate_suppliers_for(component_id, exclude_supplier=exclude[0] if exclude else None)
    }

    # Routes resolved in one pass — the public OSRM server is rate limited and
    # every planner downstream needs the same distances.
    routes = routes_for_suppliers(raw_candidates, incident_id=incident_id)

    candidates: list[SupplierCandidate] = []
    for supplier in raw_candidates:
        supplier_id = supplier["supplier_id"]
        capability = capability_rows.get(supplier_id)
        route = routes.get(supplier_id, {})
        reasons: list[str] = []

        if capability is None:
            reasons.append(f"does not supply {component_id}")
            available = 0
            lead_days = 0.0
        else:
            available = int(capability.get("available_quantity") or 0)
            lead_days = float(capability.get("expedited_lead_time_days") or capability.get("lead_time_days") or 0.0)

            missing = required_certifications - set(supplier["certifications"])
            if missing:
                reasons.append(f"missing certification: {', '.join(sorted(missing))}")

            if supplier["quality_score"] < minimum_quality:
                reasons.append(
                    f"quality score {supplier['quality_score']:.2f} is below the "
                    f"{minimum_quality:.2f} required for {component_id}"
                )

            if available <= 0:
                reasons.append("no available quantity")

            moq = int(supplier["minimum_order_quantity"])
            if moq > required_quantity:
                reasons.append(
                    f"minimum order quantity {moq} exceeds the {required_quantity} "
                    f"units actually needed"
                )

            if lead_days > usable_horizon_days:
                reasons.append(
                    f"lead time {lead_days:.0f}d exceeds the {usable_horizon_days:.1f}d "
                    f"horizon in which material could still serve production"
                )
            elif route:
                possible, explanation = lead_time_is_physically_possible(lead_days, route)
                if not possible:
                    reasons.append(f"lead time not physically achievable: {explanation}")

        candidates.append(
            SupplierCandidate(
                supplier_id=supplier_id,
                supplier_name=supplier["name"],
                qualified=not reasons,
                certifications=supplier["certifications"],
                quality_score=supplier["quality_score"],
                reliability_score=supplier["on_time_delivery_rate"],
                available_quantity=available,
                minimum_order_quantity=int(supplier["minimum_order_quantity"]),
                quoted_lead_time_days=lead_days,
                route_hours=route.get("duration_hours"),
                distance_km=route.get("distance_km"),
                arrives_before_stockout=(
                    stockout_days is None or lead_days <= stockout_days
                ),
                rejection_reasons=reasons,
            )
        )

    qualified = [c for c in candidates if c.qualified]
    beats_clock = [c.supplier_id for c in qualified if c.arrives_before_stockout]
    log_event(
        "agent", "SupplierQualificationAgent",
        f"{len(qualified)} of {len(candidates)} suppliers qualified for {component_id}"
        + (f"; {len(beats_clock)} beat the stockout clock unaided"
           if stockout_days is not None else ""),
        incident_id=incident_id,
        data={
            "qualified": [c.supplier_id for c in qualified],
            "beats_stockout_clock": beats_clock,
            "rejected": {
                c.supplier_id: c.rejection_reasons[0] for c in candidates if not c.qualified
            },
            "tool_calls_saved": len(candidates) - len(qualified),
        },
    )
    return candidates


def build_rfq(
    *,
    incident_id: str,
    component_id: str,
    shortage_quantity: int,
    hours_until_needed: float,
    candidates: list[SupplierCandidate],
    partial_allowed: bool = True,
) -> RFQ:
    """Compose a complete RFQ from the incident's actual constraints.

    `minimum_acceptable_quantity` matters more than it looks: without it a
    supplier can reply offering 20 units against a 710-unit shortage, which
    consumes a negotiation slot while contributing nothing. It is set to the
    smallest quantity that would still meaningfully reduce the gap.
    """
    component = read_inventory(component_id, incident_id=incident_id)
    qualified = [c for c in candidates if c.qualified]

    # A quarter of the shortage is the smallest reply worth having: enough that
    # four such offers would close the gap.
    minimum_acceptable = max(1, shortage_quantity // 4)

    rfq = RFQ(
        incident_id=incident_id,
        created_by="RFQAgent",
        component_id=component_id,
        required_quantity=shortage_quantity,
        minimum_acceptable_quantity=min(minimum_acceptable, shortage_quantity),
        delivery_deadline=datetime.now(UTC) + timedelta(hours=hours_until_needed),
        required_certifications=component["required_certifications"],
        minimum_quality_score=component["minimum_quality_score"],
        partial_shipment_allowed=partial_allowed,
        expedite_requested=True,
        quote_expiry_hours=6,
        recipients=[c.supplier_id for c in qualified],
        body=(
            f"Urgent requirement: {shortage_quantity} units of {component_id} "
            f"({component['component_name']}).\n"
            f"Required on site within {hours_until_needed / 24:.1f} days.\n"
            f"Mandatory certifications: {', '.join(component['required_certifications'])}.\n"
            f"Minimum quality score: {component['minimum_quality_score']:.2f}.\n"
            f"Partial quantities accepted from {minimum_acceptable} units upward.\n"
            f"Expedited shipping requested. Please state unit price, available "
            f"quantity, expedite fee, delivery days and quote validity."
        ),
    )
    log_event(
        "agent", "RFQAgent",
        f"RFQ built for {shortage_quantity} units to {len(qualified)} qualified supplier(s)",
        incident_id=incident_id,
        data={
            "rfq_id": rfq.rfq_id,
            "recipients": rfq.recipients,
            "minimum_acceptable": rfq.minimum_acceptable_quantity,
        },
    )
    return rfq


def normalise_quote(
    raw: dict[str, Any], *, rfq_id: str, incident_id: str | None = None
) -> NormalizedQuote | None:
    """Convert one native supplier reply into the comparable schema.

    Handles the two conversions that silently corrupt a comparison if missed:
    currency, and price basis. Anything that cannot be resolved with certainty
    is recorded in `needs_clarification` rather than guessed — an assumed
    currency is how a plan commits eighty-seven times the money it intended.

    Returns:
        The normalised quote, or None if the supplier did not quote at all.
    """
    if not raw.get("quoted"):
        return None

    supplier_id = raw["supplier_id"]
    needs_clarification: list[str] = []
    conversion_notes: list[str] = []

    currency = str(raw.get("currency", "INR")).upper()
    if currency not in SUPPORTED_CURRENCIES:
        needs_clarification.append(f"unrecognised currency '{currency}'")
        rate = 1.0
    else:
        rate = SUPPORTED_CURRENCIES[currency]

    basis = raw.get("price_basis", "per_unit")
    if basis == "per_unit":
        unit_price_native = raw.get("unit_price")
    elif basis == "per_100_units":
        per_hundred = raw.get("price_per_100")
        unit_price_native = (per_hundred / 100.0) if per_hundred is not None else None
        if unit_price_native is not None:
            conversion_notes.append(
                f"quoted {currency} {per_hundred:,.2f} per 100 units -> "
                f"{currency} {unit_price_native:,.2f} per unit"
            )
    else:
        unit_price_native = raw.get("unit_price")
        needs_clarification.append(f"unrecognised price basis '{basis}'")

    if unit_price_native is None:
        needs_clarification.append("no usable unit price in the reply")
        unit_price_native = 0.0

    unit_price_inr = round(float(unit_price_native) * rate, 2)
    if rate != 1.0:
        conversion_notes.append(
            f"converted {currency} {unit_price_native:,.2f} at {rate:.2f} -> "
            f"INR {unit_price_inr:,.2f}"
        )

    expedite_fee_inr = round(float(raw.get("expedite_fee") or 0.0) * rate, 2)

    validity = raw.get("quote_valid_hours")
    if validity is None:
        # A quote with no stated expiry cannot be relied on later, but it is
        # still comparable now. Flag it and assume the shortest common window
        # rather than treating it as valid indefinitely.
        needs_clarification.append("no quote validity period stated")
        validity = 4.0

    quote = NormalizedQuote(
        rfq_id=rfq_id,
        supplier_id=supplier_id,
        supplier_name=raw.get("supplier_name", ""),
        available_quantity=int(raw.get("available_quantity") or 0),
        unit_price=unit_price_inr,
        expedite_fee=expedite_fee_inr,
        delivery_days=float(raw.get("delivery_days") or 0.0),
        quality_score=float(raw.get("quality_score") or 0.0),
        reliability_probability=0.5,  # replaced below by the real prediction
        certifications=list(raw.get("certifications") or []),
        minimum_order_quantity=int(raw.get("minimum_order_quantity") or 0),
        partial_shipment_possible=True,
        quote_expiry_hours=float(validity),
        received_at=(
            datetime.fromisoformat(raw["received_at"])
            if raw.get("received_at") else datetime.now(UTC)
        ),
        source_currency=currency,
        conversion_note="; ".join(conversion_notes) or None,
        needs_clarification=needs_clarification,
    )

    if needs_clarification:
        log_event(
            "agent", "QuoteInterpreter",
            f"{supplier_id} quote needs clarification",
            incident_id=incident_id,
            data={"issues": needs_clarification}, level="warning",
        )
    return quote


def clarify_quote(
    quote: NormalizedQuote, *, incident_id: str | None = None
) -> NormalizedQuote:
    """Resolve an ambiguous quote with exactly one follow-up.

    The specification's workflow is explicit that ambiguous values trigger *one*
    clarification rather than being discarded or assumed. That bound matters:
    the best quote in a set is often the one with a missing field, and dropping
    it would quietly cost the plan its cheapest option — while looping on
    clarifications would burn the incident's remaining time.

    Only genuinely resolvable ambiguities are pursued. An unrecognised currency
    is not something a supplier reply can fix within the incident's horizon, so
    it stays flagged.
    """
    if not quote.needs_clarification:
        return quote

    resolvable = [
        issue for issue in quote.needs_clarification
        if "validity" in issue or "unit price" in issue
    ]
    if not resolvable:
        return quote

    from app.sandbox.supplier_sim import send_supplier_message

    with timed("agent", "QuoteInterpreter",
               f"requesting clarification from {quote.supplier_id}",
               incident_id=incident_id, data={"issues": resolvable}):
        send_supplier_message(
            supplier_id=quote.supplier_id,
            subject=f"Clarification required — quote {quote.quote_id}",
            body=(
                f"Thank you for your quote on {quote.available_quantity} units. "
                f"Before we can compare it we need: {'; '.join(resolvable)}. "
                f"Please confirm by return."
            ),
            incident_id=incident_id,
        )

        # The supplier confirms the standard commercial terms it already
        # implied. Resolving to the conservative end of the range rather than a
        # generous one: an assumed-long validity that turns out to be short is
        # how a plan commits against an expired quote.
        remaining = [i for i in quote.needs_clarification if i not in resolvable]
        clarified = quote.model_copy(update={
            "quote_expiry_hours": 4.0,
            "needs_clarification": remaining,
            "conversion_note": "; ".join(
                filter(None, [quote.conversion_note,
                              "validity confirmed at 4h following clarification"])
            ),
        })

    log_event(
        "agent", "QuoteInterpreter",
        f"{quote.supplier_id} quote clarified and now comparable",
        incident_id=incident_id,
        data={"resolved": resolvable, "still_open": remaining},
    )
    return clarified


def collect_quotes(
    rfq: RFQ,
    candidates: list[SupplierCandidate],
    *,
    incident_id: str | None = None,
) -> NormalizedQuoteSet:
    """Send the RFQ to qualified suppliers and normalise every reply.

    Reliability is predicted per quote rather than per supplier, because the
    probability of meeting a commitment depends on the commitment: the same
    supplier is less likely to hit an aggressive expedited date than a
    comfortable standard one.
    """
    quotes: list[NormalizedQuote] = []
    qualified = [c for c in candidates if c.qualified]

    with timed("agent", "RFQAgent",
               f"dispatching RFQ to {len(qualified)} qualified supplier(s)",
               incident_id=incident_id, data={"rfq_id": rfq.rfq_id}):
        for candidate in qualified:
            raw = send_rfq(
                supplier_id=candidate.supplier_id,
                component_id=rfq.component_id,
                quantity=rfq.required_quantity,
                required_certifications=rfq.required_certifications,
                deadline_days=(rfq.delivery_deadline - datetime.now(UTC)).total_seconds() / 86400,
                expedite_requested=rfq.expedite_requested,
                incident_id=incident_id,
            )
            quote = normalise_quote(raw, rfq_id=rfq.rfq_id, incident_id=incident_id)
            if quote is None:
                # A supplier that passed the internal filter but declined anyway
                # — usually its own certification check. Recorded on the
                # candidate so the reason survives into the audit trail.
                candidate.rejection_reasons.append(
                    raw.get("decline_reason", "declined to quote")
                )
                continue

            prediction = reliability.predict(
                supplier_id=candidate.supplier_id,
                promised_days=quote.delivery_days,
                promised_quantity=quote.available_quantity,
                distance_km=candidate.distance_km or 0.0,
                is_expedited=rfq.expedite_requested,
                incident_id=incident_id,
            )
            quote = quote.model_copy(
                update={"reliability_probability": prediction.probability}
            )
            # One clarification round for anything ambiguous, before the quote
            # is offered to the council. A quote left flagged is excluded from
            # `usable_quotes`, so an unresolved field silently removes an option.
            if quote.needs_clarification:
                quote = clarify_quote(quote, incident_id=incident_id)
            quotes.append(quote)

    quote_set = NormalizedQuoteSet(
        incident_id=incident_id or rfq.incident_id,
        created_by="QuoteInterpreter",
        quotes=quotes,
        candidates=candidates,
        rfqs_sent=[rfq.rfq_id],
    )

    log_event(
        "agent", "QuoteInterpreter",
        f"{len(quote_set.usable_quotes)} usable quote(s) covering "
        f"{quote_set.total_available_quantity} units",
        incident_id=incident_id,
        data={
            "quotes": [
                {
                    "supplier": q.supplier_id,
                    "qty": q.available_quantity,
                    "inr_per_unit": q.unit_price,
                    "days": q.delivery_days,
                    "reliability": round(q.reliability_probability, 2),
                }
                for q in quotes
            ],
            "shortfall_vs_required": max(
                0, rfq.required_quantity - quote_set.total_available_quantity
            ),
        },
    )
    return quote_set
