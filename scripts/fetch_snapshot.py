"""Fetch a snapshot of real infrastructure service requests into the package data folder.

The window defaults to 21-24 days ago so most requests are already closed: the closure records
(agency, resolution, time to close) are the ground truth for evaluation.

    python scripts/fetch_snapshot.py --days-ago 10 --span-days 3 --limit 2500
"""

from __future__ import annotations

import argparse
import gzip
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from urbanrelay.config import get_settings
from urbanrelay.data.sources import SocrataClient, normalize_records

OUT = Path(__file__).resolve().parents[1] / "urbanrelay" / "data" / "snapshot.json.gz"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--days-ago", type=float, default=21)
    p.add_argument("--span-days", type=float, default=3)
    p.add_argument("--limit", type=int, default=3000)
    p.add_argument("--out", default=str(OUT))
    args = p.parse_args()

    s = get_settings()
    end = datetime.now(UTC) - timedelta(days=args.days_ago)
    start = end - timedelta(days=args.span_days)
    client = SocrataClient(s.socrata_domain, s.socrata_dataset, s.socrata_app_token, timeout=90)
    records = None
    for attempt in range(4):  # the public API times out now and then
        try:
            records = client.fetch(limit=args.limit, since=start, until=end, order="created_date ASC")
            break
        except Exception as exc:
            print(f"fetch attempt {attempt + 1} failed: {exc}")
            time.sleep(15 * (attempt + 1))
    if records is None:
        if Path(args.out).exists():
            print(
                "::warning title=Snapshot not refreshed::The open-data API did not answer; keeping the existing snapshot."
            )
            return
        raise SystemExit("Could not fetch a snapshot and none exists yet.")
    reports = normalize_records(records)
    if len(reports) < 50:
        if Path(args.out).exists():
            print(
                f"::warning title=Snapshot not refreshed::Only {len(reports)} usable records; keeping the existing snapshot."
            )
            return
        raise SystemExit(f"Only {len(reports)} usable records returned; refusing to write a snapshot.")
    payload = {
        "source": f"https://{s.socrata_domain}/resource/{s.socrata_dataset}.json",
        "fetched_at": datetime.now(UTC).isoformat(),
        "window": [start.isoformat(), end.isoformat()],
        "records": records,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(gzip.compress(json.dumps(payload, separators=(",", ":")).encode(), compresslevel=9))
    outcomes: dict[str, int] = {}
    for r in reports:
        outcomes[r.truth.outcome] = outcomes.get(r.truth.outcome, 0) + 1
    print(f"Saved {len(records)} records ({len(reports)} usable) to {out} ({out.stat().st_size // 1024} KB)")
    print("Outcomes:", outcomes)


if __name__ == "__main__":
    main()
