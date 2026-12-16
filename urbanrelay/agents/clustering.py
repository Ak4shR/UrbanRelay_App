"""Clustering agent: merges duplicate reports into incidents.

Reports are grouped per category with complete-linkage agglomerative clustering on haversine
distance, so every pair inside a cluster is within ``cluster_radius_m`` (no chaining along a
street). Identical normalised addresses count as distance 0. New reports can also join an
incident that is still open from an earlier batch.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import timedelta
from typing import Any

import numpy as np
from sklearn.cluster import AgglomerativeClustering

from urbanrelay.agents.deps import Deps
from urbanrelay.agents.intake import rules_severity
from urbanrelay.geo import centroid, haversine_m
from urbanrelay.models import CATEGORY_LABELS, Incident, IntakeResult, Report, event, new_id
from urbanrelay.security import looks_like_injection
from urbanrelay.tracing import traceable


def norm_address(addr: str) -> str:
    a = addr.lower()
    a = re.sub(r"\b(street|st\.?)\b", "st", a)
    a = re.sub(r"\b(avenue|ave\.?)\b", "ave", a)
    a = re.sub(r"\b(road|rd\.?)\b", "rd", a)
    a = re.sub(r"\b(boulevard|blvd\.?)\b", "blvd", a)
    return re.sub(r"[^a-z0-9 ]", "", re.sub(r"\s+", " ", a)).strip()


def distance_matrix(points: list[tuple[float, float]], addresses: list[str]) -> np.ndarray:
    n = len(points)
    d = np.zeros((n, n), dtype=float)
    for i in range(n):
        for j in range(i + 1, n):
            same_addr = addresses[i] and addresses[i] == addresses[j]
            dist = 0.0 if same_addr else haversine_m(*points[i], *points[j])
            d[i, j] = d[j, i] = dist
    return d


def cluster_labels(points: list[tuple[float, float]], addresses: list[str], radius_m: float) -> list[int]:
    if len(points) == 0:
        return []
    if len(points) == 1:
        return [0]
    model = AgglomerativeClustering(
        n_clusters=None, metric="precomputed", linkage="complete", distance_threshold=radius_m
    )
    return [int(x) for x in model.fit_predict(distance_matrix(points, addresses))]


def _summary(category: str, reports: list[Report], address: str) -> str:
    # Reports joined from earlier batches carry their raw wording, so screen it again here.
    details = sorted(
        {r.descriptor for r in reports if r.descriptor and not looks_like_injection(r.descriptor)}
    )
    what = ", ".join(details[:3]) or CATEGORY_LABELS.get(category, category)
    where = f" at {address}" if address else ""
    count = f"{len(reports)} reports" if len(reports) > 1 else "1 report"
    return f"{CATEGORY_LABELS.get(category, category)}: {what}{where} ({count})"


@traceable(name="clustering_agent")
def run_clustering(
    deps: Deps, run_id: str, reports: list[dict[str, Any]], intake: list[dict[str, Any]]
) -> dict[str, Any]:
    by_id = {r["id"]: Report.model_validate(r) for r in reports}
    results = [IntakeResult.model_validate(i) for i in intake]
    accepted = [res for res in results if res.valid and res.report_id in by_id]
    radius = deps.settings.cluster_radius_m
    if not accepted:
        return {
            "incidents": [],
            "events": [
                event(run_id, "clustering", "incidents_formed", "No valid reports to cluster.", incidents=[])
            ],
        }

    batch_time = max(by_id[r.report_id].created_at for r in accepted)
    window_start = batch_time - timedelta(hours=deps.settings.cluster_window_h)
    existing = deps.store.open_incidents(since=window_start)

    groups: dict[str, list[IntakeResult]] = defaultdict(list)
    for res in accepted:
        groups[res.category].append(res)

    incidents: list[Incident] = []
    merged_reports = 0
    for category, members in groups.items():
        # Two unfamiliar reports at one spot may be different problems, so "other" is never merged.
        olds = [] if category == "other" else [i for i in existing if i.category == category]
        points = [(by_id[m.report_id].lat, by_id[m.report_id].lon) for m in members]  # type: ignore[misc]
        points += [(i.lat, i.lon) for i in olds]
        addresses = [norm_address(by_id[m.report_id].address) for m in members]
        addresses += [norm_address(i.address) for i in olds]
        labels = (
            list(range(len(points))) if category == "other" else cluster_labels(points, addresses, radius)
        )

        clusters: dict[int, list[int]] = defaultdict(list)
        for idx, label in enumerate(labels):
            clusters[label].append(idx)

        for idxs in clusters.values():
            new_members = [members[i] for i in idxs if i < len(members)]
            old_members = sorted(
                (olds[i - len(members)] for i in idxs if i >= len(members)), key=lambda x: x.first_seen
            )
            if not new_members:
                continue
            new_reports = [by_id[m.report_id] for m in new_members]
            hazards = sorted(
                {h for m in new_members for h in m.hazards} | {h for o in old_members for h in o.hazards}
            )
            if old_members:
                base = old_members[0]
                report_ids = list(dict.fromkeys(base.report_ids + [r.id for r in new_reports]))
                pts = [(r.lat, r.lon) for r in new_reports] + [(base.lat, base.lon)]
                all_reports = [
                    r for rid in report_ids if (r := deps.store.reports.get(rid) or by_id.get(rid))
                ]
                incident = Incident.model_validate(
                    {
                        **base.model_dump(),
                        "report_ids": report_ids,
                        "last_seen": max([base.last_seen] + [r.created_at for r in new_reports]),
                        "hazards": hazards,
                        "severity": max(
                            [base.severity, rules_severity(hazards)] + [m.severity for m in new_members]
                        ),
                        "summary": _summary(category, all_reports or new_reports, base.address),
                        "merged_into_existing": True,
                    }
                )
                merged_reports += len(new_reports)
            else:
                lat, lon = centroid((r.lat, r.lon) for r in new_reports)  # type: ignore[misc]
                anchor = min(new_reports, key=lambda r: r.created_at)
                pts = [(r.lat, r.lon) for r in new_reports]
                incident = Incident(
                    id=new_id("INC"),
                    category=category,  # type: ignore[arg-type]
                    lat=round(lat, 6),
                    lon=round(lon, 6),
                    address=anchor.address,
                    borough=anchor.borough,
                    report_ids=[r.id for r in sorted(new_reports, key=lambda r: r.created_at)],
                    first_seen=anchor.created_at,
                    last_seen=max(r.created_at for r in new_reports),
                    hazards=hazards,
                    severity=max(m.severity for m in new_members),
                    summary=_summary(category, new_reports, anchor.address),
                )
                merged_reports += len(new_reports) - 1
            incident.spread_m = round(
                max((haversine_m(incident.lat, incident.lon, p[0], p[1]) for p in pts), default=0.0),
                1,  # type: ignore[arg-type]
            )
            incidents.append(incident)

    incidents.sort(key=lambda i: (-i.severity, -i.report_count))
    for inc in incidents:
        deps.store.upsert_incident(inc)
    msg = (
        f"Formed {len(incidents)} incidents from {len(accepted)} reports "
        f"({merged_reports} duplicate reports merged, "
        f"{sum(1 for i in incidents if i.merged_into_existing)} joined open incidents)."
    )
    return {
        "incidents": [i.model_dump(mode="json") for i in incidents],
        "events": [
            event(
                run_id,
                "clustering",
                "incidents_formed",
                msg,
                incidents=[i.model_dump(mode="json") for i in incidents],
                merged=merged_reports,
            )
        ],
    }
