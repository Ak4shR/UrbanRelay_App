"""Prioritiser agent: scores urgency 0-100 (P1-P4) with an evidence-backed rationale.

A transparent rule score is always computed. With an LLM available the model sees the evidence and
the rule score and returns its own judgement; on a critic revision it also sees the critique.
Critic-imposed minimum levels are enforced after the model answers.
"""

from __future__ import annotations

import json
import math
from typing import Any

from pydantic import BaseModel, Field

from urbanrelay.agents.deps import SAFETY_PREAMBLE, Deps
from urbanrelay.agents.intake import SEVERE_HAZARDS
from urbanrelay.llm.base import LLMError
from urbanrelay.models import (
    LEVEL_ORDER,
    Context,
    CriticIssue,
    Incident,
    PriorityAssessment,
    event,
    level_floor_score,
)
from urbanrelay.tracing import traceable

CATEGORY_BASE = {
    "water_main_hydrant": 42,
    "traffic_signal": 40,
    "sewer_drainage": 34,
    "tree_hazard": 32,
    "pothole_road": 30,
    "street_light": 24,
    "sidewalk_curb": 20,
    "other": 18,
}
PRECEDENT_OUTCOMES = {"repaired", "not_found", "duplicate", "referred"}
SENSITIVE_SITES = {"school", "kindergarten", "hospital", "clinic", "nursing_home"}


def rule_score(inc: Incident, ctx: Context | None) -> tuple[float, list[str]]:
    score = float(CATEGORY_BASE.get(inc.category, 18))
    factors = [f"base {inc.category.replace('_', ' ')} risk"]
    severe = [h for h in inc.hazards if h in SEVERE_HAZARDS]
    other = [h for h in inc.hazards if h not in SEVERE_HAZARDS]
    if severe:
        score += 20 + 6 * (len(severe) - 1)
        factors.append("hazard: " + ", ".join(h.replace("_", " ") for h in severe))
    if other:
        score += 6 * len(other)
        factors.append("aggravating: " + ", ".join(h.replace("_", " ") for h in other))
    if inc.report_count > 1:
        bump = min(16.0, 7 * math.log2(inc.report_count))
        score += bump
        factors.append(f"{inc.report_count} independent reports")
    if ctx is not None:
        near_sensitive = [s for s in ctx.critical_sites if s.kind in SENSITIVE_SITES and s.distance_m <= 150]
        if near_sensitive:
            score += 8
            factors.append(f"near {near_sensitive[0].kind.replace('_', ' ')} ({near_sensitive[0].name})")
        weather = ctx.weather or {}
        if weather.get("freeze_thaw") and inc.category in {
            "pothole_road",
            "water_main_hydrant",
            "sidewalk_curb",
        }:
            score += 6
            factors.append("freeze-thaw weather")
        if (weather.get("precip_24h_mm") or 0) >= 10 and inc.category in {"sewer_drainage", "tree_hazard"}:
            score += 8
            factors.append("heavy rain")
        if ctx.repeat_requests >= 2:
            score += min(10, 3 * ctx.repeat_requests)
            factors.append(f"repeat location ({ctx.repeat_requests} prior requests)")
        # Precedent from vector memory: how similar, already-closed requests actually ended.
        known = [c for c in ctx.similar_cases if c.outcome in PRECEDENT_OUTCOMES]
        if len(known) >= 2:
            real = sum(1 for c in known if c.outcome == "repaired") / len(known)
            if real <= 0.34:
                score -= 12
                factors.append(
                    f"precedent: only {round(real * 100)}% of similar past requests were real faults"
                )
            elif real >= 0.66:
                score += 8
                factors.append(f"precedent: {round(real * 100)}% of similar past requests needed a repair")
    return max(0.0, min(100.0, round(score, 1))), factors


class _LLMPriority(BaseModel):
    incident_id: str
    score: float = Field(ge=0, le=100)
    rationale: str
    factors: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)


class _LLMPriorityBatch(BaseModel):
    items: list[_LLMPriority]


PRIORITY_SYSTEM = f"""You are the prioritiser agent of a city infrastructure repair dispatch system.
Score each incident's repair urgency from 0 to 100. Bands: 80-100 = P1 (life-safety, crew within 4h);
60-79 = P2 (within 24h); 35-59 = P3 (within 72h); 0-34 = P4 (schedule).
Weigh: hazards to life and traffic, number of independent reports, vulnerable sites nearby (schools,
hospitals), weather that worsens the fault, repeat failures, and what similar past cases turned out to be.
Each item gets a 1-3 sentence rationale citing the specific evidence, the key factors, and a confidence 0-1.
A rule-based reference score is supplied; depart from it when the evidence justifies it.
If critic feedback is present, address every point explicitly.
{SAFETY_PREAMBLE}"""


def _brief(inc: Incident, ctx: Context | None, ref: float) -> dict[str, Any]:
    return {
        "incident_id": inc.id,
        "category": inc.category,
        "summary": inc.summary,
        "hazards": inc.hazards,
        "reports": inc.report_count,
        "context": {
            "risk_factors": ctx.risk_factors if ctx else [],
            "notes": (ctx.notes if ctx else "")[:400],
            "weather": ctx.weather if ctx else None,
            "critical_sites": [s.model_dump() for s in (ctx.critical_sites if ctx else [])][:3],
            "similar_cases": [c.model_dump() for c in (ctx.similar_cases if ctx else [])][:3],
        },
        "rule_reference_score": ref,
    }


@traceable(name="prioritizer_agent")
def run_prioritizer(
    deps: Deps,
    run_id: str,
    incidents: list[dict[str, Any]],
    contexts: dict[str, Any],
    previous: dict[str, Any] | None = None,
    issues: list[dict[str, Any]] | None = None,
    revision: int = 0,
) -> dict[str, Any]:
    incs = [Incident.model_validate(i) for i in incidents]
    ctxs = {k: Context.model_validate(v) for k, v in (contexts or {}).items()}
    crit = [CriticIssue.model_validate(i) for i in (issues or []) if i.get("target") == "prioritizer"]
    floors: dict[str, str] = {}
    feedback: dict[str, list[str]] = {}
    for issue in crit:
        if issue.incident_id:
            feedback.setdefault(issue.incident_id, []).append(f"{issue.message} {issue.suggestion}".strip())
            if issue.min_level and (
                issue.incident_id not in floors
                or LEVEL_ORDER[issue.min_level] < LEVEL_ORDER[floors[issue.incident_id]]
            ):
                floors[issue.incident_id] = issue.min_level

    # On a revision only the criticised incidents are re-scored; the rest keep their assessment.
    targets = [i for i in incs if revision == 0 or i.id in feedback or not previous or i.id not in previous]
    assessments: dict[str, PriorityAssessment] = {
        k: PriorityAssessment.model_validate(v) for k, v in (previous or {}).items()
    }
    events: list[dict[str, Any]] = []

    for inc in targets:
        score, factors = rule_score(inc, ctxs.get(inc.id))
        rationale = "Rule score from: " + "; ".join(factors) + "."
        assessments[inc.id] = PriorityAssessment(
            incident_id=inc.id,
            score=score,
            level="P4",
            rationale=rationale,
            factors=factors,
            confidence=0.6 if len(factors) <= 2 else 0.72,
            revision=revision,
        )

    if deps.llm.available and targets:
        payload = []
        for inc in targets:
            brief = _brief(inc, ctxs.get(inc.id), assessments[inc.id].score)
            if inc.id in feedback:
                brief["critic_feedback"] = feedback[inc.id]
                if previous and inc.id in previous:
                    brief["your_previous_score"] = previous[inc.id]["score"]
            payload.append(brief)
        try:
            batch, served = deps.llm.structured(
                PRIORITY_SYSTEM, "Incidents:\n" + json.dumps(payload, default=str), _LLMPriorityBatch
            )
            for item in batch.items:
                if item.incident_id not in assessments or item.incident_id not in {t.id for t in targets}:
                    continue
                assessments[item.incident_id] = PriorityAssessment(
                    incident_id=item.incident_id,
                    score=round(item.score, 1),
                    level="P4",
                    rationale=item.rationale.strip()[:600] or assessments[item.incident_id].rationale,
                    factors=[f[:120] for f in item.factors][:8] or assessments[item.incident_id].factors,
                    confidence=item.confidence,
                    revision=revision,
                    served_by=served,
                )
        except LLMError as exc:
            events.append(
                event(run_id, "prioritizer", "error", f"LLM scoring failed, rules used: {exc}"[:300])
            )

    # Reflection: apply the critic's minimum levels deterministically.
    for inc_id, floor in floors.items():
        a = assessments.get(inc_id)
        if a and LEVEL_ORDER[a.level] > LEVEL_ORDER[floor]:
            new_score = max(a.score, level_floor_score(floor) + 2)
            assessments[inc_id] = a.model_copy(
                update={
                    "score": new_score,
                    "level": floor,
                    "rationale": a.rationale
                    + f" Raised to {floor} after critic review: {feedback[inc_id][0]}",
                }
            )
            assessments[inc_id] = PriorityAssessment.model_validate(assessments[inc_id].model_dump())

    dist = {lvl: sum(1 for a in assessments.values() if a.level == lvl) for lvl in ("P1", "P2", "P3", "P4")}
    verb = "Re-scored" if revision else "Scored"
    events.append(
        event(
            run_id,
            "prioritizer",
            "revision" if revision else "priorities_set",
            f"{verb} {len(targets)} incidents: P1 {dist['P1']}, P2 {dist['P2']}, P3 {dist['P3']}, P4 {dist['P4']}",
            assessments=[assessments[t.id].model_dump(mode="json") for t in targets],
            revision=revision,
        )
    )
    return {"assessments": {k: v.model_dump(mode="json") for k, v in assessments.items()}, "events": events}
