"""End-to-end tests of the LangGraph workflow through the Engine (needs langgraph installed)."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from conftest import FakeProvider

pytest.importorskip("langgraph")

from urbanrelay.engine import Engine  # noqa: E402
from urbanrelay.llm.base import LLMResponse  # noqa: E402
from urbanrelay.llm.router import LLMRouter  # noqa: E402
from urbanrelay.memory import VectorMemory  # noqa: E402
from urbanrelay.models import WorkOrder, utcnow  # noqa: E402
from urbanrelay.store import Store  # noqa: E402


def make_engine(settings, history, llm=None, **overrides):
    for k, v in overrides.items():
        setattr(settings, k, v)
    eng = Engine(settings, store=Store(), llm=llm or LLMRouter([]), memory=VectorMemory())
    eng.bootstrap(history, history_fraction=1.0)
    return eng


def kinds(engine):
    return [e["kind"] for e in engine.store.recent_events]


def test_full_run_offline_with_critic_revision(settings, history, batch):
    eng = make_engine(settings, history, approval_min_level="P0")  # nothing needs a human

    async def go():
        return await eng.process(batch)

    run_id = asyncio.run(go())
    run = eng.store.runs[run_id]
    assert run["status"] == "completed", run
    k = kinds(eng)
    for expected in (
        "run_started",
        "intake_done",
        "incidents_formed",
        "tool_call",
        "priorities_set",
        "dispatch_planned",
        "critique",
        "work_orders_committed",
        "run_completed",
    ):
        assert expected in k, expected
    assert "revision" in k, "hazard floors should trigger at least one critic → prioritiser revision"
    orders = list(eng.store.work_orders.values())
    assert orders and all(o.status in {"dispatched", "queued"} for o in orders)
    assert {o.incident_id for o in orders} <= set(eng.store.incidents)
    assert all(st in {"assigned", "queued"} for st in eng.store.incident_status.values())


def test_human_in_the_loop_interrupt_and_resume(settings, history, batch):
    eng = make_engine(settings, history, approval_min_level="P3")

    async def go():
        run_id = await eng.process(batch)
        assert eng.store.runs[run_id]["status"] == "awaiting_approval"
        pending = eng.pending()
        assert pending and all(p["status"] == "pending_approval" for p in pending)
        assert "approval_required" in kinds(eng)
        assert not await eng.resolve("RUN-nope", [])
        decisions = [
            {"work_order_id": p["id"], "decision": "approve", "reviewer": "test"} for p in pending[1:]
        ]
        decisions.append({"work_order_id": pending[0]["id"], "decision": "reject", "reviewer": "test"})
        assert await eng.resolve(run_id, decisions)
        assert not await eng.resolve(run_id, decisions)  # cannot resume twice
        return run_id, pending

    run_id, pending = asyncio.run(go())
    assert eng.store.runs[run_id]["status"] == "completed"
    assert eng.store.work_orders[pending[0]["id"]].status == "rejected"
    assert all(eng.store.work_orders[p["id"]].status in {"dispatched", "queued"} for p in pending[1:])
    assert eng.pending() == []


def test_auto_approval_after_timeout(settings, history, batch):
    eng = make_engine(settings, history, approval_min_level="P2", auto_approve_after_s=0.05)

    async def go():
        run_id = await eng.process(batch)
        await asyncio.sleep(0.5)
        return run_id

    run_id = asyncio.run(go())
    assert eng.store.runs[run_id]["status"] == "completed"
    assert any(o.reviewer == "auto-policy" for o in eng.store.work_orders.values())


def test_duplicate_batch_is_ignored_and_merges_into_open_incident(settings, history, batch):
    eng = make_engine(settings, history, approval_min_level="P0")

    async def go():
        await eng.process(batch[:3])
        n_inc = len(eng.store.incidents)
        n_wo = len(eng.store.work_orders)
        await eng.process(batch[:3])  # same ids → nothing new
        assert len(eng.store.incidents) == n_inc
        await eng.process([r for r in batch if r.id == "2014"])  # 3rd pothole report at the same spot
        return n_wo

    n_wo = asyncio.run(go())
    assert len(eng.store.work_orders) == n_wo, "a duplicate must not create a second crew dispatch"


def test_full_run_with_llm_and_fallback(settings, history, batch):
    def script(system, messages, schema, tools):
        if tools:
            return LLMResponse(text='{"risk_factors": ["bus route"], "notes": "checked"}')
        if "intake agent" in system:
            return {"items": []}
        if "prioritiser" in system:
            return {"items": []}
        if "critic" in system:
            return {"approved": True, "issues": []}
        return {"items": []}

    llm = LLMRouter([FakeProvider("down", lambda *a: ValueError("boom")), FakeProvider("backup", script)])
    eng = make_engine(settings, history, llm=llm, approval_min_level="P0")
    run_id = asyncio.run(eng.process(batch))
    assert eng.store.runs[run_id]["status"] == "completed"
    assert llm.snapshot()["backup"]["calls"] > 0


def test_graph_failure_is_contained(settings, history, batch):
    class Boom:
        async def astream(self, *a, **k):
            raise RuntimeError("graph exploded")
            yield  # pragma: no cover

    eng = Engine(
        settings, store=Store(), llm=LLMRouter([]), memory=VectorMemory(), graph_factory=lambda d: Boom()
    )
    run_id = asyncio.run(eng.process(batch))
    assert eng.store.runs[run_id]["status"] == "failed"
    assert "error" in kinds(eng)


def test_replay_feed_loops(settings, history, batch):
    eng = make_engine(settings, history)
    eng._replay_source = batch[:2]
    eng.replay_queue = []

    async def go():
        return await eng._next_batch(None)

    out = asyncio.run(go())
    assert [r.id for r in out] == [f"{batch[0].id}-c1", f"{batch[1].id}-c1"]


def test_freed_crews_take_queued_jobs_in_priority_order(settings, history):
    eng = make_engine(settings, history)
    crew = next(iter(eng.store.crews.values()))
    for c in eng.store.crews.values():
        c.capacity = 1 if c is crew else 0

    def order(oid, level, status="queued", **kw):
        wo = WorkOrder(
            id=oid,
            run_id="R",
            incident_id=f"I-{oid}",
            category=crew.skills[0],
            department=crew.department,
            level=level,
            score=10,
            lat=crew.lat,
            lon=crew.lon,
            status=status,
            **kw,
        )
        eng.store.work_orders[oid] = wo
        return wo

    working = order("busy", "P2", "dispatched", crew_id=crew.id, eta_minutes=1)
    later, sooner = order("later", "P4"), order("sooner", "P2")
    unapproved = order("unapproved", "P1", requires_approval=True)
    assert eng.store.assign_queued() == []  # the only crew is busy

    working.created_at = utcnow() - timedelta(days=1)
    asyncio.run(eng.tick_simulation())
    assert working.status == "completed"
    assert sooner.status == "dispatched" and sooner.crew_id == crew.id
    assert later.status == "queued"  # one slot, so the less urgent job keeps waiting
    assert unapproved.status == "queued" and unapproved.crew_id is None
    assert any(e["message"].startswith("1 queued job") for e in eng.store.recent_events)
