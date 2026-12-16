"""LLM-only baseline: one model call per batch, no clustering, tools, memory, critic or optimiser.

Without an API key the baseline degrades to a single-pass rules triage (category + keyword
hazards, every report dispatched), so the comparison still runs in CI.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field

from urbanrelay.agents.deps import SAFETY_PREAMBLE
from urbanrelay.agents.intake import SEVERE_HAZARDS, rules_category, rules_hazards
from urbanrelay.agents.prioritizer import CATEGORY_BASE
from urbanrelay.eval.metrics import ReportDecision
from urbanrelay.llm.base import LLMError
from urbanrelay.llm.router import LLMRouter
from urbanrelay.models import CATEGORIES, Category, Report


class _BaseItem(BaseModel):
    report_id: str
    category: Category
    score: float = Field(ge=0, le=100)
    duplicate_of: str | None = None
    rationale: str = ""


class _BaseBatch(BaseModel):
    items: list[_BaseItem]


BASELINE_SYSTEM = f"""You triage city infrastructure fault reports in one pass. For each report give its
category ({", ".join(CATEGORIES)}), an urgency score 0-100 (80+ = within 4 hours, 60-79 = 24h,
35-59 = 72h, below 35 = schedule), and duplicate_of = the report_id of an earlier report in this list
describing the same fault (or null). Add a one-sentence rationale. {SAFETY_PREAMBLE}"""


def _rules_item(r: Report) -> tuple[str, float]:
    cat, _ = rules_category(r)
    hazards = rules_hazards(f"{r.descriptor} {r.text}")
    score = CATEGORY_BASE.get(cat, 18) + (20 if any(h in SEVERE_HAZARDS for h in hazards) else 0)
    return cat, float(score)


def run_baseline(
    llm: LLMRouter, batch: list[Report]
) -> tuple[list[ReportDecision], list[dict[str, Any]], str]:
    preds: dict[str, tuple[str, float, str | None, str]] = {}
    served = "rules-single-pass"
    if llm.available:
        payload = [
            {
                "report_id": r.id,
                "text": r.text,
                "address": r.address,
                "lat": r.lat,
                "lon": r.lon,
                "created_at": r.created_at.isoformat(),
            }
            for r in batch
        ]
        try:
            out, served = llm.structured(BASELINE_SYSTEM, "Reports:\n" + json.dumps(payload), _BaseBatch)
            for item in out.items:
                preds[item.report_id] = (item.category, item.score, item.duplicate_of, item.rationale)
        except LLMError:
            served = "rules-single-pass (LLM failed)"
    decisions, rationales = [], []
    for r in batch:
        cat, score, dup_of, why = preds.get(r.id) or (*_rules_item(r), None, "")
        dup = bool(dup_of) and dup_of != r.id
        truth = r.truth
        decisions.append(
            ReportDecision(
                report_id=r.id,
                category=cat,
                score=score,
                duplicate=dup,
                dispatched=not dup,
                truth_agency=truth.agency if truth else None,
                truth_outcome=truth.outcome if truth else "open",
                hours_to_close=truth.hours_to_close if truth else None,
                covered=True,  # it sends a crew for every fault and ignores how many crews exist
            )
        )
        if why:
            rationales.append({"report_id": r.id, "text": r.text, "score": score, "rationale": why})
    return decisions, rationales, served
