"""The agent pipeline expressed as a graph, for the workflow canvas.

The engine already runs a fixed sequence of agents; this module is the single
place that describes that sequence as nodes and edges so the UI can draw it,
light each node as it runs, and show what it produced.

It is deliberately declarative. The alternative — having the frontend hardcode
twenty agent names and guess the wiring — would drift the moment an agent is
renamed, and would put knowledge of the pipeline in two places.

Each node declares:

* `actors`   — the `log_event` actor names that belong to it, which is how live
               events are routed to the right box on the canvas.
* `depends`  — upstream nodes, drawn as edges and used to decide what may run.
* `plain`    — what this agent does, in language a non-specialist can read.
* `produces` — what it hands downstream, so an edge means something.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Stage = Literal["radar", "investigation", "council", "tournament", "governance"]


@dataclass(frozen=True)
class AgentNode:
    """One box on the workflow canvas."""

    id: str
    label: str
    stage: Stage
    actors: tuple[str, ...]
    depends: tuple[str, ...]
    plain: str
    produces: str
    kind: Literal["llm", "deterministic", "tool", "model", "human"] = "deterministic"
    # Canvas position. Fixed rather than auto-laid-out: a stable picture is
    # easier to learn than one that reshuffles between runs.
    x: int = 0
    y: int = 0


# Column x-positions per stage, rows within a stage vary by y.
_COL = {"radar": 0, "investigation": 320, "council": 640, "tournament": 960,
        "governance": 1280}


PIPELINE: tuple[AgentNode, ...] = (
    # --- Stage 1: find out what is true ------------------------------------
    AgentNode(
        id="sentinel", label="Sentinel", stage="radar",
        actors=("SentinelAgent",), depends=(),
        kind="deterministic", x=_COL["radar"], y=0,
        plain=(
            "Watches every purchase order for delays. Most delays do not matter, "
            "so it works out whether this one will actually stop production "
            "before raising an alarm."
        ),
        produces="A delayed order worth investigating",
    ),
    AgentNode(
        id="truth", label="Truth Engine", stage="radar",
        actors=("TruthAgent", "TruthEngine", "NLIModel"), depends=("sentinel",),
        kind="model", x=_COL["radar"], y=130,
        plain=(
            "Decides what to believe when records disagree. The ERP said 800 units; "
            "a fresher warehouse count said 390. It also compares what the supplier "
            "claims against what the courier actually recorded."
        ),
        produces="Verified facts, and any lies caught",
    ),
    AgentNode(
        id="graph", label="Dependency Graph", stage="radar",
        actors=("DependencyGraphAgent", "DependencyGraph"), depends=("truth",),
        kind="tool", x=_COL["radar"], y=260,
        plain=(
            "Traces what else this shortage breaks — which production orders use "
            "this part, what they are worth, and which customers are waiting."
        ),
        produces="The blast radius",
    ),
    AgentNode(
        id="impact", label="Impact Clock", stage="radar",
        actors=("ProductionImpactAgent", "DemandAnomalyModel"), depends=("graph",),
        kind="deterministic", x=_COL["radar"], y=390,
        plain=(
            "Calculates exactly how long before production stops, separating the "
            "stock you can spend from the emergency reserve you should not. Also "
            "checks whether demand has quietly risen."
        ),
        produces="Hours remaining and the shortfall",
    ),
    AgentNode(
        id="commander", label="Incident Commander", stage="radar",
        actors=("IncidentCommander",), depends=("impact",),
        kind="llm", x=_COL["radar"], y=520,
        plain=(
            "Decides what to find out next. Picks the questions whose answers "
            "would actually change the rescue plan, rather than gathering "
            "information for its own sake."
        ),
        produces="An investigation plan",
    ),

    # --- Stage 2: resolve what is uncertain ---------------------------------
    AgentNode(
        id="investigator", label="Investigation Planner", stage="investigation",
        actors=("InvestigationPlanner", "ToolEfficiencyAgent"),
        depends=("commander",), kind="deterministic",
        x=_COL["investigation"], y=0,
        plain=(
            "Scores every open question by how much the answer would change the "
            "decision, divided by what it costs to ask. Then asks only the ones "
            "worth asking — and visibly declines the rest."
        ),
        produces="Which questions get asked",
    ),
    AgentNode(
        id="evidence", label="Evidence Agent", stage="investigation",
        actors=("EvidenceAgent",), depends=("investigator",),
        kind="llm", x=_COL["investigation"], y=130,
        plain=(
            "Reads supplier emails and pulls out firm commitments. Crucially it "
            "refuses to invent numbers: \"we'll send most of the order\" produces "
            "no quantity at all, because none was given."
        ),
        produces="Structured promises, or proof there were none",
    ),
    AgentNode(
        id="diplomat", label="Supplier Diplomat", stage="investigation",
        actors=("SupplierDiplomat",), depends=("evidence",),
        kind="llm", x=_COL["investigation"], y=260,
        plain=(
            "Writes to the supplier. If they claimed something the courier record "
            "disproves, it confronts them with the evidence and a deadline. If they "
            "were merely vague, it asks for specifics without accusing them."
        ),
        produces="A straight answer from the supplier",
    ),
    AgentNode(
        id="sourcing", label="Supplier Qualification", stage="investigation",
        actors=("SupplierQualificationAgent", "RFQAgent", "osrm.route"),
        depends=("investigator",), kind="tool",
        x=_COL["investigation"], y=390,
        plain=(
            "Finds alternative suppliers and rules out the ones that cannot help — "
            "wrong certification, too slow, too far — before wasting a request on "
            "them. Uses real road distances to check delivery promises are physically possible."
        ),
        produces="A shortlist worth contacting",
    ),
    AgentNode(
        id="quotes", label="Quote Interpreter", stage="investigation",
        actors=("QuoteInterpreter", "ReliabilityModel"), depends=("sourcing",),
        kind="model", x=_COL["investigation"], y=520,
        plain=(
            "Puts every quote into the same units so they can be compared. One "
            "supplier quotes per 100 pieces, another in dollars. It also predicts "
            "how likely each supplier is to actually deliver."
        ),
        produces="Comparable prices and reliability",
    ),

    # --- Stage 3: build competing plans -------------------------------------
    AgentNode(
        id="cost_planner", label="Cost Planner", stage="council",
        actors=("Cost Planner",), depends=("quotes", "diplomat"),
        kind="llm", x=_COL["council"], y=0,
        plain="Finds the cheapest way out that still protects the business.",
        produces="The low-spend plan",
    ),
    AgentNode(
        id="continuity_planner", label="Continuity Planner", stage="council",
        actors=("Continuity Planner",), depends=("quotes", "diplomat"),
        kind="llm", x=_COL["council"], y=130,
        plain=(
            "Protects production at almost any cost, and buys spare capacity so "
            "one supplier slipping does not sink the whole plan."
        ),
        produces="The safest-for-production plan",
    ),
    AgentNode(
        id="risk_planner", label="Supplier-Risk Planner", stage="council",
        actors=("Supplier-Risk Planner",), depends=("quotes", "diplomat"),
        kind="llm", x=_COL["council"], y=260,
        plain=(
            "Spreads orders across several suppliers. This crisis was caused by "
            "depending on one supplier; rebuilding that dependency is what this "
            "planner exists to prevent."
        ),
        produces="The spread-the-risk plan",
    ),
    AgentNode(
        id="hybrid_planner", label="Hybrid Planner", stage="council",
        actors=("Hybrid Planner",), depends=("quotes", "diplomat"),
        kind="llm", x=_COL["council"], y=390,
        plain=(
            "Mixes everything — some stock, some emergency reserve, part-shipments, "
            "and delaying a less urgent job — to get the best overall outcome."
        ),
        produces="The blended plan",
    ),
    AgentNode(
        id="optimiser", label="Feasibility Solver", stage="council",
        actors=("Optimiser[cost]", "Optimiser[continuity]",
                "Optimiser[supplier_risk]", "Optimiser[hybrid]",
                "FeasibilityValidator", "CouncilChair"),
        depends=("cost_planner", "continuity_planner", "risk_planner",
                 "hybrid_planner"),
        kind="deterministic", x=_COL["council"], y=520,
        plain=(
            "Proves with mathematics whether each plan is actually possible — enough "
            "stock, enough money, deliveries arriving in time, minimum order sizes "
            "met. A planner cannot talk its way past this."
        ),
        produces="Certified plans only",
    ),

    # --- Stage 4: try to break them -----------------------------------------
    AgentNode(
        id="assumptions", label="Assumption Miner", stage="tournament",
        actors=("AssumptionMiner",), depends=("optimiser",),
        kind="llm", x=_COL["tournament"], y=0,
        plain=(
            "Writes down every promise each plan is quietly relying on, in a form "
            "that can actually be checked later."
        ),
        produces="The plan's hidden dependencies",
    ),
    AgentNode(
        id="redteam", label="Red-Team", stage="tournament",
        actors=("RedTeamAgent", "ScenarioValidator"), depends=("assumptions",),
        kind="llm", x=_COL["tournament"], y=130,
        plain=(
            "Invents realistic disasters aimed squarely at those promises — a "
            "supplier going quiet, a delivery arriving short, a stock count being "
            "wrong. A validator throws out anything far-fetched."
        ),
        produces="A fair set of disasters",
    ),
    AgentNode(
        id="twin", label="Digital Twin", stage="tournament",
        actors=("SimulationController",), depends=("redteam",),
        kind="deterministic", x=_COL["tournament"], y=260,
        plain=(
            "Runs every plan through every disaster, hundreds of times, in a "
            "simulated copy of the factory. Same conditions for each plan, so the "
            "comparison is fair."
        ),
        produces="How each plan actually performed",
    ),
    AgentNode(
        id="judge", label="Judge", stage="tournament",
        actors=("OutcomeAnalyst", "JudgeAgent", "ExplanationAgent"),
        depends=("twin",), kind="deterministic",
        x=_COL["tournament"], y=390,
        plain=(
            "Scores each plan on production protected, cost, supplier risk and "
            "recovery speed — then subtracts points for fragility. A cheap plan "
            "that collapses under pressure cannot win."
        ),
        produces="The recommended plan, and why",
    ),

    # --- Stage 5: do it safely ----------------------------------------------
    AgentNode(
        id="policy", label="Policy Gate", stage="governance",
        actors=("PolicyAgent",), depends=("judge",),
        kind="deterministic", x=_COL["governance"], y=0,
        plain=(
            "Checks the plan against company rules. Some things need a manager's "
            "permission; some things — an uncertified supplier — nobody may "
            "authorise at all."
        ),
        produces="Permission, or a block",
    ),
    AgentNode(
        id="approval", label="Approval Brief", stage="governance",
        actors=("ApprovalAgent",), depends=("policy",),
        kind="human", x=_COL["governance"], y=130,
        plain=(
            "Writes a one-minute brief for the manager: what happened, what it "
            "costs, what was rejected and why, and what happens if nobody acts. "
            "Then waits. Nothing is bought first."
        ),
        produces="A human decision",
    ),
    AgentNode(
        id="execution", label="Execution", stage="governance",
        actors=("ExecutionAgent", "TransactionMonitor", "Governor"),
        depends=("approval",), kind="tool",
        x=_COL["governance"], y=260,
        plain=(
            "Places the real orders. If a step fails it stops rather than "
            "continuing, and it will not repeat an order it already placed."
        ),
        produces="Orders placed in the ERP",
    ),
    AgentNode(
        id="watchdog", label="Watchdog", stage="governance",
        actors=("WatchdogAgent", "ReplanningAgent"), depends=("execution",),
        kind="deterministic", x=_COL["governance"], y=390,
        plain=(
            "Keeps checking that the suppliers do what they promised. If one breaks "
            "its word, it rebuilds the plan by itself rather than waiting for "
            "somebody to notice."
        ),
        produces="Ongoing monitoring, and automatic replanning",
    ),
    AgentNode(
        id="audit", label="Audit Ledger", stage="governance",
        actors=("AuditAgent",), depends=("execution",),
        kind="deterministic", x=_COL["governance"], y=520,
        plain=(
            "Records every observation, decision and action in a chain where each "
            "entry seals the one before it. Changing history afterwards is "
            "detectable."
        ),
        produces="A tamper-evident record",
    ),
)


NODES_BY_ID: dict[str, AgentNode] = {n.id: n for n in PIPELINE}

# Reverse index from a log actor to its node, so a live event can be routed to
# the right box without the frontend knowing any agent names.
_ACTOR_TO_NODE: dict[str, str] = {
    actor: node.id for node in PIPELINE for actor in node.actors
}


def node_for_actor(actor: str) -> str | None:
    """Which canvas node an event belongs to, if any."""
    if actor in _ACTOR_TO_NODE:
        return _ACTOR_TO_NODE[actor]
    # Tool calls are named after the tool (`inventory.read`), not an agent.
    # Route them to the stage that owns them so nothing is silently dropped.
    if actor.startswith(("inventory.", "purchase_order.", "tracking.", "consumption.")):
        return "impact"
    if actor.startswith(("supplier.", "rfq.")):
        return "sourcing"
    if actor.startswith(("erp.", "production.")):
        return "execution"
    return None


STAGE_LABELS: dict[str, dict[str, str]] = {
    "radar": {
        "title": "1 · Find out what is true",
        "plain": "Detect the problem and verify it before acting on it.",
    },
    "investigation": {
        "title": "2 · Resolve what is uncertain",
        "plain": "Chase the supplier, find alternatives, get comparable prices.",
    },
    "council": {
        "title": "3 · Build competing plans",
        "plain": "Four planners with different priorities, then a maths check.",
    },
    "tournament": {
        "title": "4 · Try to break them",
        "plain": "Attack every plan with disasters and see which survives.",
    },
    "governance": {
        "title": "5 · Do it safely",
        "plain": "Get permission, execute, and keep watching.",
    },
}


def as_dict() -> dict[str, Any]:
    """The full pipeline description the canvas renders."""
    return {
        "stages": STAGE_LABELS,
        "nodes": [
            {
                "id": n.id, "label": n.label, "stage": n.stage, "kind": n.kind,
                "plain": n.plain, "produces": n.produces,
                "depends": list(n.depends), "actors": list(n.actors),
                "x": n.x, "y": n.y,
            }
            for n in PIPELINE
        ],
        "edges": [
            {"source": dep, "target": n.id}
            for n in PIPELINE for dep in n.depends
        ],
    }
