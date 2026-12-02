"""FastAPI service: REST + Server-Sent Events for the dashboard, and approvals for the human in the loop."""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sse_starlette.sse import EventSourceResponse

from urbanrelay import __version__
from urbanrelay.config import get_settings
from urbanrelay.engine import Engine
from urbanrelay.geo import valid_coords
from urbanrelay.models import ApprovalDecision, Report, new_id, utcnow

EVAL_REPORT = Path("reports/eval_report.json")


class CitizenReport(BaseModel):
    text: str = Field(min_length=3, max_length=600)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    address: str = Field(default="", max_length=200)

    @field_validator("text")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = " ".join(v.split())
        if len(v) < 3:
            raise ValueError("text too short")
        return v


class RateLimiter:
    def __init__(self, limit: int, window_s: float):
        self.limit, self.window = limit, window_s
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        q = self.hits[key]
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True


def create_app(engine: Engine | None = None, start_feed: bool = True) -> FastAPI:
    settings = get_settings()
    limiter = RateLimiter(limit=10, window_s=60)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.engine = engine or Engine(settings)
        if start_feed:
            await app.state.engine.start()
        yield
        await app.state.engine.stop()

    app = FastAPI(
        title="UrbanRelay API",
        version=__version__,
        description="Multi-agent urban infrastructure repair prioritisation and dispatch.",
        lifespan=lifespan,
    )
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware, allow_origins=origins or ["*"], allow_methods=["GET", "POST"], allow_headers=["*"]
    )

    def eng(request: Request) -> Engine:
        return request.app.state.engine

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "version": __version__, "time": utcnow().isoformat()}

    @app.get("/api/status")
    async def status(request: Request) -> dict[str, Any]:
        return eng(request).status()

    @app.get("/api/state")
    async def state(request: Request) -> dict[str, Any]:
        e = eng(request)
        return {**e.store.snapshot(), "pending": e.pending(), "status": e.status()}

    @app.get("/api/events")
    async def events(request: Request, limit: int = 200) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 3000))
        return list(eng(request).store.recent_events)[-limit:]

    @app.get("/api/stream")
    async def stream(request: Request):
        e = eng(request)
        queue = e.bus.subscribe()

        async def gen():
            try:
                yield {"event": "hello", "data": json.dumps({"version": __version__})}
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        ev = await asyncio.wait_for(queue.get(), timeout=15)
                    except TimeoutError:
                        yield {"event": "ping", "data": "{}"}
                        continue
                    yield {"event": "agent", "id": ev.get("id"), "data": json.dumps(ev, default=str)}
            finally:
                e.bus.unsubscribe(queue)

        return EventSourceResponse(gen())

    @app.post("/api/reports", status_code=202)
    async def submit(report: CitizenReport, request: Request, background: BackgroundTasks) -> dict[str, Any]:
        client = request.client.host if request.client else "anon"
        if not limiter.allow(client):
            raise HTTPException(status_code=429, detail="Too many reports; try again in a minute.")
        if not valid_coords(report.lat, report.lon):
            raise HTTPException(status_code=422, detail="Invalid location.")
        rep = Report(
            id=new_id("web"),
            source="web",
            created_at=utcnow(),
            text=report.text,
            descriptor=report.text[:80],
            address=report.address,
            lat=report.lat,
            lon=report.lon,
        )
        background.add_task(eng(request).process, [rep])
        return {"accepted": True, "report_id": rep.id}

    @app.get("/api/approvals")
    async def approvals(request: Request) -> list[dict[str, Any]]:
        return eng(request).pending()

    @app.post("/api/runs/{run_id}/decisions")
    async def decide(run_id: str, decisions: list[ApprovalDecision], request: Request) -> dict[str, Any]:
        if not decisions:
            raise HTTPException(status_code=422, detail="At least one decision is required.")
        ok = await eng(request).resolve(run_id, [d.model_dump() for d in decisions])
        if not ok:
            raise HTTPException(status_code=409, detail="Run is not awaiting approval.")
        return {"resumed": True, "run_id": run_id}

    @app.get("/api/work-orders")
    async def work_orders(request: Request, status: str | None = None) -> list[dict[str, Any]]:
        orders = [w.model_dump(mode="json") for w in eng(request).store.work_orders.values()]
        return [o for o in orders if status is None or o["status"] == status]

    @app.get("/api/crews")
    async def crews(request: Request) -> list[dict[str, Any]]:
        e = eng(request)
        load = e.store.crew_load()
        return [{**c.model_dump(mode="json"), "load": load.get(c.id, 0)} for c in e.store.crews.values()]

    @app.get("/api/eval")
    async def eval_report() -> JSONResponse:
        if not EVAL_REPORT.exists():
            raise HTTPException(status_code=404, detail="No evaluation report yet. Run `urbanrelay-eval`.")
        return JSONResponse(json.loads(EVAL_REPORT.read_text()))

    dist = Path(settings.frontend_dist)
    if (dist / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str):
            if path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not found")
            target = (dist / path).resolve()
            if path and target.is_file() and dist.resolve() in target.parents:
                return FileResponse(target)
            return FileResponse(dist / "index.html")

    return app


def run() -> None:  # pragma: no cover
    import os

    import uvicorn

    uvicorn.run("urbanrelay.api:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")), factory=False)


app = create_app()
