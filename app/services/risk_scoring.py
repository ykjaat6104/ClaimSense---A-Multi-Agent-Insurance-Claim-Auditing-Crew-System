from __future__ import annotations

from typing import Any


def _clamp01(x: Any) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, v))


def compute_risk_score(mediator: dict[str, Any]) -> int:
    """Weighted risk score 0–100 from mediator factor signals."""
    cov = _clamp01(mediator.get("coverage_violation"))
    inv = _clamp01(mediator.get("invoice_anomaly"))
    tim = _clamp01(mediator.get("timing_suspicion"))
    miss = _clamp01(mediator.get("missing_docs"))
    hist = _clamp01(mediator.get("historical_pattern"))

    # Contradictory evidence is uncertainty, not the same as confirmed fraud.
    base_risk = cov * 30 + inv * 25 + tim * 20 + miss * 15 + hist * 10
    uncertainty = _clamp01(mediator.get("uncertainty"))
    uncertainty_adjustment = uncertainty * 8
    raw = base_risk + uncertainty_adjustment
    return int(max(0, min(100, round(raw))))


def fraud_probability_from_mediator(mediator: dict[str, Any], risk_score: int) -> int:
    fp = mediator.get("fraud_probability")
    if fp is None:
        return int(round(risk_score * 0.75))
    try:
        value = float(fp)
        if value > 1.0:
            value = value / 100.0
        return int(max(0, min(100, round(value * 100 if value <= 1.0 else value))))
    except (TypeError, ValueError):
        return int(round(risk_score * 0.75))
