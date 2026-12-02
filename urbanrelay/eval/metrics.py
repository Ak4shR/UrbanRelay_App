"""Metrics comparing dispatch decisions with what the city's repair records say actually happened."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.stats import spearmanr
from sklearn.metrics import roc_auc_score

from urbanrelay.models import CATEGORY_DEPARTMENT


@dataclass
class ReportDecision:
    """One system's decision about one real report."""

    report_id: str
    category: str
    score: float
    duplicate: bool  # merged into an incident that another report already opened
    dispatched: bool  # this report caused a crew dispatch
    truth_agency: str | None
    truth_outcome: str
    hours_to_close: float | None


def _safe(x: float | None) -> float | None:
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), 4)


def prf(pred: Sequence[bool], truth: Sequence[bool]) -> dict[str, float | None]:
    tp = sum(1 for p, t in zip(pred, truth, strict=True) if p and t)
    fp = sum(1 for p, t in zip(pred, truth, strict=True) if p and not t)
    fn = sum(1 for p, t in zip(pred, truth, strict=True) if not p and t)
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = 2 * precision * recall / (precision + recall) if precision and recall else (0.0 if tp + fn else None)
    return {"precision": _safe(precision), "recall": _safe(recall), "f1": _safe(f1), "support": tp + fn}


def compute_metrics(decisions: list[ReportDecision]) -> dict[str, Any]:
    n = len(decisions)
    if n == 0:
        return {"reports": 0}
    routed = [d for d in decisions if d.truth_agency in {"DOT", "DEP", "DPR"}]
    routing = (
        sum(1 for d in routed if CATEGORY_DEPARTMENT.get(d.category) == d.truth_agency) / len(routed)
        if routed
        else None
    )
    dup = prf([d.duplicate for d in decisions], [d.truth_outcome == "duplicate" for d in decisions])

    dispatches = [d for d in decisions if d.dispatched]
    useful = [d for d in dispatches if d.truth_outcome == "repaired"]
    wasted = [d for d in dispatches if d.truth_outcome in {"duplicate", "not_found"}]

    # A report merged as a duplicate makes no separate claim on a crew, so its effective score is 0.
    def eff(d: ReportDecision) -> float:
        return 0.0 if d.duplicate else d.score

    labelled = [d for d in decisions if d.truth_outcome in {"repaired", "not_found", "duplicate"}]
    y = [1 if d.truth_outcome == "repaired" else 0 for d in labelled]
    auc = roc_auc_score(y, [eff(d) for d in labelled]) if len(set(y)) == 2 else None

    timed = [d for d in decisions if d.truth_outcome == "repaired" and d.hours_to_close is not None]
    rho = None
    if len(timed) >= 8 and len({eff(d) for d in timed}) > 1:
        rho = spearmanr([eff(d) for d in timed], [-d.hours_to_close for d in timed]).statistic  # type: ignore[operator]

    return {
        "reports": n,
        "routing_accuracy": _safe(routing),
        "duplicate_detection": dup,
        "crew_dispatches": len(dispatches),
        "dispatch_precision": _safe(len(useful) / len(dispatches)) if dispatches else None,
        "wasted_dispatch_rate": _safe(len(wasted) / len(dispatches)) if dispatches else None,
        "actionability_auc": _safe(auc),
        "urgency_spearman": _safe(rho),
        "score_mean": _safe(float(np.mean([d.score for d in decisions]))),
    }
