"""Plan Tournament orchestrator — Feature 4.

Runs the documented sequence end to end:

    receive valid plans -> extract assumptions -> generate adversarial events
    -> validate scenario relevance -> clone state -> run every plan through
    every scenario -> aggregate outcomes -> apply official weights
    -> add the fragility penalty -> select the strongest plan

Two invariants hold throughout, and both exist to make the result mean
something:

* **One frozen scenario set for every plan.** Survival rates are only
  comparable if the plans faced the same futures.
* **No selection before simulation.** The Council Chair deliberately did not
  pick a winner, and nothing here ranks plans until the twin has run.
"""

from __future__ import annotations

import time
from typing import Any

from app.contracts import (
    Assumption,
    CouncilResult,
    IncidentStatus,
    RecoveryPlan,
    TournamentResult,
)
from app.db import repo
from app.db.models import SimulationRun, TournamentRecord
from app.db.session import session_scope
from app.features.f4_tournament.assumptions import mine_assumptions
from app.features.f4_tournament.redteam import generate_scenario_set
from app.features.f4_tournament.scoring import explain, judge, score_plans
from app.features.f4_tournament.twin import build_twin_state, run_matrix
from app.features.f5_governance import ledger
from app.logging_setup import log_event, timed

# How far ahead the twin simulates. Ten days covers every quoted lead time in
# the catalogue plus room for a scenario to add delay on top.
HORIZON_HOURS = 240.0

# Repeats per plan-scenario pairing. Supplier reliability is a real random
# draw, so one trial measures luck and several measure the plan.
TRIALS_PER_PAIR = 3


def _persist(
    result: TournamentResult, outcomes: list[Any], *, seed: int
) -> None:
    """Store the tournament and every simulation run.

    Individual runs are kept, not just the aggregate: a survival rate nobody
    can drill into is an assertion, and the Simulation Replay screen needs the
    per-run event logs.
    """
    with session_scope() as session:
        session.add(TournamentRecord(
            id=result.tournament_id,
            incident_id=result.incident_id,
            council_run_id=result.council_run_id,
            scenario_set_id=result.scenario_set_id,
            seed=seed,
            selected_plan_id=result.selected_plan_id,
            total_runs=result.total_runs,
            duration_ms=result.duration_ms,
            payload=result.model_dump(mode="json"),
        ))
        # The parent row must exist before its children. SQLAlchemy batches
        # inserts and will otherwise emit the run rows first, violating the
        # foreign key.
        session.flush()

        # Only the first trial of each pairing is stored individually; storing
        # every repeat would triple the row count for no extra insight, since
        # the aggregate already carries the variance.
        stored: set[tuple[str, str]] = set()
        for outcome in outcomes:
            key = (outcome.plan_id, outcome.scenario_id)
            if key in stored:
                continue
            stored.add(key)
            session.add(SimulationRun(
                id=outcome.run_id,
                tournament_id=result.tournament_id,
                plan_id=outcome.plan_id,
                scenario_id=outcome.scenario_id,
                seed=outcome.seed,
                survived=outcome.survived,
                payload=outcome.model_dump(mode="json"),
            ))


def run_tournament(
    council: CouncilResult,
    snapshot: dict[str, Any],
    problem: Any,
    *,
    incident_id: str,
    tool_calls_used: int = 0,
    tool_budget: int = 25,
    seed: int = 20260822,
    use_model: bool = True,
) -> TournamentResult:
    """Attack, simulate, score and select. The heart of the product.

    Args:
        council: the certified plans from Feature 3.
        snapshot: the frozen incident inputs those plans were built from.
        problem: the allocation problem, supplying demand timing to the twin.
        incident_id: for the live log and the ledger.
        tool_calls_used: investigation spend, feeding the tool-efficiency score.
        tool_budget: the incident's allowance.
        seed: makes the entire tournament reproducible.
        use_model: set False for a fully deterministic run.

    Returns:
        A `TournamentResult` with scores, outcomes, the winner and the reason.
    """
    started = time.perf_counter()
    plans: list[RecoveryPlan] = council.valid_plans

    if not plans:
        log_event(
            "simulation", "SimulationController",
            "no feasible plans to test — tournament cannot run",
            incident_id=incident_id, level="error",
        )
        return TournamentResult(
            incident_id=incident_id, created_by="SimulationController",
            council_run_id=council.council_run_id, scenario_set_id="none",
            selection_reason="no plan passed feasibility validation",
        )

    # --- 1. assumptions -------------------------------------------------------
    assumptions: list[Assumption] = []
    with timed("simulation", "AssumptionMiner",
               f"extracting assumptions from {len(plans)} plans",
               incident_id=incident_id):
        for plan in plans:
            assumptions.extend(
                mine_assumptions(plan, incident_id=incident_id, use_model=use_model)
            )

    # --- 2 and 3. adversarial scenarios, validated ---------------------------
    scenario_set = generate_scenario_set(
        plans, assumptions,
        incident_id=incident_id, horizon_hours=HORIZON_HOURS,
        seed=seed, use_model=use_model,
    )

    ledger.append(
        incident_id=incident_id, actor="RedTeamAgent",
        action="scenario_set_frozen", category="tournament",
        payload={
            "scenario_set_id": scenario_set.scenario_set_id,
            "accepted": len(scenario_set.scenarios),
            "rejected": len(scenario_set.rejected_scenarios),
            "types": sorted({s.scenario_type.value for s in scenario_set.scenarios}),
            "seed": seed,
        },
    )

    # --- 4 and 5. clone state and run the matrix -----------------------------
    with timed("simulation", "SimulationController",
               f"{len(plans)} plans x {len(scenario_set.scenarios)} scenarios "
               f"x {TRIALS_PER_PAIR} trials",
               incident_id=incident_id):
        outcomes = run_matrix(
            plans, scenario_set, snapshot, problem,
            incident_id=incident_id, trials_per_pair=TRIALS_PER_PAIR,
        )

    # --- 6. score and judge ---------------------------------------------------
    scores = score_plans(
        plans, outcomes, incident_id=incident_id,
        tool_calls_used=tool_calls_used, tool_budget=tool_budget,
    )
    selected_id, reason, runner_up_id = judge(
        plans, scores, incident_id=incident_id,
        approval_threshold=float(problem.approval_threshold),
    )
    narrative = explain(
        plans, scores, selected_id, reason, incident_id=incident_id
    )

    result = TournamentResult(
        incident_id=incident_id,
        created_by="JudgeAgent",
        council_run_id=council.council_run_id,
        scenario_set_id=scenario_set.scenario_set_id,
        assumptions=assumptions,
        scores=scores,
        outcomes=outcomes,
        selected_plan_id=selected_id,
        selection_reason=reason,
        runner_up_plan_id=runner_up_id,
        explanation=narrative,
        total_runs=len(outcomes),
        duration_ms=(time.perf_counter() - started) * 1000,
    )

    _persist(result, outcomes, seed=seed)

    by_id = {p.plan_id: p for p in plans}
    ledger.append(
        incident_id=incident_id, actor="JudgeAgent",
        action="plan_selected", category="tournament",
        payload={
            "tournament_id": result.tournament_id,
            "selected_plan_id": selected_id,
            "selected_planner": (
                by_id[selected_id].planner.value if selected_id in by_id else None
            ),
            "reason": reason,
            "ranking": [
                {
                    "planner": by_id[s.plan_id].planner.value,
                    "base": s.base_score,
                    "survival": s.scenario_survival_rate,
                    "penalty": s.fragility_penalty,
                    "final": s.final_score,
                }
                for s in sorted(scores, key=lambda s: -s.final_score)
            ],
            "weights": dict(scores[0].weights_used) if scores else {},
            "total_runs": len(outcomes),
        },
        output_hash=result.content_hash(),
    )

    # Move the incident forward: a selected plan is awaiting either approval or
    # execution, and the status must say which.
    incident = repo.load_incident(incident_id)
    if incident is not None and selected_id:
        selected = by_id.get(selected_id)
        repo.save_incident(incident.model_copy(update={
            "status": (
                IncidentStatus.AWAITING_APPROVAL
                if selected and selected.required_approvals
                else IncidentStatus.EXECUTING
            ),
            "decisions_made": [
                *incident.decisions_made,
                f"Selected the {selected.planner.value} plan: {reason[:120]}"
                if selected else "",
            ],
        }))

    winner = by_id.get(selected_id) if selected_id else None
    log_event(
        "simulation", "JudgeAgent",
        f"TOURNAMENT COMPLETE — {winner.planner.value if winner else 'no'} plan selected",
        incident_id=incident_id,
        data={
            "runs": len(outcomes),
            "duration_ms": round(result.duration_ms),
            "ranking": [
                f"{by_id[s.plan_id].planner.value}={s.final_score:.1f}"
                for s in sorted(scores, key=lambda s: -s.final_score)
            ],
        },
    )
    return result
