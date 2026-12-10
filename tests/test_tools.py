from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

from mcp import Client

from urbanrelay.mcp_server import ToolContext, build_mcp_server
from urbanrelay.memory import VectorMemory
from urbanrelay.models import WorkOrder, utcnow
from urbanrelay.store import Store
from urbanrelay.tools.external import CriticalSitesService, WeatherService


class Resp:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.payload


class Session:
    def __init__(self, payload=None, fail=False):
        self.payload, self.fail, self.calls = payload, fail, 0

    def _go(self):
        self.calls += 1
        if self.fail:
            import requests

            raise requests.ConnectionError("offline")
        return Resp(self.payload)

    def get(self, *a, **k):
        return self._go()

    def post(self, *a, **k):
        return self._go()


def hourly(start: datetime, temps: list[float], precip: list[float]):
    return {
        "hourly": {
            "time": [(start + timedelta(hours=i)).strftime("%Y-%m-%dT%H:00") for i in range(len(temps))],
            "temperature_2m": temps,
            "precipitation": precip,
            "weather_code": [61] * len(temps),
        }
    }


def test_memory_search_and_filters():
    m = VectorMemory()
    m.add_many(
        [
            (
                "a",
                "Pothole on West 42 Street near Times Square",
                {"category": "pothole_road", "outcome": "repaired"},
            ),
            (
                "b",
                "Street light out on Atlantic Avenue",
                {"category": "street_light", "outcome": "not_found"},
            ),
            ("c", "Large pothole West 42nd St", {"category": "pothole_road", "outcome": "duplicate"}),
        ]
    )
    hits = m.search("pothole on west 42 street", k=2)
    assert [h.key for h in hits][0] in {"a", "c"} and len(hits) == 2
    assert all(
        h.meta["category"] == "street_light"
        for h in m.search("light out", where={"category": "street_light"})
    )
    m.add("a", "updated text", {"category": "x"})
    assert len(m) == 3
    assert VectorMemory().search("anything") == []


def test_memory_persists_to_sqlite(tmp_path):
    path = str(tmp_path / "mem.db")
    VectorMemory(path).add("k", "hydrant running on grand concourse", {"category": "water_main_hydrant"})
    again = VectorMemory(path)
    assert len(again) == 1 and again.search("hydrant running")[0].key == "k"


def test_weather_service_freeze_thaw_and_cache():
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    start = now - timedelta(hours=47)
    temps = [-2.0] * 24 + [3.0] * 24
    session = Session(hourly(start, temps, [1.0] * 48))
    w = WeatherService(session=session)
    out = w.at(40.7, -73.9, now)
    assert out["freeze_thaw"] is True and out["precip_24h_mm"] == 24.0 and out["condition"] == "rain"
    w.at(40.7, -73.9, now)
    assert session.calls == 1  # cached


def test_weather_service_degrades_gracefully():
    assert WeatherService(session=Session(fail=True)).at(40.7, -73.9) is None
    assert WeatherService(enabled=False).at(40.7, -73.9) is None


def test_critical_sites_tiles_and_failure():
    payload = {
        "elements": [
            {"type": "node", "lat": 40.7001, "lon": -73.9001, "tags": {"amenity": "school", "name": "PS 1"}},
            {"type": "way", "center": {"lat": 40.7300, "lon": -73.9300}, "tags": {"amenity": "hospital"}},
            {"type": "node", "tags": {"amenity": "clinic"}},
        ]
    }
    svc = CriticalSitesService(session=Session(payload))
    near = svc.near(40.7000, -73.9000, 200)
    assert near and near[0]["name"] == "PS 1" and near[0]["distance_m"] < 20
    assert CriticalSitesService(session=Session(fail=True)).near(40.7, -73.9) is None


def _call(server, tool, args):
    async def go():
        async with Client(server) as c:
            r = await c.call_tool(tool, args)
            text = "".join(getattr(x, "text", "") for x in r.content)
            return bool(getattr(r, "is_error", False)), text

    return asyncio.run(go())


def test_mcp_server_lists_and_validates_tools(history):
    store = Store()
    store.add_history(history)
    server = build_mcp_server(ToolContext(store=store, memory=VectorMemory()))

    async def names():
        async with Client(server) as c:
            return {t.name for t in (await c.list_tools()).tools}

    assert asyncio.run(names()) == {
        "get_weather",
        "find_critical_sites",
        "count_open_incidents_nearby",
        "get_location_history",
        "recall_similar_cases",
        "get_crew_availability",
    }
    err, text = _call(server, "get_location_history", {"lat": 40.75711, "lon": -73.98992, "days": 3650})
    assert not err and json.loads(text)["count"] == 2
    err, _ = _call(server, "get_weather", {"lat": 0, "lon": 0})
    assert err
    err, _ = _call(server, "get_crew_availability", {"category": "lasers"})
    assert err
    err, _ = _call(server, "recall_similar_cases", {"description": "   "})
    assert err
    err, text = _call(server, "get_crew_availability", {"category": "tree_hazard", "lat": 40.7, "lon": -73.9})
    crews = json.loads(text)["crews"]
    assert not err and crews and all("eta_minutes" in c for c in crews)
    err, text = _call(server, "get_weather", {"lat": 40.7, "lon": -73.9})
    assert not err and json.loads(text)["available"] is False  # network tools off → graceful


def test_store_simulation_completes_orders():
    store = Store()
    wo = WorkOrder(
        id="WO-1",
        run_id="R",
        incident_id="I",
        category="pothole_road",
        department="DOT",
        crew_id="RD-MN",
        level="P2",
        score=65,
        eta_minutes=10,
        lat=40.7,
        lon=-73.9,
        status="dispatched",
        created_at=utcnow() - timedelta(seconds=120),
    )
    store.put_work_orders([wo])
    assert store.crew_load()["RD-MN"] == 1
    assert store.complete_due_orders(utcnow(), sim_speed=60) == [wo]
    assert store.crew_load()["RD-MN"] == 0
    assert store.complete_due_orders(utcnow()) == []


def test_critical_sites_prefetch_fills_tiles_with_one_request():
    payload = {
        "elements": [
            {"type": "node", "lat": 40.7001, "lon": -73.9001, "tags": {"amenity": "school", "name": "PS 1"}},
            {
                "type": "node",
                "lat": 40.7501,
                "lon": -73.9501,
                "tags": {"amenity": "hospital", "name": "General"},
            },
        ]
    }
    session = Session(payload)
    svc = CriticalSitesService(session=session)
    assert svc.prefetch(40.65, -74.0, 40.80, -73.85) == 2
    assert svc.near(40.7, -73.9, 100)[0]["name"] == "PS 1"
    assert svc.near(40.75, -73.95, 100)[0]["name"] == "General"
    assert svc.near(40.72, -73.92, 100) == []  # tile known and empty: no extra request
    assert session.calls == 1
    assert svc.prefetch(40, -75, 42, -73) == -1  # box too large
    assert CriticalSitesService(session=Session(fail=True)).prefetch(40.65, -74.0, 40.8, -73.85) == -1


def test_breakers_stop_hammering_failing_services():
    session = Session(fail=True)
    svc = CriticalSitesService(session=session)
    for i in range(10):
        svc.near(40.0 + i * 0.05, -73.9)
    assert session.calls == 3
    wsession = Session(fail=True)
    w = WeatherService(session=wsession)
    for i in range(10):
        w.at(40.0 + i * 0.5, -73.9)
    assert wsession.calls == 3


def test_bundled_sites_answer_without_network():
    session = Session(fail=True)
    svc = CriticalSitesService(
        enabled=False,
        session=session,
        bundled=[{"name": "PS 1", "kind": "school", "lat": 40.7001, "lon": -73.9001}],
    )
    near = svc.near(40.7, -73.9, 200)
    assert near and near[0]["name"] == "PS 1"
    assert svc.near(40.75, -73.95, 200) == []
    assert session.calls == 0
