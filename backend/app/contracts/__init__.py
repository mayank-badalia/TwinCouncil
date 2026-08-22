"""Strict contracts for every TwinCouncil feature boundary.

Re-exported here so call sites import from one place and the dependency
direction stays obvious: features depend on contracts, never the reverse.
"""

from app.contracts.base import (  # noqa: F401
    SOURCE_PRECEDENCE,
    ActionType,
    ApprovalDecision,
    AssumptionStatus,
    ClaimStatus,
    Contract,
    IncidentStatus,
    PlannerType,
    PolicyOutcome,
    ScenarioType,
    Severity,
    SourceType,
    StrictModel,
    hash_payload,
    new_id,
    utc_now,
)
from app.contracts.evidence import (  # noqa: F401
    Claim,
    Contradiction,
    EvidenceBundle,
    Observation,
    SupplierPromise,
)
from app.contracts.governance import (  # noqa: F401
    ApprovalBrief,
    AuditEvent,
    DecisionReceipt,
    ExecutionCommand,
    ExecutionReport,
    ExecutionResult,
    PolicyDecision,
    PolicyRuleMatch,
    WatchedAssumption,
)
from app.contracts.incident import (  # noqa: F401
    AffectedProductionOrder,
    IncidentState,
    ProductionImpact,
)
from app.contracts.plan import (  # noqa: F401
    CouncilResult,
    FeasibilityCertificate,
    InventoryAllocation,
    PlanAction,
    ProductionChange,
    RecoveryPlan,
    SupplierOrder,
    WatchedAssumptionSpec,
)
from app.contracts.sourcing import (  # noqa: F401
    RFQ,
    NormalizedQuote,
    NormalizedQuoteSet,
    SupplierCandidate,
)
from app.contracts.tournament import (  # noqa: F401
    FRAGILITY_LAMBDA,
    SCORE_WEIGHTS,
    Assumption,
    PlanScore,
    Scenario,
    ScenarioSet,
    SimulationOutcome,
    TournamentResult,
)
