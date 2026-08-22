"""Persistence for incidents and evidence.

Contracts are the source of truth for shape; this module is the only place that
knows how they map onto rows. Features call `save_incident` and `load_incident`
rather than touching the ORM, so a schema change stays contained here.

The full `IncidentState` is stored as JSONB and the fields needed for querying,
constraints and dashboards are lifted into real columns. Both are written in one
transaction, so a listing can never disagree with the state it summarises.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.contracts import (
    Claim,
    Contradiction,
    EvidenceBundle,
    IncidentState,
    Observation,
    SupplierPromise,
)
from app.db.models import EvidenceRecord, Incident
from app.db.session import session_scope
from app.logging_setup import log_event


def save_incident(state: IncidentState, *, user_id: str | None = None) -> IncidentState:
    """Insert or update an incident, bumping its version on each save.

    The version is monotonic per incident and is what every downstream contract
    references, so a plan can always be traced to the exact incident state the
    council saw when it was built.
    """
    with session_scope() as session:
        record = session.get(Incident, state.incident_id)
        if record is None:
            record = Incident(id=state.incident_id, version=state.version)
            session.add(record)
        else:
            state = state.model_copy(update={"version": record.version + 1})
            record.version = state.version

        owner = user_id or state.owner_user_id
        if owner is not None:
            state = state.model_copy(update={"owner_user_id": owner})

        record.user_id = owner
        record.component_id = state.component_id
        record.triggering_po_id = state.triggering_po_id
        record.severity = state.severity.value
        record.status = state.status.value
        record.hours_until_stockout = state.impact.hours_until_safety_breach
        record.overall_confidence = state.overall_confidence
        record.value_at_risk = state.impact.value_at_risk
        record.replan_count = state.replan_count
        record.opened_at = state.opened_at
        record.closed_at = state.closed_at
        record.state = state.model_dump(mode="json")

    log_event(
        "system",
        "IncidentRepository",
        f"incident saved at version {state.version}",
        incident_id=state.incident_id,
        data={"severity": state.severity.value, "status": state.status.value},
    )
    return state


def find_open_incident(
    component_id: str, triggering_po_id: str | None = None
) -> IncidentState | None:
    """Return the incident already tracking this disruption, if one is open.

    The Sentinel runs on a loop, so without this every monitoring pass would
    open a fresh incident for the same ongoing problem — flooding the control
    room and, worse, splitting one disruption's audit trail across many chains.

    Matching is on the component plus the triggering order when there is one:
    a second, unrelated delay on the same component is genuinely a different
    incident and should not be folded into the first.
    """
    with session_scope() as session:
        query = (
            select(Incident)
            .where(
                Incident.component_id == component_id,
                Incident.status.notin_(("resolved", "failed")),
            )
            .order_by(Incident.opened_at.desc())
        )
        if triggering_po_id is not None:
            query = query.where(Incident.triggering_po_id == triggering_po_id)

        record = session.scalars(query.limit(1)).first()
        if record is None or not record.state:
            return None
        return IncidentState.model_validate(record.state)


def load_incident(incident_id: str) -> IncidentState | None:
    """Rehydrate an incident's full state, or None if it does not exist."""
    with session_scope() as session:
        record = session.get(Incident, incident_id)
        if record is None or not record.state:
            return None
        return IncidentState.model_validate(record.state)


def list_incidents(
    *, user_id: str | None = None, open_only: bool = False, limit: int = 50
) -> list[dict[str, Any]]:
    """Summaries for the Control Room, newest first.

    Returns the lifted columns rather than the full JSONB payload: the control
    room shows dozens of incidents and does not need every claim for each.
    """
    with session_scope() as session:
        query = select(Incident).order_by(Incident.opened_at.desc()).limit(limit)
        if user_id is not None:
            query = query.where(Incident.user_id == user_id)
        if open_only:
            query = query.where(Incident.status.notin_(("resolved", "failed")))

        return [
            {
                "incident_id": r.id,
                "component_id": r.component_id,
                "triggering_po_id": r.triggering_po_id,
                "severity": r.severity,
                "status": r.status,
                "version": r.version,
                "hours_until_stockout": r.hours_until_stockout,
                "overall_confidence": r.overall_confidence,
                "value_at_risk": r.value_at_risk,
                "replan_count": r.replan_count,
                "opened_at": r.opened_at.isoformat(),
                "closed_at": r.closed_at.isoformat() if r.closed_at else None,
            }
            for r in session.scalars(query).all()
        ]


def save_evidence(
    incident_id: str,
    *,
    observations: list[Observation] | None = None,
    claims: list[Claim] | None = None,
    contradictions: list[Contradiction] | None = None,
    promises: list[SupplierPromise] | None = None,
) -> int:
    """Persist evidence so every downstream claim can cite a stored record.

    Uses merge semantics keyed on the record's own id, because reconciliation
    re-saves a claim whose status changed from unverified to contradicted and
    that must update the record rather than duplicate it.

    Returns:
        The number of records written or updated.
    """
    written = 0
    with session_scope() as session:
        def _upsert(record_id: str, kind: str, subject: str, source: str,
                    confidence: float, status: str, payload: dict[str, Any],
                    observed_at: Any = None) -> None:
            nonlocal written
            existing = session.get(EvidenceRecord, record_id)
            if existing is None:
                existing = EvidenceRecord(id=record_id)
                session.add(existing)
            existing.incident_id = incident_id
            existing.kind = kind
            existing.subject = subject[:200]
            existing.source = source
            existing.confidence = confidence
            existing.status = status
            existing.payload = payload
            existing.observed_at = observed_at
            written += 1

        for observation in observations or []:
            _upsert(
                observation.observation_id, "observation",
                f"{observation.entity_type}:{observation.entity_id}",
                observation.source.value, 1.0, "verified",
                observation.model_dump(mode="json"), observation.observed_at,
            )
        for claim in claims or []:
            _upsert(
                claim.claim_id, "claim", claim.subject, claim.source.value,
                claim.confidence, claim.status.value,
                claim.model_dump(mode="json"), claim.observed_at,
            )
        for contradiction in contradictions or []:
            _upsert(
                contradiction.contradiction_id, "contradiction",
                f"{contradiction.claim_a_id} vs {contradiction.claim_b_id}",
                contradiction.detected_by, contradiction.nli_score, "verified",
                contradiction.model_dump(mode="json"),
            )
        for promise in promises or []:
            _upsert(
                promise.promise_id, "promise", f"{promise.supplier_id}.promise",
                "supplier_message", promise.confidence,
                "unverified" if promise.is_vague else "verified",
                promise.model_dump(mode="json"),
            )
    return written


def load_evidence(incident_id: str, kind: str | None = None) -> list[dict[str, Any]]:
    """Return stored evidence for an incident, optionally filtered by kind."""
    with session_scope() as session:
        query = select(EvidenceRecord).where(EvidenceRecord.incident_id == incident_id)
        if kind:
            query = query.where(EvidenceRecord.kind == kind)
        return [
            {
                "evidence_id": r.id,
                "kind": r.kind,
                "subject": r.subject,
                "source": r.source,
                "confidence": r.confidence,
                "status": r.status,
                "payload": r.payload,
                "observed_at": r.observed_at.isoformat() if r.observed_at else None,
            }
            for r in session.scalars(query.order_by(EvidenceRecord.created_at.asc())).all()
        ]


def load_evidence_bundle(incident_id: str) -> EvidenceBundle:
    """Reconstruct the typed evidence bundle the council consumes."""
    stored = load_evidence(incident_id)
    return EvidenceBundle(
        incident_id=incident_id,
        created_by="IncidentRepository",
        claims=[
            Claim.model_validate(r["payload"]) for r in stored if r["kind"] == "claim"
        ],
        contradictions=[
            Contradiction.model_validate(r["payload"])
            for r in stored
            if r["kind"] == "contradiction"
        ],
        promises=[
            SupplierPromise.model_validate(r["payload"])
            for r in stored
            if r["kind"] == "promise"
        ],
    )
