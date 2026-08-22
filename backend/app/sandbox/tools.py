"""The typed tool layer over the simulated operational environment.

Every fact an agent is permitted to use enters the system through a function in
this module, and every action an agent takes leaves through one. That is the
structural form of the specification's first safeguard — *agents may only use
tool-returned values* — and it is why no agent is given a database session.

Two kinds of tool live here:

* **Read tools** answer questions during investigation. They are metered: each
  call is charged against the incident's tool budget by the caller, so the
  Tool-Efficiency Agent can refuse a call whose expected value does not justify
  its cost.
* **Action tools** change the simulated ERP. Each takes an `idempotency_key`
  and is safe to retry — a repeated key returns the original result instead of
  acting twice.

`TOOL_REGISTRY` at the bottom maps tool names to callables so the Execution
Agent and the Watchdog can dispatch by name from a stored plan, without any
module importing the agents.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.contracts.base import StrictModel
from app.db.models import (
    BudgetState,
    Component,
    ConsumptionHistory,
    ExecutedAction,
    InventoryRecord,
    ProductionOrder,
    PurchaseOrder,
    Supplier,
    SupplierMessage,
    TrackingEvent,
)
from app.db.session import serializable_scope, session_scope
from app.logging_setup import log_event, timed


class ToolError(RuntimeError):
    """A tool could not complete. Carries a message safe to show an operator."""


# ===========================================================================
# Read tools — investigation
# ===========================================================================


def read_inventory(component_id: str, *, incident_id: str | None = None) -> dict[str, Any]:
    """Return every stock reading for a component, newest source first.

    Deliberately returns all readings rather than a single number. The ERP and
    the warehouse routinely disagree, and which one to believe is a judgement
    the Truth Engine makes from source precedence and age — not something this
    tool should quietly decide by returning one figure.
    """
    with timed("tool", "inventory.read", f"read stock for {component_id}",
               incident_id=incident_id, data={"component_id": component_id}) as span:
        with session_scope() as session:
            component = session.get(Component, component_id)
            if component is None:
                raise ToolError(f"unknown component {component_id}")

            readings = session.scalars(
                select(InventoryRecord)
                .where(InventoryRecord.component_id == component_id)
                .order_by(InventoryRecord.observed_at.desc())
            ).all()

            now = datetime.now(UTC)
            result = {
                "component_id": component_id,
                "component_name": component.name,
                "safety_stock": component.safety_stock,
                "daily_consumption": component.daily_consumption,
                "criticality": component.criticality,
                "required_certifications": component.required_certifications.get("list", []),
                "minimum_quality_score": component.minimum_quality_score,
                "readings": [
                    {
                        "source": r.source,
                        "quantity": r.quantity,
                        "usable_quantity": r.usable_quantity,
                        "observed_at": r.observed_at.isoformat(),
                        "age_hours": round((now - r.observed_at).total_seconds() / 3600, 2),
                        "note": r.note,
                    }
                    for r in readings
                ],
            }
            span.add(readings=len(readings))
            return result


def read_purchase_order(po_id: str, *, incident_id: str | None = None) -> dict[str, Any]:
    """Return one purchase order with its supplier and delay position."""
    with timed("tool", "purchase_order.read", f"read {po_id}",
               incident_id=incident_id, data={"po_id": po_id}):
        with session_scope() as session:
            order = session.get(PurchaseOrder, po_id)
            if order is None:
                raise ToolError(f"unknown purchase order {po_id}")
            supplier = session.get(Supplier, order.supplier_id)
            now = datetime.now(UTC)
            effective = order.revised_delivery or order.promised_delivery
            return {
                "po_id": order.id,
                "supplier_id": order.supplier_id,
                "supplier_name": supplier.name if supplier else "",
                "component_id": order.component_id,
                "quantity": order.quantity,
                "delivered_quantity": order.delivered_quantity,
                "outstanding_quantity": order.quantity - order.delivered_quantity,
                "unit_price": order.unit_price,
                "status": order.status,
                "ordered_at": order.ordered_at.isoformat(),
                "promised_delivery": order.promised_delivery.isoformat(),
                "revised_delivery": (
                    order.revised_delivery.isoformat() if order.revised_delivery else None
                ),
                "days_late": round(
                    (now - order.promised_delivery).total_seconds() / 86400, 2
                ),
                "delay_days": round(
                    (effective - order.promised_delivery).total_seconds() / 86400, 2
                ),
            }


def list_open_purchase_orders(
    component_id: str, *, incident_id: str | None = None
) -> list[dict[str, Any]]:
    """Return inbound orders that could still relieve a shortage."""
    with timed("tool", "purchase_order.list", f"list open POs for {component_id}",
               incident_id=incident_id, data={"component_id": component_id}) as span:
        with session_scope() as session:
            orders = session.scalars(
                select(PurchaseOrder).where(
                    PurchaseOrder.component_id == component_id,
                    PurchaseOrder.status.in_(("open", "delayed", "partial", "reserved")),
                )
            ).all()
            span.add(count=len(orders))
            return [
                {
                    "po_id": o.id,
                    "supplier_id": o.supplier_id,
                    "quantity": o.quantity,
                    "outstanding_quantity": o.quantity - o.delivered_quantity,
                    "status": o.status,
                    "expected": (o.revised_delivery or o.promised_delivery).isoformat(),
                }
                for o in orders
            ]


def read_tracking(po_id: str, *, incident_id: str | None = None) -> dict[str, Any]:
    """Return carrier scans and the derived physical-movement verdict.

    `physically_moved` is computed here rather than left to an agent because it
    is the single fact that decides whether a supplier's dispatch claim can be
    believed, and it must not vary with a model's mood. A label without a
    pickup is not movement, however the supplier describes it.
    """
    with timed("tool", "tracking.read", f"read tracking for {po_id}",
               incident_id=incident_id, data={"po_id": po_id}) as span:
        with session_scope() as session:
            events = session.scalars(
                select(TrackingEvent)
                .where(TrackingEvent.po_id == po_id)
                .order_by(TrackingEvent.occurred_at.asc())
            ).all()

            movement_types = {"picked_up", "in_transit", "customs", "out_for_delivery", "delivered"}
            observed = {e.event_type for e in events}
            physically_moved = bool(observed & movement_types)
            latest = events[-1] if events else None
            now = datetime.now(UTC)

            span.add(events=len(events), moved=physically_moved)
            return {
                "po_id": po_id,
                "tracking_reference": latest.tracking_reference if latest else None,
                "carrier": latest.carrier if latest else None,
                "physically_moved": physically_moved,
                "latest_event": latest.event_type if latest else None,
                "latest_event_at": latest.occurred_at.isoformat() if latest else None,
                "hours_since_last_scan": (
                    round((now - latest.occurred_at).total_seconds() / 3600, 2)
                    if latest else None
                ),
                "events": [
                    {
                        "event_type": e.event_type,
                        "location": e.location,
                        "occurred_at": e.occurred_at.isoformat(),
                    }
                    for e in events
                ],
            }


def read_supplier_messages(
    *, supplier_id: str | None = None, po_id: str | None = None,
    incident_id: str | None = None, limit: int = 20,
) -> list[dict[str, Any]]:
    """Return the supplier inbox thread, newest last."""
    with timed("tool", "supplier.messages", "read supplier inbox",
               incident_id=incident_id,
               data={"supplier_id": supplier_id, "po_id": po_id}) as span:
        with session_scope() as session:
            query = select(SupplierMessage)
            if supplier_id:
                query = query.where(SupplierMessage.supplier_id == supplier_id)
            if po_id:
                query = query.where(SupplierMessage.po_id == po_id)
            messages = session.scalars(
                query.order_by(SupplierMessage.sent_at.desc()).limit(limit)
            ).all()
            span.add(count=len(messages))
            return [
                {
                    "message_id": m.id,
                    "supplier_id": m.supplier_id,
                    "po_id": m.po_id,
                    "direction": m.direction,
                    "channel": m.channel,
                    "subject": m.subject,
                    "body": m.body,
                    "sent_at": m.sent_at.isoformat(),
                }
                for m in reversed(messages)
            ]


def read_supplier_profile(supplier_id: str, *, incident_id: str | None = None) -> dict[str, Any]:
    """Return a supplier's capability and historical performance summary."""
    with timed("tool", "supplier.profile", f"read {supplier_id}",
               incident_id=incident_id, data={"supplier_id": supplier_id}):
        with session_scope() as session:
            supplier = session.get(Supplier, supplier_id)
            if supplier is None:
                raise ToolError(f"unknown supplier {supplier_id}")
            return {
                "supplier_id": supplier.id,
                "name": supplier.name,
                "city": supplier.city,
                "latitude": supplier.latitude,
                "longitude": supplier.longitude,
                "certifications": supplier.certifications.get("list", []),
                "quality_score": supplier.quality_score,
                "on_time_delivery_rate": supplier.on_time_delivery_rate,
                "avg_response_hours": supplier.avg_response_hours,
                "minimum_order_quantity": supplier.minimum_order_quantity,
                "supports_expedite": supplier.supports_expedite,
                "is_original_supplier": supplier.is_original_supplier,
                "contact_email": supplier.contact_email,
            }


def search_suppliers(
    component_id: str, *, exclude: list[str] | None = None, incident_id: str | None = None
) -> list[dict[str, Any]]:
    """Return every alternate supplier in the catalogue for a component.

    Returns candidates unfiltered. Qualification is a separate, deterministic
    step in Feature 2 so that each rejection is recorded with its reason rather
    than a supplier silently never appearing.
    """
    with timed("tool", "supplier.search", f"search suppliers for {component_id}",
               incident_id=incident_id, data={"component_id": component_id}) as span:
        excluded = set(exclude or [])
        with session_scope() as session:
            component = session.get(Component, component_id)
            if component is None:
                raise ToolError(f"unknown component {component_id}")
            suppliers = session.scalars(select(Supplier)).all()
            span.add(count=len(suppliers) - len(excluded))
            return [
                {
                    "supplier_id": s.id,
                    "name": s.name,
                    "city": s.city,
                    "latitude": s.latitude,
                    "longitude": s.longitude,
                    "certifications": s.certifications.get("list", []),
                    "quality_score": s.quality_score,
                    "on_time_delivery_rate": s.on_time_delivery_rate,
                    "minimum_order_quantity": s.minimum_order_quantity,
                    "supports_expedite": s.supports_expedite,
                }
                for s in suppliers
                if s.id not in excluded
            ]


def read_production_schedule(
    component_id: str, *, incident_id: str | None = None
) -> list[dict[str, Any]]:
    """Return production orders consuming a component, highest priority first."""
    with timed("tool", "production.schedule", f"read schedule for {component_id}",
               incident_id=incident_id, data={"component_id": component_id}) as span:
        with session_scope() as session:
            orders = session.scalars(
                select(ProductionOrder)
                .where(
                    ProductionOrder.component_id == component_id,
                    ProductionOrder.status != "cancelled",
                )
                .order_by(ProductionOrder.priority.asc(), ProductionOrder.scheduled_start.asc())
            ).all()
            span.add(count=len(orders))
            return [
                {
                    "production_order_id": o.id,
                    "product_id": o.product_id,
                    "required_quantity": o.required_quantity,
                    "priority": o.priority,
                    "scheduled_start": o.scheduled_start.isoformat(),
                    "scheduled_end": o.scheduled_end.isoformat(),
                    "value": o.value,
                    "customer_commitment": o.customer_commitment,
                    "status": o.status,
                    "delay_hours": o.delay_hours,
                }
                for o in orders
            ]


def read_budget(*, incident_id: str | None = None) -> dict[str, Any]:
    """Return procurement budget and the authority threshold governing it."""
    with timed("tool", "budget.read", "read procurement budget", incident_id=incident_id):
        with session_scope() as session:
            budget = session.scalars(
                select(BudgetState).order_by(BudgetState.period.desc())
            ).first()
            if budget is None:
                raise ToolError("no budget configured")
            return {
                "period": budget.period,
                "total_budget": budget.total_budget,
                "committed": budget.committed,
                "available": round(budget.total_budget - budget.committed, 2),
                "approval_threshold": budget.approval_threshold,
            }


def read_consumption_history(
    component_id: str, *, days: int = 120, incident_id: str | None = None
) -> list[float]:
    """Return daily consumption, oldest first — the demand-anomaly model's input."""
    with timed("tool", "consumption.history", f"read {days}d consumption for {component_id}",
               incident_id=incident_id, data={"component_id": component_id}) as span:
        with session_scope() as session:
            rows = session.scalars(
                select(ConsumptionHistory)
                .where(ConsumptionHistory.component_id == component_id)
                .order_by(ConsumptionHistory.day.desc())
                .limit(days)
            ).all()
            span.add(points=len(rows))
            return [r.units_consumed for r in reversed(rows)]


# ===========================================================================
# Action tools — execution against the simulated ERP
# ===========================================================================


class ActionOutcome(StrictModel):
    """Uniform result of an action tool, recorded verbatim in the audit trail."""

    ok: bool
    tool_name: str
    idempotency_key: str
    replayed: bool = False
    detail: dict[str, Any] = {}
    error: str | None = None


def _already_executed(session, idempotency_key: str) -> ExecutedAction | None:
    """Return a prior execution of this key, if one committed.

    The uniqueness of `idempotency_key` in the database is the real guarantee;
    this lookup is the fast path that avoids provoking an integrity error on
    the common case of a deliberate retry.
    """
    return session.scalars(
        select(ExecutedAction).where(ExecutedAction.idempotency_key == idempotency_key)
    ).first()


def _guard_idempotent(idempotency_key: str, tool_name: str) -> ActionOutcome | None:
    """Return the original outcome when this key has already been executed."""
    with session_scope() as session:
        prior = _already_executed(session, idempotency_key)
        if prior is None:
            return None
        log_event(
            "execution",
            tool_name,
            "idempotent replay: action already committed, not repeating",
            data={"idempotency_key": idempotency_key, "original_status": prior.status},
        )
        return ActionOutcome(
            ok=prior.status == "succeeded",
            tool_name=tool_name,
            idempotency_key=idempotency_key,
            replayed=True,
            detail=dict(prior.response or {}),
            error=prior.error,
        )


def mark_po_delayed(
    *, po_id: str, revised_delivery_iso: str, idempotency_key: str,
    incident_id: str | None = None, **_: Any,
) -> ActionOutcome:
    """Record the delay against the original purchase order."""
    tool = "erp.mark_po_delayed"
    replay = _guard_idempotent(idempotency_key, tool)
    if replay:
        return replay

    with timed("execution", tool, f"mark {po_id} delayed", incident_id=incident_id):
        with serializable_scope() as session:
            order = session.get(PurchaseOrder, po_id)
            if order is None:
                raise ToolError(f"unknown purchase order {po_id}")
            order.status = "delayed"
            order.revised_delivery = datetime.fromisoformat(revised_delivery_iso)
            detail = {"po_id": po_id, "revised_delivery": revised_delivery_iso}
            return ActionOutcome(
                ok=True, tool_name=tool, idempotency_key=idempotency_key, detail=detail
            )


def create_purchase_order(
    *, supplier_id: str, component_id: str, quantity: int, unit_price: float,
    expedite_fee: float = 0.0, delivery_days: float = 5.0, idempotency_key: str,
    incident_id: str | None = None, **_: Any,
) -> ActionOutcome:
    """Place a recovery purchase order with an alternate supplier.

    Runs at SERIALIZABLE isolation and commits the budget alongside the order,
    so two workers racing on the same plan cannot both spend the same money.
    """
    tool = "erp.create_purchase_order"
    replay = _guard_idempotent(idempotency_key, tool)
    if replay:
        return replay

    if quantity <= 0:
        raise ToolError("quantity must be positive")
    if unit_price < 0 or expedite_fee < 0:
        raise ToolError("prices cannot be negative")

    with timed("execution", tool, f"create PO for {quantity} units from {supplier_id}",
               incident_id=incident_id,
               data={"supplier_id": supplier_id, "quantity": quantity}):
        with serializable_scope() as session:
            supplier = session.get(Supplier, supplier_id)
            if supplier is None:
                raise ToolError(f"unknown supplier {supplier_id}")
            if quantity < supplier.minimum_order_quantity:
                raise ToolError(
                    f"{quantity} units is below {supplier_id} MOQ of "
                    f"{supplier.minimum_order_quantity}"
                )

            # Derived from the idempotency key so a retry recreates the same id
            # rather than allocating a second order number.
            po_id = f"PO-R{abs(hash(idempotency_key)) % 100000:05d}"
            now = datetime.now(UTC)
            cost = quantity * unit_price + expedite_fee

            budget = session.scalars(
                select(BudgetState).order_by(BudgetState.period.desc())
            ).first()
            if budget is None:
                raise ToolError("no budget configured")
            if budget.committed + cost > budget.total_budget:
                raise ToolError(
                    f"order cost {cost:.0f} exceeds remaining budget "
                    f"{budget.total_budget - budget.committed:.0f}"
                )

            session.add(
                PurchaseOrder(
                    id=po_id, supplier_id=supplier_id, component_id=component_id,
                    quantity=quantity, unit_price=unit_price, expedite_fee=expedite_fee,
                    ordered_at=now, promised_delivery=now + timedelta(days=delivery_days),
                    status="open", is_recovery_order=True, incident_id=incident_id,
                )
            )
            budget.committed += cost

            try:
                session.flush()
            except IntegrityError as exc:
                raise ToolError(f"purchase order {po_id} already exists") from exc

            return ActionOutcome(
                ok=True, tool_name=tool, idempotency_key=idempotency_key,
                detail={
                    "po_id": po_id, "supplier_id": supplier_id, "quantity": quantity,
                    "total_cost": round(cost, 2),
                    "expected_delivery": (now + timedelta(days=delivery_days)).isoformat(),
                    "budget_remaining": round(budget.total_budget - budget.committed, 2),
                },
            )


def reserve_supplier_quantity(
    *, supplier_id: str, component_id: str, quantity: int, idempotency_key: str,
    incident_id: str | None = None, **_: Any,
) -> ActionOutcome:
    """Hold quantity with a supplier without committing full spend yet."""
    tool = "erp.reserve_supplier_quantity"
    replay = _guard_idempotent(idempotency_key, tool)
    if replay:
        return replay

    with timed("execution", tool, f"reserve {quantity} units at {supplier_id}",
               incident_id=incident_id):
        with serializable_scope() as session:
            supplier = session.get(Supplier, supplier_id)
            if supplier is None:
                raise ToolError(f"unknown supplier {supplier_id}")
            po_id = f"PO-V{abs(hash(idempotency_key)) % 100000:05d}"
            now = datetime.now(UTC)
            session.add(
                PurchaseOrder(
                    id=po_id, supplier_id=supplier_id, component_id=component_id,
                    quantity=quantity, unit_price=0.0, ordered_at=now,
                    promised_delivery=now + timedelta(days=7), status="reserved",
                    is_recovery_order=True, incident_id=incident_id,
                )
            )
            return ActionOutcome(
                ok=True, tool_name=tool, idempotency_key=idempotency_key,
                detail={"reservation_id": po_id, "quantity": quantity},
            )


def record_partial_shipment(
    *, po_id: str, quantity: int, idempotency_key: str,
    incident_id: str | None = None, **_: Any,
) -> ActionOutcome:
    """Record a partial delivery rescued from the delaying supplier."""
    tool = "erp.record_partial_shipment"
    replay = _guard_idempotent(idempotency_key, tool)
    if replay:
        return replay

    with timed("execution", tool, f"record {quantity} units partial on {po_id}",
               incident_id=incident_id):
        with serializable_scope() as session:
            order = session.get(PurchaseOrder, po_id)
            if order is None:
                raise ToolError(f"unknown purchase order {po_id}")
            if order.delivered_quantity + quantity > order.quantity:
                raise ToolError(
                    f"partial of {quantity} exceeds outstanding "
                    f"{order.quantity - order.delivered_quantity} on {po_id}"
                )
            order.delivered_quantity += quantity
            order.status = "delivered" if order.delivered_quantity >= order.quantity else "partial"

            # A partial receipt is real stock, so the warehouse view must move
            # with it or the next impact calculation understates coverage.
            latest = session.scalars(
                select(InventoryRecord)
                .where(
                    InventoryRecord.component_id == order.component_id,
                    InventoryRecord.source == "warehouse",
                )
                .order_by(InventoryRecord.observed_at.desc())
            ).first()
            base_quantity = latest.quantity if latest else 0
            base_usable = latest.usable_quantity if latest else 0
            session.add(
                InventoryRecord(
                    component_id=order.component_id, source="warehouse",
                    quantity=base_quantity + quantity, usable_quantity=base_usable + quantity,
                    observed_at=datetime.now(UTC),
                    note=f"Partial receipt {quantity} units against {po_id}",
                )
            )
            return ActionOutcome(
                ok=True, tool_name=tool, idempotency_key=idempotency_key,
                detail={"po_id": po_id, "received": quantity, "status": order.status},
            )


def allocate_inventory(
    *, production_order_id: str, quantity: int, from_safety_stock: int = 0,
    justification: str = "", idempotency_key: str,
    incident_id: str | None = None, **_: Any,
) -> ActionOutcome:
    """Assign existing stock to a production order.

    Refuses to touch safety stock without a written justification, mirroring
    the contract-level rule so the guarantee holds even if a plan reaches this
    tool by another route.
    """
    tool = "erp.allocate_inventory"
    replay = _guard_idempotent(idempotency_key, tool)
    if replay:
        return replay

    if from_safety_stock > 0 and not justification.strip():
        raise ToolError("consuming safety stock requires a written justification")

    with timed("execution", tool, f"allocate {quantity} units to {production_order_id}",
               incident_id=incident_id):
        with serializable_scope() as session:
            order = session.get(ProductionOrder, production_order_id)
            if order is None:
                raise ToolError(f"unknown production order {production_order_id}")
            latest = session.scalars(
                select(InventoryRecord)
                .where(
                    InventoryRecord.component_id == order.component_id,
                    InventoryRecord.source == "warehouse",
                )
                .order_by(InventoryRecord.observed_at.desc())
            ).first()
            if latest is None:
                raise ToolError(f"no warehouse reading for {order.component_id}")
            if quantity > latest.usable_quantity:
                raise ToolError(
                    f"cannot allocate {quantity}; only {latest.usable_quantity} usable"
                )
            session.add(
                InventoryRecord(
                    component_id=order.component_id, source="warehouse",
                    quantity=latest.quantity - quantity,
                    usable_quantity=latest.usable_quantity - quantity,
                    observed_at=datetime.now(UTC),
                    note=f"Allocated {quantity} to {production_order_id}"
                         + (f"; safety stock {from_safety_stock}: {justification}"
                            if from_safety_stock else ""),
                )
            )
            return ActionOutcome(
                ok=True, tool_name=tool, idempotency_key=idempotency_key,
                detail={
                    "production_order_id": production_order_id, "quantity": quantity,
                    "from_safety_stock": from_safety_stock,
                    "remaining_usable": latest.usable_quantity - quantity,
                },
            )


def reschedule_production(
    *, production_order_id: str, delay_hours: float, reason: str = "",
    idempotency_key: str, incident_id: str | None = None, **_: Any,
) -> ActionOutcome:
    """Delay a production order to free component coverage for a higher priority."""
    tool = "production.reschedule"
    replay = _guard_idempotent(idempotency_key, tool)
    if replay:
        return replay

    if delay_hours < 0:
        raise ToolError("delay_hours cannot be negative")

    with timed("execution", tool, f"delay {production_order_id} by {delay_hours}h",
               incident_id=incident_id):
        with serializable_scope() as session:
            order = session.get(ProductionOrder, production_order_id)
            if order is None:
                raise ToolError(f"unknown production order {production_order_id}")
            shift = timedelta(hours=delay_hours)
            order.scheduled_start += shift
            order.scheduled_end += shift
            order.delay_hours += delay_hours
            order.status = "rescheduled"
            return ActionOutcome(
                ok=True, tool_name=tool, idempotency_key=idempotency_key,
                detail={
                    "production_order_id": production_order_id,
                    "delay_hours": delay_hours,
                    "new_start": order.scheduled_start.isoformat(),
                    "reason": reason,
                },
            )


def reprioritise_production(
    *, production_order_id: str, new_priority: int, idempotency_key: str,
    incident_id: str | None = None, **_: Any,
) -> ActionOutcome:
    """Change a production order's business priority."""
    tool = "production.reprioritise"
    replay = _guard_idempotent(idempotency_key, tool)
    if replay:
        return replay

    if not 1 <= new_priority <= 5:
        raise ToolError("priority must be between 1 and 5")

    with timed("execution", tool, f"set {production_order_id} priority {new_priority}",
               incident_id=incident_id):
        with serializable_scope() as session:
            order = session.get(ProductionOrder, production_order_id)
            if order is None:
                raise ToolError(f"unknown production order {production_order_id}")
            previous = order.priority
            order.priority = new_priority
            return ActionOutcome(
                ok=True, tool_name=tool, idempotency_key=idempotency_key,
                detail={"from": previous, "to": new_priority},
            )


# ===========================================================================
# Registry — dispatch by name from a stored plan
# ===========================================================================

READ_TOOLS: dict[str, Callable[..., Any]] = {
    "inventory.read": read_inventory,
    "purchase_order.read": read_purchase_order,
    "purchase_order.list": list_open_purchase_orders,
    "tracking.read": read_tracking,
    "supplier.messages": read_supplier_messages,
    "supplier.profile": read_supplier_profile,
    "supplier.search": search_suppliers,
    "production.schedule": read_production_schedule,
    "budget.read": read_budget,
    "consumption.history": read_consumption_history,
}

ACTION_TOOLS: dict[str, Callable[..., ActionOutcome]] = {
    "erp.mark_po_delayed": mark_po_delayed,
    "erp.create_purchase_order": create_purchase_order,
    "erp.reserve_supplier_quantity": reserve_supplier_quantity,
    "erp.record_partial_shipment": record_partial_shipment,
    "erp.allocate_inventory": allocate_inventory,
    "production.reschedule": reschedule_production,
    "production.reprioritise": reprioritise_production,
}

# Populated with the supplier-communication tools by `app.sandbox.supplier_sim`
# at import time, keeping message simulation out of the ERP tool module.
TOOL_REGISTRY: dict[str, Callable[..., Any]] = {**READ_TOOLS, **ACTION_TOOLS}


def is_valid_tool(tool_name: str) -> bool:
    """Whether a plan action names a tool that actually exists.

    Feature 3's validator calls this: a plan containing an unperformable action
    is rejected before the tournament rather than failing at execution.
    """
    return tool_name in TOOL_REGISTRY
