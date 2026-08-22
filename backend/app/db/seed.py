"""Seeds the simulated supply-chain environment.

The problem statement requires a simulated sandbox rather than a live ERP, so
this module builds the operational world TwinCouncil reasons about: suppliers,
components, stock readings, purchase orders, production schedules, carrier
scans, supplier messages, and the closed history the ML models train on.

Two properties are deliberate:

* **Real geography.** Supplier coordinates are genuine Indian city locations,
  so OSRM returns true drive times and lead-time feasibility is a real
  calculation rather than an invented constant.
* **Built-in imperfection.** The ERP stock figure is stale and higher than the
  warehouse count, the delaying supplier claims dispatch while the carrier
  shows only a label, and one alternate supplier lacks the required
  certification. Feature 1 exists to find exactly these, so a clean world
  would make it untestable.

Randomness is seeded, so the same seed always produces the same world and a
demo is reproducible.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db.models import (
    BudgetState,
    Component,
    ConsumptionHistory,
    InventoryRecord,
    ProductionOrder,
    PurchaseOrder,
    Supplier,
    SupplierMessage,
    SupplierCapability,
    SupplierPerformanceHistory,
    TrackingEvent,
)
from app.logging_setup import log_event

# The plant everything ships to: Chakan industrial belt, Pune.
PLANT_LAT, PLANT_LON = 18.7606, 73.8636
PLANT_CITY = "Pune (Chakan)"

DEFAULT_SEED = 20260822

# Closed deliveries generated per supplier. This is the reliability model's
# entire training set, so it has to be large enough that per-supplier behaviour
# is actually learnable rather than memorised.
DELIVERIES_PER_SUPPLIER = 240

# Real coordinates so route feasibility is genuinely computed, not asserted.
# `reliability` and `quality` set each supplier's true behaviour, which the
# performance history is then generated to reflect.
SUPPLIER_BLUEPRINT = [
    # (id, name, city, lat, lon, quality, on-time, MOQ, expedite, certifications)
    ("SUP-21", "Deccan Precision Components", "Pune", 18.5204, 73.8567,
     0.88, 0.62, 100, True, ["ISO-9001", "IATF-16949"]),
    ("SUP-42", "Sanand Metalworks", "Ahmedabad", 23.0225, 72.5714,
     0.94, 0.86, 150, True, ["ISO-9001", "IATF-16949", "RoHS"]),
    ("SUP-37", "Hosur Industrial Supply", "Hosur", 12.7409, 77.8253,
     0.91, 0.81, 200, True, ["ISO-9001", "IATF-16949"]),
    ("SUP-55", "Chennai Auto Components", "Chennai", 13.0827, 80.2707,
     0.83, 0.74, 250, False, ["ISO-9001"]),
    ("SUP-63", "Gurgaon Tooling Works", "Gurgaon", 28.4595, 77.0266,
     0.96, 0.90, 300, True, ["ISO-9001", "IATF-16949", "RoHS", "REACH"]),
    ("SUP-71", "Coimbatore Castings", "Coimbatore", 11.0168, 76.9558,
     0.79, 0.68, 100, True, ["ISO-9001"]),
    ("SUP-88", "Nashik Fabrication", "Nashik", 19.9975, 73.7898,
     0.86, 0.79, 120, True, ["ISO-9001", "IATF-16949"]),
    ("SUP-94", "Rajkot Engineering", "Rajkot", 22.3039, 70.8022,
     0.90, 0.83, 180, False, ["ISO-9001", "IATF-16949"]),
    ("SUP-102", "Kolkata Steel Traders", "Kolkata", 22.5726, 88.3639,
     0.72, 0.58, 400, False, ["ISO-9001"]),
    ("SUP-115", "Aurangabad Auto Parts", "Aurangabad", 19.8762, 75.3433,
     0.92, 0.88, 100, True, ["ISO-9001", "IATF-16949", "RoHS"]),
]

# COMP-104 is the disruption subject; the rest give the radar a realistic
# background of components that must *not* raise an incident.
COMPONENT_BLUEPRINT = [
    ("COMP-104", "High-Tensile Drive Shaft", 5, 90.0, 150, 136.0,
     ["ISO-9001", "IATF-16949"], 0.85),
    ("COMP-108", "Precision Bearing Assembly", 4, 45.0, 90, 88.0,
     ["ISO-9001"], 0.80),
    ("COMP-112", "Aluminium Housing Casting", 4, 60.0, 120, 210.0,
     ["ISO-9001", "IATF-16949"], 0.85),
    ("COMP-116", "Hydraulic Seal Kit", 3, 120.0, 200, 32.0, ["ISO-9001"], 0.75),
    ("COMP-120", "Electronic Control Module", 5, 25.0, 60, 940.0,
     ["ISO-9001", "RoHS"], 0.90),
]

# Filled out to the 20 components the five-day scope calls for.
FILLER_COMPONENTS = [
    ("COMP-124", "Steel Fastener Set", 2, 400.0, 800, 4.5),
    ("COMP-128", "Rubber Gasket", 2, 300.0, 600, 6.0),
    ("COMP-132", "Copper Wiring Loom", 3, 80.0, 160, 145.0),
    ("COMP-136", "Cast Iron Bracket", 3, 70.0, 140, 78.0),
    ("COMP-140", "Torsion Spring", 2, 250.0, 500, 12.0),
    ("COMP-144", "Ball Joint Assembly", 4, 55.0, 110, 165.0),
    ("COMP-148", "Thermal Sensor", 4, 30.0, 70, 320.0),
    ("COMP-152", "Brake Pad Set", 3, 90.0, 180, 210.0),
    ("COMP-156", "Clutch Plate", 4, 40.0, 90, 380.0),
    ("COMP-160", "Oil Filter Housing", 2, 150.0, 300, 45.0),
    ("COMP-164", "Timing Belt", 3, 65.0, 130, 95.0),
    ("COMP-168", "Alternator Bracket", 3, 50.0, 100, 130.0),
    ("COMP-172", "Fuel Injector Rail", 5, 20.0, 50, 720.0),
    ("COMP-176", "Suspension Bushing", 2, 200.0, 400, 28.0),
    ("COMP-180", "Exhaust Manifold Gasket", 3, 85.0, 170, 55.0),
]


# Which suppliers can make which components, and on what terms.
#
# COMP-104 is deliberately shaped to give the council a real decision and the
# five-day scope its stated cases:
#   SUP-21  original supplier, currently delaying
#   SUP-42  fast, expensive, fully certified  -> the single-supplier plan
#   SUP-37  slower, cheaper, fully certified  -> the split-order partner
#   SUP-115 mid-priced, fully certified       -> a third option
#   SUP-55  cheapest of all but MISSING IATF-16949 -> the certification rejection
#   SUP-102 cheap but low reliability and no IATF -> a second rejection
#
# No single supplier can cover the whole 710-unit shortage alone, which is what
# forces the Hybrid Planner to genuinely split rather than picking one winner.
CAPABILITY_BLUEPRINT = [
    # (supplier, component, available_qty, unit_price, lead_days, expedite_fee, expedited_days)
    ("SUP-21",  "COMP-104", 1000, 128.0, 12.0,  9000.0, 7.0),
    ("SUP-42",  "COMP-104",  600, 136.0,  6.0, 12000.0, 4.0),
    ("SUP-37",  "COMP-104",  450, 124.0,  9.0,  9500.0, 6.0),
    ("SUP-115", "COMP-104",  380, 141.0,  7.0,  8000.0, 5.0),
    ("SUP-55",  "COMP-104",  800, 109.0,  8.0,     0.0, 8.0),
    ("SUP-102", "COMP-104",  900, 102.0, 14.0,     0.0, 14.0),
    ("SUP-63",  "COMP-104",  500, 158.0,  5.0, 15000.0, 3.0),

    ("SUP-42",  "COMP-112",  700, 205.0,  6.0, 11000.0, 4.0),
    ("SUP-88",  "COMP-112",  500, 198.0,  8.0,  7000.0, 6.0),
    ("SUP-63",  "COMP-120",  300, 930.0,  7.0, 18000.0, 4.0),
    ("SUP-115", "COMP-120",  250, 955.0,  9.0, 12000.0, 6.0),
    ("SUP-37",  "COMP-108",  900,  86.0,  7.0,  6000.0, 5.0),
    ("SUP-94",  "COMP-108",  600,  89.0,  8.0,  5500.0, 6.0),
    ("SUP-71",  "COMP-116", 1200,  31.0, 10.0,  4000.0, 7.0),
    ("SUP-88",  "COMP-116", 1000,  33.0,  8.0,  4200.0, 6.0),
]


def _seed_capabilities(session: Session, rng: np.random.Generator) -> None:
    """Insert the declared supplier catalogue.

    The blueprint above covers the components the demo turns on. The remaining
    filler components each get a few random capable suppliers so the graph is
    not artificially sparse elsewhere — a system that only has alternates for
    one component would not be testable on any other.
    """
    for (supplier_id, component_id, quantity, price, lead_days, expedite_fee,
         expedited_days) in CAPABILITY_BLUEPRINT:
        session.add(
            SupplierCapability(
                supplier_id=supplier_id, component_id=component_id,
                available_quantity=quantity, unit_price=price,
                lead_time_days=lead_days, expedite_fee=expedite_fee,
                expedited_lead_time_days=expedited_days,
            )
        )

    covered = {(s, c) for s, c, *_ in CAPABILITY_BLUEPRINT}
    supplier_ids = [s[0] for s in SUPPLIER_BLUEPRINT]
    for component_id, name, _crit, _consumption, _safety, price in FILLER_COMPONENTS:
        for supplier_id in rng.choice(supplier_ids, size=3, replace=False):
            if (str(supplier_id), component_id) in covered:
                continue
            session.add(
                SupplierCapability(
                    supplier_id=str(supplier_id), component_id=component_id,
                    available_quantity=int(rng.integers(300, 1500)),
                    unit_price=round(price * float(rng.uniform(0.9, 1.2)), 2),
                    lead_time_days=float(rng.integers(5, 14)),
                    expedite_fee=round(float(rng.uniform(3000, 12000)), 0),
                    expedited_lead_time_days=float(rng.integers(3, 7)),
                )
            )


def _clear_sandbox(session: Session) -> None:
    """Remove existing sandbox rows so reseeding is deterministic.

    Control-plane tables are left untouched: reseeding the world should not
    erase the audit trail of incidents already resolved against it.
    """
    for model in (
        TrackingEvent, SupplierMessage, ConsumptionHistory,
        SupplierPerformanceHistory, SupplierCapability, InventoryRecord, PurchaseOrder,
        ProductionOrder, BudgetState, Component, Supplier,
    ):
        session.execute(delete(model))
    session.flush()


def _seed_suppliers(session: Session) -> None:
    """Insert the supplier catalogue with real geography."""
    for (sid, name, city, lat, lon, quality, otd, moq, expedite,
         certs) in SUPPLIER_BLUEPRINT:
        session.add(
            Supplier(
                id=sid,
                name=name,
                city=city,
                latitude=lat,
                longitude=lon,
                quality_score=quality,
                on_time_delivery_rate=otd,
                # Less reliable suppliers also answer more slowly; this makes
                # response latency a genuine signal rather than noise.
                avg_response_hours=round(2.0 + (1.0 - otd) * 18.0, 1),
                minimum_order_quantity=moq,
                supports_expedite=expedite,
                certifications={"list": certs},
                # SUP-21 is the delaying supplier the demo scenario turns on.
                is_original_supplier=(sid == "SUP-21"),
                contact_email=f"orders@{name.split()[0].lower()}.example.com",
            )
        )


def _seed_components(session: Session) -> None:
    """Insert components, including the 15 that exist to be correctly ignored."""
    for (cid, name, crit, consumption, safety, price, certs,
         min_quality) in COMPONENT_BLUEPRINT:
        session.add(
            Component(
                id=cid, name=name, description=f"{name} used across multiple assemblies",
                criticality=crit, daily_consumption=consumption, safety_stock=safety,
                unit_price_baseline=price, required_certifications={"list": certs},
                minimum_quality_score=min_quality,
            )
        )
    for cid, name, crit, consumption, safety, price in FILLER_COMPONENTS:
        session.add(
            Component(
                id=cid, name=name, description=f"{name} standard part",
                criticality=crit, daily_consumption=consumption, safety_stock=safety,
                unit_price_baseline=price,
                required_certifications={"list": ["ISO-9001"]},
                minimum_quality_score=0.70,
            )
        )


def _seed_inventory(session: Session, now: datetime, rng: np.random.Generator) -> None:
    """Insert stock readings, including the stale/fresh disagreement on COMP-104.

    The ERP was last written 26 hours ago and says 800 units. A warehouse cycle
    count 40 minutes ago says 390 usable. Both are stored; deciding between
    them is Feature 1's job, and the answer changes the stockout clock from
    7.2 safe days to 2.67.
    """
    session.add(
        InventoryRecord(
            component_id="COMP-104", source="erp", quantity=800, usable_quantity=800,
            observed_at=now - timedelta(hours=26),
            note="Nightly ERP synchronisation",
        )
    )
    session.add(
        InventoryRecord(
            component_id="COMP-104", source="warehouse", quantity=445, usable_quantity=390,
            observed_at=now - timedelta(minutes=40),
            note="Cycle count: 55 units quarantined pending quality review",
        )
    )

    # Every other component gets consistent readings, so the radar has to
    # discriminate rather than flag everything.
    for component in session.scalars(select(Component)).all():
        if component.id == "COMP-104":
            continue
        days_cover = float(rng.uniform(6.0, 20.0))
        quantity = int(component.daily_consumption * days_cover) + component.safety_stock
        session.add(
            InventoryRecord(
                component_id=component.id, source="erp", quantity=quantity,
                usable_quantity=quantity, observed_at=now - timedelta(hours=2),
                note="Nightly ERP synchronisation",
            )
        )
        session.add(
            InventoryRecord(
                component_id=component.id, source="warehouse", quantity=quantity,
                usable_quantity=quantity - int(rng.integers(0, 6)),
                observed_at=now - timedelta(minutes=int(rng.integers(20, 200))),
                note="Cycle count",
            )
        )


def _seed_purchase_orders(
    session: Session, now: datetime, rng: np.random.Generator
) -> list[str]:
    """Insert 20 purchase orders, one of which is the incident trigger.

    Returns the ids created, with the delayed order first.
    """
    created: list[str] = []

    # PO-7712: the disruption. 1,000 units of COMP-104 from SUP-21, promised
    # yesterday, revised five days out.
    session.add(
        PurchaseOrder(
            id="PO-7712", supplier_id="SUP-21", component_id="COMP-104",
            quantity=1000, unit_price=128.0, expedite_fee=0.0,
            ordered_at=now - timedelta(days=12),
            promised_delivery=now - timedelta(days=1),
            revised_delivery=now + timedelta(days=5),
            status="delayed",
        )
    )
    created.append("PO-7712")

    components = [c.id for c in session.scalars(select(Component)).all()]
    suppliers = [s.id for s in session.scalars(select(Supplier)).all() if s.id != "SUP-21"]

    for index in range(19):
        po_id = f"PO-{7713 + index}"
        component_id = str(rng.choice(components))
        supplier_id = str(rng.choice(suppliers))
        ordered_days_ago = int(rng.integers(3, 30))
        lead_days = int(rng.integers(4, 20))
        promised = now - timedelta(days=ordered_days_ago) + timedelta(days=lead_days)
        delivered = promised < now
        session.add(
            PurchaseOrder(
                id=po_id, supplier_id=supplier_id, component_id=component_id,
                quantity=int(rng.integers(200, 1500)),
                unit_price=round(float(rng.uniform(20, 400)), 2),
                ordered_at=now - timedelta(days=ordered_days_ago),
                promised_delivery=promised,
                status="delivered" if delivered else "open",
                delivered_quantity=0,
            )
        )
        created.append(po_id)
    session.flush()

    # Mark delivered orders complete, satisfying the delivered<=quantity check.
    for order in session.scalars(
        select(PurchaseOrder).where(PurchaseOrder.status == "delivered")
    ).all():
        order.delivered_quantity = order.quantity

    return created


def _seed_production(session: Session, now: datetime, rng: np.random.Generator) -> None:
    """Insert the production schedule COMP-104 feeds.

    PROD-882 and PROD-914 are the high-priority orders the brief names; the
    other three give the dependency graph and the reschedule planner something
    real to trade off against.
    """
    session.add_all([
        ProductionOrder(
            id="PROD-882", product_id="PRD-A1", component_id="COMP-104",
            required_quantity=400, priority=1,
            scheduled_start=now + timedelta(hours=18),
            scheduled_end=now + timedelta(hours=66),
            value=2_400_000.0, customer_commitment="OEM contract, penalty clause",
        ),
        ProductionOrder(
            id="PROD-914", product_id="PRD-A2", component_id="COMP-104",
            required_quantity=300, priority=1,
            scheduled_start=now + timedelta(hours=40),
            scheduled_end=now + timedelta(hours=90),
            value=1_650_000.0, customer_commitment="Export order, fixed ship date",
        ),
        ProductionOrder(
            id="PROD-926", product_id="PRD-B1", component_id="COMP-104",
            required_quantity=250, priority=4,
            scheduled_start=now + timedelta(hours=72),
            scheduled_end=now + timedelta(hours=120),
            value=380_000.0, customer_commitment="Stock build",
        ),
        ProductionOrder(
            id="PROD-931", product_id="PRD-C1", component_id="COMP-112",
            required_quantity=300, priority=2,
            scheduled_start=now + timedelta(hours=24),
            scheduled_end=now + timedelta(hours=80),
            value=900_000.0, customer_commitment="Domestic dealer allocation",
        ),
        ProductionOrder(
            id="PROD-940", product_id="PRD-D1", component_id="COMP-120",
            required_quantity=120, priority=3,
            scheduled_start=now + timedelta(hours=50),
            scheduled_end=now + timedelta(hours=110),
            value=1_100_000.0, customer_commitment="Pilot build",
        ),
    ])


def _seed_tracking(session: Session, now: datetime) -> None:
    """Insert carrier scans, including the contradiction at the heart of Feature 1.

    PO-7712 has a label created 30 hours ago and nothing since. The supplier
    will claim the shipment dispatched; the absence of a pickup scan is the
    verifiable evidence that the claim is false.
    """
    session.add_all([
        TrackingEvent(
            po_id="PO-7712", carrier="BlueDart Surface",
            tracking_reference="BD-4471908", event_type="label_created",
            location="Pune Hub", occurred_at=now - timedelta(hours=30),
        ),
        TrackingEvent(
            po_id="PO-7712", carrier="BlueDart Surface",
            tracking_reference="BD-4471908", event_type="no_scan",
            location="Pune Hub", occurred_at=now - timedelta(hours=2),
            # No pickup has followed the label in 30 hours.
        ),
    ])


def _seed_messages(session: Session, now: datetime) -> None:
    """Insert the supplier inbox, including the vague and contradictory replies.

    The five-day scope asks for one certification rejection, one vague response
    and one contradictory response; the first two messages here provide the
    vague and contradictory cases against PO-7712.
    """
    session.add_all([
        SupplierMessage(
            id="MSG-9001", supplier_id="SUP-21", po_id="PO-7712", direction="inbound",
            channel="simulator", subject="RE: PO-7712 delivery status",
            body=(
                "Hello,\n\nApologies for the delay on PO-7712. We have dispatched "
                "the shipment and it is with the carrier. You should receive the "
                "material within four days.\n\nRegards,\nDeccan Precision"
            ),
            sent_at=now - timedelta(hours=5),
        ),
        SupplierMessage(
            id="MSG-9002", supplier_id="SUP-21", po_id="PO-7712", direction="inbound",
            channel="simulator", subject="RE: PO-7712 quantity",
            body=(
                "We should be able to dispatch most of the order soon. Packaging "
                "is being completed at our end."
            ),
            sent_at=now - timedelta(hours=1, minutes=20),
        ),
    ])


def _seed_history(session: Session, now: datetime, rng: np.random.Generator) -> None:
    """Generate closed delivery history and daily consumption.

    Roughly 40 deliveries per supplier gives the reliability model a real
    training set, and 120 days of consumption gives the anomaly detector enough
    history to be meaningful rather than decorative. Each supplier's record is
    generated from its declared true on-time rate, so a model trained on this
    is learning a real signal rather than noise.
    """
    suppliers = session.scalars(select(Supplier)).all()
    components = [c.id for c in session.scalars(select(Component)).all()]

    for supplier in suppliers:
        distance_km = float(
            np.hypot(supplier.latitude - PLANT_LAT, supplier.longitude - PLANT_LON) * 111.0
        )
        # 240 closed deliveries per supplier rather than 40. At 40 the
        # reliability model had too little per-supplier evidence to separate
        # the real signal (historical on-time rate, correlation +0.24) from six
        # noise features, and it inverted the supplier ranking as a result.
        for _ in range(DELIVERIES_PER_SUPPLIER):
            promised_days = float(rng.integers(3, 15))
            on_time = bool(rng.random() < supplier.on_time_delivery_rate)
            # Late deliveries slip proportionally to how unreliable the supplier is.
            slip = 0.0 if on_time else float(
                rng.uniform(1.0, 3.0 + (1.0 - supplier.on_time_delivery_rate) * 8.0)
            )
            promised_quantity = int(rng.integers(100, 1200))
            shortfall = 0 if rng.random() < 0.85 else int(promised_quantity * rng.uniform(0.1, 0.4))
            session.add(
                SupplierPerformanceHistory(
                    supplier_id=supplier.id,
                    component_id=str(rng.choice(components)),
                    promised_days=promised_days,
                    actual_days=promised_days + slip,
                    promised_quantity=promised_quantity,
                    delivered_quantity=promised_quantity - shortfall,
                    quality_passed=bool(rng.random() < supplier.quality_score),
                    was_expedited=bool(rng.random() < 0.25),
                    response_hours=float(
                        max(0.5, rng.normal(supplier.avg_response_hours, 2.0))
                    ),
                    had_contradiction=bool(
                        rng.random() < (1.0 - supplier.on_time_delivery_rate) * 0.5
                    ),
                    distance_km=distance_km,
                    on_time=on_time,
                    occurred_at=now - timedelta(days=int(rng.integers(10, 400))),
                )
            )

    for component in session.scalars(select(Component)).all():
        for day_offset in range(120, 0, -1):
            day = (now - timedelta(days=day_offset)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            units = float(max(0.0, rng.normal(component.daily_consumption, component.daily_consumption * 0.12)))
            # A recent demand spike on COMP-104 gives the anomaly detector a
            # genuine positive to find rather than a synthetic flag.
            if component.id == "COMP-104" and day_offset <= 4:
                units *= float(rng.uniform(1.25, 1.45))
            session.add(
                ConsumptionHistory(
                    component_id=component.id, day=day, units_consumed=round(units, 2)
                )
            )


def seed_sandbox(session: Session, seed: int = DEFAULT_SEED) -> dict[str, int]:
    """Build the entire simulated environment. Idempotent for a given seed.

    Args:
        session: an open transactional session; the caller commits.
        seed: NumPy seed controlling every sampled value.

    Returns:
        Row counts per table, for the startup log and the health endpoint.
    """
    rng = np.random.default_rng(seed)
    now = datetime.now(UTC)

    log_event("system", "seed", "rebuilding simulated supply chain", data={"seed": seed})
    _clear_sandbox(session)
    _seed_suppliers(session)
    _seed_components(session)
    session.flush()
    _seed_capabilities(session, rng)
    _seed_inventory(session, now, rng)
    _seed_purchase_orders(session, now, rng)
    _seed_production(session, now, rng)
    _seed_tracking(session, now)
    _seed_messages(session, now)
    _seed_history(session, now, rng)

    session.add(
        BudgetState(
            period=now.strftime("%Y-%m"),
            total_budget=4_000_000.0,
            committed=1_180_000.0,
            approval_threshold=150_000.0,
        )
    )
    session.flush()

    counts = {
        "suppliers": len(SUPPLIER_BLUEPRINT),
        "components": len(COMPONENT_BLUEPRINT) + len(FILLER_COMPONENTS),
        "purchase_orders": 20,
        "production_orders": 5,
        "inventory_records": session.query(InventoryRecord).count(),
        "tracking_events": session.query(TrackingEvent).count(),
        "supplier_messages": session.query(SupplierMessage).count(),
        "performance_history": session.query(SupplierPerformanceHistory).count(),
        "consumption_history": session.query(ConsumptionHistory).count(),
        "supplier_capabilities": session.query(SupplierCapability).count(),
    }
    log_event("system", "seed", "simulated supply chain ready", data=counts)
    return counts
