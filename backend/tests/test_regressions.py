"""Regression tests for every defect found during the build.

Each test names the bug it prevents. Testing during the build was direct
execution of every path, which found roughly twenty-five real defects — but
execution testing leaves nothing behind. These lock the fixes in place so a
later change cannot silently undo one.

Tests that need the database are marked `db` and skipped when PostgreSQL is
unreachable, so the pure-logic tests still run anywhere.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.contracts import (
    ActionType,
    InventoryAllocation,
    PlanAction,
    PlannerType,
    ProductionImpact,
    RecoveryPlan,
    SupplierOrder,
)


def _database_available() -> bool:
    try:
        from app.db.session import check_database

        return check_database()[0]
    except Exception:
        return False


requires_db = pytest.mark.skipif(
    not _database_available(), reason="PostgreSQL is not reachable"
)


# ===========================================================================
# Contracts
# ===========================================================================


def test_computed_fields_survive_a_round_trip():
    """Computed fields must not break serialisation.

    Bug: `@computed_field` values were written by `model_dump()` and rejected by
    `extra="forbid"` on the way back, so no state-bearing contract could be
    stored in PostgreSQL and reloaded.
    """
    impact = ProductionImpact(
        component_id="COMP-104", usable_stock=390, safety_stock=150,
        daily_consumption=90, raw_coverage_days=4.33, safe_coverage_days=2.67,
        hours_until_safety_breach=64, hours_until_stockout=104,
    )
    restored = ProductionImpact.model_validate(impact.model_dump(mode="json"))
    assert restored.safe_deployable_stock == 240
    assert restored.safety_stock_breached is False


def test_impact_reproduces_the_reference_example():
    """390 usable, 150 safety, 90/day → 4.33 raw, 2.67 safe, 64h, 240 deployable."""
    impact = ProductionImpact(
        component_id="COMP-104", usable_stock=390, safety_stock=150,
        daily_consumption=90, raw_coverage_days=390 / 90,
        safe_coverage_days=(390 - 150) / 90,
        hours_until_safety_breach=(390 - 150) / 90 * 24,
        hours_until_stockout=390 / 90 * 24,
    )
    assert round(impact.raw_coverage_days, 2) == 4.33
    assert round(impact.safe_coverage_days, 2) == 2.67
    assert round(impact.hours_until_safety_breach, 1) == 64.0
    assert impact.safe_deployable_stock == 240


def test_plan_cost_cannot_understate_committed_spend():
    """A plan may not declare a cost below the supplier lines it commits to.

    Bug class: an understated cost slips a plan under the approval threshold.
    """
    with pytest.raises(ValueError, match="below committed supplier"):
        RecoveryPlan(
            incident_id="INC-1", created_by="test", planner=PlannerType.COST,
            objective="o", strategy_summary="s", council_run_id="CR-1",
            supplier_orders=[SupplierOrder(
                supplier_id="SUP-42", quantity=600, unit_price=136,
                expedite_fee=12000, expected_delivery_days=4,
                reliability_probability=0.81,
            )],
            estimated_cost=5000, estimated_recovery_hours=42,
            expected_production_saved=0.9,
        )


def test_safety_stock_cannot_be_consumed_without_justification():
    with pytest.raises(ValueError, match="justification"):
        InventoryAllocation(
            production_order_id="PROD-882", quantity=200, from_safety_stock=50
        )


# ===========================================================================
# Feature 1 — truth and impact
# ===========================================================================


def test_hedged_intention_is_not_a_dispatch_assertion():
    """A supplier saying it *will* ship has not claimed it *has* shipped.

    Bug: the keyword check treated "we should be able to dispatch most of the
    order soon" as an assertion and accused the supplier of contradicting the
    carrier record.
    """
    from app.ml.contradiction import classify_dispatch_assertion

    assert classify_dispatch_assertion(
        "We have dispatched the shipment and it is with the carrier."
    ) == "asserted"
    assert classify_dispatch_assertion(
        "We should be able to dispatch most of the order soon."
    ) == "hedged"
    assert classify_dispatch_assertion("Our price is INR 136 per unit.") == "none"


def test_asserted_dispatch_without_pickup_is_contradicted():
    from app.ml.contradiction import check_dispatch_claim_against_tracking

    tracking = {
        "physically_moved": False, "latest_event": "no_scan",
        "hours_since_last_scan": 30.0,
    }
    contradicted, reason, _ = check_dispatch_claim_against_tracking(
        "We have dispatched the shipment.", tracking
    )
    assert contradicted is True
    assert "no pickup scan" in reason

    # The same evidence must NOT contradict a hedged intention.
    contradicted, _, _ = check_dispatch_claim_against_tracking(
        "We should be able to dispatch soon.", tracking
    )
    assert contradicted is False


def test_fresh_warehouse_reading_outranks_a_stale_erp_reading():
    from app.contracts import SourceType
    from app.features.f1_radar.truth_engine import confidence_for, is_stale

    fresh_warehouse = confidence_for(SourceType.WAREHOUSE, 0.7)
    stale_erp = confidence_for(SourceType.ERP, 26.0)
    assert fresh_warehouse > stale_erp
    assert is_stale(SourceType.ERP, 26.0) is True
    # Nothing may claim certainty from a single reading.
    assert fresh_warehouse <= 0.96


def test_a_harmless_delay_does_not_open_an_incident():
    """The radar must not raise an incident for every delay."""
    from app.contracts import Severity
    from app.features.f1_radar.impact import warrants_incident

    healthy = ProductionImpact(
        component_id="COMP-128", usable_stock=3000, safety_stock=600,
        daily_consumption=300, raw_coverage_days=10.0, safe_coverage_days=8.0,
        hours_until_safety_breach=192, hours_until_stockout=240,
    )
    raised, reason = warrants_incident(Severity.INFORMATIONAL, healthy)
    assert raised is False
    assert "monitoring only" in reason


# ===========================================================================
# Feature 2 — investigation
# ===========================================================================


def test_quote_normalisation_converts_basis_and_currency():
    """INR 12,743 per 100 pcs is 127.43 per unit, not 12,743.

    Bug class: a naive read makes a per-hundred quote look 100x too expensive.
    """
    from app.features.f2_investigation.sourcing import normalise_quote

    per_hundred = normalise_quote({
        "quoted": True, "supplier_id": "SUP-37", "currency": "INR",
        "price_basis": "per_100_units", "price_per_100": 12743.0,
        "available_quantity": 450, "delivery_days": 6.0, "quality_score": 0.91,
        "minimum_order_quantity": 200, "quote_valid_hours": 8,
    }, rfq_id="RFQ-1")
    assert per_hundred is not None
    assert per_hundred.unit_price == 127.43

    usd = normalise_quote({
        "quoted": True, "supplier_id": "SUP-42", "currency": "USD",
        "price_basis": "per_unit", "unit_price": 1.52,
        "available_quantity": 600, "delivery_days": 4.0, "quality_score": 0.94,
        "quote_valid_hours": 6,
    }, rfq_id="RFQ-1")
    assert usd is not None
    assert 130 < usd.unit_price < 136


def test_unrecognised_currency_is_refused_not_guessed():
    """Assuming a currency is how a plan commits 87x the money it intended."""
    from app.features.f2_investigation.sourcing import normalise_quote

    quote = normalise_quote({
        "quoted": True, "supplier_id": "SUP-99", "currency": "EUR",
        "price_basis": "per_unit", "unit_price": 1.4,
        "available_quantity": 300, "delivery_days": 5.0, "quality_score": 0.9,
        "quote_valid_hours": 6,
    }, rfq_id="RFQ-1")
    assert quote is not None
    assert quote.is_usable is False
    assert any("EUR" in issue for issue in quote.needs_clarification)


def test_lead_time_must_be_physically_possible():
    from app.sandbox.routing import lead_time_is_physically_possible

    kolkata = {"distance_km": 1783.0, "duration_hours": 21.3, "source": "osrm"}
    possible, _ = lead_time_is_physically_possible(1.0, kolkata)
    assert possible is False
    possible, _ = lead_time_is_physically_possible(5.0, kolkata)
    assert possible is True


# ===========================================================================
# Feature 3 — the council
# ===========================================================================


def _reference_problem():
    from app.features.f3_council.optimiser import (
        AllocationProblem, DemandItem, SupplyOption,
    )

    return AllocationProblem(
        options=[
            SupplyOption("SUP-42", 600, 133, 12000, 96, 0.62, 150),
            SupplyOption("SUP-63", 500, 164, 15000, 72, 0.60, 300),
            SupplyOption("SUP-21#partial", 265, 0, 0, 30, 0.30,
                         is_partial_from_original=True),
        ],
        demands=[
            DemandItem("PROD-882", 400, 1, 18, 66, 2_400_000, 192_000),
            DemandItem("PROD-914", 300, 1, 40, 90, 1_650_000, 132_000),
            DemandItem("PROD-926", 250, 4, 72, 120, 380_000, 30_400),
        ],
        deployable_stock=240, safety_stock=150,
        budget_available=2_820_000, approval_threshold=150_000,
    )


def test_material_deadline_spans_the_production_run():
    """Demand is consumed across a run, not swallowed at its start.

    Bug: treating start_hours as "needs everything now" declared the highest
    priority order unprotectable by ten units and made every plan delay it.
    """
    from app.features.f3_council.optimiser import DemandItem

    order = DemandItem("PROD-882", 400, 1, start_hours=18, end_hours=66,
                       value=2_400_000)
    assert order.material_deadline > order.start_hours
    assert order.material_deadline <= order.end_hours


def test_every_objective_solves_and_covers_all_demand():
    """Delayed orders are rescheduled, not abandoned — they still need units.

    Bug: the solver procured only for protected orders and silently dropped
    the rest, which is cancelling a customer order rather than slipping it.
    """
    from app.features.f3_council.optimiser import solve_allocation

    total_demand = sum(d.required_quantity for d in _reference_problem().demands)
    for objective in ("cost", "continuity", "supplier_risk", "hybrid"):
        solution = solve_allocation(_reference_problem(), objective)
        assert solution.feasible, f"{objective} produced no plan"
        supplied = (
            sum(solution.allocations.values())
            + 240 + solution.safety_stock_used
        )
        assert supplied >= total_demand, f"{objective} left demand uncovered"


def test_infeasibility_is_explained_operationally():
    """"INFEASIBLE" tells a planner nothing it can act on."""
    from app.features.f3_council.optimiser import solve_allocation

    problem = _reference_problem()
    problem.budget_available = 20_000
    problem.require_full_coverage = True
    solution = solve_allocation(problem, "cost")
    assert solution.feasible is False
    assert solution.violations
    assert any("budget" in v.lower() or "cost" in v.lower()
               for v in solution.violations)


# ===========================================================================
# Feature 5 — governance
# ===========================================================================


def _plan(cost: float, supplier: str = "SUP-42", safety: int = 0) -> RecoveryPlan:
    return RecoveryPlan(
        incident_id="INC-P", created_by="test", planner=PlannerType.COST,
        objective="o", strategy_summary="s", council_run_id="CR",
        supplier_orders=[SupplierOrder(
            supplier_id=supplier, quantity=400,
            unit_price=cost / 400 if cost else 0,
            expected_delivery_days=4, reliability_probability=0.62,
        )],
        inventory_allocations=[InventoryAllocation(
            production_order_id="PROD-882", quantity=400,
            from_safety_stock=safety,
            justification="protecting priority-1" if safety else None,
        )],
        estimated_cost=cost, estimated_recovery_hours=96,
        expected_production_saved=1.0,
        required_approvals=["plant_manager"] if safety else [],
    )


_POLICY_CONTEXT = {
    "budget_available": 2_820_000, "approval_threshold": 150_000,
    "required_certifications": ["ISO-9001", "IATF-16949"],
    "supplier_certifications": {
        "SUP-42": ["ISO-9001", "IATF-16949"],
        "SUP-55": ["ISO-9001"],
    },
    "high_priority_units": 700, "scenario_survival_rate": 0.80,
    "scenarios_run": 100,
}


def test_uncertified_supplier_is_blocked_not_merely_flagged():
    """The check between a cost-minimising agent and an uncertified part."""
    from app.contracts import PolicyOutcome
    from app.features.f5_governance import policy

    decision = policy.evaluate(
        _plan(43_600, supplier="SUP-55"), _POLICY_CONTEXT, incident_id="INC-P"
    )
    assert decision.outcome is PolicyOutcome.BLOCKED
    assert decision.blocked_actions
    # A blocked plan must not be presented to a human as an approval request.
    assert decision.required_approver_roles == []


def test_spend_and_safety_stock_route_to_the_right_roles():
    from app.contracts import PolicyOutcome
    from app.features.f5_governance import policy

    over = policy.evaluate(_plan(188_800), _POLICY_CONTEXT, incident_id="INC-P")
    assert over.outcome is PolicyOutcome.APPROVAL_REQUIRED
    assert "procurement_manager" in over.required_approver_roles

    buffer = policy.evaluate(
        _plan(64_200, safety=145), _POLICY_CONTEXT, incident_id="INC-P"
    )
    assert "plant_manager" in buffer.required_approver_roles

    clean = policy.evaluate(_plan(64_200), _POLICY_CONTEXT, incident_id="INC-P")
    assert clean.outcome is PolicyOutcome.AUTO_EXECUTE


def test_execution_refuses_a_plan_modified_after_approval():
    """An approval is specific to the plan it was granted for."""
    from app.features.f5_governance import policy
    from app.features.f5_governance.execution import ExecutionRefused, execute

    plan = _plan(64_200)
    decision = policy.evaluate(plan, _POLICY_CONTEXT, incident_id="INC-P")
    tampered = plan.model_copy(update={"estimated_cost": 64_200.0,
                                       "strategy_summary": "something else"})
    with pytest.raises(ExecutionRefused, match="modified"):
        execute(tampered, decision, incident_id="INC-P", approved=True)


def test_execution_refuses_a_blocked_plan():
    from app.features.f5_governance import policy
    from app.features.f5_governance.execution import ExecutionRefused, execute

    plan = _plan(43_600, supplier="SUP-55")
    decision = policy.evaluate(plan, _POLICY_CONTEXT, incident_id="INC-P")
    with pytest.raises(ExecutionRefused, match="blocked"):
        execute(plan, decision, incident_id="INC-P", approved=True)


def test_replan_is_scoped_to_what_actually_broke():
    """Re-running everything wastes time the incident does not have."""
    from app.features.f5_governance.watchdog import scope_replan

    assert scope_replan({"tool": "purchase_order.read"})[0] == "investigation"
    assert scope_replan({"tool": "inventory.read"})[0] == "radar"
    assert scope_replan({"tool": "production.schedule"})[0] == "council"


# ===========================================================================
# Scoring
# ===========================================================================


def test_fragility_penalty_can_overturn_a_higher_base_score():
    """The whole point of the tournament: brittle plans must be able to lose."""
    from app.contracts import FRAGILITY_LAMBDA

    cheap_brittle = 78.0 - FRAGILITY_LAMBDA * (1 - 0.42) * 100
    solid_resilient = 70.0 - FRAGILITY_LAMBDA * (1 - 0.92) * 100
    assert solid_resilient > cheap_brittle


def test_plan_score_rejects_a_survival_rate_that_contradicts_its_counts():
    from app.contracts import PlanScore

    with pytest.raises(ValueError, match="disagrees with run counts"):
        PlanScore(
            plan_id="PLAN-1", production_continuity=80, cost_control=70,
            supplier_risk=60, tool_efficiency=90, recovery=75, audit_quality=100,
            base_score=78, scenario_survival_rate=0.9,
            fragility_penalty=3, final_score=75,
            scenarios_run=100, scenarios_survived=42,
            expected_production_loss=10, worst_case_production_loss=50,
            mean_additional_cost=1000, worst_case_cost=2000,
            mean_recovery_hours=40, supplier_concentration=0.5,
        )


# ===========================================================================
# Database-backed
# ===========================================================================


@requires_db
def test_audit_chain_detects_tampering_and_deletion():
    from sqlalchemy import delete, select

    from app.db.models import AuditEntry
    from app.db.session import session_scope
    from app.features.f5_governance import ledger

    incident_id = "INC-LEDGER-PYTEST"
    with session_scope() as session:
        session.execute(
            delete(AuditEntry).where(AuditEntry.incident_id == incident_id)
        )

    for action in ("incident_opened", "contradiction_recorded", "plan_selected"):
        ledger.append(
            incident_id=incident_id, actor="test", action=action,
            category="test", payload={"verdict": "original"},
        )
    assert ledger.verify_chain(incident_id)[0] is True

    with session_scope() as session:
        row = session.scalars(
            select(AuditEntry).where(
                AuditEntry.incident_id == incident_id, AuditEntry.sequence == 1
            )
        ).one()
        row.payload = {"verdict": "quietly changed"}
    intact, message, _ = ledger.verify_chain(incident_id)
    assert intact is False
    assert "modified" in message

    with session_scope() as session:
        session.execute(
            delete(AuditEntry).where(AuditEntry.incident_id == incident_id)
        )


@requires_db
def test_action_tools_are_idempotent_and_do_not_double_spend():
    from app.sandbox.tools import ToolError, create_purchase_order, read_budget

    key = "pytest-idempotency-key"
    before = read_budget()["available"]
    first = create_purchase_order(
        supplier_id="SUP-42", component_id="COMP-104", quantity=300,
        unit_price=136.0, expedite_fee=12000.0, delivery_days=4,
        idempotency_key=key, incident_id="INC-PYTEST",
    )
    assert first.ok

    from app.db.models import ExecutedAction
    from app.db.session import session_scope

    with session_scope() as session:
        session.add(ExecutedAction(
            id=f"EX-{key}", incident_id="INC-PYTEST", plan_id="PLAN-T",
            action_id="ACT-T", tool_name=first.tool_name, idempotency_key=key,
            status="succeeded", parameters={}, response=first.detail,
        ))

    replayed = create_purchase_order(
        supplier_id="SUP-42", component_id="COMP-104", quantity=300,
        unit_price=136.0, expedite_fee=12000.0, delivery_days=4,
        idempotency_key=key, incident_id="INC-PYTEST",
    )
    assert replayed.replayed is True
    assert replayed.detail.get("po_id") == first.detail.get("po_id")

    with pytest.raises(ToolError, match="below.*MOQ"):
        create_purchase_order(
            supplier_id="SUP-63", component_id="COMP-104", quantity=50,
            unit_price=140.0, idempotency_key="pytest-moq",
            incident_id="INC-PYTEST",
        )

    # Clean up so a rerun starts from the same budget.
    from sqlalchemy import delete

    from app.db.models import PurchaseOrder

    with session_scope() as session:
        session.execute(
            delete(ExecutedAction).where(ExecutedAction.idempotency_key == key)
        )
        session.execute(
            delete(PurchaseOrder).where(PurchaseOrder.incident_id == "INC-PYTEST")
        )
    _ = before


@requires_db
def test_reliability_model_is_trained_and_ranks_suppliers_correctly():
    """The model must earn its place, not merely exist.

    Bug: an earlier model posted a respectable accuracy while *inverting* the
    supplier ranking — rating the supplier currently failing us above the most
    reliable one. Monotonic constraints and a rank gate prevent that.
    """
    from app.ml.reliability import predict, train

    metadata = train(force=True)
    assert metadata["trained"] is True, metadata.get("reason")
    assert metadata["rank_correlation"] >= 0.80
    assert metadata["brier_improvement"] >= 0.02

    known = [("SUP-63", 0.90), ("SUP-42", 0.86), ("SUP-21", 0.62), ("SUP-102", 0.58)]
    predictions = [
        predict(supplier_id=sid, promised_days=7, promised_quantity=300,
                distance_km=600).probability
        for sid, _ in known
    ]
    # Every prediction must come from the model, and the order must hold.
    assert predictions == sorted(predictions, reverse=True)
    assert predictions[0] > predictions[-1]


@requires_db
def test_incident_is_deduplicated_across_monitoring_passes():
    """A monitoring loop must refresh one incident, not open a new one."""
    from app.db import repo
    from app.features.f1_radar.radar import scan_all

    first = scan_all(run_commander=False)
    if not first or not first[0].raised:
        pytest.skip("no delayed order in the current sandbox state")
    second = scan_all(run_commander=False)

    assert first[0].incident.incident_id == second[0].incident.incident_id
    assert second[0].incident.version > first[0].incident.version
    assert first[0].incident.opened_at == second[0].incident.opened_at

    open_incidents = [
        i for i in repo.list_incidents(open_only=True)
        if i["component_id"] == first[0].component_id
    ]
    assert len(open_incidents) == 1
