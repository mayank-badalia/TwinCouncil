"""Truth reconciliation — Feature 1, sub-feature 2.

Turns raw tool output into confidence-weighted claims and decides which one to
operate on when sources disagree, without asking a language model to pick.

The confidence model is deliberately simple and inspectable:

    confidence = source_precedence x freshness
    freshness  = max(0.30, 1 - 0.5 x age_hours / staleness_horizon)

Source precedence encodes an operational truth rather than a preference: a
physical warehouse count outranks an ERP record, which outranks a supplier's
assertion about its own behaviour. Freshness encodes the other half — a
warehouse count from last week is not better evidence than an ERP record from
this morning, so age has to bite.

Applied to the seeded environment this yields roughly the numbers the
specification's worked example shows: a 26-hour-old ERP reading of 800 units
lands near 0.35 and is marked stale, a 40-minute-old warehouse count of 390
usable lands near 0.93 and is verified, and a supplier's dispatch claim lands
near 0.48 before being contradicted outright by the carrier feed.

Contradictions are never discarded. Both claims are kept, the loser is marked,
and the reason is recorded — the brief requires contradictions be preserved,
because the fact that a supplier said something untrue is itself evidence that
matters to the Supplier-Risk Planner later.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.contracts import (
    SOURCE_PRECEDENCE,
    Claim,
    ClaimStatus,
    Contradiction,
    SourceType,
)
from app.logging_setup import log_event
from app.ml import contradiction as nli

# How quickly each source's evidence loses authority, in hours. A carrier scan
# stays meaningful far longer than a stock count, because stock moves
# continuously while a shipment's position changes in discrete events.
STALENESS_HORIZON_HOURS: dict[SourceType, float] = {
    SourceType.WAREHOUSE: 24.0,
    SourceType.TRACKING: 48.0,
    SourceType.ERP: 24.0,
    SourceType.PURCHASE_ORDER: 168.0,
    SourceType.DOCUMENT: 168.0,
    SourceType.SUPPLIER_MESSAGE: 72.0,
    SourceType.SUPPLIER_ESTIMATE: 72.0,
    SourceType.MODEL_INFERENCE: 12.0,
}

_MAX_PRECEDENCE = max(SOURCE_PRECEDENCE.values())

# Ceiling on what any single reading may claim. Even a warehouse count taken
# moments ago can be wrong — stock is miscounted, items are quarantined after
# the fact — so nothing reads as certain. Corroboration across sources, not one
# authoritative reading, is what should push an incident's confidence high.
MAX_SOURCE_CONFIDENCE = 0.96

# Floor on the freshness multiplier: very old evidence is weak, never worthless.
MIN_FRESHNESS = 0.30


def freshness(source: SourceType, age_hours: float) -> float:
    """Multiplier in [MIN_FRESHNESS, 1.0] for how much age has cost this reading."""
    horizon = STALENESS_HORIZON_HOURS.get(source, 24.0)
    return max(MIN_FRESHNESS, 1.0 - 0.5 * (max(0.0, age_hours) / horizon))


def confidence_for(source: SourceType, age_hours: float) -> float:
    """Deterministic confidence for a reading from `source` at `age_hours` old."""
    base = (SOURCE_PRECEDENCE[source] / _MAX_PRECEDENCE) * MAX_SOURCE_CONFIDENCE
    return round(base * freshness(source, age_hours), 4)


def is_stale(source: SourceType, age_hours: float) -> bool:
    """Whether a reading has outlived its source's staleness horizon."""
    return age_hours > STALENESS_HORIZON_HOURS.get(source, 24.0)


def claims_from_inventory(inventory: dict[str, Any], component_id: str) -> list[Claim]:
    """Convert stock readings into competing claims about usable stock.

    Every reading becomes its own claim. Nothing is merged here — reconciliation
    is a separate step so the disagreement stays visible in the audit trail.
    """
    claims: list[Claim] = []
    for reading in inventory.get("readings", []):
        source = SourceType(reading["source"]) if reading["source"] in {
            s.value for s in SourceType
        } else SourceType.ERP
        age_hours = float(reading["age_hours"])
        observed_at = datetime.fromisoformat(reading["observed_at"])
        claims.append(
            Claim(
                subject=f"{component_id}.usable_stock",
                statement=(
                    f"{reading['usable_quantity']} units of {component_id} are usable "
                    f"according to {reading['source']}"
                ),
                value=reading["usable_quantity"],
                unit="units",
                source=source,
                source_ref=reading["source"],
                observed_at=observed_at,
                confidence=confidence_for(source, age_hours),
                status=ClaimStatus.STALE if is_stale(source, age_hours) else ClaimStatus.VERIFIED,
                notes=reading.get("note") or None,
            )
        )
    return claims


def claims_from_tracking(tracking: dict[str, Any], po_id: str) -> list[Claim]:
    """Convert the carrier feed into a claim about physical movement."""
    moved = bool(tracking.get("physically_moved"))
    latest = tracking.get("latest_event") or "no scans"
    age_hours = float(tracking.get("hours_since_last_scan") or 0.0)
    observed_at = (
        datetime.fromisoformat(tracking["latest_event_at"])
        if tracking.get("latest_event_at")
        else datetime.now(UTC)
    )
    statement = (
        f"{po_id} has physically moved (latest carrier event: {latest})"
        if moved
        else f"{po_id} has not been collected by the carrier (latest event: {latest})"
    )
    return [
        Claim(
            subject=f"{po_id}.physically_moved",
            statement=statement,
            value=moved,
            source=SourceType.TRACKING,
            source_ref=tracking.get("tracking_reference") or po_id,
            observed_at=observed_at,
            confidence=confidence_for(SourceType.TRACKING, age_hours),
            status=ClaimStatus.VERIFIED,
        )
    ]


def claims_from_messages(messages: list[dict[str, Any]]) -> list[Claim]:
    """Convert inbound supplier messages into unverified claims.

    Supplier statements enter as UNVERIFIED by construction. A supplier's
    account of its own conduct is a claim to be checked, never a fact.
    """
    now = datetime.now(UTC)
    claims: list[Claim] = []
    for message in messages:
        if message["direction"] != "inbound":
            continue
        sent_at = datetime.fromisoformat(message["sent_at"])
        age_hours = (now - sent_at).total_seconds() / 3600
        claims.append(
            Claim(
                subject=f"{message['supplier_id']}.statement",
                statement=message["body"].strip(),
                source=SourceType.SUPPLIER_MESSAGE,
                source_ref=message["message_id"],
                observed_at=sent_at,
                confidence=confidence_for(SourceType.SUPPLIER_MESSAGE, age_hours),
                status=ClaimStatus.UNVERIFIED,
            )
        )
    return claims


def reconcile_by_precedence(claims: list[Claim]) -> tuple[list[Claim], list[Contradiction]]:
    """Resolve numeric claims that describe the same subject differently.

    Two readings of the same subject with different values are a factual
    disagreement, not a linguistic one, so it is settled by confidence — which
    already combines source authority with age. The loser is marked STALE and
    kept.

    Returns:
        The claims with statuses updated, and the contradictions recorded.
    """
    contradictions: list[Contradiction] = []
    by_subject: dict[str, list[Claim]] = {}
    for claim in claims:
        by_subject.setdefault(claim.subject, []).append(claim)

    for subject, group in by_subject.items():
        if len(group) < 2:
            continue
        # Only value-bearing claims can disagree numerically; free text is
        # handled by the NLI path instead.
        valued = [c for c in group if c.value is not None]
        if len(valued) < 2:
            continue
        distinct = {c.value for c in valued}
        if len(distinct) < 2:
            continue

        winner = max(valued, key=lambda c: c.confidence)
        for loser in valued:
            if loser.claim_id == winner.claim_id:
                continue
            loser.status = ClaimStatus.STALE
            loser.contradicts = [*loser.contradicts, winner.claim_id]
            impact = (
                f"believing {loser.value} instead of {winner.value} would misstate "
                f"{subject} by {abs(_as_number(loser.value) - _as_number(winner.value)):g}"
            )
            contradictions.append(
                Contradiction(
                    claim_a_id=winner.claim_id,
                    claim_b_id=loser.claim_id,
                    nli_label="contradiction",
                    nli_score=1.0,
                    detected_by="source-precedence",
                    resolution="prefer_a",
                    resolution_reason=(
                        f"{winner.source.value} at confidence {winner.confidence:.2f} "
                        f"outranks {loser.source.value} at {loser.confidence:.2f}"
                    ),
                    operational_impact=impact,
                )
            )
            log_event(
                "calculation",
                "TruthAgent",
                f"resolved conflicting readings for {subject}",
                data={
                    "chosen": f"{winner.source.value}={winner.value}",
                    "rejected": f"{loser.source.value}={loser.value}",
                    "confidence_gap": round(winner.confidence - loser.confidence, 3),
                },
            )
    return claims, contradictions


def _as_number(value: Any) -> float:
    """Best-effort numeric coercion for impact wording; 0.0 when not numeric."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def check_supplier_claims_against_evidence(
    claims: list[Claim], tracking: dict[str, Any], po_id: str
) -> list[Contradiction]:
    """Test each supplier statement against the carrier feed.

    This is the specification's headline check. Structured evidence decides it;
    the NLI model contributes a scored comparison for the record.
    """
    contradictions: list[Contradiction] = []
    tracking_claim = next(
        (c for c in claims if c.subject == f"{po_id}.physically_moved"), None
    )
    if tracking_claim is None:
        return contradictions

    for claim in claims:
        if claim.source != SourceType.SUPPLIER_MESSAGE:
            continue
        contradicted, reason, confidence = nli.check_dispatch_claim_against_tracking(
            claim.statement, tracking
        )
        if not contradicted:
            continue

        claim.status = ClaimStatus.CONTRADICTED
        claim.contradicts = [*claim.contradicts, tracking_claim.claim_id]
        contradictions.append(
            Contradiction(
                claim_a_id=tracking_claim.claim_id,
                claim_b_id=claim.claim_id,
                nli_label="contradiction",
                nli_score=confidence,
                detected_by="tracking-evidence+nli",
                resolution="prefer_a",
                resolution_reason=reason,
                operational_impact=(
                    "the shipment cannot be relied on to arrive as claimed; "
                    "alternate sourcing must proceed in parallel"
                ),
            )
        )
        log_event(
            "calculation",
            "TruthAgent",
            "supplier dispatch claim contradicted by carrier evidence",
            data={"supplier_ref": claim.source_ref, "reason": reason},
            level="warning",
        )
    return contradictions


def overall_confidence(claims: list[Claim]) -> float:
    """Confidence in the incident as a whole.

    A weighted mean over operative claims, penalised for each contradiction
    still standing. Contradicted and stale claims are excluded from the mean
    but still count against it — an incident resting on evidence that has been
    caught disagreeing with itself deserves a lower number than one that has
    not.
    """
    operative = [c for c in claims if c.status in (ClaimStatus.VERIFIED, ClaimStatus.ESTIMATED)]
    if not operative:
        return 0.0
    mean = sum(c.confidence for c in operative) / len(operative)
    unresolved = sum(
        1 for c in claims if c.status in (ClaimStatus.CONTRADICTED, ClaimStatus.STALE)
    )
    penalty = min(0.35, 0.06 * unresolved)
    return round(max(0.0, min(1.0, mean - penalty)), 4)


def operative_value(claims: list[Claim], subject: str) -> Any:
    """Return the value the system should act on for a subject.

    The single point where "what do we believe about X" is answered. Stale and
    contradicted claims are excluded, and the highest-confidence survivor wins.
    """
    candidates = [
        c for c in claims
        if c.subject == subject
        and c.value is not None
        and c.status in (ClaimStatus.VERIFIED, ClaimStatus.ESTIMATED)
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda c: c.confidence).value
