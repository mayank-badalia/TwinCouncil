"""OR-Tools CP-SAT allocation model — Feature 3's calculation authority.

The division of labour the specification insists on: *the LLM proposes
strategies, the optimiser determines whether they are mathematically feasible.*
A planner agent says "split across two suppliers and delay the low-priority
order"; this module decides whether that can actually be done with the
quantities, minimum order sizes, budget and arrival times that exist, and
returns the allocation that does it best under that planner's objective.

The model is one shared formulation with a per-planner objective, not four
different models. That matters for fairness: four planners solving four
subtly different feasibility problems would produce plans that cannot be
compared, and the tournament downstream depends on comparability.

**Timing is modelled, not assumed.** Supply arriving after a production order
starts cannot protect it. The cumulative coverage constraint below is the whole
reason a cheap slow supplier does not win by default:

    for each at-risk order i, in start-time order:
        sum of demand from protected orders up to i  <=  supply landed by t_i

CP-SAT works in integers, so money is carried in whole rupees and probabilities
are scaled to basis points. Every scaling factor is named rather than inlined,
because a silent unit mismatch here would produce a confidently wrong plan.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from ortools.sat.python import cp_model

from app.logging_setup import log_event, timed

# CP-SAT is integer-only. Probabilities arrive as 0-1 floats and are scaled to
# basis points (0-10000) so reliability differences survive as integers.
PROBABILITY_SCALE = 10_000

# Solver time limit. Generous enough for this problem size, bounded so a
# pathological model cannot stall an incident that is hours from a stockout.
SOLVE_TIME_LIMIT_SECONDS = 10.0

PlannerObjective = Literal["cost", "continuity", "supplier_risk", "hybrid"]


@dataclass
class SupplyOption:
    """One source of units the optimiser may allocate against."""

    supplier_id: str
    available_quantity: int
    unit_price: int          # whole rupees
    expedite_fee: int        # whole rupees, charged once if used at all
    arrival_hours: float     # hours from now until the units are on site
    reliability: float       # 0-1 probability the commitment is met
    minimum_order_quantity: int = 0
    is_partial_from_original: bool = False


@dataclass
class DemandItem:
    """One at-risk production order competing for the available units."""

    production_order_id: str
    required_quantity: int
    priority: int            # 1 = highest
    start_hours: float       # hours from now until the run begins
    end_hours: float         # hours from now until the run must complete
    value: int               # whole rupees of revenue at stake
    reschedule_cost: int = 0  # whole rupees lost if delayed rather than protected

    @property
    def material_deadline(self) -> float:
        """When the last unit must be on site for the order to finish on time.

        A production run consumes its component over its duration rather than
        swallowing the whole quantity the instant it starts. Modelling it as an
        instantaneous draw at `start_hours` made every plan look impossible: the
        reference order needs 400 units at +18h against 390 units of total stock,
        so it was declared unprotectable by ten units — while in reality the run
        has until +66h to receive the balance.

        A margin is kept before the end so material does not arrive as the last
        unit is consumed.
        """
        return self.start_hours + max(0.0, (self.end_hours - self.start_hours) * 0.75)


@dataclass
class AllocationProblem:
    """Everything the optimiser needs, independent of which planner is asking."""

    options: list[SupplyOption]
    demands: list[DemandItem]
    deployable_stock: int        # usable stock excluding the safety buffer
    safety_stock: int            # buffer, consumable only with justification
    budget_available: int        # whole rupees
    approval_threshold: int      # spend above this needs a human
    allow_safety_stock: bool = True
    allow_rescheduling: bool = True
    max_suppliers: int | None = None   # cap used by the risk planner
    require_full_coverage: bool = False


@dataclass
class AllocationSolution:
    """What the solver decided, and whether it could decide anything at all."""

    status: str
    feasible: bool
    allocations: dict[str, int] = field(default_factory=dict)
    safety_stock_used: int = 0
    protected_orders: list[str] = field(default_factory=list)
    delayed_orders: list[str] = field(default_factory=list)
    # Hours each delayed order must actually wait for supply to reach it.
    # A delay is a bounded reschedule, not an abandonment: the specification's
    # split-order and hybrid plans both depend on "delay this order by one day"
    # being a costed, finite decision the tournament can price.
    delay_hours: dict[str, float] = field(default_factory=dict)
    unservable_orders: list[str] = field(default_factory=list)
    total_cost: int = 0
    procurement_cost: int = 0
    reschedule_cost: int = 0
    suppliers_used: int = 0
    max_arrival_hours: float = 0.0
    expected_units_delivered: float = 0.0
    solve_ms: float = 0.0
    violations: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        """Compact form for the live log and the audit trail."""
        return {
            "status": self.status,
            "feasible": self.feasible,
            "allocations": self.allocations,
            "safety_used": self.safety_stock_used,
            "protected": self.protected_orders,
            "delayed": self.delayed_orders,
            "cost": self.total_cost,
            "solve_ms": round(self.solve_ms, 1),
        }


def solve_allocation(
    problem: AllocationProblem,
    objective: PlannerObjective,
    *,
    incident_id: str | None = None,
    weights: dict[str, float] | None = None,
) -> AllocationSolution:
    """Find the best allocation for one planner's objective, or prove none exists.

    Args:
        problem: the shared, planner-independent problem statement.
        objective: which planner is asking, selecting the objective function.
        incident_id: for the live log.
        weights: hybrid objective weights; ignored for the other three.

    Returns:
        An `AllocationSolution`. `feasible` is False with `violations` populated
        when the constraints cannot all be satisfied — an honest impossibility,
        not an approximation.
    """
    model = cp_model.CpModel()
    options = problem.options
    demands = sorted(problem.demands, key=lambda d: d.start_hours)

    # --- decision variables --------------------------------------------------
    # Units taken from each supplier.
    quantity = {
        option.supplier_id: model.NewIntVar(
            0, option.available_quantity, f"qty_{option.supplier_id}"
        )
        for option in options
    }
    # Whether a supplier is used at all — drives minimum order quantity and the
    # one-off expedite fee.
    used = {
        option.supplier_id: model.NewBoolVar(f"use_{option.supplier_id}")
        for option in options
    }
    # Units drawn from the protective buffer.
    safety_used = model.NewIntVar(
        0, problem.safety_stock if problem.allow_safety_stock else 0, "safety_used"
    )
    # Whether each production order is served on time.
    protected = {
        demand.production_order_id: model.NewBoolVar(f"prot_{demand.production_order_id}")
        for demand in demands
    }

    # --- linking constraints -------------------------------------------------
    for option in options:
        supplier_id = option.supplier_id
        # Ordering nothing means the supplier is unused; ordering anything means
        # at least their minimum order quantity.
        model.Add(quantity[supplier_id] <= option.available_quantity * used[supplier_id])
        if option.minimum_order_quantity > 0:
            model.Add(
                quantity[supplier_id]
                >= option.minimum_order_quantity * used[supplier_id]
            )
        else:
            model.Add(quantity[supplier_id] >= used[supplier_id])

    if problem.max_suppliers is not None:
        model.Add(sum(used.values()) <= problem.max_suppliers)

    if not problem.allow_rescheduling:
        for demand in demands:
            model.Add(protected[demand.production_order_id] == 1)

    if problem.require_full_coverage:
        for demand in demands:
            model.Add(protected[demand.production_order_id] == 1)

    # Every at-risk order must eventually be produced, whether on time or late.
    # Without this the solver procures only for the orders it protects and
    # silently abandons the rest — which is not a reschedule, it is cancelling a
    # customer order. A delayed order still consumes units; it just consumes
    # them later, and this constraint is what makes the plan pay for them.
    total_demand_units = sum(d.required_quantity for d in demands)
    total_supply = (
        problem.deployable_stock
        + safety_used
        + sum(quantity[option.supplier_id] for option in options)
    )
    if total_demand_units > 0:
        model.Add(total_supply >= total_demand_units)

    # --- the constraint that makes timing real -------------------------------
    # For each order in start-time order, everything protected up to and
    # including it must be covered by supply that has actually landed by then.
    # Supply arriving later is not supply for that order, which is precisely why
    # a cheap 14-day supplier cannot protect a 40-hour deadline.
    for index, demand in enumerate(demands):
        landed_terms = [problem.deployable_stock, safety_used]
        for option in options:
            if option.arrival_hours <= demand.material_deadline:
                landed_terms.append(quantity[option.supplier_id])

        cumulative_demand = sum(
            demands[j].required_quantity * protected[demands[j].production_order_id]
            for j in range(index + 1)
        )
        model.Add(cumulative_demand <= sum(landed_terms))

    # --- cost ----------------------------------------------------------------
    procurement_terms = []
    for option in options:
        procurement_terms.append(quantity[option.supplier_id] * option.unit_price)
        if option.expedite_fee:
            procurement_terms.append(used[option.supplier_id] * option.expedite_fee)
    procurement_cost = sum(procurement_terms)

    reschedule_cost = sum(
        demand.reschedule_cost * (1 - protected[demand.production_order_id])
        for demand in demands
    )

    total_cost_var = model.NewIntVar(0, problem.budget_available, "total_cost")
    model.Add(total_cost_var == procurement_cost)
    # Spending more than exists is not a trade-off, it is impossible.
    model.Add(procurement_cost <= problem.budget_available)

    # --- objectives ----------------------------------------------------------
    # Protection is measured in revenue rather than units: protecting 300 units
    # of a 1.65M export order matters more than 400 units of a stock build.
    protected_value = sum(
        demand.value * protected[demand.production_order_id] for demand in demands
    )
    # High-priority orders carry an explicit extra weight so the continuity
    # objective cannot trade a priority-1 line for two priority-4 ones.
    priority_weight = sum(
        (6 - demand.priority) * demand.required_quantity
        * protected[demand.production_order_id]
        for demand in demands
    )
    # Unreliability exposure, expressed as units x percentage-points of failure
    # risk. CP-SAT linear expressions do not support floor division, so every
    # objective weight below has to be an integer coefficient applied at
    # construction rather than a division applied afterwards.
    risk_exposure = sum(
        quantity[option.supplier_id] * int(round((1.0 - option.reliability) * 100))
        for option in options
    )
    # Consuming the buffer is not free even when permitted.
    safety_penalty = safety_used * 250

    if objective == "cost":
        model.Minimize(procurement_cost + reschedule_cost + safety_penalty)

    elif objective == "continuity":
        # Protected revenue and priority weight dominate; cost is a tie-breaker
        # only, so it cannot outvote keeping a production line running.
        #
        # Two further terms stop this collapsing into the cost objective, which
        # it otherwise does whenever the cheapest plan happens to protect the
        # same orders. A continuity planner does not buy the minimum that works:
        #
        #   `expected_delivered` rewards buying redundancy from reliable
        #   suppliers, because a plan sized exactly to demand fails outright if
        #   one supplier slips.
        #   `arrival_penalty` prefers units that land sooner, buying schedule
        #   slack rather than arriving exactly on the deadline.
        expected_delivered = sum(
            quantity[option.supplier_id] * int(round(option.reliability * 100))
            for option in options
        )
        arrival_penalty = sum(
            quantity[option.supplier_id] * int(option.arrival_hours)
            for option in options
        )
        model.Maximize(
            protected_value * 100
            + priority_weight * 1_000
            + expected_delivered * 400
            - arrival_penalty * 30
            - procurement_cost
            - safety_penalty * 4
        )

    elif objective == "supplier_risk":
        # Minimise exposure to unreliable suppliers while still protecting
        # production. Protected value has to appear here or the objective is
        # degenerate: an empty plan has zero risk and zero value, and would win.
        #
        # Concentration is penalised explicitly. Unreliability alone is not
        # enough: an earlier version scored only expected failures and happily
        # put 70% of the quantity on one supplier — rebuilding exactly the
        # single-source dependency that caused this incident. `largest_order`
        # tracks the biggest single allocation, so spreading the same quantity
        # across two suppliers scores strictly better than concentrating it.
        largest_order = model.NewIntVar(
            0, max((o.available_quantity for o in options), default=0), "largest_order"
        )
        for option in options:
            model.Add(largest_order >= quantity[option.supplier_id])

        model.Maximize(
            protected_value * 40
            - risk_exposure * 60
            - largest_order * 9_000
            - safety_penalty * 6
        )

    else:  # hybrid
        w = weights or {"continuity": 0.45, "cost": 0.30, "risk": 0.25}
        continuity_coefficient = max(1, int(w["continuity"] * 100))
        cost_coefficient = max(1, int(w["cost"] * 10))
        risk_coefficient = max(1, int(w["risk"] * 40))
        model.Maximize(
            continuity_coefficient * protected_value
            + continuity_coefficient * 800 * priority_weight
            - cost_coefficient * procurement_cost
            - risk_coefficient * risk_exposure
            - safety_penalty * 3
        )

    # --- solve ---------------------------------------------------------------
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = SOLVE_TIME_LIMIT_SECONDS
    # Fixed seed and single worker: the same problem must produce the same plan
    # on every run, or the tournament is comparing noise.
    solver.parameters.random_seed = 42
    solver.parameters.num_workers = 1

    with timed("calculation", f"Optimiser[{objective}]",
               "solving allocation model", incident_id=incident_id,
               data={"suppliers": len(options), "orders": len(demands)}) as span:
        status = solver.Solve(model)
        status_name = solver.StatusName(status)
        span.add(status=status_name)

    solution = AllocationSolution(
        status=status_name,
        feasible=status in (cp_model.OPTIMAL, cp_model.FEASIBLE),
        solve_ms=solver.WallTime() * 1000,
    )

    if not solution.feasible:
        solution.violations = _diagnose_infeasibility(problem)
        log_event(
            "calculation", f"Optimiser[{objective}]",
            f"no feasible allocation exists ({status_name})",
            incident_id=incident_id,
            data={"violations": solution.violations}, level="warning",
        )
        return solution

    for option in options:
        allocated = solver.Value(quantity[option.supplier_id])
        if allocated > 0:
            solution.allocations[option.supplier_id] = allocated
            solution.max_arrival_hours = max(
                solution.max_arrival_hours, option.arrival_hours
            )
            solution.expected_units_delivered += allocated * option.reliability

    solution.safety_stock_used = solver.Value(safety_used)
    solution.suppliers_used = len(solution.allocations)
    solution.procurement_cost = sum(
        solver.Value(quantity[o.supplier_id]) * o.unit_price
        + (o.expedite_fee if solver.Value(used[o.supplier_id]) else 0)
        for o in options
    )
    solution.reschedule_cost = sum(
        demand.reschedule_cost
        for demand in demands
        if not solver.Value(protected[demand.production_order_id])
    )
    solution.total_cost = solution.procurement_cost
    solution.protected_orders = [
        d.production_order_id for d in demands
        if solver.Value(protected[d.production_order_id])
    ]
    solution.delayed_orders = [
        d.production_order_id for d in demands
        if not solver.Value(protected[d.production_order_id])
    ]
    _compute_delay_hours(solution, problem, demands)

    log_event(
        "calculation", f"Optimiser[{objective}]",
        f"{status_name}: {solution.suppliers_used} supplier(s), "
        f"INR {solution.total_cost:,} , {len(solution.protected_orders)} order(s) protected",
        incident_id=incident_id,
        data=solution.summary(),
    )
    return solution


def _compute_delay_hours(
    solution: AllocationSolution,
    problem: AllocationProblem,
    demands: list[DemandItem],
) -> None:
    """Work out how long each delayed order must actually wait.

    The solver decides *which* orders give way; this decides *by how much*,
    which is what turns "PROD-914 is delayed" into "PROD-914 slips 32 hours" —
    a costed reschedule the tournament can weigh against buying more units.

    Method: walk the timeline of supply arrivals, consuming it in the order
    production needs it. Protected orders take their share at their original
    start; each delayed order is then served at the first moment enough supply
    has landed to cover it. An order that never gets enough supply within the
    horizon is reported as unservable rather than given a fictional date.
    """
    if not solution.delayed_orders:
        return

    # Supply timeline: what lands, and when.
    arrivals: list[tuple[float, int]] = [(0.0, problem.deployable_stock + solution.safety_stock_used)]
    for option in problem.options:
        allocated = solution.allocations.get(option.supplier_id, 0)
        if allocated > 0:
            arrivals.append((option.arrival_hours, allocated))
    arrivals.sort(key=lambda a: a[0])

    # Protected orders consume first, at their original start times.
    committed = sum(
        d.required_quantity for d in demands
        if d.production_order_id in solution.protected_orders
    )

    # Delayed orders queue behind them, earliest-needed first.
    delayed = [d for d in demands if d.production_order_id in solution.delayed_orders]
    delayed.sort(key=lambda d: d.start_hours)

    running_need = committed
    for demand in delayed:
        running_need += demand.required_quantity
        cumulative_supply = 0
        served_at: float | None = None
        for arrival_time, units in arrivals:
            cumulative_supply += units
            if cumulative_supply >= running_need:
                served_at = arrival_time
                break

        if served_at is None:
            solution.unservable_orders.append(demand.production_order_id)
            continue

        # Material landing before the order was due means the constraint that
        # displaced it was competition for units, not arrival time; the order
        # can run at its original slot once the queue clears.
        solution.delay_hours[demand.production_order_id] = round(
            max(0.0, served_at - demand.material_deadline), 1
        )


def _diagnose_infeasibility(problem: AllocationProblem) -> list[str]:
    """Explain why no allocation exists, in operational rather than solver terms.

    "INFEASIBLE" tells a planner nothing it can act on. Re-checking each
    constraint independently identifies which one is actually binding, so the
    council can relax the right thing — or report honestly that the shortage
    cannot be covered at all.
    """
    violations: list[str] = []

    total_supply = (
        problem.deployable_stock
        + (problem.safety_stock if problem.allow_safety_stock else 0)
        + sum(o.available_quantity for o in problem.options)
    )
    total_demand = sum(d.required_quantity for d in problem.demands)
    if total_supply < total_demand:
        violations.append(
            f"total available supply {total_supply} units cannot meet {total_demand} "
            f"units of demand, even ignoring timing and cost"
        )

    # Cheapest way to buy the shortfall, ignoring MOQ and timing.
    shortfall = max(0, total_demand - problem.deployable_stock)
    if shortfall > 0 and problem.options:
        cheapest = sorted(problem.options, key=lambda o: o.unit_price)
        remaining = shortfall
        minimum_spend = 0
        for option in cheapest:
            if remaining <= 0:
                break
            take = min(remaining, option.available_quantity)
            minimum_spend += take * option.unit_price + option.expedite_fee
            remaining -= take
        if minimum_spend > problem.budget_available:
            violations.append(
                f"covering the shortfall costs at least INR {minimum_spend:,} but only "
                f"INR {problem.budget_available:,} is available"
            )

    # Timing: can anything reach the earliest order in time?
    if problem.demands:
        earliest = min(problem.demands, key=lambda d: d.material_deadline)
        in_time = [o for o in problem.options if o.arrival_hours <= earliest.material_deadline]
        landed = problem.deployable_stock + sum(o.available_quantity for o in in_time)
        if (
            not problem.allow_rescheduling
            and landed < earliest.required_quantity
        ):
            violations.append(
                f"{earliest.production_order_id} needs {earliest.required_quantity} units "
                f"by {earliest.material_deadline:.0f}h but only {landed} can land in time, "
                f"and rescheduling is not permitted"
            )

    if not violations:
        violations.append(
            "constraints are jointly unsatisfiable; no single constraint is "
            "individually binding"
        )
    return violations


def build_problem(
    *,
    quotes: list[Any],
    partial_offer: dict[str, Any] | None,
    affected_orders: list[Any],
    deployable_stock: int,
    safety_stock: int,
    budget_available: float,
    approval_threshold: float,
    allow_safety_stock: bool = True,
    allow_rescheduling: bool = True,
    max_suppliers: int | None = None,
) -> AllocationProblem:
    """Translate the incident's evidence into the solver's problem statement.

    A single place where quotes, a partial offer and the production schedule
    become supply options and demand items, so all four planners genuinely see
    identical inputs.
    """
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    options: list[SupplyOption] = []

    for quote in quotes:
        options.append(SupplyOption(
            supplier_id=quote.supplier_id,
            available_quantity=quote.available_quantity,
            unit_price=int(round(quote.unit_price)),
            expedite_fee=int(round(quote.expedite_fee)),
            arrival_hours=quote.delivery_days * 24.0,
            reliability=quote.reliability_probability,
            minimum_order_quantity=quote.minimum_order_quantity,
        ))

    if partial_offer and partial_offer.get("offered_quantity", 0) > 0:
        pickup = partial_offer.get("pickup_time")
        arrival_hours = 6.0
        if pickup:
            arrival_hours = max(
                1.0, (datetime.fromisoformat(pickup) - now).total_seconds() / 3600
            )
        options.append(SupplyOption(
            supplier_id=f"{partial_offer['supplier_id']}#partial",
            available_quantity=int(partial_offer["offered_quantity"]),
            unit_price=0,  # already paid for on the original purchase order
            expedite_fee=int(partial_offer.get("expedite_fee") or 0),
            arrival_hours=arrival_hours,
            # A hedged offer is far less likely to materialise than a committed
            # one, and the solver must see that difference rather than treating
            # "we may be able to" as supply in hand.
            reliability=0.85 if partial_offer.get("committed") else 0.30,
            is_partial_from_original=True,
        ))

    demands: list[DemandItem] = []
    for order in affected_orders:
        start_hours = max(
            0.0, (order.scheduled_start - now).total_seconds() / 3600
        )
        end_hours = max(
            start_hours + 1.0, (order.scheduled_end - now).total_seconds() / 3600
        )
        demands.append(DemandItem(
            production_order_id=order.production_order_id,
            required_quantity=order.required_quantity,
            priority=order.priority,
            start_hours=start_hours,
            end_hours=end_hours,
            value=int(round(order.value)),
            # Delaying an order costs a fraction of its value: the revenue is
            # deferred and penalties may apply, but it is not lost outright.
            reschedule_cost=int(round(order.value * 0.08)),
        ))

    return AllocationProblem(
        options=options,
        demands=demands,
        deployable_stock=deployable_stock,
        safety_stock=safety_stock,
        budget_available=int(round(budget_available)),
        approval_threshold=int(round(approval_threshold)),
        allow_safety_stock=allow_safety_stock,
        allow_rescheduling=allow_rescheduling,
        max_suppliers=max_suppliers,
    )
