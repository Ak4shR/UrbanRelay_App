"""UrbanRelay MCP server: the context tools the agents call.

The same server object is used two ways:
* in-process by the context agent through an MCP ``Client`` (real MCP protocol, no subprocess), and
* standalone over stdio (``python -m urbanrelay.mcp_server``) so any MCP client can use the tools.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from mcp.server.mcpserver import MCPServer

from urbanrelay.data.sources import parse_ts
from urbanrelay.geo import valid_coords
from urbanrelay.memory import VectorMemory
from urbanrelay.models import CATEGORIES
from urbanrelay.security import looks_like_injection
from urbanrelay.store import Store
from urbanrelay.tools.external import CriticalSitesService, WeatherService


@dataclass
class ToolContext:
    store: Store
    memory: VectorMemory
    weather: WeatherService = field(default_factory=lambda: WeatherService(enabled=False))
    sites: CriticalSitesService = field(default_factory=lambda: CriticalSitesService(enabled=False))


def _check_point(lat: float, lon: float) -> None:
    if not valid_coords(lat, lon):
        raise ValueError(f"invalid coordinates: {lat}, {lon}")


def build_mcp_server(ctx: ToolContext) -> MCPServer:
    server = MCPServer(
        "urbanrelay-context",
        instructions="Context tools for triaging urban infrastructure fault reports.",
        version="1.0.0",
    )

    @server.tool()
    def get_weather(lat: float, lon: float, at_time: str | None = None) -> dict[str, Any]:
        """Weather at a location and time (ISO 8601): temperature, 24h precipitation, freeze-thaw flag.
        Freeze-thaw cycles and heavy rain make potholes, water-main breaks and sewer backups worse."""
        _check_point(lat, lon)
        result = ctx.weather.at(lat, lon, parse_ts(at_time) if at_time else None)
        return result or {"available": False, "reason": "weather service unavailable"}

    @server.tool()
    def find_critical_sites(lat: float, lon: float, radius_m: float = 200.0) -> dict[str, Any]:
        """Schools, hospitals, clinics, care homes and fire stations within radius_m metres (OpenStreetMap)."""
        _check_point(lat, lon)
        sites = ctx.sites.near(lat, lon, radius_m)
        if sites is None:
            return {"available": False, "sites": []}
        return {"available": True, "sites": sites}

    @server.tool()
    def count_open_incidents_nearby(
        lat: float, lon: float, radius_m: float = 400.0, category: str | None = None
    ) -> dict[str, Any]:
        """Open (not yet repaired) incidents near a point, optionally for one category."""
        _check_point(lat, lon)
        if category is not None and category not in CATEGORIES:
            raise ValueError(f"unknown category {category!r}; expected one of {', '.join(CATEGORIES)}")
        found = ctx.store.open_incidents_near(lat, lon, max(10.0, min(radius_m, 3000.0)), category)
        return {
            "count": len(found),
            "incidents": [
                {"id": i.id, "category": i.category, "reports": i.report_count, "address": i.address}
                for i in found[:10]
            ],
        }

    @server.tool()
    def get_location_history(
        lat: float, lon: float, radius_m: float = 60.0, days: float = 90.0, before: str | None = None
    ) -> dict[str, Any]:
        """Earlier service requests at (almost) the same spot. Repeat faults suggest a failing asset."""
        _check_point(lat, lon)
        history = ctx.store.location_history(
            lat, lon, max(5.0, min(radius_m, 500.0)), parse_ts(before) if before else None, max(1.0, days)
        )
        return {
            "count": len(history),
            "recent": [
                {
                    "created_at": r.created_at.isoformat(),
                    "type": r.complaint_type,
                    "detail": "" if looks_like_injection(r.descriptor) else r.descriptor,
                }
                for r in history[-5:]
            ],
        }

    @server.tool()
    def recall_similar_cases(description: str, category: str | None = None, k: int = 3) -> dict[str, Any]:
        """Vector-memory search over past incidents: how similar cases were prioritised and how they ended."""
        if not description.strip():
            raise ValueError("description must not be empty")
        where = {"category": category} if category else None
        hits = ctx.memory.search(description, k=max(1, min(k, 8)), where=where)
        return {
            "cases": [
                {
                    "summary": h.text,
                    "category": h.meta.get("category"),
                    "level": h.meta.get("level"),
                    "outcome": h.meta.get("outcome"),
                    "similarity": h.similarity,
                }
                for h in hits
            ]
        }

    @server.tool()
    def get_crew_availability(
        category: str, lat: float | None = None, lon: float | None = None
    ) -> dict[str, Any]:
        """Crews qualified for a category, their free slots and estimated travel time to a point."""
        if category not in CATEGORIES:
            raise ValueError(f"unknown category {category!r}")
        if lat is not None and lon is not None:
            _check_point(lat, lon)
        return {"crews": ctx.store.crew_availability(category, lat, lon)}

    return server


def main() -> None:  # pragma: no cover - stdio entry point
    from urbanrelay.config import get_settings
    from urbanrelay.data.sources import load_bundled_reports

    settings = get_settings()
    store = Store()
    store.add_history(load_bundled_reports())
    ctx = ToolContext(
        store=store,
        memory=VectorMemory(settings.memory_path),
        weather=WeatherService(enabled=settings.enable_network_tools),
        sites=CriticalSitesService(enabled=settings.enable_network_tools),
    )
    build_mcp_server(ctx).run("stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
