"""Plan Compiler, Feasibility Validator and Council Chair — Feature 3, sub-features 5-6.

Three jobs that turn four solver outputs into a comparable, trustworthy set of
plans:

**Compile.** An `AllocationSolution` is numbers; a `RecoveryPlan` is something
executable. The compiler turns allocations into ordered tool calls, delays into
production changes, and each plan's dependencies into the watched assumptions
Feature 5 will monitor after execution.

**Validate.** Deterministic checks that an LLM cannot argue with. The
specification lists them explicitly — allocation within stock, quantity within
supplier availability, minimum order quantities, certification, cost
arithmetic, safety stock not silently consumed, every action mapping to a real
tool, approvals declared. A plan that fails any of them never reaches the
tournament.

**Chair.** Fan the frozen snapshot out to four isolated planners, collect what
survives, and hand the set on. The Chair coordinates; it explicitly does not
choose a winner. Selecting before simulation is the exact failure the Plan
Tournament exists to prevent.
"""

from __future__ import annotations

import concurrent.futures
from datetime import UTC, datetime, timedelta
from typing import Any

from app.contracts import (
    ActionType,
    CouncilResult,
    FeasibilityCertificate,
    InventoryAllocation,
    PlanAction,
    PlannerType,
    ProductionChange,
    RecoveryPlan,
    SupplierOrder,
    WatchedAssumptionSpec,
    new_id,
)
from app.db import repo
from app.db.models import PlanRecord
from app.db.session import session_scope
from app.features.f3_council.optimiser import AllocationProblem, AllocationSolution
from app.features.f3_council.planners import StrategyChoice, run_planner
from app.features.f5_governance import ledger
from app.logging_setup import log_event, timed
from app.sandbox.tools import is_valid_tool

# Plans are compared on cost, so a tolerance is needed for rounding between the
# solver's integer rupees and the contract's floats.
COST_TOLERANCE = 1.0


def compile_plan(
    planner: PlannerType,
    choice: StrategyChoice,
    solution: AllocationSolution,
    problem: AllocationProblem,
    snapshot: dict[str, Any],
    *,
    incident_id: str,
    council_run_id: str,
) -> RecoveryPlan:
    """Turn one solver result into an executable, contract-shaped plan.

    Actions are sequenced by urgency rather than by supplier: a partial
    shipment collectable today is sequence 0 because it is the only supply that
    can reach the earliest production order, whereas a four-day order can be
    placed alongside it in parallel.
    """
    options_by_id = {o.supplier_id: o for o in problem.options}
    demands_by_id = {d.production_order_id: d for d in problem.demands}

    actions: list[PlanAction] = []
    supplier_orders: list[SupplierOrder] = []
    production_changes: list[ProductionChange] = []
    inventory_allocations: list[InventoryAllocation] = []
    watched: list[WatchedAssumptionSpec] = []
    fallbacks: list[PlanAction] = []
    approvals: list[str] = []
    dependencies: list[str] = []

    sequence = 0

    # --- the original order is always marked delayed first -------------------
    if snapshot.get("triggering_po_id"):
        actions.append(PlanAction(
            action_type=ActionType.MARK_PO_DELAYED,
            tool_name="erp.mark_po_delayed",
            description=f"Record the confirmed delay against {snapshot['triggering_po_id']}",
            parameters={
                "po_id": str(snapshot["triggering_po_id"]),
                "revised_delivery_iso": (
                    datetime.now(UTC) + timedelta(days=7)
                ).isoformat(),
            },
            sequence=sequence,
            reversible=True,
        ))
        sequence += 1

    # --- supply actions -------------------------------------------------------
    for supplier_id, quantity in sorted(
        solution.allocations.items(),
        key=lambda kv: options_by_id[kv[0]].arrival_hours,
    ):
        option = options_by_id[supplier_id]

        if option.is_partial_from_original:
            real_supplier = supplier_id.split("#")[0]
            actions.append(PlanAction(
                action_type=ActionType.REQUEST_PARTIAL_SHIPMENT,
                tool_name="supplier.request_partial",
                description=(
                    f"Collect {quantity} units as a partial shipment from "
                    f"{real_supplier} against {snapshot.get('triggering_po_id')}"
                ),
                parameters={
                    "supplier_id": real_supplier,
                    "po_id": str(snapshot.get("triggering_po_id") or ""),
                    "requested_quantity": quantity,
                },
                sequence=sequence,
                # Collection is arranged, not purchased — nothing is spent that
                # cannot be unwound if the supplier fails to load.
                reversible=True,
                estimated_cost=float(option.expedite_fee),
            ))
            supplier_orders.append(SupplierOrder(
                supplier_id=real_supplier,
                quantity=quantity,
                unit_price=0.0,
                expedite_fee=float(option.expedite_fee),
                expected_delivery_days=option.arrival_hours / 24.0,
                reliability_probability=option.reliability,
                is_partial_from_original=True,
            ))
            watched.append(WatchedAssumptionSpec(
                claim=(
                    f"{real_supplier} releases {quantity} units for collection "
                    f"within {option.arrival_hours:.0f} hours"
                ),
                verification_tool="tracking.read",
                deadline_hours=max(2.0, option.arrival_hours),
                failure_action="reopen_plan_tournament",
                criticality="high",
            ))
            dependencies.append(
                f"{real_supplier} physically releases {quantity} units as promised"
            )
        else:
            quote = next(
                (q for q in snapshot.get("quotes", []) if q["supplier_id"] == supplier_id),
                None,
            )
            line_cost = quantity * option.unit_price + option.expedite_fee
            actions.append(PlanAction(
                action_type=ActionType.PLACE_PURCHASE_ORDER,
                tool_name="erp.create_purchase_order",
                description=(
                    f"Place an emergency order for {quantity} units with {supplier_id} "
                    f"at INR {option.unit_price:,}/unit, arriving in "
                    f"{option.arrival_hours / 24:.0f} days"
                ),
                parameters={
                    "supplier_id": supplier_id,
                    "component_id": str(snapshot["component_id"]),
                    "quantity": quantity,
                    "unit_price": float(option.unit_price),
                    "expedite_fee": float(option.expedite_fee),
                    "delivery_days": option.arrival_hours / 24.0,
                },
                sequence=sequence,
                # Emergency procurement is committed spend.
                reversible=False,
                estimated_cost=float(line_cost),
            ))
            supplier_orders.append(SupplierOrder(
                supplier_id=supplier_id,
                quote_id=quote["quote_id"] if quote else None,
                quantity=quantity,
                unit_price=float(option.unit_price),
                expedite_fee=float(option.expedite_fee),
                expected_delivery_days=option.arrival_hours / 24.0,
                reliability_probability=option.reliability,
            ))
            watched.append(WatchedAssumptionSpec(
                claim=(
                    f"{supplier_id} delivers {quantity} units within "
                    f"{option.arrival_hours / 24:.0f} days"
                ),
                verification_tool="purchase_order.read",
                deadline_hours=option.arrival_hours,
                failure_action="reopen_plan_tournament",
                criticality="high" if quantity > 200 else "medium",
            ))
            dependencies.append(
                f"{supplier_id} delivers {quantity} units in "
                f"{option.arrival_hours / 24:.0f} days"
            )
            if quote:
                watched.append(WatchedAssumptionSpec(
                    claim=f"{supplier_id}'s quote remains valid until the order is placed",
                    verification_tool="supplier.messages",
                    deadline_hours=max(1.0, float(quote.get("quote_expiry_hours", 4))),
                    failure_action="reopen_plan_tournament",
                    criticality="medium",
                ))
        sequence += 1

    # --- inventory allocation ------------------------------------------------
    # Only stock that exists *now* can be allocated now. An earlier version
    # allocated each protected order's full requirement from current stock,
    # which produced plans committing 950 units against 390 on hand — the ERP
    # rejected the first allocation at execution time and the Transaction
    # Monitor correctly halted the run. The balance of each order is covered by
    # inbound supply and is allocated when it lands, not promised in advance.
    protected = [demands_by_id[o] for o in solution.protected_orders if o in demands_by_id]
    safety_remaining = solution.safety_stock_used
    stock_remaining = problem.deployable_stock + solution.safety_stock_used

    for demand in sorted(protected, key=lambda d: d.start_hours):
        allocatable = min(stock_remaining, demand.required_quantity)
        if allocatable <= 0:
            # Everything this order needs arrives from suppliers; there is no
            # allocation action to take today.
            continue
        stock_remaining -= allocatable

        from_safety = 0
        if safety_remaining > 0:
            from_safety = min(safety_remaining, allocatable)
            safety_remaining -= from_safety

        inventory_allocations.append(InventoryAllocation(
            production_order_id=demand.production_order_id,
            quantity=allocatable,
            from_safety_stock=from_safety,
            justification=(
                f"Protecting priority-{demand.priority} order "
                f"{demand.production_order_id} worth INR {demand.value:,} against a "
                f"confirmed supplier failure; buffer to be restored when the "
                f"delayed order arrives"
                if from_safety else None
            ),
        ))
        actions.append(PlanAction(
            action_type=(
                ActionType.CONSUME_SAFETY_STOCK if from_safety
                else ActionType.ALLOCATE_INVENTORY
            ),
            tool_name="erp.allocate_inventory",
            description=(
                f"Allocate {allocatable} units of existing stock to "
                f"{demand.production_order_id}"
                + (f" ({demand.required_quantity - allocatable} more to follow from "
                   f"inbound supply)" if allocatable < demand.required_quantity else "")
                + (f", including {from_safety} from the safety buffer" if from_safety else "")
            ),
            parameters={
                "production_order_id": demand.production_order_id,
                "quantity": allocatable,
                "from_safety_stock": from_safety,
                "justification": (
                    f"Protecting priority-{demand.priority} production"
                    if from_safety else ""
                ),
            },
            sequence=sequence,
            reversible=True,
        ))
        sequence += 1

    if solution.safety_stock_used > 0:
        approvals.append("plant_manager")

    # --- production changes ---------------------------------------------------
    for order_id, delay in solution.delay_hours.items():
        demand = demands_by_id.get(order_id)
        if demand is None or delay <= 0:
            continue
        production_changes.append(ProductionChange(
            production_order_id=order_id,
            change_type="delay",
            delay_hours=delay,
            reason=(
                f"Supply cannot reach {order_id} before its scheduled start; "
                f"rescheduling by {delay:.0f}h to when material actually lands"
            ),
            revenue_impact=float(demand.reschedule_cost),
        ))
        actions.append(PlanAction(
            action_type=ActionType.RESCHEDULE_PRODUCTION,
            tool_name="production.reschedule",
            description=f"Delay {order_id} by {delay:.0f} hours",
            parameters={
                "production_order_id": order_id,
                "delay_hours": delay,
                "reason": "component supply timing",
            },
            sequence=sequence,
            reversible=True,
        ))
        sequence += 1

    # --- approvals and fallbacks ---------------------------------------------
    if solution.total_cost > problem.approval_threshold:
        approvals.append("procurement_manager")

    if solution.suppliers_used == 1 and supplier_orders:
        # A single-source plan has no natural fallback, so one is written in.
        fallbacks.append(PlanAction(
            action_type=ActionType.SEND_SUPPLIER_MESSAGE,
            tool_name="supplier.send_message",
            description=(
                "If the sole supplier fails, immediately request emergency "
                "availability from the next qualified alternate"
            ),
            parameters={"supplier_id": "", "body": "Emergency availability check"},
            sequence=0,
        ))

    total_units = (
        sum(solution.allocations.values())
        + problem.deployable_stock
        + solution.safety_stock_used
    )
    total_demand = sum(d.required_quantity for d in problem.demands)
    expected_saved = 0.0
    if total_demand > 0:
        protected_units = sum(d.required_quantity for d in protected)
        expected_saved = min(1.0, protected_units / total_demand)

    plan = RecoveryPlan(
        incident_id=incident_id,
        created_by=f"{planner.value}_planner",
        planner=planner,
        objective=choice.strategy_summary,
        strategy_summary=choice.strategy_summary,
        council_run_id=council_run_id,
        actions=actions,
        supplier_orders=supplier_orders,
        production_changes=production_changes,
        inventory_allocations=inventory_allocations,
        estimated_cost=float(solution.total_cost),
        estimated_recovery_hours=solution.max_arrival_hours,
        expected_production_saved=round(expected_saved, 4),
        required_approvals=sorted(set(approvals)),
        hard_dependencies=dependencies,
        watched_assumptions=watched,
        fallback_actions=fallbacks,
        reasoning=choice.reasoning,
    )
    return plan


def validate_plan(
    plan: RecoveryPlan,
    problem: AllocationProblem,
    solution: AllocationSolution,
    snapshot: dict[str, Any],
) -> FeasibilityCertificate:
    """Prove a plan's numbers hold, or reject it with the specific violations.

    These are the checks the specification enumerates, and none of them is
    negotiable by an agent. A plan failing any of them is not a worse plan; it
    is not a plan, because executing it would fail partway through and leave
    the incident in a state nobody chose.
    """
    checks: list[str] = []
    violations: list[str] = []

    if not solution.feasible:
        return FeasibilityCertificate(
            feasible=False,
            solver_status=solution.status,
            violations=solution.violations or ["solver found no feasible allocation"],
            solve_ms=solution.solve_ms,
        )

    options_by_id = {o.supplier_id.split("#")[0]: o for o in problem.options}

    # 1. Supplier quantity within availability, and minimum order quantities met.
    for order in plan.supplier_orders:
        option = options_by_id.get(order.supplier_id)
        if option is None:
            violations.append(
                f"{order.supplier_id} is not among the quoted supply options"
            )
            continue
        if order.quantity > option.available_quantity:
            violations.append(
                f"{order.supplier_id}: ordering {order.quantity} units exceeds the "
                f"{option.available_quantity} available"
            )
        if 0 < order.quantity < option.minimum_order_quantity:
            violations.append(
                f"{order.supplier_id}: {order.quantity} units is below the "
                f"minimum order quantity of {option.minimum_order_quantity}"
            )
    checks.append("supplier quantities within availability and minimum order sizes")

    # 2. Certification. The two cheapest suppliers in this catalogue lack
    #    IATF-16949, so this is the check standing between a cost-minimising
    #    plan and an uncertified part reaching a production line.
    required = set(snapshot.get("required_certifications") or [])
    quotes_by_supplier = {
        q["supplier_id"]: q for q in snapshot.get("quotes", [])
    }
    for order in plan.supplier_orders:
        if order.is_partial_from_original:
            continue
        quote = quotes_by_supplier.get(order.supplier_id)
        held = set(quote.get("certifications", [])) if quote else set()
        missing = required - held
        if missing:
            violations.append(
                f"{order.supplier_id} lacks required certification: "
                f"{', '.join(sorted(missing))}"
            )
    checks.append("all sourced suppliers hold the required certifications")

    # 3. Inventory allocation within what actually exists.
    allocated_total = sum(a.quantity for a in plan.inventory_allocations)
    available_total = (
        problem.deployable_stock
        + solution.safety_stock_used
        + sum(solution.allocations.values())
    )
    if allocated_total > available_total:
        violations.append(
            f"allocating {allocated_total} units against {available_total} available"
        )
    checks.append("inventory allocation within available stock plus inbound supply")

    # 4. Safety stock never consumed silently.
    for allocation in plan.inventory_allocations:
        if allocation.from_safety_stock > 0 and not allocation.justification:
            violations.append(
                f"{allocation.production_order_id}: safety stock consumed without "
                f"written justification"
            )
    safety_declared = sum(a.from_safety_stock for a in plan.inventory_allocations)
    if safety_declared != solution.safety_stock_used:
        violations.append(
            f"plan declares {safety_declared} units of safety stock but the "
            f"allocation uses {solution.safety_stock_used}"
        )
    if solution.safety_stock_used > problem.safety_stock:
        violations.append(
            f"consuming {solution.safety_stock_used} units exceeds the "
            f"{problem.safety_stock}-unit buffer"
        )
    checks.append("safety-stock use is justified, declared and within the buffer")

    # 5. Cost arithmetic agrees with the committed lines.
    line_total = sum(o.line_cost for o in plan.supplier_orders)
    if abs(line_total - plan.estimated_cost) > max(COST_TOLERANCE, line_total * 0.02):
        violations.append(
            f"declared cost INR {plan.estimated_cost:,.0f} does not match committed "
            f"supplier lines totalling INR {line_total:,.0f}"
        )
    if plan.estimated_cost > problem.budget_available:
        violations.append(
            f"plan costs INR {plan.estimated_cost:,.0f} against INR "
            f"{problem.budget_available:,.0f} available"
        )
    checks.append("cost arithmetic matches committed lines and fits the budget")

    # 6. Every action maps to a tool that actually exists.
    for action in [*plan.actions, *plan.fallback_actions]:
        if not is_valid_tool(action.tool_name):
            violations.append(
                f"action '{action.description[:40]}' names unknown tool "
                f"'{action.tool_name}'"
            )
    checks.append("every action maps to a registered execution tool")

    # 7. Approval requirements declared rather than discovered at execution.
    if plan.estimated_cost > problem.approval_threshold:
        if "procurement_manager" not in plan.required_approvals:
            violations.append(
                f"plan spends INR {plan.estimated_cost:,.0f}, above the INR "
                f"{problem.approval_threshold:,.0f} threshold, but does not declare "
                f"procurement-manager approval"
            )
    if plan.uses_safety_stock and "plant_manager" not in plan.required_approvals:
        violations.append(
            "plan consumes safety stock but does not declare plant-manager approval"
        )
    checks.append("approval requirements declared up front")

    # 8. No production order double-booked between protection and delay.
    protected_ids = {a.production_order_id for a in plan.inventory_allocations}
    delayed_ids = {c.production_order_id for c in plan.production_changes}
    overlap = protected_ids & delayed_ids
    if overlap:
        violations.append(
            f"production orders both protected and delayed: {', '.join(sorted(overlap))}"
        )
    checks.append("no production order is both protected and delayed")

    return FeasibilityCertificate(
        feasible=not violations,
        solver_status=solution.status,
        checks_passed=checks if not violations else [],
        violations=violations,
        solve_ms=solution.solve_ms,
    )


def _persist_plan(plan: RecoveryPlan) -> None:
    """Store a plan as an immutable version.

    A council re-run creates a new version rather than overwriting, so a
    decision can always be traced to the exact plan that was in front of it.
    """
    with session_scope() as session:
        existing = session.query(PlanRecord).filter(
            PlanRecord.incident_id == plan.incident_id,
            PlanRecord.council_run_id == plan.council_run_id,
            PlanRecord.planner == plan.planner.value,
        ).count()
        session.add(PlanRecord(
            id=plan.plan_id,
            incident_id=plan.incident_id,
            council_run_id=plan.council_run_id,
            planner=plan.planner.value,
            version=existing + 1,
            estimated_cost=plan.estimated_cost,
            expected_production_saved=plan.expected_production_saved,
            feasible=plan.is_executable,
            rejected=plan.rejected,
            rejection_reason=plan.rejection_reason,
            plan_hash=plan.content_hash(),
            payload=plan.model_dump(mode="json"),
        ))


def build_snapshot(investigation: Any) -> tuple[dict[str, Any], AllocationProblem]:
    """Freeze Feature 2's findings into the immutable inputs all planners share.

    Called once. Every planner then reads the same dictionary and the same
    problem object, which is what makes their disagreement meaningful — four
    planners reasoning over four slightly different pictures would produce
    plans that cannot be compared.
    """
    from app.features.f3_council.optimiser import build_problem

    incident = investigation.incident
    impact = incident.impact
    quotes = list(investigation.quotes.usable_quotes) if investigation.quotes else []

    now = datetime.now(UTC)
    orders = [
        {
            "production_order_id": o.production_order_id,
            "required_quantity": o.required_quantity,
            "priority": o.priority,
            "start_hours": max(0.0, (o.scheduled_start - now).total_seconds() / 3600),
            "value": o.value,
        }
        for o in impact.affected_orders
    ]

    from app.sandbox.tools import read_inventory

    component = read_inventory(incident.component_id, incident_id=incident.incident_id)

    snapshot: dict[str, Any] = {
        "incident_id": incident.incident_id,
        "component_id": incident.component_id,
        "triggering_po_id": incident.triggering_po_id,
        "original_supplier_id": incident.original_supplier_id,
        "usable_stock": impact.usable_stock,
        "safety_stock": impact.safety_stock,
        "deployable_stock": impact.safe_deployable_stock,
        "daily_consumption": impact.daily_consumption,
        "hours_until_breach": impact.hours_until_safety_breach,
        "shortage_quantity": impact.shortage_quantity,
        "budget_available": incident.budget_remaining,
        "approval_threshold": incident.approval_threshold,
        "required_certifications": component["required_certifications"],
        "findings": incident.confirmed_facts + incident.contradictions,
        "orders": orders,
        "quotes": [
            {
                "quote_id": q.quote_id,
                "supplier_id": q.supplier_id,
                "available_quantity": q.available_quantity,
                "unit_price": q.unit_price,
                "expedite_fee": q.expedite_fee,
                "delivery_days": q.delivery_days,
                "reliability_probability": q.reliability_probability,
                "minimum_order_quantity": q.minimum_order_quantity,
                "quality_score": q.quality_score,
                "certifications": q.certifications,
                "quote_expiry_hours": q.quote_expiry_hours,
            }
            for q in quotes
        ],
        "partial_offer": (
            {
                "supplier_id": investigation.partial_offer["supplier_id"],
                "offered_quantity": investigation.partial_offer["offered_quantity"],
                "committed": investigation.partial_offer["committed"],
                "pickup_time": investigation.partial_offer.get("pickup_time"),
                "expedite_fee": investigation.partial_offer.get("expedite_fee", 0),
            }
            if investigation.partial_offer else None
        ),
    }

    problem = build_problem(
        quotes=quotes,
        partial_offer=snapshot["partial_offer"],
        affected_orders=impact.affected_orders,
        deployable_stock=impact.safe_deployable_stock,
        safety_stock=impact.safety_stock,
        budget_available=incident.budget_remaining,
        approval_threshold=incident.approval_threshold,
    )
    return snapshot, problem


def convene(investigation: Any) -> CouncilResult:
    """Run the whole council from a completed investigation."""
    snapshot, problem = build_snapshot(investigation)
    return run_council(
        snapshot, problem, incident_id=investigation.incident.incident_id
    )


def run_council(
    snapshot: dict[str, Any],
    problem: AllocationProblem,
    *,
    incident_id: str,
) -> CouncilResult:
    """Fan the frozen snapshot out to all four planners and collect what survives.

    The planners run concurrently against an identical, immutable snapshot.
    Concurrency here is not only for speed: it guarantees no planner can see
    another's output, which is what keeps the four strategies genuinely
    independent rather than four variations on whichever ran first.
    """
    council_run_id = new_id("CR")
    snapshot_hash = repo.load_incident(incident_id).content_hash() if repo.load_incident(incident_id) else ""

    log_event(
        "plan", "CouncilChair",
        f"convening council {council_run_id} — four planners, one frozen snapshot",
        incident_id=incident_id,
        data={
            "shortage": snapshot.get("shortage_quantity"),
            "quotes": len(snapshot.get("quotes", [])),
            "orders": len(snapshot.get("orders", [])),
        },
    )

    plans: list[RecoveryPlan] = []

    with timed("plan", "CouncilChair", "four planners deliberating in parallel",
               incident_id=incident_id):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futures = {
                pool.submit(
                    run_planner, planner, snapshot, problem, incident_id=incident_id
                ): planner
                for planner in PlannerType
            }
            results: dict[PlannerType, tuple[StrategyChoice, AllocationSolution]] = {}
            for future in concurrent.futures.as_completed(futures):
                planner = futures[future]
                try:
                    results[planner] = future.result()
                except Exception as exc:
                    log_event(
                        "error", f"{planner.value}_planner",
                        f"planner failed: {exc}",
                        incident_id=incident_id, level="error",
                    )

    for planner in PlannerType:
        if planner not in results:
            continue
        choice, solution = results[planner]
        plan = compile_plan(
            planner, choice, solution, problem, snapshot,
            incident_id=incident_id, council_run_id=council_run_id,
        )
        certificate = validate_plan(plan, problem, solution, snapshot)
        plan = plan.model_copy(update={
            "feasibility": certificate,
            "rejected": not certificate.feasible,
            "rejection_reason": (
                "; ".join(certificate.violations) if not certificate.feasible else None
            ),
        })
        plans.append(plan)
        _persist_plan(plan)

        if certificate.feasible:
            log_event(
                "plan", "FeasibilityValidator",
                f"{planner.value} plan CERTIFIED: INR {plan.estimated_cost:,.0f}, "
                f"{len(certificate.checks_passed)} checks passed",
                incident_id=incident_id,
                data={
                    "plan_id": plan.plan_id,
                    "suppliers": len(plan.supplier_orders),
                    "concentration": plan.supplier_concentration,
                    "approvals": plan.required_approvals,
                },
            )
        else:
            log_event(
                "plan", "FeasibilityValidator",
                f"{planner.value} plan REJECTED",
                incident_id=incident_id,
                data={"violations": certificate.violations}, level="warning",
            )

        ledger.append(
            incident_id=incident_id,
            actor="CouncilChair",
            action="plan_compiled",
            category="planning",
            payload={
                "planner": planner.value,
                "plan_id": plan.plan_id,
                "strategy": plan.strategy_summary,
                "cost": plan.estimated_cost,
                "suppliers": [o.supplier_id for o in plan.supplier_orders],
                "feasible": certificate.feasible,
                "violations": certificate.violations,
                "approvals": plan.required_approvals,
            },
            output_hash=plan.content_hash(),
        )

    result = CouncilResult(
        incident_id=incident_id,
        created_by="CouncilChair",
        council_run_id=council_run_id,
        plans=plans,
        snapshot_hash=snapshot_hash,
        constraints_applied=[
            f"budget INR {problem.budget_available:,}",
            f"approval threshold INR {problem.approval_threshold:,}",
            f"safety buffer {problem.safety_stock} units",
            f"{len(problem.options)} supply options",
        ],
    )

    valid = result.valid_plans
    log_event(
        "plan", "CouncilChair",
        f"council complete: {len(valid)} of {len(plans)} plans certified feasible",
        incident_id=incident_id,
        data={
            "certified": [
                {
                    "planner": p.planner.value,
                    "cost": p.estimated_cost,
                    "suppliers": len(p.supplier_orders),
                    "approvals": p.required_approvals,
                }
                for p in valid
            ],
            "rejected": [
                {"planner": p.planner.value, "reason": p.rejection_reason}
                for p in plans if p.rejected
            ],
        },
    )
    return result
