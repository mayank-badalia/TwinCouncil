"""Stockout clock, production consequence and severity — Feature 1, sub-features 4 and 5.

Every number in this module is computed in Python from tool-returned values.
The specification's safeguard table lists "LLM performs incorrect calculations"
as a named risk with "deterministic calculation service" as the mitigation, and
this is that service. No language model participates in any arithmetic here,
and severity is a rule score rather than a judgement.

The distinction the whole feature turns on:

    raw_coverage_days  = usable_stock / daily_consumption
    safe_coverage_days = (usable_stock - safety_stock) / daily_consumption

Raw coverage is what a naive dashboard reports. Safe coverage is what a planner
can actually spend without eating the buffer that exists precisely for events
like this one. For the reference case — 390 usable, 150 safety, 90/day — those
are 4.33 days and 2.67 days, and the 2.67 figure (64 hours) is the one that
makes the delay an incident rather than a notification.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.contracts import AffectedProductionOrder, ProductionImpact, Severity
from app.logging_setup import log_event
from app.ml.demand import detect_demand_anomaly

# Severity thresholds on hours of safe coverage remaining. Chosen against the
# operational reality that emergency sourcing itself takes time: below 24 hours
# most recovery options have already expired, which is what makes it critical
# rather than merely high.
CRITICAL_HOURS = 24.0
HIGH_HOURS = 72.0
MEDIUM_HOURS = 168.0

# A production order is "high priority" at 1 or 2; the reference scenario's
# PROD-882 and PROD-914 are both priority 1.
HIGH_PRIORITY_MAX = 2


def calculate_impact(
    *,
    component_id: str,
    usable_stock: int,
    erp_stock: int | None,
    safety_stock: int,
    daily_consumption: float,
    production_schedule: list[dict[str, Any]],
    delayed_quantity: int = 0,
    delay_days: float = 0.0,
    consumption_history: list[float] | None = None,
    incident_id: str | None = None,
) -> ProductionImpact:
    """Compute the full consequence picture for a component shortage.

    Args:
        component_id: the component under pressure.
        usable_stock: the operative figure from the Truth Engine, not the ERP's.
        erp_stock: what the ERP believes, recorded when it differs.
        safety_stock: the protected buffer.
        daily_consumption: baseline burn rate.
        production_schedule: output of `production.schedule`.
        delayed_quantity: units stuck on the late purchase order.
        delay_days: how late that order now is.
        consumption_history: daily history for anomaly detection.
        incident_id: for the live log.

    Returns:
        A validated `ProductionImpact`.

    Raises:
        ValueError: if daily consumption is not positive, which would make
            every coverage figure infinite and every downstream decision
            meaningless.
    """
    if daily_consumption <= 0:
        raise ValueError(
            f"daily_consumption for {component_id} must be positive, got {daily_consumption}"
        )

    # Demand anomalies accelerate the clock. Using the baseline rate when
    # consumption has genuinely spiked would report more time than exists.
    effective_consumption = daily_consumption
    anomaly_detected = False
    anomaly_note: str | None = None
    if consumption_history:
        anomaly_detected, anomaly_note, observed_rate = detect_demand_anomaly(
            consumption_history, baseline=daily_consumption
        )
        if anomaly_detected and observed_rate > daily_consumption:
            effective_consumption = observed_rate

    raw_coverage_days = usable_stock / effective_consumption
    safe_coverage_days = (usable_stock - safety_stock) / effective_consumption

    hours_until_safety_breach = max(0.0, safe_coverage_days) * 24.0
    hours_until_stockout = max(0.0, raw_coverage_days) * 24.0

    now = datetime.now(UTC)
    affected: list[AffectedProductionOrder] = []
    units_at_risk = 0
    value_at_risk = 0.0
    high_priority_units = 0

    # An order is at risk when the component runs out before it finishes, using
    # safe coverage rather than raw: a plan that survives only by consuming the
    # safety buffer has not actually protected anything.
    safe_exhaustion = now + timedelta(hours=hours_until_safety_breach)

    for order in production_schedule:
        scheduled_end = datetime.fromisoformat(order["scheduled_end"])
        scheduled_start = datetime.fromisoformat(order["scheduled_start"])
        if scheduled_start > safe_exhaustion or scheduled_end > safe_exhaustion:
            affected.append(
                AffectedProductionOrder(
                    production_order_id=order["production_order_id"],
                    product_id=order["product_id"],
                    priority=order["priority"],
                    required_quantity=order["required_quantity"],
                    scheduled_start=scheduled_start,
                    scheduled_end=scheduled_end,
                    value=order["value"],
                    customer_commitment=order.get("customer_commitment") or None,
                )
            )
            units_at_risk += order["required_quantity"]
            value_at_risk += order["value"]
            if order["priority"] <= HIGH_PRIORITY_MAX:
                high_priority_units += order["required_quantity"]

    # What must actually be sourced: demand from at-risk orders that the
    # deployable stock (excluding the buffer) cannot cover.
    deployable = max(0, usable_stock - safety_stock)
    shortage = max(0, units_at_risk - deployable)

    impact = ProductionImpact(
        component_id=component_id,
        usable_stock=usable_stock,
        erp_stock=erp_stock,
        safety_stock=safety_stock,
        daily_consumption=effective_consumption,
        inbound_delayed_quantity=delayed_quantity,
        delay_days=delay_days,
        raw_coverage_days=round(raw_coverage_days, 4),
        safe_coverage_days=round(safe_coverage_days, 4),
        hours_until_safety_breach=round(hours_until_safety_breach, 2),
        hours_until_stockout=round(hours_until_stockout, 2),
        affected_orders=affected,
        units_at_risk=units_at_risk,
        value_at_risk=round(value_at_risk, 2),
        high_priority_units_at_risk=high_priority_units,
        shortage_quantity=shortage,
        demand_anomaly_detected=anomaly_detected,
        demand_anomaly_note=anomaly_note,
    )

    log_event(
        "calculation",
        "ProductionImpactAgent",
        f"stockout clock for {component_id}",
        incident_id=incident_id,
        data={
            "usable": usable_stock,
            "safety": safety_stock,
            "raw_days": round(raw_coverage_days, 2),
            "safe_days": round(safe_coverage_days, 2),
            "hours_to_safety_breach": round(hours_until_safety_breach, 1),
            "orders_at_risk": len(affected),
            "shortage": shortage,
            "value_at_risk": round(value_at_risk, 0),
        },
    )
    return impact


def classify_severity(
    impact: ProductionImpact,
    *,
    component_criticality: int,
    overall_confidence: float,
    alternate_suppliers_available: int,
    incident_id: str | None = None,
) -> tuple[Severity, list[str]]:
    """Score severity from impact, time, criticality, confidence and alternatives.

    The specification is explicit that severity is not selected by an LLM
    alone. It is a points total over five factors, each of which is returned as
    a reason string so the UI can show why an incident is critical rather than
    asserting that it is.

    Args:
        impact: the computed consequence picture.
        component_criticality: 1 (trivial) to 5 (line-stopping).
        overall_confidence: Truth Engine confidence in the evidence.
        alternate_suppliers_available: qualified alternatives known so far.
        incident_id: for the live log.

    Returns:
        The severity and the human-readable reasons behind it.
    """
    score = 0
    reasons: list[str] = []

    hours = impact.hours_until_safety_breach
    if hours <= CRITICAL_HOURS:
        score += 4
        reasons.append(f"only {hours:.0f}h of protected coverage remains")
    elif hours <= HIGH_HOURS:
        score += 3
        reasons.append(f"{hours:.0f}h until the safety buffer is breached")
    elif hours <= MEDIUM_HOURS:
        score += 1
        reasons.append(f"{hours / 24:.1f} days of protected coverage remains")
    else:
        reasons.append(f"{hours / 24:.1f} days of coverage — no immediate time pressure")

    if impact.high_priority_units_at_risk > 0:
        score += 3
        reasons.append(
            f"{impact.high_priority_units_at_risk} units of high-priority production at risk"
        )
    elif impact.units_at_risk > 0:
        score += 1
        reasons.append(f"{impact.units_at_risk} units of lower-priority production at risk")

    if component_criticality >= 5:
        score += 2
        reasons.append("component is line-critical")
    elif component_criticality == 4:
        score += 1
        reasons.append("component has high criticality")

    # Low confidence raises severity rather than lowering it: not knowing
    # whether production is about to stop is itself an urgent condition.
    if overall_confidence < 0.60:
        score += 2
        reasons.append(f"evidence confidence is only {overall_confidence:.0%}")
    elif overall_confidence < 0.80:
        score += 1
        reasons.append(f"evidence confidence is {overall_confidence:.0%}, not yet firm")

    if alternate_suppliers_available == 0:
        score += 2
        reasons.append("no qualified alternate supplier is known")
    elif alternate_suppliers_available == 1:
        score += 1
        reasons.append("only one qualified alternate supplier is known")

    if impact.safety_stock_breached:
        score += 2
        reasons.append("usable stock has already fallen to or below safety stock")

    if impact.demand_anomaly_detected and impact.demand_anomaly_note:
        score += 1
        reasons.append(impact.demand_anomaly_note)

    if score >= 9:
        severity = Severity.CRITICAL
    elif score >= 6:
        severity = Severity.HIGH
    elif score >= 4:
        severity = Severity.MEDIUM
    elif score >= 2:
        severity = Severity.LOW
    else:
        severity = Severity.INFORMATIONAL

    log_event(
        "calculation",
        "IncidentCommander",
        f"severity assessed as {severity.value}",
        incident_id=incident_id,
        data={"score": score, "reasons": len(reasons)},
    )
    return severity, reasons


def warrants_incident(severity: Severity, impact: ProductionImpact) -> tuple[bool, str]:
    """Decide whether this delay deserves an incident at all.

    The feature's stated purpose includes *not* raising an incident for every
    delay. A delay with no production consequence and comfortable coverage is
    noise, and treating it as an incident would spend real money and real tool
    budget defending against nothing.
    """
    if severity in (Severity.INFORMATIONAL, Severity.LOW) and impact.units_at_risk == 0:
        return False, (
            f"no production is at risk and {impact.safe_coverage_days:.1f} days of "
            f"protected coverage remain — monitoring only"
        )
    if impact.units_at_risk == 0 and impact.hours_until_safety_breach > MEDIUM_HOURS:
        return False, "delay has no downstream production consequence within the horizon"
    return True, "delay threatens production within the response horizon"


def response_deadline(impact: ProductionImpact, severity: Severity) -> datetime:
    """When a recovery decision must exist by.

    Set to a fraction of remaining coverage rather than to the stockout moment:
    a plan that arrives as the line stops is not a recovery. The fraction
    tightens with severity because expedited options disappear first.
    """
    fraction = {
        Severity.CRITICAL: 0.25,
        Severity.HIGH: 0.35,
        Severity.MEDIUM: 0.50,
        Severity.LOW: 0.70,
        Severity.INFORMATIONAL: 0.90,
    }[severity]
    hours = max(1.0, impact.hours_until_safety_breach * fraction)
    return datetime.now(UTC) + timedelta(hours=hours)
