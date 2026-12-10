"""Regenerate tests/fixtures/parity.json from the Python rules.

Both test suites check it: pytest (Python must still produce it) and vitest (the browser engine must
produce the same). Run this after changing any rule, then make the TypeScript port agree.
"""

from __future__ import annotations

import json
from pathlib import Path

from urbanrelay.agents.intake import rules_category, rules_hazards, rules_severity
from urbanrelay.agents.prioritizer import rule_score
from urbanrelay.models import Context, CriticalSite, Incident, Report, SimilarCase, level_for_score, utcnow

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "parity.json"

TEXTS = [
    ("", "", "Manhole cover missing and sewer flooding the street"),
    ("", "", "Water gushing from a broken main on 5th Ave"),
    ("", "", "Traffic light dark at the junction, cars not stopping"),
    ("", "", "Street light out on our block for a week"),
    ("", "", "Big pothole, cars swerving into the bike lane"),
    ("", "", "Sinkhole opened in the road, lane blocked"),
    ("", "", "Fallen tree across the road after the storm, wires down"),
    ("", "", "Cracked sidewalk slab is a trip hazard"),
    ("", "", "Hydrant running for two days"),
    ("", "", "Lamppost knocked down by a truck, sparking"),
    ("", "", "hello there"),
    ("", "", "Street lamp not working outside number 4"),
    ("", "", "Trees down in the park, branches everywhere"),
    ("Street Condition", "Cave-in", ""),
    ("Street Light Condition", "Wire Exposed", ""),
    ("Traffic Signal Condition", "Controller", ""),
    ("Damaged Tree", "Branch or Limb Has Fallen Down", ""),
    ("Sidewalk Condition", "Sidewalk Violation", ""),
    ("Sewer", "Catch Basin Clogged/Flooding (Use Comments) (SC)", ""),
]

SCORES = [
    {"category": "pothole_road", "hazards": [], "report_count": 1},
    {"category": "pothole_road", "hazards": ["cave_in", "road_blocked"], "report_count": 3},
    {
        "category": "sewer_drainage",
        "hazards": ["open_manhole", "flooding"],
        "report_count": 1,
        "critical_sites": [{"name": "PS 11", "kind": "school", "distance_m": 90}],
    },
    {
        "category": "water_main_hydrant",
        "hazards": ["water_main_break"],
        "report_count": 2,
        "weather": {"freeze_thaw": True, "precip_24h_mm": 2.0},
    },
    {
        "category": "tree_hazard",
        "hazards": ["fallen_tree"],
        "report_count": 1,
        "weather": {"freeze_thaw": False, "precip_24h_mm": 18.5},
        "repeat_requests": 3,
    },
    {
        "category": "street_light",
        "hazards": [],
        "report_count": 1,
        "similar_outcomes": ["not_found", "not_found", "referred"],
    },
    {
        "category": "traffic_signal",
        "hazards": ["signal_outage"],
        "report_count": 5,
        "similar_outcomes": ["repaired", "repaired", "repaired", None],
    },
    {"category": "sidewalk_curb", "hazards": [], "report_count": 7, "repeat_requests": 5},
]


def main() -> None:
    texts = []
    for ct, desc, text in TEXTS:
        r = Report(id="x", created_at=utcnow(), complaint_type=ct, descriptor=desc or text[:80], text=text)
        cat, conf = rules_category(r)
        hz = rules_hazards(f"{r.descriptor} {r.text}")
        texts.append(
            {
                "complaint_type": ct,
                "descriptor": desc,
                "text": text,
                "category": cat,
                "confidence": conf,
                "hazards": hz,
                "severity": rules_severity(hz),
            }
        )
    scores = []
    for case in SCORES:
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
        scores.append({**case, "score": score, "level": level_for_score(score)})
    OUT.write_text(json.dumps({"texts": texts, "scores": scores}, indent=1) + "\n")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
