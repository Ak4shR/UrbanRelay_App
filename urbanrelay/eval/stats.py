"""Uncertainty for the evaluation: bootstrap intervals over reports, paired between the two systems."""

from __future__ import annotations

from typing import Any

import numpy as np
from sklearn.metrics import roc_auc_score

from urbanrelay.eval.metrics import LABELLED, ReportDecision

Arrays = dict[str, np.ndarray]


def _arrays(decisions: list[ReportDecision]) -> Arrays:
    return {
        "sent": np.array([d.dispatched and d.truth_outcome in LABELLED for d in decisions]),
        "repaired": np.array([d.truth_outcome == "repaired" for d in decisions]),
        "scored": np.array([d.truth_outcome in {"repaired", "not_found", "duplicate"} for d in decisions]),
        "score": np.array([0.0 if d.duplicate else d.score for d in decisions]),
    }


def _precision(a: Arrays, idx: np.ndarray) -> float:
    sent = a["sent"][idx]
    return float(a["repaired"][idx][sent].mean()) if sent.any() else float("nan")


def _auc(a: Arrays, idx: np.ndarray) -> float:
    keep = idx[a["scored"][idx]]
    y = a["repaired"][keep]
    return float(roc_auc_score(y, a["score"][keep])) if 0 < y.sum() < len(y) else float("nan")


MEASURES = {"dispatch_precision": _precision, "actionability_auc": _auc}


def _interval(values: np.ndarray) -> list[float] | None:
    ok = values[~np.isnan(values)]
    if len(ok) < 0.9 * len(values):
        return None  # too few usable resamples to say anything
    return [round(float(v), 3) for v in np.percentile(ok, [2.5, 97.5])]


def compare(
    system: list[ReportDecision], baseline: list[ReportDecision], samples: int = 2000, seed: int = 7
) -> dict[str, Any]:
    """95% intervals per system and for the difference. Both see the same resampled reports."""
    if [d.report_id for d in system] != [d.report_id for d in baseline]:
        raise ValueError("system and baseline must score the same reports in the same order")
    if not system:
        return {}
    sys_a, base_a, n = _arrays(system), _arrays(baseline), len(system)
    rng = np.random.default_rng(seed)
    draws = [rng.integers(0, n, n) for _ in range(samples)]
    out: dict[str, Any] = {}
    for name, fn in MEASURES.items():
        s = np.array([fn(sys_a, i) for i in draws])
        b = np.array([fn(base_a, i) for i in draws])
        diff = _interval(s - b)
        if diff is None:
            verdict = "not enough data"
        elif diff[0] > 0:
            verdict = "system better"
        elif diff[1] < 0:
            verdict = "baseline better"
        else:
            verdict = "no clear difference"
        out[name] = {
            "system_ci": _interval(s),
            "baseline_ci": _interval(b),
            "difference_ci": diff,
            "verdict": verdict,
        }
    return out
