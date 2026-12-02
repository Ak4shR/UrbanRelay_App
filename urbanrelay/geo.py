"""Small geospatial helpers (no GIS dependency needed)."""

from __future__ import annotations

import math
from collections.abc import Iterable

EARTH_RADIUS_M = 6_371_008.8


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def valid_coords(lat: float | None, lon: float | None) -> bool:
    if lat is None or lon is None:
        return False
    try:
        lat_f, lon_f = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    if math.isnan(lat_f) or math.isnan(lon_f):
        return False
    if lat_f == 0.0 and lon_f == 0.0:  # "null island" - a classic bad geocode
        return False
    return -90 <= lat_f <= 90 and -180 <= lon_f <= 180


def centroid(points: Iterable[tuple[float, float]]) -> tuple[float, float]:
    pts = list(points)
    if not pts:
        raise ValueError("centroid of empty point set")
    return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)


def travel_minutes(distance_m: float, speed_kmh: float, overhead_min: float = 8.0) -> float:
    """Urban travel estimate: straight-line distance inflated by a 1.35 detour factor."""
    if speed_kmh <= 0:
        raise ValueError("speed must be positive")
    return overhead_min + (distance_m * 1.35 / 1000.0) / speed_kmh * 60.0
