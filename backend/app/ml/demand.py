"""Demand anomaly detection — Feature 1, sub-feature 4.

A consumption spike shortens the stockout clock, so the radar must notice one
rather than assuming the baseline rate holds. The resource map ranks
IsolationForest first *conditionally*: "a rolling z-score is more honest than
ML if fewer than roughly 30 historical periods exist."

That condition is enforced here rather than ignored. With enough history the
IsolationForest runs; below the threshold the function falls back to a rolling
z-score and says so in the returned note. Reporting a model's verdict on eight
data points would be presenting noise as inference.
"""

from __future__ import annotations

import statistics

from app.logging_setup import log_error, log_event

# Below this many observations an IsolationForest is fitting noise.
MIN_HISTORY_FOR_MODEL = 30

# How many recent days constitute "current" demand.
RECENT_WINDOW = 5

# Z-score beyond which recent demand is called anomalous.
Z_THRESHOLD = 2.0

# Relative jump that counts as a spike regardless of variance, for series so
# stable that any deviation produces an enormous z-score.
RELATIVE_SPIKE = 0.20


def detect_demand_anomaly(
    history: list[float], *, baseline: float
) -> tuple[bool, str | None, float]:
    """Decide whether recent consumption has departed from its own history.

    Args:
        history: daily consumption, oldest first.
        baseline: the component's configured daily consumption.

    Returns:
        `(is_anomalous, note, observed_recent_rate)`. The note names the method
        used, so a figure derived from the fallback is never mistaken for a
        model result.
    """
    if len(history) < RECENT_WINDOW + 2:
        return False, None, baseline

    recent = history[-RECENT_WINDOW:]
    prior = history[:-RECENT_WINDOW]
    recent_rate = statistics.fmean(recent)

    if not prior:
        return False, None, recent_rate

    prior_mean = statistics.fmean(prior)
    relative_change = (recent_rate - prior_mean) / prior_mean if prior_mean else 0.0

    if len(history) >= MIN_HISTORY_FOR_MODEL:
        anomalous, method = _isolation_forest_verdict(prior, recent)
    else:
        anomalous, method = _zscore_verdict(prior, recent_rate)

    # A statistical outlier that is *lower* than baseline is not a supply risk,
    # so only upward departures raise the flag.
    if anomalous and relative_change > 0 and abs(relative_change) >= RELATIVE_SPIKE * 0.5:
        note = (
            f"demand up {relative_change:+.0%} over the last {RECENT_WINDOW} days "
            f"({recent_rate:.0f} vs {prior_mean:.0f} units/day, detected by {method})"
        )
        log_event(
            "calculation",
            "DemandAnomalyModel",
            "consumption anomaly detected",
            data={
                "method": method,
                "recent_rate": round(recent_rate, 1),
                "prior_mean": round(prior_mean, 1),
                "change": f"{relative_change:+.1%}",
            },
            level="warning",
        )
        return True, note, recent_rate

    return False, None, recent_rate


def _isolation_forest_verdict(prior: list[float], recent: list[float]) -> tuple[bool, str]:
    """Fit an IsolationForest on prior demand and score the recent window.

    Falls back to the z-score on any failure, because a missing or misbehaving
    model must not stop the stockout clock being computed.
    """
    try:
        import numpy as np
        from sklearn.ensemble import IsolationForest

        train = np.asarray(prior, dtype=float).reshape(-1, 1)
        test = np.asarray(recent, dtype=float).reshape(-1, 1)

        # contamination fixed rather than "auto" so the same history always
        # yields the same verdict; a demo that flips between runs is unusable.
        forest = IsolationForest(
            n_estimators=120, contamination=0.05, random_state=42
        ).fit(train)

        predictions = forest.predict(test)
        outlier_share = float((predictions == -1).mean())
        # Anomalous when most of the recent window reads as outlying, not just
        # a single unusual day.
        return outlier_share >= 0.6, "IsolationForest"
    except Exception as exc:
        log_error("DemandAnomalyModel", "IsolationForest failed, using z-score", exc)
        return _zscore_verdict(prior, statistics.fmean(recent))


def _zscore_verdict(prior: list[float], recent_rate: float) -> tuple[bool, str]:
    """Rolling z-score fallback for short histories."""
    if len(prior) < 2:
        return False, "insufficient history"
    mean = statistics.fmean(prior)
    stdev = statistics.pstdev(prior)
    if stdev == 0:
        # A perfectly flat series: any movement at all is a real change.
        return abs(recent_rate - mean) > 0, "flat-series comparison"
    z = (recent_rate - mean) / stdev
    return abs(z) >= Z_THRESHOLD, f"rolling z-score (z={z:.1f})"
