"""Thread-safe in-memory operational store: reports, incidents, work orders, crews and runs."""

from __future__ import annotations

import json
import threading
from collections import deque
from datetime import datetime, timedelta
from importlib import resources
from typing import Any

from urbanrelay.geo import haversine_m, travel_minutes
from urbanrelay.models import LEVEL_ORDER, Crew, Incident, Report, WorkOrder, utcnow

ACTIVE_ORDER_STATES = {"proposed", "pending_approval", "approved", "dispatched"}
# Typical on-site job duration by category (minutes); used to free crews in the simulation.
JOB_MINUTES = {
    "pothole_road": 60,
    "street_light": 45,
    "traffic_signal": 75,
    "sidewalk_curb": 90,
    "water_main_hydrant": 150,
    "sewer_drainage": 120,
    "tree_hazard": 120,
    "other": 60,
}


def load_crews() -> list[Crew]:
    raw = (resources.files("urbanrelay") / "data" / "crews.json").read_text(encoding="utf-8")
    return [Crew.model_validate(c) for c in json.loads(raw)["crews"]]


class Store:
    def __init__(self, crews: list[Crew] | None = None, history_days: float = 120.0):
        self._lock = threading.RLock()
        self.crews: dict[str, Crew] = {c.id: c for c in (crews if crews is not None else load_crews())}
        self.reports: dict[str, Report] = {}
        self.history: list[Report] = []  # older reports used as location history (not processed)
        self.incidents: dict[str, Incident] = {}
        self.incident_status: dict[str, str] = {}
        self.incident_level: dict[str, str] = {}
        self.work_orders: dict[str, WorkOrder] = {}
        self.runs: dict[str, dict[str, Any]] = {}
        self.history_days = history_days
        self.clock_offset = timedelta(0)
        self.recent_events: deque[dict[str, Any]] = deque(maxlen=3000)

    # ---------- history & reports ----------
    def add_history(self, reports: list[Report]) -> None:
        with self._lock:
            self.history.extend(reports)
            self.history.sort(key=lambda r: r.created_at)

    def add_reports(self, reports: list[Report]) -> list[Report]:
        """Add reports, skipping ids we have already seen. Returns only the new ones."""
        fresh: list[Report] = []
        with self._lock:
            for r in reports:
                if r.id in self.reports:
                    continue
                self.reports[r.id] = r
                fresh.append(r)
        return fresh

    def location_history(
        self, lat: float, lon: float, radius_m: float, before: datetime | None = None, days: float = 90
    ) -> list[Report]:
        with self._lock:
            pool = list(self.history) + list(self.reports.values())
        cutoff = (before or utcnow()) - timedelta(days=days)
        out = []
        for r in pool:
            if r.lat is None or r.lon is None or r.created_at < cutoff:
                continue
            if before is not None and r.created_at >= before:
                continue
            if haversine_m(lat, lon, r.lat, r.lon) <= radius_m:
                out.append(r)
        return out

    # ---------- incidents ----------
    def upsert_incident(self, incident: Incident, status: str = "open") -> None:
        with self._lock:
            self.incidents[incident.id] = incident
            self.incident_status.setdefault(incident.id, status)

    def set_incident_status(self, incident_id: str, status: str, level: str | None = None) -> None:
        with self._lock:
            if incident_id in self.incidents:
                self.incident_status[incident_id] = status
                if level:
                    self.incident_level[incident_id] = level

    def open_incidents(self, since: datetime | None = None) -> list[Incident]:
        with self._lock:
            items = [
                i
                for i in self.incidents.values()
                if self.incident_status.get(i.id) in {"open", "assigned", "queued"}
            ]
        if since is not None:
            items = [i for i in items if i.last_seen >= since]
        return items

    def open_incidents_near(
        self, lat: float, lon: float, radius_m: float, category: str | None = None
    ) -> list[Incident]:
        return [
            i
            for i in self.open_incidents()
            if (category is None or i.category == category)
            and haversine_m(lat, lon, i.lat, i.lon) <= radius_m
        ]

    # ---------- work orders & crews ----------
    def put_work_orders(self, orders: list[WorkOrder]) -> None:
        with self._lock:
            for wo in orders:
                self.work_orders[wo.id] = wo

    def drop_work_orders(self, run_id: str, statuses: set[str]) -> None:
        with self._lock:
            for wid in [
                w.id for w in self.work_orders.values() if w.run_id == run_id and w.status in statuses
            ]:
                del self.work_orders[wid]

    def now(self) -> datetime:
        """Wall-clock time, plus any offset set by the evaluation when it replays past reports."""
        return utcnow() + self.clock_offset

    def crew_load(self, exclude_run: str | None = None) -> dict[str, int]:
        with self._lock:
            load = dict.fromkeys(self.crews, 0)
            for wo in self.work_orders.values():
                if wo.crew_id and wo.status in ACTIVE_ORDER_STATES and wo.run_id != exclude_run:
                    load[wo.crew_id] = load.get(wo.crew_id, 0) + 1
            return load

    def crew_availability(self, category: str, lat: float | None = None, lon: float | None = None):
        load = self.crew_load()
        rows = []
        for crew in self.crews.values():
            if category not in crew.skills:
                continue
            row = {
                "crew_id": crew.id,
                "name": crew.name,
                "department": crew.department,
                "free_slots": max(0, crew.capacity - load.get(crew.id, 0)),
                "capacity": crew.capacity,
            }
            if lat is not None and lon is not None:
                dist = haversine_m(lat, lon, crew.lat, crew.lon)
                row["distance_km"] = round(dist / 1000, 2)
                row["eta_minutes"] = round(travel_minutes(dist, crew.speed_kmh), 1)
            rows.append(row)
        rows.sort(key=lambda r: (-r["free_slots"], r.get("eta_minutes", 0)))
        return rows

    def complete_due_orders(self, now: datetime, sim_speed: float = 60.0) -> list[WorkOrder]:
        """Simulation: mark dispatched orders complete once travel + job time has elapsed."""
        done: list[WorkOrder] = []
        with self._lock:
            for wo in self.work_orders.values():
                if wo.status != "dispatched":
                    continue
                minutes = (wo.eta_minutes or 30) + JOB_MINUTES.get(wo.category, 60)
                if (now - (wo.dispatched_at or wo.created_at)).total_seconds() * sim_speed / 60.0 >= minutes:
                    wo.status = "completed"
                    self.incident_status[wo.incident_id] = "resolved"
                    done.append(wo)
        return done

    def assign_queued(self) -> list[WorkOrder]:
        """Give free crews the queued jobs they are qualified for, most urgent first, nearest crew first.

        Jobs still waiting for a supervisor's decision are left alone.
        """
        sent: list[WorkOrder] = []
        with self._lock:
            busy = {w.incident_id for w in self.work_orders.values() if w.status in ACTIVE_ORDER_STATES}
            waiting = [
                w
                for w in self.work_orders.values()
                if w.status == "queued" and (w.reviewer or not w.requires_approval)
            ]
            waiting.sort(key=lambda w: (LEVEL_ORDER[w.level], -w.score, w.created_at))
            load = self.crew_load()
            for wo in waiting:
                if wo.incident_id in busy or self.incident_status.get(wo.incident_id) == "resolved":
                    continue
                free = [c for c in self.crews.values() if wo.category in c.skills and load[c.id] < c.capacity]
                if not free:
                    continue
                crew = min(
                    free,
                    key=lambda c: travel_minutes(haversine_m(wo.lat, wo.lon, c.lat, c.lon), c.speed_kmh),
                )
                dist = haversine_m(wo.lat, wo.lon, crew.lat, crew.lon)
                wo.crew_id, wo.crew_name = crew.id, crew.name
                wo.eta_minutes = round(travel_minutes(dist, crew.speed_kmh), 1)
                wo.distance_km = round(dist / 1000, 2)
                wo.status, wo.dispatched_at = "dispatched", self.now()
                load[crew.id] += 1
                busy.add(wo.incident_id)
                self.incident_status[wo.incident_id] = "assigned"
                sent.append(wo)
        return sent

    def drop_stale_queued(self, incident_ids: set[str], keep_run: str) -> None:
        """A newer plan for an incident replaces the job an earlier run left in the queue."""
        with self._lock:
            for oid in [
                w.id
                for w in self.work_orders.values()
                if w.status == "queued" and w.incident_id in incident_ids and w.run_id != keep_run
            ]:
                del self.work_orders[oid]

    # ---------- snapshot ----------
    def snapshot(self, max_reports: int = 800) -> dict[str, Any]:
        with self._lock:
            reports = sorted(self.reports.values(), key=lambda r: r.created_at)[-max_reports:]
            return {
                "crews": [c.model_dump(mode="json") for c in self.crews.values()],
                "crew_load": self.crew_load(),
                "reports": [r.public() for r in reports],
                "incidents": [
                    {
                        **i.model_dump(mode="json"),
                        "status": self.incident_status.get(i.id, "open"),
                        "level": self.incident_level.get(i.id),
                    }
                    for i in self.incidents.values()
                ],
                "work_orders": [w.model_dump(mode="json") for w in self.work_orders.values()],
                "runs": list(self.runs.values())[-50:],
            }
