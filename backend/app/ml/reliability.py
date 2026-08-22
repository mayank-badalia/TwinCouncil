"""Supplier reliability prediction — Feature 2, and an input to Feature 3's risk planner.

Predicts the probability that a supplier will actually meet the commitment it
is about to make, rather than trusting the date it quotes.

The resource map is explicit about when a model is honest here: gradient
boosting "only when seeded labeled history is adequate", and "with tiny data, a
transparent weighted reliability score ranks above fake ML". That judgement is
enforced in code. `train()` refuses to fit below `MIN_TRAINING_ROWS` and the
predictor falls back to a transparent weighted score whose components are
returned alongside the number, so a caller can always see what drove it.

Every prediction carries `basis` — `"model"` or `"weighted_score"` — and that
label is propagated to the UI. A figure derived from a model trained on seeded
history must never be presented as if it were measured production accuracy.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from app.db.models import Supplier, SupplierPerformanceHistory
from app.db.session import session_scope
from app.logging_setup import log_error, log_event, timed

# Below this many labelled deliveries a fitted model is memorising noise.
MIN_TRAINING_ROWS = 120

# Rank correlation the model must achieve against known supplier reliability
# before it is trusted. Accuracy alone is not enough: a model can score well
# overall while ordering suppliers wrongly, and ordering is what every
# downstream planner actually consumes.
MIN_RANK_CORRELATION = 0.80

# Accuracy is deliberately NOT a gate here, and the reason is worth stating.
#
# Every delivery outcome is a weighted coin flip at the supplier's true on-time
# rate, and every supplier in this catalogue sits above 0.5. That makes "always
# predict on-time" the Bayes-optimal classifier: measured on this data the
# theoretical ceiling and the majority-class baseline are both 0.769, so the
# maximum accuracy any model can gain is zero. An earlier version demanded a
# three-point accuracy improvement and rejected a perfectly good model for
# failing to achieve the impossible.
#
# What the system actually consumes is a *probability* — the optimiser weights
# allocations by it and the twin draws against it. So the gates below measure
# the two things that matter for that use: is the probability better calibrated
# than assuming the base rate, and does it order suppliers correctly.

# The model's Brier score must improve on always predicting the base rate by
# at least this fraction. Brier rewards being both calibrated and sharp.
MIN_BRIER_IMPROVEMENT = 0.02

# Features the model sees. Kept explicit rather than inferred so the ordering
# is stable between training and inference — a silent column reorder would
# produce confident nonsense.
FEATURE_NAMES = [
    "promised_days",
    "promised_quantity",
    "distance_km",
    "response_hours",
    "was_expedited",
    "had_contradiction",
    "historical_on_time_rate",
    "quality_score",
]

_model: Any = None
_model_lock = threading.Lock()
_model_metadata: dict[str, Any] = {}
# Set once training has been attempted, whether or not a model survived the
# quality gate. Without it a rejected model leaves `_model` as None and every
# subsequent prediction refits the whole dataset — the fallback path would be
# more expensive than the model it replaced.
_training_attempted = False


@dataclass
class ReliabilityPrediction:
    """A reliability estimate and the reasoning behind it."""

    supplier_id: str
    probability: float
    basis: str
    factors: dict[str, float] = field(default_factory=dict)
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        """Serialisable form, including the basis label the UI must display."""
        return {
            "supplier_id": self.supplier_id,
            "probability": round(self.probability, 4),
            "basis": self.basis,
            "factors": {k: round(v, 4) for k, v in self.factors.items()},
            "note": self.note,
        }


def _load_training_data() -> tuple[list[list[float]], list[int], dict[str, Any]]:
    """Assemble the feature matrix from closed historical deliveries."""
    with session_scope() as session:
        rows = session.execute(
            select(SupplierPerformanceHistory, Supplier)
            .join(Supplier, Supplier.id == SupplierPerformanceHistory.supplier_id)
        ).all()

        features: list[list[float]] = []
        labels: list[int] = []
        for history, supplier in rows:
            features.append([
                float(history.promised_days),
                float(history.promised_quantity),
                float(history.distance_km),
                float(history.response_hours),
                1.0 if history.was_expedited else 0.0,
                1.0 if history.had_contradiction else 0.0,
                float(supplier.on_time_delivery_rate),
                float(supplier.quality_score),
            ])
            labels.append(1 if history.on_time else 0)

    positive_rate = sum(labels) / len(labels) if labels else 0.0
    return features, labels, {"rows": len(labels), "positive_rate": positive_rate}


def train(force: bool = False) -> dict[str, Any]:
    """Fit the reliability model on seeded delivery history.

    Args:
        force: refit even if a model is already loaded.

    Returns:
        Metadata including row count, holdout accuracy and whether a model was
        actually produced. When there is too little data the function returns
        `trained: False` rather than fitting something misleading.
    """
    global _model, _model_metadata, _training_attempted

    with _model_lock:
        if _training_attempted and not force:
            return _model_metadata
        _training_attempted = True

        features, labels, stats = _load_training_data()

        if stats["rows"] < MIN_TRAINING_ROWS:
            _model_metadata = {
                "trained": False,
                "reason": (
                    f"only {stats['rows']} labelled deliveries, below the "
                    f"{MIN_TRAINING_ROWS} needed for a model to be meaningful"
                ),
                **stats,
            }
            log_event(
                "system", "ReliabilityModel",
                "insufficient history; using transparent weighted score",
                data=_model_metadata, level="warning",
            )
            return _model_metadata

        # Both classes must be present or the classifier learns a constant.
        if len(set(labels)) < 2:
            _model_metadata = {
                "trained": False,
                "reason": "history contains only one outcome class",
                **stats,
            }
            return _model_metadata

        try:
            with timed("system", "ReliabilityModel",
                       f"training on {stats['rows']} deliveries") as span:
                import numpy as np
                from sklearn.ensemble import HistGradientBoostingClassifier
                from sklearn.model_selection import train_test_split

                X = np.asarray(features, dtype=float)
                y = np.asarray(labels, dtype=int)

                # Stratified so the holdout keeps the real on-time/late balance;
                # an unstratified split on skewed data reports a flattering
                # accuracy that would not survive contact with a real supplier.
                X_train, X_test, y_train, y_test = train_test_split(
                    X, y, test_size=0.25, random_state=42, stratify=y
                )
                # Monotonic constraints encode what is not in doubt: a
                # supplier with a better track record, better quality, or no
                # history of contradicting itself cannot be predicted LESS
                # likely to deliver. Without them the model was free to invert
                # the ranking to fit noise, and did — rating the supplier
                # currently failing us above the most reliable one.
                #
                #  +1 must increase the prediction, -1 must decrease it,
                #   0 unconstrained.
                monotonic = np.zeros(len(FEATURE_NAMES), dtype=int)
                monotonic[FEATURE_NAMES.index("historical_on_time_rate")] = 1
                monotonic[FEATURE_NAMES.index("quality_score")] = 1
                monotonic[FEATURE_NAMES.index("had_contradiction")] = -1
                monotonic[FEATURE_NAMES.index("response_hours")] = -1

                model = HistGradientBoostingClassifier(
                    max_iter=200,
                    max_depth=4,
                    learning_rate=0.06,
                    monotonic_cst=monotonic,
                    early_stopping=True,
                    validation_fraction=0.15,
                    random_state=42,
                ).fit(X_train, y_train)

                accuracy = float(model.score(X_test, y_test))
                baseline = max(float(y_test.mean()), 1.0 - float(y_test.mean()))

                # Brier score: mean squared error of the predicted probability.
                # Lower is better. The reference is predicting the training base
                # rate for everyone, which is what "no model" would give you.
                probabilities = model.predict_proba(X_test)[:, 1]
                model_brier = float(np.mean((probabilities - y_test) ** 2))
                base_rate = float(y_train.mean())
                baseline_brier = float(np.mean((base_rate - y_test) ** 2))
                brier_improvement = (
                    (baseline_brier - model_brier) / baseline_brier
                    if baseline_brier > 0 else 0.0
                )
                beats_baseline = brier_improvement >= MIN_BRIER_IMPROVEMENT

                # Accuracy cannot detect an inverted ranking, and ranking is
                # what every downstream planner consumes. This checks the model
                # against each supplier's known true on-time rate directly.
                rank_correlation = _rank_correlation_against_truth(model)
                ranks_correctly = rank_correlation >= MIN_RANK_CORRELATION
                span.add(
                    accuracy=round(accuracy, 3),
                    brier=round(model_brier, 4),
                    baseline_brier=round(baseline_brier, 4),
                    brier_gain=f"{brier_improvement:+.1%}",
                    rank_corr=round(rank_correlation, 3),
                )

                if not beats_baseline or not ranks_correctly:
                    # The gate that matters. A model that cannot outperform
                    # "always predict the majority class" has learned noise, and
                    # on this dataset it actively inverted the supplier ranking
                    # — predicting the delaying supplier as more reliable than
                    # the best one. Shipping it because it is nominally ML would
                    # make every downstream risk decision worse. The transparent
                    # weighted score is used instead.
                    _model = None
                    if not beats_baseline:
                        reason = (
                            f"Brier score {model_brier:.4f} improves on the "
                            f"base-rate prediction ({baseline_brier:.4f}) by only "
                            f"{brier_improvement:+.1%}, below the required "
                            f"{MIN_BRIER_IMPROVEMENT:.0%} — the probabilities carry "
                            f"no more information than assuming the average"
                        )
                    else:
                        reason = (
                            f"supplier ranking correlates only {rank_correlation:+.2f} "
                            f"with known reliability, below the required "
                            f"{MIN_RANK_CORRELATION:.2f} — the model would mis-order "
                            f"suppliers for every planner downstream"
                        )
                    _model_metadata = {
                        "trained": False,
                        "reason": f"{reason} — rejected in favour of the weighted score",
                        "rejected_model_accuracy": round(accuracy, 4),
                        "brier_score": round(model_brier, 4),
                        "baseline_brier": round(baseline_brier, 4),
                        "brier_improvement": round(brier_improvement, 4),
                        "rank_correlation": round(rank_correlation, 4),
                        **stats,
                    }
                    log_event(
                        "system", "ReliabilityModel",
                        "trained model rejected: does not beat majority-class baseline",
                        data=_model_metadata, level="warning",
                    )
                    return _model_metadata

                _model = model
                _model_metadata = {
                    "trained": True,
                    "model": "HistGradientBoostingClassifier (monotonic)",
                    "holdout_accuracy": round(accuracy, 4),
                    "majority_class_baseline": round(baseline, 4),
                    "accuracy_note": (
                        "accuracy is not a gate here — the outcome is a weighted "
                        "coin flip, so the Bayes-optimal classifier and the "
                        "majority-class baseline coincide"
                    ),
                    "brier_score": round(model_brier, 4),
                    "baseline_brier": round(baseline_brier, 4),
                    "brier_improvement": round(brier_improvement, 4),
                    "rank_correlation": round(rank_correlation, 4),
                    "features": FEATURE_NAMES,
                    "data_source": "seeded historical deliveries, not production data",
                    **stats,
                }
                return _model_metadata

        except Exception as exc:
            log_error("ReliabilityModel", "training failed", exc)
            _model_metadata = {"trained": False, "reason": str(exc)[:200], **stats}
            return _model_metadata


def _rank_correlation_against_truth(model: Any) -> float:
    """Spearman correlation between predicted and known supplier reliability.

    Scores every supplier on one identical commitment, so the only thing that
    varies is the supplier. A model that ranks them in the right order scores
    near +1; the earlier gradient-boosted model scored negative here while
    posting a respectable accuracy, which is exactly why accuracy alone is not
    a sufficient gate.
    """
    try:
        import numpy as np

        with session_scope() as session:
            suppliers = session.scalars(select(Supplier)).all()
            rows = [
                (
                    s.id,
                    s.on_time_delivery_rate,
                    [
                        7.0, 300.0, 600.0, s.avg_response_hours, 0.0, 0.0,
                        s.on_time_delivery_rate, s.quality_score,
                    ],
                )
                for s in suppliers
            ]

        if len(rows) < 3:
            return 0.0

        predicted = model.predict_proba(
            np.asarray([r[2] for r in rows], dtype=float)
        )[:, 1]
        truth = np.asarray([r[1] for r in rows], dtype=float)

        def rank(values: Any) -> Any:
            order = np.argsort(values)
            ranks = np.empty(len(values))
            ranks[order] = np.arange(len(values))
            return ranks

        n = len(rows)
        d_squared = float(np.sum((rank(truth) - rank(predicted)) ** 2))
        return 1.0 - (6.0 * d_squared) / (n * (n * n - 1))
    except Exception as exc:
        log_error("ReliabilityModel", "rank check failed; treating as failed", exc)
        return 0.0


def _weighted_score(
    *, on_time_rate: float, quality_score: float, promised_days: float,
    distance_km: float, had_contradiction: bool, is_expedited: bool,
) -> tuple[float, dict[str, float]]:
    """Transparent fallback score, with its components exposed.

    Every term is something a procurement manager would recognise as a reason,
    which is the point: when there is not enough data for a model, an
    explainable number beats an opaque one.
    """
    factors = {
        # Historical on-time rate dominates, as it should.
        "historical_on_time": on_time_rate * 0.55,
        "quality": quality_score * 0.15,
        # Very short promises are less credible; very long ones have more room
        # to slip. The sweet spot sits around a week.
        "lead_time_realism": (
            0.15 * math.exp(-((promised_days - 7.0) ** 2) / 50.0)
        ),
        # Distance adds transit risk, saturating around 2000km.
        "proximity": 0.10 * math.exp(-distance_km / 1200.0),
        "responsiveness": 0.05,
    }
    score = sum(factors.values())

    if had_contradiction:
        # A supplier previously caught contradicting itself is materially less
        # trustworthy on a fresh promise.
        penalty = 0.18
        factors["contradiction_penalty"] = -penalty
        score -= penalty
    if is_expedited:
        # Expedited commitments are met less often than standard ones.
        penalty = 0.05
        factors["expedite_penalty"] = -penalty
        score -= penalty

    return max(0.02, min(0.98, score)), factors


def predict(
    *,
    supplier_id: str,
    promised_days: float,
    promised_quantity: int,
    distance_km: float = 0.0,
    is_expedited: bool = False,
    incident_id: str | None = None,
) -> ReliabilityPrediction:
    """Estimate the probability a supplier meets the commitment under discussion.

    Args:
        supplier_id: the supplier being considered.
        promised_days: lead time being quoted.
        promised_quantity: units being committed.
        distance_km: distance to the plant, from routing.
        is_expedited: whether expedited shipping is part of the offer.
        incident_id: for the live log.

    Returns:
        A `ReliabilityPrediction` whose `basis` states how it was derived.
    """
    with session_scope() as session:
        supplier = session.get(Supplier, supplier_id)
        if supplier is None:
            return ReliabilityPrediction(
                supplier_id=supplier_id, probability=0.5, basis="unknown_supplier",
                note="supplier not in catalogue; assuming no information",
            )
        on_time_rate = supplier.on_time_delivery_rate
        quality_score = supplier.quality_score
        response_hours = supplier.avg_response_hours

        # Whether this supplier has been caught contradicting itself before.
        had_contradiction = bool(
            session.scalars(
                select(SupplierPerformanceHistory.id).where(
                    SupplierPerformanceHistory.supplier_id == supplier_id,
                    SupplierPerformanceHistory.had_contradiction.is_(True),
                ).limit(1)
            ).first()
        )

    metadata = train()

    if metadata.get("trained") and _model is not None:
        try:
            import numpy as np

            vector = np.asarray([[
                float(promised_days), float(promised_quantity), float(distance_km),
                float(response_hours), 1.0 if is_expedited else 0.0,
                1.0 if had_contradiction else 0.0, float(on_time_rate),
                float(quality_score),
            ]], dtype=float)
            probability = float(_model.predict_proba(vector)[0][1])

            prediction = ReliabilityPrediction(
                supplier_id=supplier_id,
                probability=probability,
                basis="model",
                factors={
                    "historical_on_time_rate": on_time_rate,
                    "quality_score": quality_score,
                    "promised_days": promised_days,
                    "distance_km": distance_km,
                    "had_prior_contradiction": 1.0 if had_contradiction else 0.0,
                },
                note=(
                    f"GradientBoosting trained on {metadata['rows']} seeded historical "
                    f"deliveries (holdout accuracy {metadata['holdout_accuracy']:.0%}); "
                    f"seeded data, not production-measured"
                ),
            )
            log_event(
                "calculation", "ReliabilityModel",
                f"{supplier_id} reliability {probability:.0%}",
                incident_id=incident_id,
                data={"basis": "model", "promised_days": promised_days},
            )
            return prediction
        except Exception as exc:
            log_error("ReliabilityModel", "inference failed, using weighted score", exc)

    probability, factors = _weighted_score(
        on_time_rate=on_time_rate, quality_score=quality_score,
        promised_days=promised_days, distance_km=distance_km,
        had_contradiction=had_contradiction, is_expedited=is_expedited,
    )
    prediction = ReliabilityPrediction(
        supplier_id=supplier_id, probability=probability, basis="weighted_score",
        factors=factors,
        note=metadata.get("reason", "transparent weighted score over supplier history"),
    )
    log_event(
        "calculation", "ReliabilityModel",
        f"{supplier_id} reliability {probability:.0%}",
        incident_id=incident_id, data={"basis": "weighted_score"},
    )
    return prediction


def model_status() -> dict[str, Any]:
    """Report training status for the health endpoint and the UI."""
    return dict(_model_metadata) or {"trained": False, "reason": "not yet trained"}
