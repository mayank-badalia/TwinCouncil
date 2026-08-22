"""Foundations for every cross-feature contract.

The coordination rule from the resource map is that agents never pass
unstructured chat to one another: each feature boundary is a strict Pydantic
model carrying `incident_id`, `version`, `evidence_ids`, `created_by`,
`created_at` and `schema_version`. `Contract` below supplies that envelope, and
`StrictModel` supplies the validation posture every nested model inherits.

`extra="forbid"` is deliberate. An LLM that invents a field must fail loudly at
the boundary rather than have the field silently dropped, because a dropped
field is how a hallucinated quantity becomes a real purchase order.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = "1.0"


def utc_now() -> datetime:
    """Timezone-aware current time; naive datetimes are rejected downstream."""
    return datetime.now(UTC)


class StrictModel(BaseModel):
    """Base for all TwinCouncil models.

    Unknown fields are rejected, strings are whitespace-stripped, and enum
    values serialise as their string form so stored JSON stays human-readable
    in the audit trail.
    """

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        use_enum_values=False,
        validate_assignment=True,
    )

    @model_validator(mode="before")
    @classmethod
    def _drop_computed_fields(cls, data: Any) -> Any:
        """Discard computed properties when reloading a serialised model.

        `model_dump()` includes `@computed_field` values so the API and the UI
        get them for free, but they are derived rather than stored, and
        `extra="forbid"` would otherwise reject them on the way back in. Without
        this, no contract carrying a computed field could survive a round trip
        through PostgreSQL — which is every state-bearing contract in the system.

        Dropping rather than validating them is deliberate: the property is
        recomputed from the fields it derives from, so a stale or tampered value
        in stored JSON can never override the live calculation.
        """
        if isinstance(data, dict) and cls.model_computed_fields:
            computed = set(cls.model_computed_fields)
            if computed & data.keys():
                return {k: v for k, v in data.items() if k not in computed}
        return data

    def canonical_json(self) -> str:
        """Deterministic JSON used for hashing.

        Keys are sorted and separators fixed so the same logical object always
        produces the same bytes — a requirement for the hash-linked decision
        ledger and for the on-chain receipt to mean anything.
        """
        return json.dumps(
            self.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
        )

    def content_hash(self) -> str:
        """SHA-256 of the canonical form, prefixed `0x` for chain compatibility."""
        return "0x" + hashlib.sha256(self.canonical_json().encode()).hexdigest()


class Contract(StrictModel):
    """Envelope carried across every feature boundary."""

    incident_id: str = Field(description="Incident this artefact belongs to")
    version: int = Field(default=1, ge=1, description="Monotonic version of this artefact")
    evidence_ids: list[str] = Field(
        default_factory=list,
        description="Evidence records supporting this artefact; empty means unsourced",
    )
    created_by: str = Field(description="Agent or service that produced this")
    created_at: datetime = Field(default_factory=utc_now)
    schema_version: str = Field(default=SCHEMA_VERSION)


# ---------------------------------------------------------------------------
# Shared vocabularies
# ---------------------------------------------------------------------------


class Severity(StrEnum):
    """Incident severity. Computed from impact and time, never chosen by an LLM."""

    INFORMATIONAL = "informational"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class IncidentStatus(StrEnum):
    """Lifecycle of an incident; transitions are constrained in the database."""

    DETECTED = "detected"
    INVESTIGATING = "investigating"
    PLANNING = "planning"
    TOURNAMENT = "tournament"
    AWAITING_APPROVAL = "awaiting_approval"
    EXECUTING = "executing"
    WATCHING = "watching"
    REPLANNING = "replanning"
    RESOLVED = "resolved"
    FAILED = "failed"


class ClaimStatus(StrEnum):
    """How much a single piece of information can be trusted."""

    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    CONTRADICTED = "contradicted"
    STALE = "stale"
    MISSING = "missing"
    ESTIMATED = "estimated"


class SourceType(StrEnum):
    """Where a claim came from. Drives deterministic source precedence.

    Ordering matters: a physical warehouse count outranks an ERP record, which
    outranks a supplier's own assertion about itself.
    """

    WAREHOUSE = "warehouse"
    TRACKING = "tracking"
    ERP = "erp"
    PURCHASE_ORDER = "purchase_order"
    DOCUMENT = "document"
    SUPPLIER_MESSAGE = "supplier_message"
    SUPPLIER_ESTIMATE = "supplier_estimate"
    MODEL_INFERENCE = "model_inference"


# Higher wins when two sources disagree. Used by the Truth Engine instead of
# asking a language model which record to believe.
SOURCE_PRECEDENCE: dict[SourceType, int] = {
    SourceType.WAREHOUSE: 100,
    SourceType.TRACKING: 95,
    SourceType.DOCUMENT: 80,
    SourceType.ERP: 70,
    SourceType.PURCHASE_ORDER: 65,
    SourceType.MODEL_INFERENCE: 40,
    SourceType.SUPPLIER_MESSAGE: 35,
    SourceType.SUPPLIER_ESTIMATE: 25,
}


class PlannerType(StrEnum):
    """The four council planners, each with a deliberately different objective."""

    COST = "cost"
    CONTINUITY = "continuity"
    SUPPLIER_RISK = "supplier_risk"
    HYBRID = "hybrid"


class ActionType(StrEnum):
    """Every action a plan may contain must map to one executable tool."""

    PLACE_PURCHASE_ORDER = "place_purchase_order"
    SPLIT_ORDER = "split_order"
    EXPEDITE_EXISTING_PO = "expedite_existing_po"
    REQUEST_PARTIAL_SHIPMENT = "request_partial_shipment"
    MARK_PO_DELAYED = "mark_po_delayed"
    ALLOCATE_INVENTORY = "allocate_inventory"
    CONSUME_SAFETY_STOCK = "consume_safety_stock"
    RESCHEDULE_PRODUCTION = "reschedule_production"
    REPRIORITISE_PRODUCTION = "reprioritise_production"
    SEND_SUPPLIER_MESSAGE = "send_supplier_message"
    RESERVE_SUPPLIER_QUANTITY = "reserve_supplier_quantity"
    WAIT = "wait"


class PolicyOutcome(StrEnum):
    """Result of the deterministic policy gate."""

    AUTO_EXECUTE = "auto_execute"
    APPROVAL_REQUIRED = "approval_required"
    BLOCKED = "blocked"


class ApprovalDecision(StrEnum):
    """What a human did with a decision brief."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    REQUEST_CHEAPER = "request_cheaper"
    REQUEST_SAFER = "request_safer"
    EXPIRED = "expired"


class ScenarioType(StrEnum):
    """The failure categories the Red-Team Agent may generate.

    Bounded on purpose: the brief requires plausible attacks tied to real plan
    dependencies, not arbitrary invented drama.
    """

    SUPPLIER_DELAY_EXTENDED = "supplier_delay_extended"
    SUPPLIER_QUANTITY_REDUCED = "supplier_quantity_reduced"
    SUPPLIER_WITHDRAWS_QUOTE = "supplier_withdraws_quote"
    EXPEDITE_UNAVAILABLE = "expedite_unavailable"
    TRACKING_CONTRADICTION = "tracking_contradiction"
    INVENTORY_CORRECTED_DOWN = "inventory_corrected_down"
    DEMAND_SPIKE = "demand_spike"
    QUALITY_CERT_REJECTED = "quality_cert_rejected"
    PRODUCTION_PRIORITY_CHANGED = "production_priority_changed"
    APPROVAL_DELAYED = "approval_delayed"
    ROUTE_UNAVAILABLE = "route_unavailable"


class AssumptionStatus(StrEnum):
    """Lifecycle of a watched assumption after a plan is executed."""

    PENDING = "pending"
    HOLDING = "holding"
    BREACHED = "breached"
    SATISFIED = "satisfied"
    EXPIRED = "expired"


def new_id(prefix: str) -> str:
    """Short, readable, collision-resistant identifier, e.g. `INC-4f2a91`."""
    import uuid

    return f"{prefix}-{uuid.uuid4().hex[:6]}"


def hash_payload(payload: Any) -> str:
    """SHA-256 of an arbitrary payload, matching `StrictModel.content_hash`."""
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return "0x" + hashlib.sha256(blob.encode()).hexdigest()
