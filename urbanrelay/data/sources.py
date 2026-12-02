"""Data sources.

Real reports come from an Open311-style public service-request feed exposed through the
Socrata SODA API (the default is the NYC Open Data 311 dataset). Records are normalised into
:class:`urbanrelay.models.Report`; what the city actually did (agency, closure, resolution text)
is kept apart as ground truth for evaluation and is never shown to the agents.
"""

from __future__ import annotations

import gzip
import json
import logging
import os
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import requests

from urbanrelay.geo import valid_coords
from urbanrelay.models import GroundTruth, Report

log = logging.getLogger(__name__)

# Complaint types that describe physical infrastructure faults.
INFRA_COMPLAINT_TYPES: tuple[str, ...] = (
    "Street Condition",
    "Highway Condition",
    "Street Light Condition",
    "Traffic Signal Condition",
    "Sidewalk Condition",
    "Curb Condition",
    "Water System",
    "Sewer",
    "Damaged Tree",
    "Overgrown Tree/Branches",
    "Dead/Dying Tree",
)

FIELDS = (
    "unique_key,created_date,closed_date,agency,complaint_type,descriptor,location_type,"
    "incident_address,street_name,cross_street_1,intersection_street_1,intersection_street_2,borough,"
    "latitude,longitude,status,resolution_description"
)


def parse_ts(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


# Closure texts are matched in order. "repaired" means the agency confirmed a real fault and fixed it or
# ordered the fix (repair, work order, corrective action, summons); "not_found" means no actionable fault
# (not found, or the asset meets standards). Phrases come from the agencies' actual resolution texts.
_OUTCOME_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("duplicate", ("duplicate",)),
    (
        "not_found",
        (
            "not found",
            "could not find",
            "did not find",
            "unable to find",
            "no evidence",
            "did not observe",
            "no violation",
            "meets its standards",
            "meets resurfacing standards",
            "in compliance",
            "not hazardous",
            "no work is necessary",
            "no action is necessary",
            "no further action",
        ),
    ),
    (
        "repaired",
        (
            "repaired",
            "performed the work",
            "corrected the condition",
            "fixed",
            "restored",
            "replaced",
            "made safe",
            "completed the work",
            "removed the",
            "entered into the maintenance system",
            "corrective action repair",
            "issued a summons",
            "created a work order",
            "requires general maintenance",
            "has requested the department of environmental protection",
        ),
    ),
    (
        "referred",
        (
            "referred",
            "forwarded",
            "another agency",
            "jurisdiction",
            "property owner",
            "work done by owner",
            "re-assignment",
            "private property",
        ),
    ),
    (
        "open",
        (
            "status for this request is available",
            "will inspect",
            "will visit",
            "will determine",
            "has been scheduled",
        ),
    ),
)


def classify_outcome(resolution: str | None, status: str | None) -> str:
    text = (resolution or "").lower()
    for outcome, needles in _OUTCOME_RULES:
        if any(n in text for n in needles):
            return outcome
    if (status or "").lower() in {"open", "assigned", "in progress", "pending", "started"}:
        return "open"
    return "other" if text else "open"


def _clean_text(*parts: str | None) -> str:
    joined = ". ".join(p.strip() for p in parts if p and str(p).strip())
    return re.sub(r"\s+", " ", joined).strip()


def normalize_record(rec: dict[str, Any]) -> Report | None:
    """Turn one raw service-request record into a Report. Returns None if unusable."""
    rid = str(rec.get("unique_key") or rec.get("id") or "").strip()
    created = parse_ts(rec.get("created_date") or rec.get("created_at"))
    if not rid or created is None:
        return None
    lat, lon = rec.get("latitude"), rec.get("longitude")
    try:
        lat_f = float(lat) if lat not in (None, "") else None
        lon_f = float(lon) if lon not in (None, "") else None
    except (TypeError, ValueError):
        lat_f = lon_f = None
    if not valid_coords(lat_f, lon_f):
        lat_f = lon_f = None

    complaint = str(rec.get("complaint_type") or "").strip()
    descriptor = str(rec.get("descriptor") or "").strip()
    location_type = str(rec.get("location_type") or "").strip()
    text = rec.get("text") or _clean_text(
        f"{complaint}: {descriptor}" if descriptor else complaint,
        f"Location type: {location_type}" if location_type else "",
    )
    address = str(rec.get("incident_address") or rec.get("address") or "").strip()
    if not address:
        a, b = (str(rec.get(k) or "").strip() for k in ("intersection_street_1", "intersection_street_2"))
        street = str(rec.get("street_name") or "").strip()
        cross = str(rec.get("cross_street_1") or "").strip()
        address = f"{a} & {b}" if a and b else (f"{street} & {cross}" if street and cross else street or a)

    closed = parse_ts(rec.get("closed_date"))
    resolution = rec.get("resolution_description")
    status = rec.get("status")
    hours = None
    if closed is not None and closed >= created:
        hours = round((closed - created).total_seconds() / 3600.0, 2)
    truth = GroundTruth(
        agency=(rec.get("agency") or None),
        status=status,
        resolution=resolution,
        outcome=classify_outcome(resolution, status),  # type: ignore[arg-type]
        closed_at=closed,
        hours_to_close=hours,
    )
    return Report(
        id=rid,
        source=str(rec.get("source") or "open311"),
        created_at=created,
        text=text,
        complaint_type=complaint,
        descriptor=descriptor,
        address=address.title() if address.isupper() else address,  # "W 42 St & 5 Ave" style
        borough=str(rec.get("borough") or "").strip().title(),
        lat=lat_f,
        lon=lon_f,
        truth=truth,
    )


def normalize_records(records: Iterable[dict[str, Any]]) -> list[Report]:
    out: list[Report] = []
    seen: set[str] = set()
    for rec in records:
        try:
            report = normalize_record(rec)
        except Exception as exc:  # one malformed record must never sink a batch
            log.warning("skipping malformed record: %s", exc)
            continue
        if report and report.id not in seen:
            seen.add(report.id)
            out.append(report)
    out.sort(key=lambda r: r.created_at)
    return out


class SocrataClient:
    """Minimal SODA API client for the public service-request dataset."""

    def __init__(self, domain: str, dataset: str, app_token: str = "", timeout: float = 30.0):
        self.base = f"https://{domain}/resource/{dataset}.json"
        self.app_token = app_token
        self.timeout = timeout
        self.session = requests.Session()

    def _where(self, since: datetime | None, until: datetime | None) -> str:
        types = ",".join(f"'{t}'" for t in INFRA_COMPLAINT_TYPES)
        clauses = [f"complaint_type in ({types})", "latitude IS NOT NULL"]
        if since:
            clauses.append(f"created_date > '{since.strftime('%Y-%m-%dT%H:%M:%S')}'")
        if until:
            clauses.append(f"created_date <= '{until.strftime('%Y-%m-%dT%H:%M:%S')}'")
        return " AND ".join(clauses)

    def fetch(
        self,
        limit: int = 500,
        since: datetime | None = None,
        until: datetime | None = None,
        order: str = "created_date DESC",
    ) -> list[dict[str, Any]]:
        params = {
            "$select": FIELDS,
            "$where": self._where(since, until),
            "$order": order,
            "$limit": str(max(1, min(limit, 50_000))),
        }
        headers = {"X-App-Token": self.app_token} if self.app_token else {}
        resp = self.session.get(self.base, params=params, headers=headers, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            raise ValueError(f"unexpected SODA response: {str(data)[:200]}")
        return data


def load_records_file(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    raw = gzip.decompress(p.read_bytes()) if p.suffix == ".gz" else p.read_bytes()
    payload = json.loads(raw.decode("utf-8"))
    return payload["records"] if isinstance(payload, dict) else payload


def bundled_snapshot_path() -> Path | None:
    """The newest real-data snapshot shipped with the package (refreshed by a GitHub Action).

    ``URBANRELAY_SNAPSHOT`` overrides the location.
    """
    override = os.getenv("URBANRELAY_SNAPSHOT")
    if override:
        return Path(override) if Path(override).exists() else None
    base = resources.files("urbanrelay") / "data"
    for name in ("snapshot.json.gz", "snapshot.json"):
        candidate = Path(str(base / name))
        if candidate.exists():
            return candidate
    return None


def load_bundled_reports() -> list[Report]:
    path = bundled_snapshot_path()
    if path is None:
        return []
    return normalize_records(load_records_file(path))
