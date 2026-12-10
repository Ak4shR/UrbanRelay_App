"""External context services: weather (Open-Meteo) and nearby critical sites (OpenStreetMap Overpass).

Both are free and keyless. Results are cached, calls time out quickly, and every failure degrades
to "unknown" instead of breaking the pipeline.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import requests

from urbanrelay.geo import haversine_m

log = logging.getLogger(__name__)

FREEZING_C = 0.5
WMO_LABELS = {
    0: "clear",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "fog",
    51: "drizzle",
    53: "drizzle",
    55: "drizzle",
    61: "rain",
    63: "rain",
    65: "heavy rain",
    66: "freezing rain",
    67: "freezing rain",
    71: "snow",
    73: "snow",
    75: "heavy snow",
    80: "showers",
    81: "showers",
    82: "violent showers",
    95: "thunderstorm",
}


def _session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = "UrbanRelay/1.0 (+https://github.com/Ak4shR/UrbanRelay_App)"
    return s


class _Breaker:
    """Stop calling a struggling public service for a while after repeated failures."""

    def __init__(self, threshold: int = 3, cooldown_s: float = 600.0):
        self.threshold, self.cooldown_s = threshold, cooldown_s
        self.failures = 0
        self.open_until = 0.0

    @property
    def open(self) -> bool:
        return time.time() < self.open_until

    def ok(self) -> None:
        self.failures = 0

    def fail(self) -> None:
        self.failures += 1
        if self.failures >= self.threshold:
            self.open_until = time.time() + self.cooldown_s
            self.failures = 0


class _Health:
    def __init__(self) -> None:
        self.calls = 0
        self.failures = 0
        self.last_error: str | None = None

    def record(self, error: Exception | None = None) -> None:
        self.calls += 1
        if error is not None:
            self.failures += 1
            self.last_error = f"{type(error).__name__}: {error}"[:200]

    def as_dict(self) -> dict[str, Any]:
        return {"calls": self.calls, "failures": self.failures, "last_error": self.last_error}


class WeatherService:
    FORECAST = "https://api.open-meteo.com/v1/forecast"
    ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"

    def __init__(self, enabled: bool = True, session: requests.Session | None = None, timeout: float = 6.0):
        self.enabled = enabled
        self.session = session or _session()
        self.timeout = timeout
        self._cache: dict[tuple[float, float, str], dict[str, Any] | None] = {}
        self._lock = threading.Lock()
        self.breaker = _Breaker()
        self.health = _Health()

    def _hourly(self, lat: float, lon: float, day: datetime) -> dict[str, Any] | None:
        # Weather is regional: a ~25 km grid keeps a whole city to a handful of requests.
        key = (round(lat * 4) / 4, round(lon * 4) / 4, day.strftime("%Y-%m-%d"))
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        if self.breaker.open:
            return None
        now = datetime.now(UTC)
        common = {
            "latitude": key[0],
            "longitude": key[1],
            "hourly": "temperature_2m,precipitation,weather_code",
            "timezone": "UTC",
        }
        if now - day > timedelta(days=5):
            url = self.ARCHIVE
            params = {**common, "start_date": key[2], "end_date": key[2]}
        else:
            url = self.FORECAST
            params = {**common, "past_days": 7, "forecast_days": 1}
        data: dict[str, Any] | None
        try:
            resp = self.session.get(url, params=params, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json().get("hourly")
            self.breaker.ok()
            self.health.record()
        except (requests.RequestException, ValueError) as exc:
            log.info("weather lookup failed: %s", exc)
            self.breaker.fail()
            self.health.record(exc)
            return None  # not cached: a later call may succeed
        with self._lock:
            self._cache[key] = data
        return data

    def at(self, lat: float, lon: float, when: datetime | None = None) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        when = (when or datetime.now(UTC)).astimezone(UTC)
        hourly = self._hourly(lat, lon, when)
        if not hourly or not hourly.get("time"):
            return None
        target = when.strftime("%Y-%m-%dT%H:00")
        times: list[str] = hourly["time"]
        idx = (
            times.index(target)
            if target in times
            else min(range(len(times)), key=lambda i: abs(_parse_hour(times[i]) - when))
        )

        def pick(field: str) -> Any:
            values = hourly.get(field) or []
            return values[idx] if idx < len(values) else None

        temp, code = pick("temperature_2m"), pick("weather_code")
        # Precipitation over the previous 24h matters for flooding and potholes.
        precip = [p for p in (hourly.get("precipitation") or [])[max(0, idx - 23) : idx + 1] if p is not None]
        temps = [t for t in (hourly.get("temperature_2m") or [])[max(0, idx - 47) : idx + 1] if t is not None]
        return {
            "temperature_c": temp,
            "precip_24h_mm": round(sum(precip), 1) if precip else None,
            "condition": WMO_LABELS.get(int(code), f"code {code}") if code is not None else None,
            "freeze_thaw": bool(temps) and min(temps) <= FREEZING_C < max(temps),
            "freezing": temp is not None and temp <= FREEZING_C,
            "observed_at": times[idx],
        }


def _parse_hour(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


class CriticalSitesService:
    """Schools, hospitals, clinics, care homes and fire stations near a point, from OpenStreetMap."""

    URL = "https://overpass-api.de/api/interpreter"
    MIRRORS = (
        "https://overpass-api.de/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
        "https://overpass.private.coffee/api/interpreter",
    )
    TILE_DEG = 0.02
    KINDS = "school|hospital|clinic|kindergarten|fire_station|nursing_home|college"

    def __init__(
        self,
        enabled: bool = True,
        session: requests.Session | None = None,
        timeout: float = 8.0,
        bundled: list[dict[str, Any]] | None = None,
    ):
        self.enabled = enabled
        self.session = session or _session()
        self.timeout = timeout
        self.breaker = _Breaker()
        self.health = _Health()
        self.prefetched: int | None = None
        self._tiles: dict[tuple[int, int], list[dict[str, Any]] | None] = {}
        self._failed_at: dict[tuple[int, int], float] = {}
        self._lock = threading.Lock()
        # A bundled city facilities list (scripts/fetch_sites.py) is authoritative where it exists:
        # no network needed, and the public Overpass servers are frequently overloaded.
        self.bundled = bundled is not None
        self._bundled_tiles: dict[tuple[int, int], list[dict[str, Any]]] = {}
        for site in bundled or []:
            self._bundled_tiles.setdefault(self._tile_key(site["lat"], site["lon"]), []).append(site)

    def _tile_key(self, lat: float, lon: float) -> tuple[int, int]:
        return math.floor(lat / self.TILE_DEG), math.floor(lon / self.TILE_DEG)

    def _load_tile(self, key: tuple[int, int]) -> list[dict[str, Any]] | None:
        if self.bundled:
            return self._bundled_tiles.get(key, [])
        with self._lock:
            if key in self._tiles:
                return self._tiles[key]
            if time.time() - self._failed_at.get(key, 0) < 600 or self.breaker.open:
                return None
        s, w = key[0] * self.TILE_DEG, key[1] * self.TILE_DEG
        n, e = s + self.TILE_DEG, w + self.TILE_DEG
        query = (
            f'[out:json][timeout:20];nwr["amenity"~"^({self.KINDS})$"]({s:.5f},{w:.5f},{n:.5f},{e:.5f});'
            "out center tags;"
        )
        try:
            resp = self.session.post(self.URL, data={"data": query}, timeout=self.timeout)
            resp.raise_for_status()
            sites = []
            for el in resp.json().get("elements", []):
                lat = el.get("lat") or (el.get("center") or {}).get("lat")
                lon = el.get("lon") or (el.get("center") or {}).get("lon")
                if lat is None or lon is None:
                    continue
                tags = el.get("tags", {})
                sites.append(
                    {
                        "name": tags.get("name") or tags.get("amenity", "site").replace("_", " ").title(),
                        "kind": tags.get("amenity", "site"),
                        "lat": float(lat),
                        "lon": float(lon),
                    }
                )
        except (requests.RequestException, ValueError) as exc:
            log.info("overpass lookup failed: %s", exc)
            with self._lock:
                self._failed_at[key] = time.time()
            self.breaker.fail()
            self.health.record(exc)
            return None
        self.breaker.ok()
        self.health.record()
        with self._lock:
            self._tiles[key] = sites
        return sites

    def prefetch(self, south: float, west: float, north: float, east: float, max_deg: float = 0.6) -> int:
        """Load every site in a bounding box with ONE query and fill the tile cache from it.

        Avoids one request per tile when a whole city is processed. Returns the number of sites
        loaded, or -1 if the lookup failed (per-tile lookups still work afterwards).
        """
        if self.bundled:
            return sum(len(v) for v in self._bundled_tiles.values())
        if not self.enabled or north <= south or east <= west:
            return -1
        if north - south > max_deg or east - west > max_deg:
            return -1  # too large for a single polite query
        query = (
            f'[out:json][timeout:90];nwr["amenity"~"^({self.KINDS})$"]({south:.5f},{west:.5f},{north:.5f},{east:.5f});'
            "out center tags;"
        )
        elements = None
        for url in self.MIRRORS:  # public instances are often overloaded; try the mirrors in turn
            try:
                resp = self.session.post(url, data={"data": query}, timeout=max(self.timeout, 100))
                resp.raise_for_status()
                elements = resp.json().get("elements", [])
                self.health.record()
                self.URL = url  # stick with the instance that answered
                break
            except (requests.RequestException, ValueError) as exc:
                log.info("overpass prefetch failed on %s: %s", url, exc)
                self.health.record(exc)
        if elements is None:
            self.prefetched = -1
            return -1
        tiles: dict[tuple[int, int], list[dict[str, Any]]] = {}
        k0, k1 = self._tile_key(south, west), self._tile_key(north, east)
        for a in range(k0[0] + 1, k1[0]):  # only tiles fully inside the box are complete
            for b in range(k0[1] + 1, k1[1]):
                tiles[(a, b)] = []
        count = 0
        for el in elements:
            lat = el.get("lat") or (el.get("center") or {}).get("lat")
            lon = el.get("lon") or (el.get("center") or {}).get("lon")
            if lat is None or lon is None:
                continue
            key = self._tile_key(float(lat), float(lon))
            if key not in tiles:
                continue
            tags = el.get("tags", {})
            tiles[key].append(
                {
                    "name": tags.get("name") or tags.get("amenity", "site").replace("_", " ").title(),
                    "kind": tags.get("amenity", "site"),
                    "lat": float(lat),
                    "lon": float(lon),
                }
            )
            count += 1
        with self._lock:
            self._tiles.update(tiles)
        self.prefetched = count
        return count

    def near(self, lat: float, lon: float, radius_m: float = 200.0) -> list[dict[str, Any]] | None:
        if not self.enabled and not self.bundled:
            return None
        radius_m = max(10.0, min(radius_m, 1000.0))
        pad = radius_m / 111_000.0
        keys = {self._tile_key(lat + dlat, lon + dlon) for dlat in (-pad, 0, pad) for dlon in (-pad, 0, pad)}
        found: list[dict[str, Any]] = []
        any_loaded = False
        for key in keys:
            tile = self._load_tile(key)
            if tile is None:
                continue
            any_loaded = True
            for site in tile:
                dist = haversine_m(lat, lon, site["lat"], site["lon"])
                if dist <= radius_m:
                    found.append({"name": site["name"], "kind": site["kind"], "distance_m": round(dist, 1)})
        if not any_loaded:
            return None
        found.sort(key=lambda s: s["distance_m"])
        unique, seen = [], set()
        for s in found:
            if s["name"] not in seen:
                seen.add(s["name"])
                unique.append(s)
        return unique[:8]


def load_bundled_sites() -> list[dict[str, Any]] | None:
    """Critical sites shipped with the package (refreshed by the data workflow), if present."""
    import gzip
    import json
    from importlib import resources
    from pathlib import Path

    path = Path(str(resources.files("urbanrelay") / "data" / "critical_sites.json.gz"))
    if not path.exists():
        return None
    try:
        return json.loads(gzip.decompress(path.read_bytes()))["sites"]
    except (OSError, ValueError, KeyError) as exc:
        log.warning("could not read bundled critical sites: %s", exc)
        return None
