"""The browser engine (frontend/src/engine) ports these rules; both suites check the same fixture."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from urbanrelay.agents.intake import NOT_A_FAULT, rules_category, rules_hazards, rules_intake, rules_severity
from urbanrelay.agents.prioritizer import rule_score
from urbanrelay.models import Context, CriticalSite, Incident, Report, SimilarCase, level_for_score, utcnow

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "parity.json").read_text())


@pytest.mark.parametrize("case", FIXTURE["texts"], ids=lambda c: (c["text"] or c["descriptor"])[:30])
def test_text_rules_match_fixture(case):
    r = Report(
        id="x",
        created_at=utcnow(),
        complaint_type=case["complaint_type"],
        descriptor=case["descriptor"] or case["text"][:80],
        text=case["text"],
    )
    assert rules_category(r) == (case["category"], case["confidence"])
    hz = rules_hazards(f"{r.descriptor} {r.text}")
    assert hz == case["hazards"]
    assert rules_severity(hz) == case["severity"]


@pytest.mark.parametrize("case", FIXTURE["scores"], ids=lambda c: c["category"])
def test_scores_match_fixture(case):
    inc = Incident(
        id="I",
        category=case["category"],
        lat=40.7,
        lon=-73.9,
        report_ids=[f"r{i}" for i in range(case["report_count"])],
        first_seen=utcnow(),
        last_seen=utcnow(),
        hazards=case["hazards"],
    )
    ctx = Context(
        incident_id="I",
        weather=case.get("weather"),
        critical_sites=[CriticalSite(**s) for s in case.get("critical_sites", [])],
        repeat_requests=case.get("repeat_requests", 0),
        similar_cases=[
            SimilarCase(summary="s", category=case["category"], outcome=o, similarity=0.5)
            for o in case.get("similar_outcomes", [])
        ],
    )
    score, _ = rule_score(inc, ctx)
    assert score == pytest.approx(case["score"], abs=0.11)
    assert level_for_score(score) == case["level"]


def test_unrecognisable_free_text_is_rejected_but_structured_types_are_not():
    free = Report(
        id="a", created_at=utcnow(), text="hello there", descriptor="hello there", lat=40.7, lon=-73.9
    )
    assert rules_intake(free, None).reject_reason == NOT_A_FAULT
    typed = Report(
        id="b", created_at=utcnow(), complaint_type="Unknown Type", descriptor="x", lat=40.7, lon=-73.9
    )
    assert rules_intake(typed, None).valid
