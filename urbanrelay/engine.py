"""Engine: owns the agents' dependencies, runs the graph per batch, streams events and handles approvals."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from urbanrelay.agents.deps import Deps
from urbanrelay.agents.intake import rules_category
from urbanrelay.config import Settings, get_settings
from urbanrelay.data.sources import SocrataClient, load_bundled_reports, normalize_records
from urbanrelay.llm.router import LLMRouter, build_router
from urbanrelay.mcp_server import ToolContext
from urbanrelay.memory import VectorMemory
from urbanrelay.models import ApprovalDecision, Report, event, new_id, utcnow
from urbanrelay.store import Store
from urbanrelay.tools.external import CriticalSitesService, WeatherService, load_bundled_sites

log = logging.getLogger(__name__)


def seed_history(store: Store, memory: VectorMemory, history: list[Report], as_of: datetime | None) -> int:
    """Load older reports as location history and as vector-memory precedents.

    Only outcomes already known at ``as_of`` are stored, so replay/evaluation never leaks the future.
    """
    store.add_history(history)
    items = []
    for r in history:
        truth = r.truth
        known = (
            truth is not None and truth.closed_at is not None and (as_of is None or truth.closed_at <= as_of)
        )
        category, _ = rules_category(r)
        where = f" at {r.address}" if r.address else ""
        items.append(
            (
                f"hist-{r.id}",
                f"{r.complaint_type}: {r.descriptor}{where}".strip(),
                {
                    "category": category,
                    "level": None,
                    "outcome": truth.outcome if known and truth else "open",
                },
            )
        )
    memory.add_many(items)
    return len(items)


class EventBus:
    def __init__(self, store: Store):
        self.store = store
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()
        self.listeners: list[Callable[[dict[str, Any]], None]] = []

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=2000)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subs.discard(q)

    def publish(self, ev: dict[str, Any]) -> None:
        self.store.recent_events.append(ev)
        for fn in self.listeners:
            fn(ev)
        for q in list(self._subs):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:  # slow consumer: drop rather than block the agents
                pass


class Engine:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        store: Store | None = None,
        llm: LLMRouter | None = None,
        memory: VectorMemory | None = None,
        tools: ToolContext | None = None,
        graph_factory: Callable[[Deps], Any] | None = None,
    ):
        self.settings = settings or get_settings()
        self.store = store or Store()
        self.memory = memory or VectorMemory(self.settings.memory_path)
        self.llm = llm if llm is not None else build_router(self.settings)
        net = self.settings.enable_network_tools
        self.tools = tools or ToolContext(
            store=self.store,
            memory=self.memory,
            weather=WeatherService(enabled=net),
            sites=CriticalSitesService(
                enabled=net, bundled=load_bundled_sites() if self.settings.use_bundled_sites else None
            ),
        )
        self.deps = Deps(self.settings, self.llm, self.store, self.memory, self.tools)
        if graph_factory is None:
            from urbanrelay.graph import build_graph

            graph_factory = build_graph
        self.graph = graph_factory(self.deps)
        self.bus = EventBus(self.store)
        self._lock = asyncio.Lock()
        self._feed_task: asyncio.Task[None] | None = None
        self._timers: dict[str, asyncio.Task[None]] = {}
        self.replay_queue: list[Report] = []
        self._replay_source: list[Report] = []
        self._replay_cycle = 0
        self.replay_total = 0
        self._watermark: datetime | None = None
        self.started_at = utcnow()

    # ------------------------------------------------------------------ lifecycle
    def bootstrap(self, reports: list[Report] | None = None, history_fraction: float = 0.5) -> None:
        """Split real reports: the older part becomes history/memory, the newer part the replay feed."""
        if reports is None:
            reports = load_bundled_reports() or self._fetch_recent()
        reports = sorted(reports, key=lambda r: r.created_at)
        if not reports:
            log.warning("no bundled snapshot found; replay feed is empty")
            return
        self.prefetch_area(reports)
        cut = int(len(reports) * history_fraction)
        history, live = reports[:cut], reports[cut:]
        as_of = live[0].created_at if live else None
        seed_history(self.store, self.memory, history, as_of)
        self.replay_queue = list(live)
        self._replay_source = list(live)
        self.replay_total = len(live)

    def prefetch_area(self, reports: list[Report]) -> None:
        """Warm the schools/hospitals cache for the whole area in one request."""
        pts = [(r.lat, r.lon) for r in reports if r.lat is not None and r.lon is not None]
        if not pts or not self.settings.enable_network_tools:
            return
        lats, lons = sorted(p[0] for p in pts), sorted(p[1] for p in pts)
        # Trim the 1% extremes so one stray geocode can't blow up the box.
        lo, hi = int(len(pts) * 0.01), max(0, int(len(pts) * 0.99) - 1)
        pad = 0.03
        n = self.tools.sites.prefetch(lats[lo] - pad, lons[lo] - pad, lats[hi] + pad, lons[hi] + pad)
        log.info("prefetched %s critical sites", n)

    def _fetch_recent(self, limit: int = 800) -> list[Report]:
        """No bundled snapshot: pull recent real requests straight from the public API."""
        try:
            client = SocrataClient(
                self.settings.socrata_domain, self.settings.socrata_dataset, self.settings.socrata_app_token
            )
            until = datetime.now(UTC) - timedelta(days=4)
            raw = client.fetch(limit, since=until - timedelta(days=2), until=until, order="created_date ASC")
            return normalize_records(raw)
        except Exception as exc:
            log.warning("could not fetch recent requests: %s", exc)
            return []

    async def start(self) -> None:
        mode = self.settings.feed_mode
        if mode == "off":
            return
        if mode == "replay" and not self.replay_queue:
            self.bootstrap()
        self._feed_task = asyncio.create_task(self._feed_loop(mode))

    async def stop(self) -> None:
        for task in [self._feed_task, *self._timers.values()]:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._feed_task = None
        self._timers.clear()

    async def _feed_loop(self, mode: str) -> None:
        client = (
            SocrataClient(
                self.settings.socrata_domain, self.settings.socrata_dataset, self.settings.socrata_app_token
            )
            if mode == "live"
            else None
        )
        while True:
            try:
                await self.tick_simulation()
                batch = await self._next_batch(client)
                if batch:
                    await self.process(batch)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # the feed must survive any single bad batch
                log.exception("feed tick failed")
                self.bus.publish(event("feed", "system", "error", f"Feed tick failed: {exc}"[:300]))
            await asyncio.sleep(self.settings.feed_interval_s)

    async def _next_batch(self, client: SocrataClient | None) -> list[Report]:
        size = self.settings.batch_size
        if client is None:
            if not self.replay_queue and self._replay_source:
                self._replay_cycle += 1
                self.replay_queue = self._recycled()
            if not self.replay_queue:
                return []
            batch, self.replay_queue = self.replay_queue[:size], self.replay_queue[size:]
            return batch
        since = self._watermark or (datetime.now(UTC) - timedelta(days=3))
        raw = await asyncio.to_thread(client.fetch, size, since, None, "created_date ASC")
        reports = normalize_records(raw)
        if reports:
            self._watermark = max(r.created_at for r in reports)
        return reports

    def _recycled(self) -> list[Report]:
        """Loop the replay forever: re-issue the same real reports with fresh ids, shifted to end now."""
        src = self._replay_source
        shift = max(timedelta(0), utcnow() - src[-1].created_at - timedelta(minutes=5))
        return [
            r.model_copy(update={"id": f"{r.id}-c{self._replay_cycle}", "created_at": r.created_at + shift})
            for r in src
        ]

    async def tick_simulation(self) -> None:
        done = self.store.complete_due_orders(utcnow())
        if done:
            self.bus.publish(
                event(
                    "sim",
                    "system",
                    "crew_update",
                    f"{len(done)} work order(s) completed; crews released.",
                    work_orders=[w.model_dump(mode="json") for w in done],
                )
            )
        sent = self.store.assign_queued()
        if sent:
            self.bus.publish(
                event(
                    "sim",
                    "dispatcher",
                    "work_orders_committed",
                    f"{len(sent)} queued job(s) sent to crews that are free again.",
                    work_orders=[w.model_dump(mode="json") for w in sent],
                )
            )

    # ------------------------------------------------------------------ runs
    async def process(self, reports: list[Report]) -> str:
        fresh = self.store.add_reports(reports)
        run_id = new_id("RUN")
        if not fresh:
            return run_id
        async with self._lock:
            self.store.runs[run_id] = {
                "run_id": run_id,
                "status": "running",
                "started_at": utcnow().isoformat(),
                "reports": len(fresh),
            }
            self.bus.publish(
                event(
                    run_id,
                    "system",
                    "run_started",
                    f"Batch of {len(fresh)} new reports received.",
                    reports=[r.public() for r in fresh],
                )
            )
            payload = {"run_id": run_id, "reports": [r.model_dump(mode="json") for r in fresh]}
            await self._drive(run_id, payload)
        return run_id

    async def _drive(self, run_id: str, graph_input: Any) -> None:
        config = {"configurable": {"thread_id": run_id}}
        try:
            async for update in self.graph.astream(graph_input, config, stream_mode="updates"):
                for node, payload in (update or {}).items():
                    if node.startswith("__") or not isinstance(payload, dict):
                        continue
                    for ev in payload.get("events", []) or []:
                        self.bus.publish(ev)
            snapshot = await self.graph.aget_state(config)
        except Exception as exc:
            log.exception("run %s failed", run_id)
            self.store.runs[run_id].update(status="failed", error=str(exc)[:300])
            self.store.drop_work_orders(run_id, {"proposed"})
            self.bus.publish(event(run_id, "system", "error", f"Run failed: {exc}"[:300]))
            return
        if snapshot.next:
            pending = []
            for task in snapshot.tasks:
                for intr in getattr(task, "interrupts", ()) or ():
                    value = getattr(intr, "value", None) or {}
                    pending += value.get("work_orders", [])
            for wo in pending:
                if wo["id"] in self.store.work_orders:
                    self.store.work_orders[wo["id"]].status = "pending_approval"
            self.store.runs[run_id].update(status="awaiting_approval", pending=[w["id"] for w in pending])
            self.bus.publish(
                event(
                    run_id,
                    "human",
                    "approval_required",
                    f"{len(pending)} work order(s) need supervisor approval.",
                    work_orders=pending,
                )
            )
            if self.settings.auto_approve_after_s > 0:
                self._timers[run_id] = asyncio.create_task(self._auto_approve(run_id, pending))
        else:
            self.store.runs[run_id].update(status="completed", finished_at=utcnow().isoformat())

    async def _auto_approve(self, run_id: str, pending: list[dict[str, Any]]) -> None:
        await asyncio.sleep(self.settings.auto_approve_after_s)
        decisions = [
            ApprovalDecision(
                work_order_id=w["id"],
                decision="approve",
                reviewer="auto-policy",
                note="Approved after timeout",
            ).model_dump()
            for w in pending
        ]
        await self.resolve(run_id, decisions, from_timer=True)

    async def resolve(self, run_id: str, decisions: list[dict[str, Any]], from_timer: bool = False) -> bool:
        from langgraph.types import Command

        run = self.store.runs.get(run_id)
        if not run or run.get("status") != "awaiting_approval":
            return False
        timer = self._timers.pop(run_id, None)
        if timer and not from_timer:
            timer.cancel()
        async with self._lock:
            if run.get("status") != "awaiting_approval":
                return False
            run["status"] = "running"
            await self._drive(run_id, Command(resume=decisions))
        return True

    def tool_health(self) -> dict[str, Any]:
        return {
            "weather": self.tools.weather.health.as_dict(),
            "critical_sites": {
                **self.tools.sites.health.as_dict(),
                "prefetched": self.tools.sites.prefetched,
            },
        }

    def pending(self) -> list[dict[str, Any]]:
        out = []
        for run in self.store.runs.values():
            if run.get("status") == "awaiting_approval":
                for wid in run.get("pending", []):
                    wo = self.store.work_orders.get(wid)
                    if wo:
                        out.append({**wo.model_dump(mode="json"), "run_id": run["run_id"]})
        return out

    def status(self) -> dict[str, Any]:
        return {
            "feed_mode": self.settings.feed_mode,
            "llm": {"enabled": self.llm.available, "providers": self.llm.names, "stats": self.llm.snapshot()},
            "replay": {"remaining": len(self.replay_queue), "total": self.replay_total},
            "memory_items": len(self.memory),
            "runs": len(self.store.runs),
            "network_tools": self.settings.enable_network_tools,
            "tool_health": self.tool_health(),
            "approvals_protected": bool(self.settings.supervisor_token),
            "started_at": self.started_at.isoformat(),
        }
