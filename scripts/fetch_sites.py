"""Fetch schools, hospitals, clinics, nursing homes and fire stations for the critical-sites tool.

Source: the city's Facilities Database (FacDB) on NYC Open Data, dataset ji82-xba5. Bundling it makes
the "is this next to a school or hospital?" check reliable; the public OpenStreetMap servers it
falls back to are often overloaded.

    python scripts/fetch_sites.py
"""

from __future__ import annotations

import gzip
import json
import time
from pathlib import Path

import requests

URL = "https://data.cityofnewyork.us/resource/ji82-xba5.json"
OUT = Path(__file__).resolve().parents[1] / "urbanrelay" / "data" / "critical_sites.json.gz"


def kind_of(text: str) -> str | None:
    t = text.lower()
    if "after school" in t or "after-school" in t or "school age child care" in t:
        return None
    if "hospital" in t:
        return "hospital"
    if "nursing home" in t or "residential health care" in t:
        return "nursing_home"
    if "fire" in t and ("service" in t or "station" in t or "company" in t or "fdny" in t):
        return "fire_station"
    if "k-12" in t or "elementary" in t or "high school" in t or "middle school" in t or "public school" in t:
        return "school"
    if "pre-k" in t or "early childhood" in t:
        return "kindergarten"
    if "diagnostic and treatment" in t or "clinic" in t or "health center" in t:
        return "clinic"
    return None


def fetch(params: dict[str, str]) -> list[dict]:
    for attempt in range(4):
        try:
            r = requests.get(URL, params=params, timeout=120)
            r.raise_for_status()
            return r.json()
        except Exception as exc:  # the public API times out now and then
            print(f"attempt {attempt + 1} failed: {exc}")
            time.sleep(10 * (attempt + 1))
    raise RuntimeError("Facilities API did not answer")


def main() -> None:
    try:
        sample = fetch({"$limit": "1"})
        cols = set(sample[0]) if sample else set()
        name = next((c for c in ("facname", "name", "facility_name") if c in cols), None)
        kinds = [c for c in ("factype", "facsubgrp", "facgroup", "facdomain") if c in cols]  # specific first
        lat = next((c for c in ("latitude", "lat") if c in cols), None)
        lon = next((c for c in ("longitude", "lon", "long") if c in cols), None)
        if not (name and kinds and lat and lon):
            raise RuntimeError(f"unexpected columns: {sorted(cols)}")
        rows = fetch({"$select": ",".join([name, *kinds, lat, lon]), "$limit": "60000"})
    except Exception as exc:
        if OUT.exists():
            print(f"::warning title=Sites not refreshed::{exc}; keeping the existing file.")
            return
        print(f"::warning title=No critical-sites file::{exc}; the OpenStreetMap fallback will be used.")
        return

    sites = []
    seen = set()
    for row in rows:
        # Most specific field first: "Hospitals and clinics" is a group that also holds clinics.
        k = next((kk for c in kinds if (kk := kind_of(str(row.get(c, ""))))), None)
        try:
            la, lo = float(row[lat]), float(row[lon])
        except (KeyError, TypeError, ValueError):
            continue
        if k is None or not (40.4 < la < 41.0 and -74.3 < lo < -73.6):
            continue
        nm = str(row.get(name) or k.replace("_", " ")).strip().title()
        key = (nm, round(la, 4), round(lo, 4))
        if key in seen:
            continue
        seen.add(key)
        sites.append({"name": nm, "kind": k, "lat": round(la, 6), "lon": round(lo, 6)})
    counts: dict[str, int] = {}
    for s in sites:
        counts[s["kind"]] = counts.get(s["kind"], 0) + 1
    if len(sites) < 200:
        print(f"::warning title=Too few sites::{len(sites)} matched ({counts}); not writing the file.")
        return
    OUT.write_bytes(
        gzip.compress(json.dumps({"source": URL, "sites": sites}, separators=(",", ":")).encode())
    )
    print(f"Saved {len(sites)} sites to {OUT}: {counts}")


if __name__ == "__main__":
    main()
