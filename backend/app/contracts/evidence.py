"""Evidence contracts — Feature 1 truth reconciliation and Feature 2 extraction.

The safeguard table in the idea document requires that agents may only use
tool-returned values. These models enforce that structurally: a `Claim` cannot
exist without a source and a timestamp, and a `SupplierPromise` cannot exist
without the message id it was extracted from.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from app.contracts.base import (
    ClaimStatus,
    Contract,
    SourceType,
    StrictModel,
    new_id,
    utc_now,
)


class Observation(StrictModel):
    """One normalised operational change seen by the Sentinel Agent.

    Observations are raw and pre-judgement: they say what a source reported,
    not what is true. The Truth Agent turns them into claims and facts.
    """

    observation_id: str = Field(default_factory=lambda: new_id("OBS"))
    source: SourceType
    source_ref: str = Field(description="Identifier within the source, e.g. PO-7712")
    entity_type: Literal[
        "inventory", "purchase_order", "production_order", "tracking",
        "supplier_message", "supplier", "component", "budget",
    ]
    entity_id: str
    payload: dict[str, Any] = Field(description="Normalised fields from the source")
    observed_at: datetime = Field(description="When the source recorded this")
    ingested_at: datetime = Field(default_factory=utc_now)

    @field_validator("observed_at", "ingested_at")
    @classmethod
    def _require_timezone(cls, value: datetime) -> datetime:
        """Reject naive datetimes.

        Staleness is the core signal of Feature 1; comparing a naive timestamp
        against an aware one silently mis-ranks sources, so it is forbidden.
        """
        if value.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware")
        return value


class Claim(StrictModel):
    """A single assertion about the world, with provenance and confidence.

    Confidence is assigned deterministically from source precedence and record
    age, then adjusted by contradiction findings — it is not an LLM's guess.
    """

    claim_id: str = Field(default_factory=lambda: new_id("CLM"))
    subject: str = Field(description="What the claim is about, e.g. COMP-104.usable_stock")
    statement: str = Field(description="Human-readable assertion")
    value: Any = Field(default=None, description="Machine-usable value, when numeric")
    unit: str | None = None
    source: SourceType
    source_ref: str
    observed_at: datetime
    confidence: float = Field(ge=0.0, le=1.0)
    status: ClaimStatus = ClaimStatus.UNVERIFIED
    observation_ids: list[str] = Field(default_factory=list)
    contradicts: list[str] = Field(
        default_factory=list, description="Claim ids this one is inconsistent with"
    )
    notes: str | None = None

    @field_validator("observed_at")
    @classmethod
    def _require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("observed_at must be timezone-aware")
        return value


class Contradiction(StrictModel):
    """A detected inconsistency between two claims.

    `nli_label` comes from the DeBERTa cross-encoder; `resolution` records what
    deterministic source precedence decided to operate on. Both claims are
    preserved — the brief requires contradictions be kept, not overwritten.
    """

    contradiction_id: str = Field(default_factory=lambda: new_id("CTR"))
    claim_a_id: str
    claim_b_id: str
    nli_label: Literal["contradiction", "entailment", "neutral"]
    nli_score: float = Field(ge=0.0, le=1.0)
    detected_by: str = Field(description="Model or rule that found it")
    resolution: Literal["prefer_a", "prefer_b", "unresolved"] = "unresolved"
    resolution_reason: str = ""
    operational_impact: str = Field(
        default="", description="What changes if the losing claim were believed"
    )

    @model_validator(mode="after")
    def _distinct_claims(self) -> Contradiction:
        """A claim cannot contradict itself; that indicates a dedup bug upstream."""
        if self.claim_a_id == self.claim_b_id:
            raise ValueError("a contradiction requires two distinct claims")
        return self


class SupplierPromise(StrictModel):
    """A supplier commitment extracted from free text into enforceable fields.

    Every field may be `None`: the point of the contract is to make vagueness
    explicit. "We should be able to dispatch most of the order soon" yields
    nulls plus a populated `missing_fields`, which is what triggers the
    evidence-backed challenge in Feature 2.
    """

    promise_id: str = Field(default_factory=lambda: new_id("PRM"))
    supplier_id: str
    message_id: str = Field(description="Source message; a promise may never be uncited")
    po_id: str | None = None
    quantity: int | None = Field(default=None, ge=0)
    dispatch_date: datetime | None = None
    delivery_date: datetime | None = None
    shipment_mode: str | None = None
    partial_shipment_offered: bool | None = None
    tracking_reference: str | None = None
    expedite_fee: float | None = Field(default=None, ge=0)
    confidence: float = Field(ge=0.0, le=1.0, description="How specific the promise is")
    missing_fields: list[str] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)
    evidence_spans: list[str] = Field(
        default_factory=list, description="Verbatim quotes the extraction rests on"
    )

    @model_validator(mode="after")
    def _dates_are_ordered(self) -> SupplierPromise:
        """A shipment cannot arrive before it leaves.

        Catches an extraction that swapped the two dates, which would otherwise
        make an impossible promise look like the fastest option available.
        """
        if self.dispatch_date and self.delivery_date:
            if self.delivery_date < self.dispatch_date:
                raise ValueError("delivery_date cannot precede dispatch_date")
        return self

    @property
    def is_vague(self) -> bool:
        """Whether this promise is too unspecific to plan against."""
        return bool(self.missing_fields) or self.confidence < 0.5


class EvidenceBundle(Contract):
    """Everything Feature 2 verified, handed to the council in Feature 3."""

    claims: list[Claim] = Field(default_factory=list)
    contradictions: list[Contradiction] = Field(default_factory=list)
    promises: list[SupplierPromise] = Field(default_factory=list)
    resolved_questions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    tool_calls_used: int = Field(default=0, ge=0)
    tool_budget: int = Field(default=0, ge=0)

    @property
    def verified_claims(self) -> list[Claim]:
        """Claims a planner is allowed to treat as operational fact."""
        return [c for c in self.claims if c.status == ClaimStatus.VERIFIED]
