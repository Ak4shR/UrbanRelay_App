"""Context agent: gathers evidence for each incident through MCP tools.

The highest-risk incidents get a ReAct loop: the LLM chooses which MCP tools to call, reads the
results and writes risk notes. Every other incident (and every incident when no LLM is
configured) gets a fixed tool plan. Either way the calls go through the MCP protocol.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from mcp import Client

from urbanrelay.agents.deps import SAFETY_PREAMBLE, Deps
from urbanrelay.agents.intake import SEVERE_HAZARDS
from urbanrelay.llm.base import LLMError, extract_json
from urbanrelay.models import Context, CriticalSite, Incident, SimilarCase, ToolCall, event
from urbanrelay.tracing import traceable

ESSENTIAL_TOOLS = (
    "get_weather",
    "find_critical_sites",
    "get_location_history",
    "recall_similar_cases",
    "count_open_incidents_nearby",
)

REACT_SYSTEM = f"""You are the context agent in a city infrastructure repair dispatch system.
Investigate ONE incident with the tools available, then stop calling tools and answer with JSON:
{{"risk_factors": ["short phrase", ...], "notes": "2-3 sentences on what matters for urgency"}}.
Call only tools that help judge urgency (weather for freeze/rain-sensitive faults, critical sites for
public-safety exposure, location history for repeat failures, similar cases for precedent).
{SAFETY_PREAMBLE}"""


def preliminary_risk(inc: Incident) -> float:
    severe = sum(1 for h in inc.hazards if h in SEVERE_HAZARDS)
    return inc.severity * 10 + severe * 15 + min(inc.report_count, 6) * 4


def _parse_result(result: Any) -> tuple[bool, Any]:
    is_error = bool(getattr(result, "is_error", False) or getattr(result, "isError", False))
    structured = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if structured is not None and not is_error:
        return True, structured.get("result", structured) if isinstance(structured, dict) else structured
    texts = [getattr(c, "text", "") for c in getattr(result, "content", []) or []]
    joined = "\n".join(t for t in texts if t)
    if is_error:
        return False, joined or "tool error"
    try:
        return True, json.loads(joined)
    except (json.JSONDecodeError, TypeError):
        return True, joined


def _summarise(tool: str, ok: bool, data: Any) -> str:
    if not ok:
        return f"error: {str(data)[:120]}"
    if not isinstance(data, dict):
        return str(data)[:120]
    if tool == "get_weather":
        if data.get("available") is False:
            return "unavailable"
        return (
            f"{data.get('temperature_c')}°C, {data.get('condition')}, {data.get('precip_24h_mm')} mm/24h"
            + (", freeze-thaw" if data.get("freeze_thaw") else "")
        )
    if tool == "find_critical_sites":
        sites = data.get("sites") or []
        if data.get("available") is False:
            return "unavailable"
        return ", ".join(f"{s['name']} ({s['distance_m']:.0f} m)" for s in sites[:3]) or "none nearby"
    if tool == "get_location_history":
        return f"{data.get('count', 0)} earlier requests at this spot"
    if tool == "recall_similar_cases":
        cases = data.get("cases") or []
        return f"{len(cases)} similar past cases" + (
            f" (top: {cases[0].get('level')}, {cases[0].get('outcome')})" if cases else ""
        )
    if tool == "count_open_incidents_nearby":
        return f"{data.get('count', 0)} open incidents nearby"
    if tool == "get_crew_availability":
        return f"{len(data.get('crews', []))} qualified crews"
    return json.dumps(data)[:120]


class _Investigation:
    def __init__(self, incident: Incident):
        self.incident = incident
        self.results: dict[str, Any] = {}
        self.calls: list[ToolCall] = []

    def record(self, tool: str, args: dict[str, Any], ok: bool, data: Any, ms: float) -> None:
        if ok:
            self.results[tool] = data
        self.calls.append(
            ToolCall(tool=tool, args=args, ok=ok, summary=_summarise(tool, ok, data), ms=round(ms, 1))
        )


def default_args(tool: str, inc: Incident) -> dict[str, Any]:
    base = {"lat": inc.lat, "lon": inc.lon}
    return {
        "get_weather": {**base, "at_time": inc.last_seen.isoformat()},
        "find_critical_sites": {**base, "radius_m": 200},
        "get_location_history": {**base, "radius_m": 60, "days": 90, "before": inc.first_seen.isoformat()},
        "recall_similar_cases": {"description": inc.summary, "category": inc.category, "k": 3},
        "count_open_incidents_nearby": {**base, "radius_m": 400},
    }[tool]


async def _call(client: Client, inv: _Investigation, tool: str, args: dict[str, Any]) -> tuple[bool, Any]:
    start = time.perf_counter()
    try:
        result = await client.call_tool(tool, args)
        ok, data = _parse_result(result)
    except Exception as exc:  # a broken tool must not break the investigation
        ok, data = False, str(exc)
    inv.record(tool, args, ok, data, (time.perf_counter() - start) * 1000)
    return ok, data


def derive_context(
    inv: _Investigation, extra: dict[str, Any] | None = None, mode: str = "plan", served: str = "rules"
):
    inc, res = inv.incident, inv.results
    weather = res.get("get_weather")
    if isinstance(weather, dict) and weather.get("available") is False:
        weather = None
    sites_raw = (res.get("find_critical_sites") or {}).get("sites") or []
    sites = [CriticalSite(name=s["name"], kind=s["kind"], distance_m=s["distance_m"]) for s in sites_raw]
    history = (res.get("get_location_history") or {}).get("count", 0)
    cases = [
        SimilarCase(
            summary=c.get("summary", ""),
            category=c.get("category") or inc.category,
            level=c.get("level"),
            outcome=c.get("outcome"),
            similarity=float(c.get("similarity", 0)),
        )
        for c in (res.get("recall_similar_cases") or {}).get("cases", [])
    ]
    nearby = max(0, int((res.get("count_open_incidents_nearby") or {}).get("count", 0)) - 1)

    factors: list[str] = []
    if weather:
        if weather.get("freeze_thaw") and inc.category in {
            "pothole_road",
            "water_main_hydrant",
            "sidewalk_curb",
        }:
            factors.append("freeze-thaw cycle in last 48h")
        precip = weather.get("precip_24h_mm") or 0
        if precip >= 10 and inc.category in {"sewer_drainage", "pothole_road", "tree_hazard"}:
            factors.append(f"heavy rain ({precip} mm in 24h)")
    for site in sites[:2]:
        factors.append(f"{site.kind.replace('_', ' ')} within {site.distance_m:.0f} m ({site.name})")
    if history >= 2:
        factors.append(f"repeat location: {history} earlier requests in 90 days")
    if nearby >= 3:
        factors.append(f"{nearby} other open incidents within 400 m")
    extra = extra or {}
    for f in extra.get("risk_factors") or []:
        if isinstance(f, str) and f.strip() and f.strip() not in factors:
            factors.append(f.strip()[:120])
    notes = str(extra.get("notes") or "").strip()[:600] or "; ".join(c.summary for c in inv.calls if c.ok)
    return Context(
        incident_id=inc.id,
        weather=weather,
        critical_sites=sites,
        nearby_open=nearby,
        repeat_requests=history,
        similar_cases=cases,
        risk_factors=factors[:8],
        notes=notes,
        tool_calls=inv.calls,
        mode=mode,  # type: ignore[arg-type]
        served_by=served,
    ), history


async def _plan(client: Client, inc: Incident) -> _Investigation:
    inv = _Investigation(inc)
    for tool in ESSENTIAL_TOOLS:
        await _call(client, inv, tool, default_args(tool, inc))
    return inv


async def _react(deps: Deps, client: Client, inc: Incident, tool_specs: list[dict[str, Any]]):
    inv = _Investigation(inc)
    brief = {
        "incident_id": inc.id,
        "category": inc.category,
        "summary": inc.summary,
        "hazards": inc.hazards,
        "reports": inc.report_count,
        "lat": inc.lat,
        "lon": inc.lon,
        "first_seen": inc.first_seen.isoformat(),
        "last_seen": inc.last_seen.isoformat(),
    }
    messages: list[dict[str, Any]] = [{"role": "user", "content": "Incident:\n" + json.dumps(brief)}]
    final: dict[str, Any] | None = None
    served = deps.llm.names[0] if deps.llm.names else "rules"
    for _ in range(deps.settings.react_max_steps):
        resp = await asyncio.to_thread(deps.llm.chat, REACT_SYSTEM, messages, tool_specs)
        served = resp.provider or served
        if not resp.tool_calls:
            try:
                parsed = extract_json(resp.text)
                final = parsed if isinstance(parsed, dict) else {"notes": resp.text}
            except LLMError:
                final = {"notes": resp.text}
            break
        messages.append(
            {
                "role": "assistant",
                "content": resp.text,
                "tool_calls": [{"id": c.id, "name": c.name, "args": c.args} for c in resp.tool_calls],
                "raw": resp.raw,
            }
        )
        for call in resp.tool_calls:
            ok, data = await _call(client, inv, call.name, call.args)
            payload = json.dumps(data, default=str) if ok else f"ERROR: {data}"
            messages.append(
                {"role": "tool", "tool_call_id": call.id, "name": call.name, "content": payload[:4000]}
            )
    if final is None:
        messages.append({"role": "user", "content": "Stop calling tools. Give the final JSON answer now."})
        resp = await asyncio.to_thread(deps.llm.chat, REACT_SYSTEM, messages, None)
        try:
            parsed = extract_json(resp.text)
            final = parsed if isinstance(parsed, dict) else {"notes": resp.text}
        except LLMError:
            final = {"notes": resp.text}
    # Guarantee the evidence the prioritiser relies on, even if the model skipped a tool.
    for tool in ESSENTIAL_TOOLS:
        if tool not in inv.results:
            await _call(client, inv, tool, default_args(tool, inc))
    return inv, final, served


@traceable(name="context_agent")
async def run_context(deps: Deps, run_id: str, incidents: list[dict[str, Any]]) -> dict[str, Any]:
    parsed = [Incident.model_validate(i) for i in incidents]
    contexts: dict[str, Any] = {}
    events: list[dict[str, Any]] = []
    if not parsed:
        return {
            "contexts": {},
            "events": [event(run_id, "context", "context_ready", "No incidents to investigate.")],
        }

    react_ids: set[str] = set()
    if deps.llm.available and deps.settings.react_max_incidents > 0:
        ranked = sorted(parsed, key=preliminary_risk, reverse=True)
        react_ids = {i.id for i in ranked[: deps.settings.react_max_incidents] if preliminary_risk(i) >= 30}

    async with Client(deps.mcp_server) as client:
        listed = await client.list_tools()
        tool_specs = [
            {
                "name": t.name,
                "description": t.description or "",
                "parameters": getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) or {},
            }
            for t in listed.tools
        ]
        for inc in parsed:
            mode, served, extra = "plan", "rules", None
            if inc.id in react_ids:
                try:
                    inv, extra, served = await _react(deps, client, inc, tool_specs)
                    mode = "react"
                except LLMError as exc:
                    events.append(
                        event(run_id, "context", "error", f"ReAct failed for {inc.id}: {exc}"[:300])
                    )
                    inv = await _plan(client, inc)
            else:
                inv = await _plan(client, inc)
            ctx, _history = derive_context(inv, extra, mode, served)
            contexts[inc.id] = ctx.model_dump(mode="json")
            for call in ctx.tool_calls:
                events.append(
                    event(
                        run_id,
                        "context",
                        "tool_call",
                        f"{call.tool} → {call.summary}",
                        incident_id=inc.id,
                        tool=call.tool,
                        ok=call.ok,
                        ms=call.ms,
                        mode=mode,
                    )
                )
            events.append(
                event(
                    run_id,
                    "context",
                    "context_ready",
                    f"{inc.id}: " + ("; ".join(ctx.risk_factors) or "no aggravating factors found"),
                    incident_id=inc.id,
                    context=contexts[inc.id],
                )
            )
    return {"contexts": contexts, "events": events}
