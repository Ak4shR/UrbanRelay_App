from __future__ import annotations

import asyncio
from datetime import timedelta

from conftest import FakeProvider, dump

from urbanrelay.agents.clustering import cluster_labels, norm_address, run_clustering
from urbanrelay.agents.context import run_context
from urbanrelay.agents.critic import route_after_critic, run_critic
from urbanrelay.agents.dispatcher import run_dispatcher
from urbanrelay.agents.intake import rules_category, rules_hazards, run_intake
from urbanrelay.agents.prioritizer import rule_score, run_prioritizer
from urbanrelay.agents.review import apply_decisions, commit, pending_approvals
from urbanrelay.llm.base import LLMResponse, ToolRequest
from urbanrelay.llm.router import LLMRouter
from urbanrelay.models import Incident, PriorityAssessment, Report, utcnow


def pipeline_until_priorities(deps, batch):
    run = "RUN-t"
    i = run_intake(deps, run, dump(batch))
    c = run_clustering(deps, run, dump(batch), i["intake"])
    ctx = asyncio.run(run_context(deps, run, c["incidents"]))
    p = run_prioritizer(deps, run, c["incidents"], ctx["contexts"])
    return run, i, c, ctx, p


# ---------------------------------------------------------------- intake
def test_intake_rejects_invalid_reports(deps, batch):
    out = run_intake(deps, "RUN-t", dump(batch))
    by_id = {r["report_id"]: r for r in out["intake"]}
    assert by_id["2012"]["valid"] is False and "location" in by_id["2012"]["reject_reason"]
    assert by_id["2013"]["reject_reason"] == "outside service area"
    assert by_id["2001"]["category"] == "pothole_road"
    assert by_id["2008"]["category"] == "sewer_drainage" and "open_manhole" in by_id["2008"]["hazards"]
    assert "exposed_wiring" in by_id["2011"]["hazards"]
    assert out["events"][-1]["kind"] == "intake_done"


def test_intake_rejects_future_and_empty(deps):
    future = Report(id="f1", created_at=utcnow() + timedelta(days=2), text="Pothole", lat=40.75, lon=-73.98)
    empty = Report(id="e1", created_at=utcnow(), text="", lat=40.75, lon=-73.98)
    out = {r["report_id"]: r for r in run_intake(deps, "R", dump([future, empty]))["intake"]}
    assert out["f1"]["reject_reason"] == "timestamp in the future"
    assert out["e1"]["reject_reason"] == "empty report text"


def test_free_text_classification_and_hazards():
    r = Report(
        id="w", created_at=utcnow(), text="Big sinkhole opened on the road, cars swerving", lat=1, lon=1
    )
    assert rules_category(r)[0] == "pothole_road"
    assert "cave_in" in rules_hazards(r.text)
    assert rules_hazards("lovely day") == []


def test_intake_llm_cannot_resurrect_invalid_or_override_structured_category(make_deps, batch):
    def script(system, messages, schema, tools):
        return {
            "items": [
                {"report_id": "2012", "category": "other", "severity": 1, "summary": "x"},
                {
                    "report_id": "2001",
                    "category": "tree_hazard",
                    "hazards": ["made_up_flag", "cave_in"],
                    "severity": 2,
                    "summary": "Pothole on W 42 St",
                },
            ]
        }

    deps = make_deps(llm=LLMRouter([FakeProvider("fake", script)]))
    out = {r["report_id"]: r for r in run_intake(deps, "R", dump(batch))["intake"]}
    assert out["2012"]["valid"] is False
    assert out["2001"]["category"] == "pothole_road"
    assert out["2001"]["hazards"] == ["cave_in"]  # unknown flag filtered
    assert out["2001"]["served_by"] == "fake"


def test_intake_survives_llm_failure(make_deps, batch):
    deps = make_deps(llm=LLMRouter([FakeProvider("bad", ["not json at all", "still not json"])]))
    out = run_intake(deps, "R", dump(batch))
    assert any(e["kind"] == "error" for e in out["events"])
    assert len(out["intake"]) == len(batch)


# ---------------------------------------------------------------- clustering
def test_clustering_merges_duplicates(deps, batch):
    i = run_intake(deps, "R", dump(batch))
    out = run_clustering(deps, "R", dump(batch), i["intake"])
    incidents = [Incident.model_validate(x) for x in out["incidents"]]
    pothole = next(x for x in incidents if "2001" in x.report_ids)
    assert set(pothole.report_ids) == {"2001", "2002", "2014"}
    hydrant = next(x for x in incidents if "2005" in x.report_ids)
    assert set(hydrant.report_ids) == {"2005", "2006"}
    all_ids = [rid for x in incidents for rid in x.report_ids]
    assert len(all_ids) == len(set(all_ids))  # each report in exactly one incident
    assert "2012" not in all_ids and "2013" not in all_ids


def test_complete_linkage_prevents_chaining():
    # Points 60 m apart in a line: single-linkage would chain them; complete linkage must not.
    pts = [(40.7000 + k * 0.00054, -73.9) for k in range(6)]
    labels = cluster_labels(pts, [""] * 6, 75.0)
    assert len(set(labels)) >= 3


def test_same_address_counts_as_duplicate():
    pts = [(40.70, -73.90), (40.7025, -73.90)]  # ~280 m apart
    assert len(set(cluster_labels(pts, ["5 main st", "5 main st"], 75))) == 1
    assert norm_address("5 Main Street") == norm_address("5 MAIN ST.")


def test_clustering_joins_open_incident_from_earlier_batch(deps, batch):
    first = [r for r in batch if r.id in {"2001", "2002"}]
    i1 = run_intake(deps, "R1", dump(first))
    c1 = run_clustering(deps, "R1", dump(first), i1["intake"])
    second = [r for r in batch if r.id == "2014"]
    i2 = run_intake(deps, "R2", dump(second))
    c2 = run_clustering(deps, "R2", dump(second), i2["intake"])
    assert c2["incidents"][0]["id"] == c1["incidents"][0]["id"]
    assert c2["incidents"][0]["merged_into_existing"] is True
    assert c2["incidents"][0]["report_count"] == 3


def test_clustering_empty(deps):
    out = run_clustering(deps, "R", [], [])
    assert out["incidents"] == []


# ---------------------------------------------------------------- context (MCP)
def test_context_plan_calls_tools_over_mcp(deps, batch):
    _, _, c, ctx, _ = pipeline_until_priorities(deps, batch)
    assert set(ctx["contexts"]) == {x["id"] for x in c["incidents"]}
    pothole = next(x for x in c["incidents"] if "2001" in x["report_ids"])
    pctx = ctx["contexts"][pothole["id"]]
    assert {t["tool"] for t in pctx["tool_calls"]} >= {
        "get_weather",
        "get_location_history",
        "recall_similar_cases",
    }
    assert pctx["repeat_requests"] >= 2  # two older pothole requests at the same spot in history
    assert any("repeat location" in f for f in pctx["risk_factors"])
    assert any(e["kind"] == "tool_call" for e in ctx["events"])


def test_context_react_loop_with_tool_calls(make_deps, history, batch):
    def script(system, messages, schema, tools):
        if tools and not any(m["role"] == "tool" for m in messages):
            return LLMResponse(
                text="",
                tool_calls=[
                    ToolRequest("c1", "get_location_history", {"lat": 40.7571, "lon": -73.9899}),
                    ToolRequest("c2", "get_weather", {"lat": 999, "lon": 0}),  # invalid → tool error
                ],
            )
        if tools:
            return '{"risk_factors": ["recurring pothole on a bus route"], "notes": "Third report here."}'
        return {"items": []}

    deps = make_deps(llm=LLMRouter([FakeProvider("fake", script)]), with_history=history)
    i = run_intake(deps, "R", dump(batch))
    c = run_clustering(deps, "R", dump(batch), i["intake"])
    out = asyncio.run(run_context(deps, "R", c["incidents"]))
    react = [v for v in out["contexts"].values() if v["mode"] == "react"]
    assert react, "high-risk incidents should get a ReAct investigation"
    calls = react[0]["tool_calls"]
    assert any(not t["ok"] for t in calls)  # bad args surfaced, not crashed
    assert {t["tool"] for t in calls if t["ok"]} >= {"get_location_history", "recall_similar_cases"}


# ---------------------------------------------------------------- prioritiser
def test_rule_score_monotonic_in_hazards_and_reports():
    base = Incident(
        id="I",
        category="pothole_road",
        lat=1,
        lon=1,
        report_ids=["a"],
        first_seen=utcnow(),
        last_seen=utcnow(),
    )
    s0, _ = rule_score(base, None)
    s1, _ = rule_score(base.model_copy(update={"hazards": ["cave_in"]}), None)
    s2, _ = rule_score(Incident.model_validate({**base.model_dump(), "report_ids": ["a", "b", "c"]}), None)
    assert s1 > s0 and s2 > s0


def test_prioritizer_outputs_valid_levels(deps, batch):
    _, _, c, _, p = pipeline_until_priorities(deps, batch)
    assert set(p["assessments"]) == {x["id"] for x in c["incidents"]}
    for a in p["assessments"].values():
        a = PriorityAssessment.model_validate(a)
        assert 0 <= a.score <= 100 and a.rationale


def test_prioritizer_applies_critic_floor(deps, batch):
    run, _, c, ctx, p = pipeline_until_priorities(deps, batch)
    target = min(p["assessments"].values(), key=lambda a: a["score"])
    issue = {
        "target": "prioritizer",
        "incident_id": target["incident_id"],
        "rule": "hazard_floor",
        "message": "test",
        "min_level": "P2",
    }
    rev = run_prioritizer(deps, run, c["incidents"], ctx["contexts"], p["assessments"], [issue], revision=1)
    assert rev["assessments"][target["incident_id"]]["level"] in {"P1", "P2"}
    assert rev["events"][-1]["kind"] == "revision"


def test_prioritizer_llm_output_is_clamped_and_level_consistent(make_deps, history, batch):
    def script(system, messages, schema, tools):
        import json as _j

        payload = _j.loads(messages[0]["content"].split("\n", 1)[1])
        return {
            "items": [
                {
                    "incident_id": x["incident_id"],
                    "score": 91,
                    "rationale": "Hazard with many reports.",
                    "confidence": 0.9,
                }
                for x in payload
            ]
        }

    deps = make_deps(llm=LLMRouter([FakeProvider("fake", script)]), with_history=history)
    deps.settings.react_max_incidents = 0
    _, _, _, _, p = pipeline_until_priorities(deps, batch)
    for a in p["assessments"].values():
        assert a["level"] == "P1" and a["served_by"] == "fake"


# ---------------------------------------------------------------- dispatcher + critic
def test_dispatcher_assigns_qualified_crews(deps, batch):
    run, _, c, _, p = pipeline_until_priorities(deps, batch)
    d = run_dispatcher(deps, run, c["incidents"], p["assessments"])
    assert d["work_orders"]
    for wo in d["work_orders"]:
        if wo["crew_id"]:
            assert wo["category"] in deps.store.crews[wo["crew_id"]].skills
            assert wo["eta_minutes"] > 0


def test_dispatcher_respects_capacity_and_queues_low_priority(deps, batch):
    for crew in deps.store.crews.values():
        crew.capacity = 0
    run, _, c, _, p = pipeline_until_priorities(deps, batch)
    d = run_dispatcher(deps, run, c["incidents"], p["assessments"])
    assert all(wo["status"] == "queued" and wo["crew_id"] is None for wo in d["work_orders"])


def test_critic_requests_overtime_for_unassigned_p1(deps, batch):
    for crew in deps.store.crews.values():
        crew.capacity = 0
    run, _, c, ctx, p = pipeline_until_priorities(deps, batch)
    inc_id = next(iter(p["assessments"]))
    p["assessments"][inc_id].update(score=95, level="P1")
    d = run_dispatcher(deps, run, c["incidents"], p["assessments"])
    v = run_critic(deps, run, c["incidents"], ctx["contexts"], p["assessments"], d["work_orders"], 0)
    assert any(i["rule"] == "p1_unassigned" for i in v["pending_issues"])
    only_dispatch = [i for i in v["pending_issues"] if i["target"] == "dispatcher"]
    assert route_after_critic(only_dispatch) == "dispatcher"
    d2 = run_dispatcher(deps, run, c["incidents"], p["assessments"], v["pending_issues"], revision=1)
    wo = next(w for w in d2["work_orders"] if w["incident_id"] == inc_id)
    assert wo["crew_id"] and "overtime" in wo["approval_reason"]


def test_critic_flags_underprioritised_hazard_and_stops_after_max_rounds(deps, batch):
    run, _, c, ctx, p = pipeline_until_priorities(deps, batch)
    hazard_inc = next(x for x in c["incidents"] if "open_manhole" in x["hazards"])
    p["assessments"][hazard_inc["id"]].update(score=10, level="P4")
    d = run_dispatcher(deps, run, c["incidents"], p["assessments"])
    v = run_critic(deps, run, c["incidents"], ctx["contexts"], p["assessments"], d["work_orders"], 0)
    assert v["verdicts"][0]["approved"] is False
    assert route_after_critic(v["pending_issues"]) == "prioritizer"
    final = run_critic(deps, run, c["incidents"], ctx["contexts"], p["assessments"], d["work_orders"], 2)
    assert final["verdicts"][0]["approved"] is True and final["pending_issues"] == []


def test_route_after_critic_default():
    assert route_after_critic([]) == "human_review"


# ---------------------------------------------------------------- review + commit
def test_human_decisions_and_commit(deps, batch):
    run, _, c, _, p = pipeline_until_priorities(deps, batch)
    d = run_dispatcher(deps, run, c["incidents"], p["assessments"])
    orders = d["work_orders"]
    assigned = [o for o in orders if o["crew_id"]]
    for o in assigned[:3]:
        o["requires_approval"] = True
    pending = pending_approvals(orders)
    decisions = [
        {"work_order_id": pending[0]["id"], "decision": "approve"},
        {"work_order_id": pending[1]["id"], "decision": "reject", "note": "already fixed"},
        {"work_order_id": "WO-unknown", "decision": "approve"},
        {"bogus": True},
    ]
    updated, events = apply_decisions(run, orders, decisions)
    status = {o["id"]: o["status"] for o in updated}
    assert status[pending[0]["id"]] == "approved"
    assert status[pending[1]["id"]] == "rejected"
    assert status[pending[2]["id"]] == "queued"  # no decision → held back, never auto-dispatched
    assert len(events) == 2
    assert "rejected" in events[1]["message"] and "rejectd" not in events[1]["message"]
    out = commit(deps, run, c["incidents"], p["assessments"], updated)
    final = {o["id"]: o["status"] for o in out["work_orders"]}
    assert final[pending[0]["id"]] == "dispatched"
    assert len(deps.memory) > 0


def test_override_changes_level(deps, batch):
    run, _, c, _, p = pipeline_until_priorities(deps, batch)
    d = run_dispatcher(deps, run, c["incidents"], p["assessments"])
    o = next(o for o in d["work_orders"] if o["crew_id"])
    o["requires_approval"] = True
    updated, _ = apply_decisions(
        run, d["work_orders"], [{"work_order_id": o["id"], "decision": "override", "level": "P1"}]
    )
    new = next(x for x in updated if x["id"] == o["id"])
    assert new["level"] == "P1" and new["score"] >= 80 and new["status"] == "approved"


def test_llm_can_accept_free_text_the_rules_do_not_recognise(make_deps):
    from urbanrelay.agents.intake import NOT_A_FAULT

    r = Report(
        id="w1", created_at=utcnow(), text="Water bubbling up between the cobbles", lat=40.75, lon=-73.98
    )
    junk = Report(id="w2", created_at=utcnow(), text="hello there", lat=40.75, lon=-73.98)
    offline = {x["report_id"]: x for x in run_intake(make_deps(), "R", dump([junk]))["intake"]}
    assert offline["w2"]["reject_reason"] == NOT_A_FAULT

    def script(system, messages, schema, tools):
        return {
            "items": [
                {
                    "report_id": "w1",
                    "is_infrastructure_fault": True,
                    "category": "water_main_hydrant",
                    "hazards": [],
                    "severity": 3,
                    "summary": "Water surfacing through road",
                },
                {
                    "report_id": "w2",
                    "is_infrastructure_fault": False,
                    "category": "other",
                    "hazards": [],
                    "severity": 1,
                    "summary": "Greeting",
                },
            ]
        }

    deps = make_deps(llm=LLMRouter([FakeProvider("fake", script)]))
    out = {x["report_id"]: x for x in run_intake(deps, "R", dump([r, junk]))["intake"]}
    assert out["w1"]["valid"] and out["w1"]["category"] == "water_main_hydrant"
    assert not out["w2"]["valid"]


UNFAMILIAR = [
    "shops glass broken and glass pieces shattered on the footpath",
    "Oil spill on the road",
    "Someone dumped a mattress outside number 12",
    "Vidrio roto en la acera",
]


def test_unfamiliar_reports_wait_for_a_person_and_are_not_merged(deps):
    batch = [
        Report(id=f"u{i}", created_at=utcnow(), text=t, descriptor=t, lat=40.75, lon=-73.98)
        for i, t in enumerate(UNFAMILIAR)
    ]
    run, _, c, _, p = pipeline_until_priorities(deps, batch)
    d = run_dispatcher(deps, run, c["incidents"], p["assessments"])
    assert len(d["work_orders"]) == len(UNFAMILIAR)
    for o in d["work_orders"]:
        assert o["category"] == "other" and o["requires_approval"]
        assert "unfamiliar" in o["approval_reason"]


def test_unfamiliar_report_without_a_free_crew_still_needs_a_person(deps):
    for crew in deps.store.crews.values():
        crew.capacity = 0
    r = Report(id="u", created_at=utcnow(), text=UNFAMILIAR[0], lat=40.75, lon=-73.98)
    run, _, c, _, p = pipeline_until_priorities(deps, [r])
    d = run_dispatcher(deps, run, c["incidents"], p["assessments"])
    assert d["work_orders"][0]["status"] == "queued" and d["work_orders"][0]["requires_approval"]


def test_messages_that_describe_nothing_are_rejected(deps):
    batch = [
        Report(id=str(i), created_at=utcnow(), text=t, lat=40.75, lon=-73.98)
        for i, t in enumerate(["Hello, is anyone there? Just testing", "test 123", "???"])
    ]
    assert not any(x["valid"] for x in run_intake(deps, "R", dump(batch))["intake"])
