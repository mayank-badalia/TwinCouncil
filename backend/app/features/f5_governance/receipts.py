"""Decision receipts — Feature 5, sub-feature 6, on-chain half.

Anchors four hashes on a local chain: the incident snapshot the decision rested
on, the plan selected, the approval given, and the audit log at that moment.

What this is for, and what it is not for. The specification is explicit that
blockchain should not store inventory or replace the ERP, and the resource map
ranks a PostgreSQL append-only hash chain *above* a blockchain as the
operational ledger. That ordering is respected here: `ledger.py` is the
authoritative, queryable record, and this module adds an anchor that a third
party could check without trusting our database.

Failure is never fatal. If the chain is unreachable the receipt is stored with
`chain_error` populated and the incident continues — losing an anchor is a
weaker guarantee, not a broken recovery.
"""

from __future__ import annotations

from typing import Any

from app.config import settings
from app.contracts import DecisionReceipt, RecoveryPlan, TournamentResult, hash_payload
from app.db.models import ReceiptRecord
from app.db.session import session_scope
from app.features.f5_governance import ledger
from app.logging_setup import log_event

# Minimal contract ABI: one function that stores four hashes against an
# incident id and emits an event. Deliberately tiny — the chain's only job is
# to make the hashes tamper-evident.
DECISION_RECEIPT_ABI: list[dict[str, Any]] = [
    {
        "inputs": [
            {"internalType": "string", "name": "incidentId", "type": "string"},
            {"internalType": "bytes32", "name": "inputHash", "type": "bytes32"},
            {"internalType": "bytes32", "name": "planHash", "type": "bytes32"},
            {"internalType": "bytes32", "name": "approvalHash", "type": "bytes32"},
            {"internalType": "bytes32", "name": "auditHash", "type": "bytes32"},
        ],
        "name": "recordDecision",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function",
    }
]


def _to_bytes32(value: str) -> bytes:
    """Convert a `0x`-prefixed SHA-256 hex string into 32 bytes."""
    return bytes.fromhex(value.removeprefix("0x"))[:32].ljust(32, b"\0")


def anchor_decision(
    *,
    incident_id: str,
    plan: RecoveryPlan,
    tournament: TournamentResult,
    approved: bool,
) -> DecisionReceipt:
    """Hash the decision and anchor it on the local chain.

    Args:
        incident_id: the incident being decided.
        plan: the executed plan.
        tournament: the tournament that selected it.
        approved: whether a human authorised it.

    Returns:
        A persisted `DecisionReceipt`. `tx_hash` is None and `chain_error` is
        populated when anchoring failed.
    """
    from app.db import repo

    incident = repo.load_incident(incident_id)
    input_snapshot_hash = incident.content_hash() if incident else hash_payload({})
    selected_plan_hash = plan.content_hash()
    approval_hash = hash_payload({
        "approved": approved,
        "required_roles": plan.required_approvals,
        "cost": plan.estimated_cost,
    })
    audit_log_hash = ledger.chain_head(incident_id)

    receipt = DecisionReceipt(
        incident_id=incident_id,
        input_snapshot_hash=input_snapshot_hash,
        selected_plan_hash=selected_plan_hash,
        approval_hash=approval_hash,
        audit_log_hash=audit_log_hash,
    )

    if settings.chain_enabled:
        receipt = _write_to_chain(receipt)
    else:
        receipt = receipt.model_copy(update={
            "chain_error": "chain anchoring disabled by configuration"
        })

    with session_scope() as session:
        session.add(ReceiptRecord(
            incident_id=incident_id,
            input_snapshot_hash=receipt.input_snapshot_hash,
            selected_plan_hash=receipt.selected_plan_hash,
            approval_hash=receipt.approval_hash,
            audit_log_hash=receipt.audit_log_hash,
            tx_hash=receipt.tx_hash,
            block_number=receipt.block_number,
            contract_address=receipt.contract_address,
            chain_error=receipt.chain_error,
        ))

    ledger.append(
        incident_id=incident_id, actor="AuditAgent",
        action="decision_receipt_created", category="ledger",
        payload={
            "input_snapshot_hash": receipt.input_snapshot_hash,
            "selected_plan_hash": receipt.selected_plan_hash,
            "approval_hash": receipt.approval_hash,
            "audit_log_hash": receipt.audit_log_hash,
            "tx_hash": receipt.tx_hash,
            "chain_error": receipt.chain_error,
        },
    )

    log_event(
        "chain", "AuditAgent",
        (
            f"decision receipt anchored in block {receipt.block_number}"
            if receipt.tx_hash
            else f"decision receipt recorded off-chain: {receipt.chain_error}"
        ),
        incident_id=incident_id,
        data={
            "plan_hash": selected_plan_hash[:14],
            "audit_head": audit_log_hash[:14],
            "tx": receipt.tx_hash,
        },
        level="info" if receipt.tx_hash else "warning",
    )
    return receipt


def _write_to_chain(receipt: DecisionReceipt) -> DecisionReceipt:
    """Send the receipt to the local Hardhat node, degrading on any failure."""
    try:
        from web3 import Web3

        web3 = Web3(Web3.HTTPProvider(settings.chain_rpc_url, request_kwargs={"timeout": 8}))
        if not web3.is_connected():
            return receipt.model_copy(update={
                "chain_error": f"no local chain at {settings.chain_rpc_url}"
            })

        account = web3.eth.account.from_key(settings.chain_private_key)

        if not settings.chain_contract_address:
            # No contract deployed. The hashes still go on chain as calldata on
            # a zero-value self-transaction, which is enough to timestamp them
            # immutably without requiring a deployment step for the demo.
            payload = ":".join([
                receipt.incident_id,
                receipt.input_snapshot_hash,
                receipt.selected_plan_hash,
                receipt.approval_hash,
                receipt.audit_log_hash,
            ]).encode()
            transaction = {
                "from": account.address,
                "to": account.address,
                "value": 0,
                "data": web3.to_hex(payload),
                "nonce": web3.eth.get_transaction_count(account.address),
                "gas": 200_000,
                "gasPrice": web3.eth.gas_price,
                "chainId": web3.eth.chain_id,
            }
            signed = account.sign_transaction(transaction)
            tx_hash = web3.eth.send_raw_transaction(signed.raw_transaction)
            recept = web3.eth.wait_for_transaction_receipt(tx_hash, timeout=15)
            return receipt.model_copy(update={
                "tx_hash": recept["transactionHash"].hex(),
                "block_number": recept["blockNumber"],
                "contract_address": None,
            })

        contract = web3.eth.contract(
            address=Web3.to_checksum_address(settings.chain_contract_address),
            abi=DECISION_RECEIPT_ABI,
        )
        transaction = contract.functions.recordDecision(
            receipt.incident_id,
            _to_bytes32(receipt.input_snapshot_hash),
            _to_bytes32(receipt.selected_plan_hash),
            _to_bytes32(receipt.approval_hash),
            _to_bytes32(receipt.audit_log_hash),
        ).build_transaction({
            "from": account.address,
            "nonce": web3.eth.get_transaction_count(account.address),
            "gas": 300_000,
            "gasPrice": web3.eth.gas_price,
            "chainId": web3.eth.chain_id,
        })
        signed = account.sign_transaction(transaction)
        tx_hash = web3.eth.send_raw_transaction(signed.raw_transaction)
        recept = web3.eth.wait_for_transaction_receipt(tx_hash, timeout=15)
        return receipt.model_copy(update={
            "tx_hash": recept["transactionHash"].hex(),
            "block_number": recept["blockNumber"],
            "contract_address": settings.chain_contract_address,
        })

    except Exception as exc:
        return receipt.model_copy(update={
            "chain_error": f"{type(exc).__name__}: {str(exc)[:180]}"
        })


def verify_receipt(incident_id: str) -> dict[str, Any]:
    """Re-derive the hashes and confirm the stored receipt still matches.

    Detects the tampering the receipt exists to catch: an audit log rewritten
    after the fact no longer hashes to the anchored value.
    """
    from sqlalchemy import select

    from app.db import repo

    with session_scope() as session:
        record = session.scalars(
            select(ReceiptRecord)
            .where(ReceiptRecord.incident_id == incident_id)
            .order_by(ReceiptRecord.anchored_at.desc())
        ).first()
        if record is None:
            return {"verified": False, "reason": "no receipt recorded"}
        stored = {
            "input_snapshot_hash": record.input_snapshot_hash,
            "selected_plan_hash": record.selected_plan_hash,
            "audit_log_hash": record.audit_log_hash,
            "tx_hash": record.tx_hash,
        }

    chain_intact, chain_message, entries = ledger.verify_chain(incident_id)
    incident = repo.load_incident(incident_id)

    mismatches = []
    if incident is not None and incident.content_hash() != stored["input_snapshot_hash"]:
        # Expected whenever the incident advanced after the decision — the
        # receipt anchors the state at decision time, not the latest state.
        mismatches.append(
            "incident state has changed since the decision was anchored "
            "(expected if the incident progressed)"
        )

    return {
        "verified": chain_intact,
        "audit_chain": chain_message,
        "entries": entries,
        "anchored_audit_head": stored["audit_log_hash"],
        "current_audit_head": ledger.chain_head(incident_id),
        "audit_head_matches": stored["audit_log_hash"] == ledger.chain_head(incident_id),
        "tx_hash": stored["tx_hash"],
        "notes": mismatches,
    }
