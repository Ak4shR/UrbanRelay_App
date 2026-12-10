"""Run the agents over the real-data snapshot and record every event for the static demo site.

The recorded timeline is what the GitHub Pages demo replays in the browser, so anyone can watch the
system work without running a backend. Approvals in the recording are made by a scripted reviewer.

    python scripts/build_demo.py --batches 24 --batch-size 12
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from urbanrelay.agents.intake import rules_category
from urbanrelay.config import get_settings
from urbanrelay.data.sources import bundled_snapshot_path, load_records_file, normalize_records
from urbanrelay.engine import Engine
from urbanrelay.memory import VectorMemory
from urbanrelay.models import ApprovalDecision
from urbanrelay.store import Store
from urbanrelay.tools.external import load_bundled_sites

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "frontend" / "public" / "demo"


def slim(ev: dict[str, Any]) -> dict[str, Any]:
    data = ev.get("data", {})
    if "context" in data:
        data["context"] = {k: v for k, v in data["context"].items() if k != "tool_calls"}
    return ev


async def record(engine: Engine, batches, reviewer_every: int) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    engine.bus.listeners.append(lambda ev: events.append(slim(json.loads(json.dumps(ev, default=str)))))
    offset = timedelta(0)
    for i, batch in enumerate(batches):
        if i:
            offset += max(timedelta(0), batch[0].created_at - batches[i - 1][0].created_at)
            done = engine.store.complete_due_orders(datetime.now(UTC) + offset, sim_speed=1.0)
            if done:
                engine.bus.publish(
                    {
                        "id": f"ev-sim-{i}",
                        "ts": datetime.now(UTC).isoformat(),
                        "run_id": "sim",
                        "agent": "system",
                        "kind": "crew_update",
                        "message": f"{len(done)} work order(s) completed; crews back in service.",
                        "incident_id": None,
                        "data": {"work_orders": [w.model_dump(mode="json") for w in done]},
                    }
                )
        run_id = await engine.process(batch)
        run = engine.store.runs.get(run_id, {})
        if run.get("status") == "awaiting_approval":
            decisions = []
            for j, wid in enumerate(run.get("pending", [])):
                reject = reviewer_every and (i % reviewer_every == reviewer_every - 1) and j == 0
                decisions.append(
                    ApprovalDecision(
                        work_order_id=wid,
                        decision="reject" if reject else "approve",
                        reviewer="Duty supervisor (scripted demo)",
                        note="Crew from an earlier call is already on site" if reject else "Confirmed",
                    ).model_dump()
                )
            await engine.resolve(run_id, decisions)
    return events


def write_sandbox_data(engine: Engine, live: list, out: Path) -> None:
    """Real data for the in-browser "Try it yourself" engine.

    history.json: older requests with the outcome known before the live window (location history and
    precedent). feed.json: newer real requests the visitor can stream in as background city activity.
    """
    as_of = live[0].created_at if live else None
    history = []
    for r in engine.store.history:
        if r.lat is None or r.lon is None:
            continue
        t = r.truth
        known = t is not None and t.closed_at is not None and (as_of is None or t.closed_at <= as_of)
        history.append(
            {
                "id": r.id,
                "lat": round(r.lat, 6),
                "lon": round(r.lon, 6),
                "type": r.complaint_type,
                "detail": r.descriptor,
                "category": rules_category(r)[0],
                "outcome": t.outcome if known and t else "open",
                "created_at": r.created_at.isoformat(),
            }
        )
    feed = [
        {
            "text": r.text,
            "complaint_type": r.complaint_type,
            "descriptor": r.descriptor,
            "address": r.address,
            "lat": round(r.lat, 6),
            "lon": round(r.lon, 6),
        }
        for r in live
        if r.lat is not None and r.lon is not None
    ][:400]
    (out / "history.json").write_text(json.dumps(history, separators=(",", ":")))
    (out / "feed.json").write_text(json.dumps(feed, separators=(",", ":")))
    sites = load_bundled_sites()
    if sites:
        (out / "sites.json").write_text(json.dumps(sites, separators=(",", ":")))
    print(
        f"Sandbox data: {len(history)} history records, {len(feed)} feed requests, {len(sites or [])} sites"
    )


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--batches", type=int, default=24)
    p.add_argument("--batch-size", type=int, default=12)
    p.add_argument("--reject-every", type=int, default=5)
    p.add_argument("--out", default=str(OUT))
    args = p.parse_args()

    path = bundled_snapshot_path()
    if path is None:
        raise SystemExit("No snapshot found. Run scripts/fetch_snapshot.py first.")
    raw = load_records_file(path)
    meta_src: dict[str, Any] = {}
    try:
        full = (
            json.loads(gzip.decompress(path.read_bytes()))
            if path.suffix == ".gz"
            else json.loads(path.read_text())
        )
        if isinstance(full, dict):
            meta_src = {k: full.get(k) for k in ("source", "fetched_at", "window")}
    except Exception:
        pass
    reports = normalize_records(raw)
    settings = get_settings().model_copy(update={"feed_mode": "off"})
    engine = Engine(settings, store=Store(), memory=VectorMemory())
    engine.bootstrap(reports, history_fraction=0.5)
    q = engine.replay_queue
    batches = [q[i : i + args.batch_size] for i in range(0, len(q), args.batch_size)][: args.batches]
    events = asyncio.run(record(engine, batches, args.reject_every))

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    replay = {
        "meta": {
            "generated_at": datetime.now(UTC).isoformat(),
            "llm": engine.llm.names or ["offline rules (no API key in this build)"],
            "network_tools": settings.enable_network_tools,
            "tool_health": engine.tool_health(),
            "batches": len(batches),
            "reports": sum(len(b) for b in batches),
            "history_reports": len(engine.store.history),
            **meta_src,
        },
        "crews": [c.model_dump(mode="json") for c in engine.store.crews.values()],
        "events": events,
    }
    (out / "replay.json").write_text(json.dumps(replay, separators=(",", ":"), default=str))
    write_sandbox_data(engine, q, out)
    report = ROOT / "reports" / "eval_report.json"
    if report.exists():
        shutil.copy(report, out / "eval.json")
    size = (out / "replay.json").stat().st_size // 1024
    print(f"Recorded {len(events)} events from {len(batches)} batches → {out / 'replay.json'} ({size} KB)")


if __name__ == "__main__":
    main()
