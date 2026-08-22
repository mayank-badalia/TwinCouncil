"""Append-only, hash-linked decision ledger — Feature 5, sub-feature 6.

Every state-changing event in the system lands here. Each entry stores the hash
of the entry before it, so altering an earlier record — an explanation, a
rejected plan, who approved what — invalidates every hash that follows. That is
what makes the trail tamper *evident* without needing a blockchain at all; the
local chain anchor in `receipts.py` is a supporting demonstration on top of
this, not a substitute for it.

Two properties are enforced at the database level rather than in code:

* `(incident_id, sequence)` is unique, so two concurrent writers cannot both
  claim position 7 in the chain. The loser retries and re-links.
* `entry_hash` is globally unique, which catches an accidental replay of an
  identical event.

Writes run at SERIALIZABLE isolation because appending to a chain is exactly
the operation that must not interleave: two writers reading sequence 6 and both
writing sequence 7 would fork the ledger.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select

from app.contracts import AuditEvent
from app.db.models import AuditEntry
from app.db.session import serializable_scope, session_scope
from app.logging_setup import log_event

# First link in every incident's chain. A fixed value rather than a random one
# so a verifier can check the chain from its start without extra state.
GENESIS_HASH = "0x" + "0" * 64


def _compute_entry_hash(
    *,
    incident_id: str,
    sequence: int,
    actor: str,
    action: str,
    category: str,
    payload: dict[str, Any],
    previous_hash: str,
    recorded_at: str,
) -> str:
    """Hash one ledger entry over its content and its predecessor.

    Canonical JSON with sorted keys, so the same logical entry always produces
    the same hash regardless of dictionary ordering — otherwise verification
    would fail spuriously on a round trip through the database.
    """
    body = json.dumps(
        {
            "incident_id": incident_id,
            "sequence": sequence,
            "actor": actor,
            "action": action,
            "category": category,
            "payload": payload,
            "previous_hash": previous_hash,
            "recorded_at": recorded_at,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return "0x" + hashlib.sha256(body.encode()).hexdigest()


def append(
    *,
    incident_id: str,
    actor: str,
    action: str,
    category: str,
    payload: dict[str, Any] | None = None,
    input_hash: str | None = None,
    output_hash: str | None = None,
    evidence_ids: list[str] | None = None,
    incident_version: int = 1,
) -> AuditEvent:
    """Append one event to an incident's chain.

    Args:
        incident_id: the incident this belongs to.
        actor: the agent, tool or human responsible.
        action: what happened, e.g. "incident_opened".
        category: coarse grouping for filtering in the audit view.
        payload: the event's data; stored in full and hashed.
        input_hash: hash of what the actor consumed, when relevant.
        output_hash: hash of what the actor produced, when relevant.
        evidence_ids: evidence records supporting this event.
        incident_version: incident version at the time of writing.

    Returns:
        The written `AuditEvent`, including its position and hash.
    """
    payload = payload or {}
    evidence_ids = evidence_ids or []

    with serializable_scope() as session:
        last = session.scalars(
            select(AuditEntry)
            .where(AuditEntry.incident_id == incident_id)
            .order_by(AuditEntry.sequence.desc())
            .limit(1)
        ).first()

        sequence = 0 if last is None else last.sequence + 1
        previous_hash = GENESIS_HASH if last is None else last.entry_hash
        recorded_at = datetime.now(UTC)

        # Serialised through the same coercion the payload will be stored with,
        # so the hash covers exactly what is persisted rather than a richer
        # in-memory object that would not round-trip.
        stored_payload = json.loads(json.dumps(payload, default=str))

        entry_hash = _compute_entry_hash(
            incident_id=incident_id,
            sequence=sequence,
            actor=actor,
            action=action,
            category=category,
            payload=stored_payload,
            previous_hash=previous_hash,
            recorded_at=recorded_at.isoformat(),
        )

        event = AuditEvent(
            sequence=sequence,
            incident_id=incident_id,
            actor=actor,
            action=action,
            category=category,
            payload=stored_payload,
            input_hash=input_hash,
            output_hash=output_hash,
            evidence_ids=evidence_ids,
            incident_version=incident_version,
            previous_hash=previous_hash,
            entry_hash=entry_hash,
            recorded_at=recorded_at,
        )

        session.add(
            AuditEntry(
                id=event.event_id,
                incident_id=incident_id,
                sequence=sequence,
                actor=actor,
                action=action,
                category=category,
                incident_version=incident_version,
                payload=stored_payload,
                input_hash=input_hash,
                output_hash=output_hash,
                previous_hash=previous_hash,
                entry_hash=entry_hash,
                recorded_at=recorded_at,
            )
        )

    log_event(
        "system",
        "AuditAgent",
        f"ledger #{sequence}: {action}",
        incident_id=incident_id,
        data={"actor": actor, "category": category, "hash": entry_hash[:12]},
    )
    return event


def read_trail(incident_id: str) -> list[dict[str, Any]]:
    """Return an incident's full chain in order, for the Audit Trail screen."""
    with session_scope() as session:
        entries = session.scalars(
            select(AuditEntry)
            .where(AuditEntry.incident_id == incident_id)
            .order_by(AuditEntry.sequence.asc())
        ).all()
        return [
            {
                "sequence": e.sequence,
                "event_id": e.id,
                "actor": e.actor,
                "action": e.action,
                "category": e.category,
                "payload": e.payload,
                "input_hash": e.input_hash,
                "output_hash": e.output_hash,
                "previous_hash": e.previous_hash,
                "entry_hash": e.entry_hash,
                "incident_version": e.incident_version,
                "recorded_at": e.recorded_at.isoformat(),
            }
            for e in entries
        ]


def verify_chain(incident_id: str) -> tuple[bool, str, int]:
    """Recompute every hash and confirm the chain has not been altered.

    This is the check that gives the ledger its value: it detects both a
    modified payload and a deleted entry, because either breaks the link to
    every subsequent record.

    Returns:
        `(is_intact, explanation, entries_checked)`.
    """
    entries = read_trail(incident_id)
    if not entries:
        return True, "no entries recorded for this incident", 0

    expected_previous = GENESIS_HASH
    for index, entry in enumerate(entries):
        if entry["sequence"] != index:
            return False, (
                f"sequence gap at position {index}: found {entry['sequence']}, "
                f"expected {index} — an entry was removed"
            ), index

        if entry["previous_hash"] != expected_previous:
            return False, (
                f"broken link at entry {entry['sequence']}: recorded predecessor "
                f"{entry['previous_hash'][:14]} does not match actual "
                f"{expected_previous[:14]}"
            ), index

        recomputed = _compute_entry_hash(
            incident_id=incident_id,
            sequence=entry["sequence"],
            actor=entry["actor"],
            action=entry["action"],
            category=entry["category"],
            payload=entry["payload"],
            previous_hash=entry["previous_hash"],
            recorded_at=entry["recorded_at"],
        )
        if recomputed != entry["entry_hash"]:
            return False, (
                f"entry {entry['sequence']} ('{entry['action']}') has been modified "
                f"since it was written"
            ), index

        expected_previous = entry["entry_hash"]

    return True, f"chain intact across {len(entries)} entries", len(entries)


def chain_head(incident_id: str) -> str:
    """Hash of the newest entry — what a decision receipt anchors on chain."""
    with session_scope() as session:
        head = session.scalars(
            select(AuditEntry.entry_hash)
            .where(AuditEntry.incident_id == incident_id)
            .order_by(AuditEntry.sequence.desc())
            .limit(1)
        ).first()
        return head or GENESIS_HASH


def entry_count(incident_id: str) -> int:
    """Number of entries recorded for an incident."""
    with session_scope() as session:
        return int(
            session.scalar(
                select(func.count(AuditEntry.id)).where(
                    AuditEntry.incident_id == incident_id
                )
            )
            or 0
        )
