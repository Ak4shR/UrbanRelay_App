"""HTTP API tests (needs fastapi + langgraph installed)."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("langgraph")

from fastapi.testclient import TestClient  # noqa: E402

from urbanrelay.api import create_app  # noqa: E402
from urbanrelay.engine import Engine  # noqa: E402
from urbanrelay.llm.router import LLMRouter  # noqa: E402
from urbanrelay.memory import VectorMemory  # noqa: E402
from urbanrelay.store import Store  # noqa: E402


@pytest.fixture
def client(settings, history):
    settings.approval_min_level = "P2"
    eng = Engine(settings, store=Store(), llm=LLMRouter([]), memory=VectorMemory())
    eng.bootstrap(history, history_fraction=1.0)
    app = create_app(eng, start_feed=False)
    with TestClient(app) as c:
        yield c


def test_health_and_status(client):
    assert client.get("/api/health").json()["status"] == "ok"
    st = client.get("/api/status").json()
    assert st["llm"]["enabled"] is False and st["memory_items"] > 0


def test_state_has_crews(client):
    s = client.get("/api/state").json()
    assert len(s["crews"]) >= 10 and s["pending"] == [] and "status" in s


def test_submit_report_runs_the_agents(client):
    r = client.post(
        "/api/reports",
        json={
            "text": "Water gushing from a broken main, street flooding",
            "lat": 40.7536,
            "lon": -73.9832,
            "address": "5th Ave & W 42nd St",
        },
    )
    assert r.status_code == 202 and r.json()["accepted"]
    events = client.get("/api/events?limit=500").json()
    kinds = {e["kind"] for e in events}
    assert {"run_started", "intake_done", "incidents_formed", "priorities_set"} <= kinds
    state = client.get("/api/state").json()
    assert any(rep["id"] == r.json()["report_id"] for rep in state["reports"])
    inc = next(i for i in state["incidents"] if r.json()["report_id"] in i["report_ids"])
    assert inc["category"] == "water_main_hydrant" and "water_main_break" in inc["hazards"]


@pytest.mark.parametrize(
    "body",
    [
        {"text": "x", "lat": 40.7, "lon": -73.9},
        {"text": "pothole here", "lat": 200, "lon": -73.9},
        {"text": "pothole here", "lat": 0, "lon": 0},
        {"text": "pothole here"},
        {"text": "a" * 601, "lat": 40.7, "lon": -73.9},
    ],
)
def test_submit_report_validation(client, body):
    assert client.post("/api/reports", json=body).status_code == 422


def test_rate_limit(client):
    codes = [
        client.post(
            "/api/reports", json={"text": f"Street light out {i}", "lat": 40.70 + i / 1000, "lon": -73.9}
        ).status_code
        for i in range(11)
    ]
    assert codes[:10] == [202] * 10 and codes[10] == 429


def test_decisions_errors(client):
    assert client.post("/api/runs/RUN-x/decisions", json=[]).status_code == 422
    assert (
        client.post(
            "/api/runs/RUN-x/decisions", json=[{"work_order_id": "W", "decision": "approve"}]
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/runs/RUN-x/decisions", json=[{"work_order_id": "W", "decision": "maybe"}]
        ).status_code
        == 422
    )


def test_approval_flow_over_http(client):
    client.post(
        "/api/reports",
        json={"text": "Manhole cover missing and sewer flooding the street", "lat": 40.7380, "lon": -73.8776},
    )
    pending = client.get("/api/approvals").json()
    if not pending:
        pytest.skip("no P1 generated under offline rules")
    run_id = pending[0]["run_id"]
    body = [{"work_order_id": p["id"], "decision": "approve"} for p in pending if p["run_id"] == run_id]
    assert client.post(f"/api/runs/{run_id}/decisions", json=body).status_code == 200
    assert all(o["status"] != "pending_approval" for o in client.get("/api/work-orders").json())


def test_misc_endpoints(client):
    assert isinstance(client.get("/api/work-orders?status=dispatched").json(), list)
    assert all("load" in c for c in client.get("/api/crews").json())
    assert client.get("/api/eval").status_code in {200, 404}
    assert client.get("/api/events?limit=0").status_code == 200
