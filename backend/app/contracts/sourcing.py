"""Sourcing contracts — Feature 2 RFQ generation, qualification and quotes.

Qualification exists to stop the system wasting its tool budget on suppliers
that cannot satisfy a hard constraint, so every rejection carries a reason that
the audit trail and the UI can both show.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import Field, computed_field, model_validator

from app.contracts.base import Contract, StrictModel, new_id, utc_now


class SupplierCandidate(StrictModel):
    """An alternate supplier considered for the shortage, qualified or not.

    Hard constraints are evaluated deterministically before any RFQ is sent;
    `rejection_reasons` being non-empty means no tool call was spent on them.
    """

    supplier_id: str
    supplier_name: str
    qualified: bool
    certifications: list[str] = Field(default_factory=list)
    quality_score: float = Field(ge=0.0, le=1.0)
    reliability_score: float = Field(ge=0.0, le=1.0)
    available_quantity: int = Field(ge=0)
    minimum_order_quantity: int = Field(default=0, ge=0)
    quoted_lead_time_days: float = Field(ge=0)
    route_hours: float | None = Field(
        default=None, ge=0, description="Real OSRM drive time from supplier to plant"
    )
    distance_km: float | None = Field(default=None, ge=0)
    semantic_match_score: float | None = Field(
        default=None, ge=0.0, le=1.0,
        description="Embedding similarity when the component description is non-standard",
    )
    # Whether this supplier beats the stockout clock on its own. False does not
    # disqualify: arriving after stock runs out is still useful in combination
    # with safety stock, a partial shipment or a production reschedule, and
    # deciding that trade-off is the council's job, not the filter's.
    arrives_before_stockout: bool = Field(
        default=True,
        description="Whether this supplier's lead time beats the safe-coverage window",
    )
    rejection_reasons: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _rejection_matches_qualification(self) -> SupplierCandidate:
        """A qualified supplier cannot also carry rejection reasons.

        Guards against a filter that recorded a violation but forgot to flip
        the flag, which would let an uncertified supplier reach a plan.
        """
        if self.qualified and self.rejection_reasons:
            raise ValueError("qualified candidate must have no rejection reasons")
        if not self.qualified and not self.rejection_reasons:
            raise ValueError("rejected candidate must state why")
        return self


class RFQ(Contract):
    """A request for quotation, complete enough that a reply is comparable.

    The required fields exist because an RFQ missing a deadline or a quality
    requirement produces quotes that cannot be scored against one another.
    """

    rfq_id: str = Field(default_factory=lambda: new_id("RFQ"))
    component_id: str
    required_quantity: int = Field(gt=0)
    minimum_acceptable_quantity: int = Field(
        gt=0, description="Below this a reply cannot help, so partials are rejected"
    )
    delivery_deadline: datetime
    required_certifications: list[str] = Field(default_factory=list)
    minimum_quality_score: float = Field(default=0.0, ge=0.0, le=1.0)
    partial_shipment_allowed: bool = True
    expedite_requested: bool = False
    quote_expiry_hours: int = Field(default=6, gt=0)
    recipients: list[str] = Field(default_factory=list, description="Supplier ids contacted")
    body: str = Field(default="", description="Rendered message sent to suppliers")

    @model_validator(mode="after")
    def _minimum_within_requirement(self) -> RFQ:
        if self.minimum_acceptable_quantity > self.required_quantity:
            raise ValueError("minimum acceptable quantity cannot exceed required quantity")
        return self


class NormalizedQuote(StrictModel):
    """A supplier reply reduced to one comparable schema.

    Suppliers answer in different currencies, units and shipping terms; the
    council can only compare options once every quote means the same thing.
    All monetary values are INR, all quantities are units of the component.
    """

    quote_id: str = Field(default_factory=lambda: new_id("QTE"))
    rfq_id: str
    supplier_id: str
    supplier_name: str = ""
    available_quantity: int = Field(ge=0)
    unit_price: float = Field(ge=0, description="INR per unit, landed")
    expedite_fee: float = Field(default=0.0, ge=0, description="INR, one-off")
    delivery_days: float = Field(ge=0)
    quality_score: float = Field(ge=0.0, le=1.0)
    reliability_probability: float = Field(
        ge=0.0, le=1.0, description="Modelled probability this commitment is met"
    )
    certifications: list[str] = Field(default_factory=list)
    minimum_order_quantity: int = Field(default=0, ge=0)
    partial_shipment_possible: bool = True
    quote_expiry_hours: float = Field(gt=0)
    received_at: datetime = Field(default_factory=utc_now)
    source_currency: str = Field(default="INR")
    conversion_note: str | None = Field(
        default=None, description="Set when units or currency were converted"
    )
    needs_clarification: list[str] = Field(
        default_factory=list, description="Ambiguities that must be resolved before use"
    )

    @computed_field
    @property
    def total_cost(self) -> float:
        """Full landed cost of taking the whole quoted quantity."""
        return round(self.available_quantity * self.unit_price + self.expedite_fee, 2)

    @computed_field
    @property
    def is_usable(self) -> bool:
        """Whether a planner may allocate against this quote."""
        return (
            not self.needs_clarification
            and self.available_quantity >= max(1, self.minimum_order_quantity)
        )

    def expires_at(self) -> datetime:
        """Absolute expiry, used by the watchdog and by scenario generation."""
        from datetime import timedelta

        return self.received_at + timedelta(hours=self.quote_expiry_hours)


class NormalizedQuoteSet(Contract):
    """Every comparable option available to the council for one incident."""

    quotes: list[NormalizedQuote] = Field(default_factory=list)
    candidates: list[SupplierCandidate] = Field(default_factory=list)
    rfqs_sent: list[str] = Field(default_factory=list)
    original_supplier_offer: NormalizedQuote | None = Field(
        default=None, description="Partial or revised offer from the delaying supplier"
    )

    @computed_field
    @property
    def usable_quotes(self) -> list[NormalizedQuote]:
        """Quotes with no outstanding ambiguity, safe to allocate against."""
        return [q for q in self.quotes if q.is_usable]

    @computed_field
    @property
    def total_available_quantity(self) -> int:
        """Ceiling on what alternate sourcing can contribute."""
        return sum(q.available_quantity for q in self.usable_quotes)
