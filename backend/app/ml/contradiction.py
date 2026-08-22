"""Contradiction detection between claims — Feature 1 truth reconciliation.

Uses `cross-encoder/nli-deberta-v3-base`, a natural-language inference model
that labels a premise/hypothesis pair as contradiction, entailment or neutral.
The resource map ranks this above asking a language model to judge, for a
concrete reason: NLI returns a calibrated score for a *pair*, which makes the
decision reproducible and inspectable, whereas an LLM's opinion varies with
phrasing and cannot be compared across incidents.

The model runs locally on CPU. It is loaded lazily on first use so importing
this module — which the API does at startup — costs nothing, and a machine
without the weights cached still starts.

Structured evidence is checked *before* the model runs. "The shipment has
dispatched" versus a carrier feed showing no pickup scan is not a linguistic
judgement; it is a fact comparison, and deciding it with a neural network when
a boolean is available would be strictly worse.
"""

from __future__ import annotations

import threading
from typing import Any, Literal

from app.logging_setup import log_error, log_event, timed

MODEL_NAME = "cross-encoder/nli-deberta-v3-base"

# The model card's label order for this checkpoint.
LABELS: tuple[str, str, str] = ("contradiction", "entailment", "neutral")

# Below this the pair is treated as merely different rather than contradictory.
# Set deliberately high: a false contradiction sends the Supplier Diplomat to
# challenge a supplier who did nothing wrong, which costs credibility and a
# tool call.
CONTRADICTION_THRESHOLD = 0.60

_model: Any = None
_tokenizer: Any = None
_load_lock = threading.Lock()
_load_failed = False


def _ensure_loaded() -> bool:
    """Load the NLI model once, returning whether it is usable.

    Thread-safe because the four council planners and the investigation loop
    can reach contradiction checking concurrently. A load failure is recorded
    once and then reported cheaply, so a missing model degrades the system to
    rule-based checks instead of raising on every claim pair.
    """
    global _model, _tokenizer, _load_failed
    if _model is not None:
        return True
    if _load_failed:
        return False

    with _load_lock:
        if _model is not None:
            return True
        if _load_failed:
            return False
        try:
            with timed("system", "NLIModel", f"loading {MODEL_NAME}"):
                import torch
                from transformers import AutoModelForSequenceClassification, AutoTokenizer

                _tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)
                model = AutoModelForSequenceClassification.from_pretrained(MODEL_NAME)
                model.eval()
                # Inference only; no gradients are ever needed.
                torch.set_grad_enabled(False)
                _model = model
            return True
        except Exception as exc:
            _load_failed = True
            log_error(
                "NLIModel",
                "NLI model unavailable; falling back to structured evidence checks only",
                exc,
            )
            return False


def infer(premise: str, hypothesis: str) -> tuple[Literal["contradiction", "entailment", "neutral"], float]:
    """Classify the relationship between two statements.

    Args:
        premise: the established statement, e.g. a verified tracking fact.
        hypothesis: the statement under test, e.g. a supplier's claim.

    Returns:
        The label and its probability. Returns `("neutral", 0.0)` when the
        model is unavailable, so callers need no special case — an
        undetectable contradiction is simply not asserted.
    """
    if not _ensure_loaded():
        return "neutral", 0.0

    try:
        import torch

        inputs = _tokenizer(
            premise, hypothesis, return_tensors="pt", truncation=True, max_length=256
        )
        logits = _model(**inputs).logits[0]
        probabilities = torch.softmax(logits, dim=-1).tolist()
        index = max(range(len(probabilities)), key=lambda i: probabilities[i])
        return LABELS[index], round(probabilities[index], 4)  # type: ignore[return-value]
    except Exception as exc:
        log_error("NLIModel", "NLI inference failed", exc,
                  data={"premise": premise[:120], "hypothesis": hypothesis[:120]})
        return "neutral", 0.0


# Wording that asserts dispatch has already happened. Only these can be
# contradicted by an absent pickup scan.
_ASSERTED_DISPATCH = (
    "have dispatched", "has dispatched", "we dispatched", "was dispatched",
    "have despatched", "has despatched", "have shipped", "has shipped",
    "we shipped", "was shipped", "handed over", "with the carrier",
    "has been collected", "was collected", "picked up", "on its way",
    "in transit", "is dispatched", "already dispatched",
)

# Wording that states an intention or expectation rather than an accomplished
# fact. "We should be able to dispatch soon" is vague, not false: the correct
# response is to demand specifics, not to accuse the supplier of lying.
_HEDGED_OR_FUTURE = (
    "should be able", "will dispatch", "will ship", "plan to", "planning to",
    "expect to", "expecting to", "hope to", "aim to", "intend to",
    "shortly", "soon", "is being", "are being", "being completed",
    "we can dispatch", "could dispatch", "may dispatch", "would dispatch",
)


def classify_dispatch_assertion(claim_text: str) -> Literal["asserted", "hedged", "none"]:
    """Decide whether a message asserts dispatch, merely intends it, or neither.

    Separated out because the distinction drives two different behaviours in
    Feature 2: an asserted dispatch that tracking disproves earns an
    evidence-backed challenge, whereas a hedged intention earns a request for
    the missing quantity, date and reference.
    """
    text = claim_text.lower()
    asserted = any(phrase in text for phrase in _ASSERTED_DISPATCH)
    hedged = any(phrase in text for phrase in _HEDGED_OR_FUTURE)

    if asserted and not hedged:
        return "asserted"
    if asserted and hedged:
        # Both present, e.g. "we have dispatched part and will ship the rest".
        # The assertion is still checkable, so it is treated as asserted.
        return "asserted"
    if hedged:
        return "hedged"
    return "none"


def check_dispatch_claim_against_tracking(
    claim_text: str, tracking: dict[str, Any]
) -> tuple[bool, str, float]:
    """Decide whether a dispatch claim is contradicted by the carrier feed.

    This is the specification's headline example: the supplier says the
    shipment has dispatched, the carrier shows a label created and no pickup.

    Only an *asserted* dispatch can be contradicted. A hedged intention makes
    no factual claim about the past, so no amount of missing carrier scans
    disproves it — the earlier version of this function treated the two alike
    and falsely accused a supplier who had only said "we should be able to
    dispatch most of the order soon".

    Args:
        claim_text: the supplier's assertion.
        tracking: the result of `tracking.read`.

    Returns:
        `(is_contradicted, reason, confidence)`.
    """
    assertion = classify_dispatch_assertion(claim_text)

    if assertion == "none":
        return False, "message makes no dispatch claim", 0.0
    if assertion == "hedged":
        # Vague, not false. Feature 2 handles this as a missing-information
        # case rather than a credibility case.
        return False, "message states an intention to dispatch, not an accomplished dispatch", 0.0

    if tracking.get("physically_moved"):
        return False, "carrier scans confirm physical movement", 0.95

    latest = tracking.get("latest_event") or "no scans at all"
    hours = tracking.get("hours_since_last_scan")
    reason = (
        f"supplier asserts dispatch but carrier shows '{latest}' with no pickup scan"
        + (f" ({hours:.1f}h since last scan)" if isinstance(hours, (int, float)) else "")
    )

    # Structured evidence is decisive here. The NLI model is still run so the
    # audit trail carries a model-scored comparison alongside the fact check.
    premise = (
        f"The carrier tracking record shows the latest event is '{latest}' "
        f"and the shipment has not been picked up."
    )
    label, score = infer(premise, claim_text)

    confidence = 0.96 if label != "contradiction" else max(0.96, score)
    log_event(
        "calculation",
        "TruthEngine",
        "asserted dispatch contradicted by tracking evidence",
        data={"nli_label": label, "nli_score": score, "verdict": "contradicted"},
    )
    return True, reason, confidence


def compare_claims(claim_a: str, claim_b: str) -> tuple[bool, str, float]:
    """Compare two free-text claims for contradiction.

    Used for supplier statements that have no structured counterpart — for
    example an earlier "600 units will dispatch today" against a later "we
    expect packaging to finish tomorrow", which the specification names as a
    case the model should flag for Evidence Agent review.
    """
    label, score = infer(claim_a, claim_b)
    if label == "contradiction" and score >= CONTRADICTION_THRESHOLD:
        return True, f"NLI classified the statements as contradictory ({score:.2f})", score

    # Contradiction is asymmetric in NLI, so an unflagged pair is retried with
    # the arguments reversed before being cleared.
    reverse_label, reverse_score = infer(claim_b, claim_a)
    if reverse_label == "contradiction" and reverse_score >= CONTRADICTION_THRESHOLD:
        return True, f"NLI classified the statements as contradictory ({reverse_score:.2f})", reverse_score

    return False, f"no contradiction detected (best: {label} {score:.2f})", score


def model_status() -> dict[str, Any]:
    """Report model availability for the health endpoint and the UI."""
    return {
        "model": MODEL_NAME,
        "loaded": _model is not None,
        "failed": _load_failed,
        "threshold": CONTRADICTION_THRESHOLD,
    }
