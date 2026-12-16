"""Intake agent: validates raw reports, classifies the fault and flags hazards."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import Any

from pydantic import BaseModel, Field

from urbanrelay.agents.deps import SAFETY_PREAMBLE, Deps
from urbanrelay.geo import valid_coords
from urbanrelay.llm.base import LLMError
from urbanrelay.models import CATEGORIES, Category, IntakeResult, Report, event, utcnow
from urbanrelay.security import looks_like_injection
from urbanrelay.tracing import traceable

MAX_TEXT = 600

COMPLAINT_CATEGORY: dict[str, str] = {
    "street condition": "pothole_road",
    "highway condition": "pothole_road",
    "street light condition": "street_light",
    "traffic signal condition": "traffic_signal",
    "sidewalk condition": "sidewalk_curb",
    "curb condition": "sidewalk_curb",
    "water system": "water_main_hydrant",
    "sewer": "sewer_drainage",
    "damaged tree": "tree_hazard",
    "overgrown tree/branches": "tree_hazard",
    "dead/dying tree": "tree_hazard",
}
KEYWORD_CATEGORY: tuple[tuple[str, str], ...] = (
    (r"pot ?hole|cave[- ]?in|sinkhole|road surface|asphalt|pavement|street condition", "pothole_road"),
    (r"street ?lights?|street ?lamps?|lamp ?post|lamppost|light out", "street_light"),
    (r"traffic (signal|light)|signal (out|dark)|pedestrian signal|ped signal|controller", "traffic_signal"),
    (r"sidewalk|curb|kerb|trip hazard", "sidewalk_curb"),
    (
        r"hydrant|water main|main break|broken main|burst main|water leak|no water|gushing|leak",
        "water_main_hydrant",
    ),
    (r"sewer|catch basin|manhole|drain|flood|backup", "sewer_drainage"),
    (r"\btrees?\b|\bbranch(es)?\b|\blimbs?\b", "tree_hazard"),
)
# Hazard phrase -> canonical flag. Severe hazards are life-safety issues.
HAZARD_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"cave[- ]?in|sink ?hole|collapse", "cave_in"),
    (r"wire[s]? exposed|exposed wire|live wire|wires? down|sparking", "exposed_wiring"),
    (r"manhole (cover )?(missing|open)|missing manhole|open manhole", "open_manhole"),
    (r"water main|main break|broken main|burst main|gushing|geyser", "water_main_break"),
    (
        r"signal (out|dark)|all (lights|signals) out|traffic lights? (is |are )?(out|dark|off|not working)|signal not working",
        "signal_outage",
    ),
    (r"flood|backing up|sewer backup|backup", "flooding"),
    (r"hydrant running|hydrant (leaking|open)", "hydrant_running"),
    (
        r"trees? (is |are )?(down|fell|fallen|uprooted)|fallen (tree|branch|limb)|hanging (limb|branch)|(branch|limb|tree)e?s? (has |have )?(fallen|come down)",
        "fallen_tree",
    ),
    (r"blocking|blocked (lane|road|street)|road closed", "road_blocked"),
    (r"emergency", "declared_emergency"),
    (r"lamppost (damaged|knocked)|pole (down|leaning)|knocked down", "damaged_pole"),
)
HAZARD_FLAGS = {flag for _, flag in HAZARD_PATTERNS}
SEVERE_HAZARDS = {
    "cave_in",
    "exposed_wiring",
    "open_manhole",
    "water_main_break",
    "signal_outage",
    "fallen_tree",
}


def rules_category(report: Report) -> tuple[str, float]:
    ct = report.complaint_type.lower().strip()
    if ct in COMPLAINT_CATEGORY:
        return COMPLAINT_CATEGORY[ct], 0.95
    text = f"{report.complaint_type} {report.descriptor} {report.text}".lower()
    for pattern, cat in KEYWORD_CATEGORY:
        if re.search(pattern, text):
            return cat, 0.7
    return "other", 0.4


def rules_hazards(text: str) -> list[str]:
    low = text.lower()
    return [flag for pattern, flag in HAZARD_PATTERNS if re.search(pattern, low)]


def rules_severity(hazards: list[str]) -> int:
    if any(h in SEVERE_HAZARDS for h in hazards):
        return 5 if len(hazards) > 1 else 4
    return 3 if hazards else 2


def validate_report(report: Report, service_bbox: tuple[float, float, float, float] | None) -> str | None:
    if not (report.text.strip() or report.descriptor.strip() or report.complaint_type.strip()):
        return "empty report text"
    if not valid_coords(report.lat, report.lon):
        return "missing or invalid location"
    if service_bbox is not None:
        s, w, n, e = service_bbox
        if not (s <= report.lat <= n and w <= report.lon <= e):  # type: ignore[operator]
            return "outside service area"
    if report.created_at > utcnow() + timedelta(hours=1):
        return "timestamp in the future"
    return None


def service_bbox(deps: Deps, pad: float = 0.35) -> tuple[float, float, float, float] | None:
    crews = list(deps.store.crews.values())
    if not crews:
        return None
    lats, lons = [c.lat for c in crews], [c.lon for c in crews]
    return min(lats) - pad, min(lons) - pad, max(lats) + pad, max(lons) + pad


NOT_A_FAULT = "not recognisable as an infrastructure fault"
# Words that carry no information on their own. A report made only of these says nothing is wrong.
FILLER = set(
    "hi hello hey there test testing ok okay thanks thank you please yes no lol is are anyone someone just here you this my me it".split()
)


def describes_something(text: str) -> bool:
    """False for greetings, tests and symbols. Unfamiliar wording still counts as a description."""
    return any(w not in FILLER for w in re.findall(r"[^\W\d_]{2,}", text.lower()))


def rules_intake(report: Report, reject: str | None) -> IntakeResult:
    if reject:
        return IntakeResult(report_id=report.id, valid=False, reject_reason=reject, confidence=1.0)
    category, conf = rules_category(report)
    hazards = rules_hazards(f"{report.descriptor} {report.text}")
    # Wording the rules do not know is kept as "other", which a person must approve before a crew goes.
    if not describes_something(f"{report.complaint_type} {report.descriptor} {report.text}"):
        return IntakeResult(report_id=report.id, valid=False, reject_reason=NOT_A_FAULT, confidence=conf)
    summary = report.descriptor or report.text[:120] or report.complaint_type
    return IntakeResult(
        report_id=report.id,
        category=category,  # type: ignore[arg-type]
        hazards=hazards,
        severity=rules_severity(hazards),
        summary=summary[:160],
        confidence=conf,
    )


class _LLMIntakeItem(BaseModel):
    report_id: str
    is_infrastructure_fault: bool = True
    category: Category
    hazards: list[str] = Field(default_factory=list)
    severity: int = Field(ge=1, le=5)
    summary: str


class _LLMIntakeBatch(BaseModel):
    items: list[_LLMIntakeItem]


INTAKE_SYSTEM = f"""You are the intake agent of a city infrastructure repair dispatch system.
For every report decide: is it a physical problem in a public place that a city crew could repair, clear or make
safe (including debris, broken glass, spills and damaged street furniture); its category, or "other" if none fits; hazard flags; severity 1-5
(5 = immediate danger to life); and a one-line neutral summary (max 20 words).
Categories: {", ".join(CATEGORIES)}.
Hazard flags (use only these): cave_in, exposed_wiring, open_manhole, water_main_break, signal_outage, flooding,
hydrant_running, fallen_tree, road_blocked, declared_emergency, damaged_pole.
{SAFETY_PREAMBLE}"""


@traceable(name="intake_agent")
def run_intake(deps: Deps, run_id: str, reports: list[dict[str, Any]]) -> dict[str, Any]:
    parsed = [Report.model_validate(r) for r in reports]
    bbox = service_bbox(deps)
    results: dict[str, IntakeResult] = {}
    suspected: list[str] = []
    for r in parsed:
        r.text = r.text[:MAX_TEXT]
        results[r.id] = rules_intake(r, validate_report(r, bbox))
        if looks_like_injection(f"{r.text} {r.descriptor} {r.address}"):
            # The rules still triage the fault, but no model ever sees the reporter's wording.
            suspected.append(r.id)
            base = results[r.id]
            label = base.category.replace("_", " ")
            results[r.id] = base.model_copy(
                update={"injection_suspected": True, "summary": f"{label} report (wording withheld)"}
            )
            r.text = r.descriptor = f"{label} report (wording withheld)"
            r.address = ""

    events: list[dict[str, Any]] = []
    if suspected:
        events.append(
            event(
                run_id,
                "intake",
                "intake_flagged",
                f"{len(suspected)} report(s) tried to instruct the agents; handled by rules only.",
                report_ids=suspected,
            )
        )
    # The model also gets text the rules could not read (another script, slang); hard validation failures never.
    valid_ids = [
        rid
        for rid, res in results.items()
        if not res.injection_suspected and (res.valid or res.reject_reason == NOT_A_FAULT)
    ]
    if deps.llm.available and valid_ids:
        payload = [
            {"report_id": r.id, "text": r.text, "type": r.complaint_type, "detail": r.descriptor}
            for r in parsed
            if r.id in valid_ids
        ]
        try:
            batch, served = deps.llm.structured(
                INTAKE_SYSTEM, "Reports:\n" + json.dumps(payload, ensure_ascii=False), _LLMIntakeBatch
            )
            for item in batch.items:
                base = results.get(item.report_id)
                if item.report_id not in valid_ids or base is None:
                    continue  # never let the model resurrect a report that failed hard validation
                rule_hazards = set(base.hazards)
                hazards = sorted(rule_hazards | {h for h in item.hazards if h in HAZARD_FLAGS})
                results[item.report_id] = base.model_copy(
                    update={
                        "valid": item.is_infrastructure_fault,
                        "reject_reason": None
                        if item.is_infrastructure_fault
                        else "not an infrastructure fault",
                        # Structured complaint types are authoritative; the model classifies free text.
                        "category": base.category if base.confidence >= 0.9 else item.category,
                        "hazards": hazards,
                        "severity": max(item.severity, rules_severity(hazards)),
                        "summary": item.summary[:160] or base.summary,
                        "confidence": max(base.confidence, 0.8),
                        "served_by": served,
                    }
                )
        except LLMError as exc:
            events.append(event(run_id, "intake", "error", f"LLM intake failed, rules used: {exc}"[:300]))

    rejected = [res for res in results.values() if not res.valid]
    hazardous = [res for res in results.values() if res.valid and res.hazards]
    events.append(
        event(
            run_id,
            "intake",
            "intake_done",
            f"Validated {len(results)} reports: {len(results) - len(rejected)} accepted, "
            f"{len(rejected)} rejected, {len(hazardous)} with hazards.",
            results=[r.model_dump(mode="json") for r in results.values()],
        )
    )
    out: dict[str, Any] = {"intake": [r.model_dump(mode="json") for r in results.values()], "events": events}
    if suspected:
        out["reports"] = [r.model_dump(mode="json") for r in parsed]
    return out
