"""SimPy digital twin — Feature 4, sub-features 4 and 5.

Executes one plan against one adversarial future and reports what happened.

The resource map ranks SimPy above an LLM-narrated simulation for a reason that
decides the credibility of the whole feature: results have to be *repeatable and
inspectable*. Asking a model "what would happen if this supplier slipped?"
produces a plausible story that varies between runs and cannot be audited. A
discrete-event simulation produces the same answer every time from the same
`(plan, scenario, seed)`, and every state change is a logged event a human can
read back.

**State cloning.** Each run gets its own deep copy of the operational state, so
a simulation can never touch the real incident or another run. The copy is
built from plain dataclasses rather than the database, which makes cloning
cheap enough to run the full plan x scenario matrix.

Time is measured in hours from execution start. The clock only matters relative
to production deadlines, so absolute dates are deliberately absent.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import simpy

from app.contracts import RecoveryPlan, Scenario, ScenarioType, SimulationOutcome
from app.logging_setup import log_event

# How far ahead the twin runs. Beyond this the incident is either resolved or
# has become a different problem.
DEFAULT_HORIZON_HOURS = 240.0

# A production order counts as on time if it completes within this many hours
# of its material deadline.
ON_TIME_TOLERANCE_HOURS = 4.0

# The lateness at which a delay stops being a delay and becomes a line stoppage.
#
# Survival is deliberately NOT "every order hit its exact deadline". Under that
# definition even undisturbed baseline runs failed three quarters of the time,
# because a plan finishing six hours late scored identically to one that never
# delivered at all — and a survival rate that cannot separate those two cannot
# rank plans. What the specification actually asks is whether *production was
# protected*: did the line keep running. An order completing inside this window
# was late; an order completing outside it, or not at all, stopped the line.
STOPPAGE_THRESHOLD_HOURS = 24.0

# How long a routine approval takes when nothing goes wrong. A plan requiring
# approval must be able to *receive* it in the undisturbed baseline; leaving it
# permanently pending made every such plan fail every run, which silently
# punished plans for needing approval rather than testing whether they survive
# approval being slow. The APPROVAL_DELAYED scenario pushes this out.
BASELINE_APPROVAL_HOURS = 2.0


@dataclass
class TwinShipment:
    """One expected inbound delivery inside the simulation."""

    supplier_id: str
    quantity: int
    arrival_hours: float
    reliability: float
    is_partial: bool = False
    # Mutated by scenarios rather than by the plan.
    cancelled: bool = False
    quantity_reduction: float = 0.0
    extra_delay_hours: float = 0.0


@dataclass
class TwinOrder:
    """One production order inside the simulation."""

    production_order_id: str
    required_quantity: int
    priority: int
    start_hours: float
    deadline_hours: float
    value: float
    planned_delay_hours: float = 0.0
    completed_at: float | None = None
    units_received: int = 0


@dataclass
class TwinState:
    """The complete operational state one simulation run owns.

    Deliberately plain data. `clone()` is a deep copy, which is what makes each
    `(plan, scenario, seed)` run independent — the specification requires every
    plan to face identical starting conditions, and shared mutable state would
    quietly break that.
    """

    usable_stock: int
    safety_stock: int
    safety_stock_used: int
    daily_consumption: float
    shipments: list[TwinShipment]
    orders: list[TwinOrder]
    budget_remaining: float
    approval_required: bool
    approval_granted_at: float | None
    procurement_cost: float

    def clone(self) -> TwinState:
        """Independent deep copy for one simulation run."""
        return copy.deepcopy(self)


def build_twin_state(
    plan: RecoveryPlan, snapshot: dict[str, Any], problem: Any
) -> TwinState:
    """Project a plan and the incident snapshot into simulable state.

    Built once per plan and cloned per scenario, so every scenario tests the
    same plan from the same starting position.
    """
    shipments = [
        TwinShipment(
            supplier_id=order.supplier_id,
            quantity=order.quantity,
            arrival_hours=order.expected_delivery_days * 24.0,
            reliability=order.reliability_probability,
            is_partial=order.is_partial_from_original,
        )
        for order in plan.supplier_orders
    ]

    delays = {c.production_order_id: c.delay_hours for c in plan.production_changes}
    orders = [
        TwinOrder(
            production_order_id=d.production_order_id,
            required_quantity=d.required_quantity,
            priority=d.priority,
            start_hours=d.start_hours,
            deadline_hours=d.material_deadline,
            value=float(d.value),
            planned_delay_hours=delays.get(d.production_order_id, 0.0),
        )
        for d in problem.demands
    ]

    return TwinState(
        usable_stock=problem.deployable_stock,
        safety_stock=problem.safety_stock,
        safety_stock_used=sum(a.from_safety_stock for a in plan.inventory_allocations),
        daily_consumption=float(snapshot.get("daily_consumption", 1.0)),
        shipments=shipments,
        orders=orders,
        budget_remaining=float(snapshot.get("budget_available", 0.0)),
        approval_required=bool(plan.required_approvals),
        approval_granted_at=(
            0.0 if not plan.required_approvals else BASELINE_APPROVAL_HOURS
        ),
        procurement_cost=plan.estimated_cost,
    )


def _apply_scenario(
    state: TwinState, scenario: Scenario, events: list[str]
) -> None:
    """Mutate the cloned state to reflect one adversarial event.

    The scenario acts on the *world*, never on the plan. That asymmetry is the
    point of the exercise: the plan is fixed, reality moves, and the question is
    whether the plan still works.
    """
    kind = scenario.scenario_type
    entity = scenario.affected_entity
    at = scenario.occurs_at_hours

    def matching_shipments() -> list[TwinShipment]:
        return [
            s for s in state.shipments
            if s.supplier_id == entity or entity.startswith(s.supplier_id)
        ]

    if kind is ScenarioType.SUPPLIER_DELAY_EXTENDED:
        for shipment in matching_shipments():
            shipment.extra_delay_hours += scenario.magnitude * 24.0
            events.append(
                f"t={at:.0f}h  {shipment.supplier_id} slips a further "
                f"{scenario.magnitude:.1f} days"
            )

    elif kind is ScenarioType.SUPPLIER_QUANTITY_REDUCED:
        for shipment in matching_shipments():
            shipment.quantity_reduction = max(
                shipment.quantity_reduction, scenario.magnitude
            )
            lost = int(shipment.quantity * scenario.magnitude)
            events.append(
                f"t={at:.0f}h  {shipment.supplier_id} reduces its commitment by "
                f"{lost} units ({scenario.magnitude:.0%})"
            )

    elif kind in (ScenarioType.SUPPLIER_WITHDRAWS_QUOTE, ScenarioType.QUALITY_CERT_REJECTED):
        for shipment in matching_shipments():
            shipment.cancelled = True
            events.append(
                f"t={at:.0f}h  {shipment.supplier_id} is lost entirely "
                f"({kind.value.replace('_', ' ')}): {shipment.quantity} units gone"
            )

    elif kind is ScenarioType.EXPEDITE_UNAVAILABLE:
        for shipment in matching_shipments():
            # Losing expedited transport reverts the shipment to standard
            # transit, which is where the specification's "cheapest plan fails
            # after expedited shipping is withdrawn" comes from.
            shipment.extra_delay_hours += 48.0
            events.append(
                f"t={at:.0f}h  expedited shipping withdrawn for "
                f"{shipment.supplier_id}: +48h standard transit"
            )

    elif kind is ScenarioType.ROUTE_UNAVAILABLE:
        for shipment in matching_shipments():
            shipment.extra_delay_hours += scenario.magnitude
            events.append(
                f"t={at:.0f}h  route disruption adds {scenario.magnitude:.0f}h to "
                f"{shipment.supplier_id}"
            )

    elif kind is ScenarioType.INVENTORY_CORRECTED_DOWN:
        lost = int(state.usable_stock * scenario.magnitude)
        state.usable_stock = max(0, state.usable_stock - lost)
        events.append(
            f"t={at:.0f}h  stock correction: {lost} units written off "
            f"({scenario.magnitude:.0%} of usable)"
        )

    elif kind is ScenarioType.DEMAND_SPIKE:
        for order in state.orders:
            extra = int(order.required_quantity * scenario.magnitude)
            order.required_quantity += extra
        events.append(
            f"t={at:.0f}h  demand rises {scenario.magnitude:.0%} across all orders"
        )

    elif kind is ScenarioType.PRODUCTION_PRIORITY_CHANGED:
        # A lower-priority order is promoted, so a plan that chose to delay it
        # is now delaying something that matters.
        for order in sorted(state.orders, key=lambda o: -o.priority)[:1]:
            order.priority = max(1, order.priority - int(scenario.magnitude))
            order.value *= 1.5
            events.append(
                f"t={at:.0f}h  {order.production_order_id} promoted to priority "
                f"{order.priority}"
            )

    elif kind is ScenarioType.APPROVAL_DELAYED:
        if state.approval_required:
            base = state.approval_granted_at or BASELINE_APPROVAL_HOURS
            state.approval_granted_at = base + scenario.magnitude
            events.append(
                f"t={at:.0f}h  approval delayed a further {scenario.magnitude:.0f}h "
                f"(now expected at t={state.approval_granted_at:.0f}h)"
            )

    elif kind is ScenarioType.TRACKING_CONTRADICTION:
        for shipment in matching_shipments():
            if shipment.is_partial:
                # The collection that was promised turns out not to have
                # happened — the same failure the incident opened with.
                shipment.cancelled = True
                events.append(
                    f"t={at:.0f}h  {shipment.supplier_id} partial collection never "
                    f"occurred despite the claim: {shipment.quantity} units gone"
                )


def simulate(
    plan: RecoveryPlan,
    scenario: Scenario | None,
    base_state: TwinState,
    *,
    seed: int,
    horizon_hours: float = DEFAULT_HORIZON_HOURS,
) -> SimulationOutcome:
    """Run one plan through one future and report the outcome.

    Args:
        plan: the plan under test; never mutated.
        scenario: the adversarial event, or None for the undisturbed baseline.
        base_state: the plan's starting state, cloned before use.
        seed: makes supplier reliability draws reproducible.
        horizon_hours: simulation length.

    Returns:
        A `SimulationOutcome` with the metrics the scorer needs and an ordered
        event log the UI replays.
    """
    state = base_state.clone()
    rng = np.random.default_rng(seed)
    events: list[str] = []

    if scenario is not None:
        _apply_scenario(state, scenario, events)

    env = simpy.Environment()
    # Stock is a container so consumption and arrivals interleave correctly in
    # simulated time rather than being netted off at the end.
    stock = simpy.Container(
        env, init=state.usable_stock + state.safety_stock_used, capacity=10**7
    )

    delivered_units = {"total": 0}
    failed_shipments: list[str] = []

    def shipment_process(shipment: TwinShipment) -> Any:
        """One inbound delivery, subject to reliability and scenario effects."""
        if shipment.cancelled:
            failed_shipments.append(shipment.supplier_id)
            return

        arrival = shipment.arrival_hours + shipment.extra_delay_hours
        yield env.timeout(max(0.0, arrival))

        quantity = int(shipment.quantity * (1.0 - shipment.quantity_reduction))

        # Reliability is a real draw, not an expected value — but a supplier
        # missing its commitment almost never means zero units arriving. It
        # means late, short, or both.
        #
        # An earlier version treated a failed draw as the shipment vanishing.
        # With a 30%-reliable partial offer in every plan, that made every plan
        # fail roughly 70% of futures and collapsed the survival spread to
        # nothing: the tournament could not tell a resilient plan from a
        # fragile one because all of them were being destroyed by the same
        # coin flip. Partial failure is both more realistic and what makes
        # redundancy — the continuity planner's whole strategy — actually pay.
        if rng.random() > shipment.reliability:
            failed_shipments.append(shipment.supplier_id)
            shortfall = float(rng.uniform(0.25, 0.65))
            extra_hours = float(rng.uniform(18.0, 60.0))
            quantity = int(quantity * (1.0 - shortfall))
            yield env.timeout(extra_hours)
            events.append(
                f"t={env.now:.0f}h  {shipment.supplier_id} misses its commitment: "
                f"{shortfall:.0%} short and {extra_hours:.0f}h late"
            )
        if quantity <= 0:
            failed_shipments.append(shipment.supplier_id)
            return

        yield stock.put(quantity)
        delivered_units["total"] += quantity
        events.append(
            f"t={env.now:.0f}h  {shipment.supplier_id} delivers {quantity} units "
            f"(stock now {stock.level})"
        )

    def production_process(order: TwinOrder) -> Any:
        """One production order drawing its material when it needs it."""
        # An approval that has not arrived blocks execution, and therefore
        # blocks everything downstream of it.
        if state.approval_required:
            while state.approval_granted_at is None or env.now < state.approval_granted_at:
                if state.approval_granted_at is None:
                    yield env.timeout(1.0)
                    if env.now > horizon_hours * 0.5:
                        events.append(
                            f"t={env.now:.0f}h  {order.production_order_id} abandoned: "
                            f"approval never arrived"
                        )
                        return
                else:
                    yield env.timeout(
                        max(0.1, state.approval_granted_at - env.now)
                    )

        start = order.start_hours + order.planned_delay_hours
        if start > env.now:
            yield env.timeout(start - env.now)

        # Wait for enough material, giving up only at the horizon.
        deadline = horizon_hours
        while stock.level < order.required_quantity and env.now < deadline:
            yield env.timeout(1.0)

        if stock.level < order.required_quantity:
            events.append(
                f"t={env.now:.0f}h  {order.production_order_id} NOT COMPLETED — "
                f"{order.required_quantity - stock.level} units short at horizon"
            )
            return

        yield stock.get(order.required_quantity)
        order.units_received = order.required_quantity
        order.completed_at = env.now
        late_by = env.now - order.deadline_hours
        events.append(
            f"t={env.now:.0f}h  {order.production_order_id} completed"
            + (f" ({late_by:.0f}h late)" if late_by > ON_TIME_TOLERANCE_HOURS else " on time")
        )

    for shipment in state.shipments:
        env.process(shipment_process(shipment))
    for order in sorted(state.orders, key=lambda o: (o.priority, o.start_hours)):
        env.process(production_process(order))

    env.run(until=horizon_hours)

    # --- metrics -------------------------------------------------------------
    completed = [o for o in state.orders if o.completed_at is not None]
    on_time = [
        o for o in completed
        if o.completed_at is not None
        and o.completed_at <= o.deadline_hours + ON_TIME_TOLERANCE_HOURS
    ]
    high_priority = [o for o in state.orders if o.priority <= 2]
    high_priority_on_time = [o for o in on_time if o.priority <= 2]

    units_short = sum(
        o.required_quantity - o.units_received for o in state.orders
    )
    stopped_hours = sum(
        max(0.0, (o.completed_at or horizon_hours) - o.deadline_hours)
        for o in state.orders
    )
    delivery_delay = max(
        (max(0.0, (o.completed_at or horizon_hours) - o.deadline_hours) for o in state.orders),
        default=0.0,
    )

    # Survival is defined on high-priority production specifically. Protecting a
    # stock build while an export order misses its ship date is not survival.
    def kept_running(order: TwinOrder) -> bool:
        """Whether this order completed without stopping the line."""
        if order.completed_at is None:
            return False
        return order.completed_at <= order.deadline_hours + STOPPAGE_THRESHOLD_HOURS

    judged = high_priority or state.orders
    survived = all(kept_running(o) for o in judged) if judged else True

    failure_reason = None
    if not survived:
        stopped = [o.production_order_id for o in judged if not kept_running(o)]
        never_completed = [
            o.production_order_id for o in judged if o.completed_at is None
        ]
        if never_completed:
            failure_reason = (
                f"production never completed for {', '.join(never_completed)}"
                + (f" after supply failed from {', '.join(sorted(set(failed_shipments)))}"
                   if failed_shipments else "")
            )
        else:
            failure_reason = (
                f"line stopped: {', '.join(stopped)} ran more than "
                f"{STOPPAGE_THRESHOLD_HOURS:.0f}h past deadline"
                + (f" after supply failed from {', '.join(sorted(set(failed_shipments)))}"
                   if failed_shipments else "")
            )

    recovery_hours = (
        max((o.completed_at or horizon_hours) for o in state.orders)
        if state.orders else 0.0
    )

    return SimulationOutcome(
        plan_id=plan.plan_id,
        scenario_id=scenario.scenario_id if scenario else "baseline",
        seed=seed,
        survived=survived,
        production_stopped_hours=round(stopped_hours, 2),
        production_orders_completed=len(completed),
        production_orders_total=len(state.orders),
        units_produced=sum(o.units_received for o in state.orders),
        units_short=max(0, units_short),
        additional_cost=round(state.procurement_cost, 2),
        safety_stock_consumed=state.safety_stock_used,
        delivery_delay_hours=round(delivery_delay, 2),
        recovery_hours=round(recovery_hours, 2),
        approvals_required=1 if state.approval_required else 0,
        remaining_risk=round(
            min(1.0, len(failed_shipments) / max(1, len(state.shipments))), 4
        ),
        failure_reason=failure_reason,
        event_log=events[:60],
    )


def run_matrix(
    plans: list[RecoveryPlan],
    scenario_set: Any,
    snapshot: dict[str, Any],
    problem: Any,
    *,
    incident_id: str,
    trials_per_pair: int = 3,
) -> list[SimulationOutcome]:
    """Run every plan against every scenario, plus an undisturbed baseline.

    `trials_per_pair` repeats each pairing with different seeds. Supplier
    reliability is a real random draw, so a single trial measures luck; three
    trials measure the plan. Seeds derive from the scenario set's own seed, so
    the whole matrix is reproducible.
    """
    outcomes: list[SimulationOutcome] = []
    base_seed = scenario_set.seed

    for plan in plans:
        base_state = build_twin_state(plan, snapshot, problem)

        if scenario_set.baseline_included:
            for trial in range(trials_per_pair):
                outcomes.append(
                    simulate(plan, None, base_state, seed=base_seed + trial)
                )

        for index, scenario in enumerate(scenario_set.scenarios):
            for trial in range(trials_per_pair):
                seed = base_seed + (index + 1) * 1000 + trial
                outcomes.append(simulate(plan, scenario, base_state, seed=seed))

    survived = sum(1 for o in outcomes if o.survived)
    log_event(
        "simulation", "SimulationController",
        f"digital twin complete: {len(outcomes)} runs, {survived} survived",
        incident_id=incident_id,
        data={
            "plans": len(plans),
            "scenarios": len(scenario_set.scenarios),
            "trials_per_pair": trials_per_pair,
            "survival_rate": round(survived / len(outcomes), 4) if outcomes else 0.0,
        },
    )
    return outcomes
