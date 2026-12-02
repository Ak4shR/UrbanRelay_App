from datetime import UTC, datetime

import pytest

from urbanrelay.data.sources import (
    SocrataClient,
    classify_outcome,
    normalize_record,
    normalize_records,
    parse_ts,
)
from urbanrelay.geo import centroid, haversine_m, travel_minutes, valid_coords


def test_normalize_skips_bad_and_sorts(raw_records):
    reports = normalize_records(raw_records)
    assert len(reports) == len(raw_records) - 1  # the garbage record is dropped
    assert reports == sorted(reports, key=lambda r: r.created_at)
    assert len({r.id for r in reports}) == len(reports)


def test_normalize_dedupes_ids(raw_records):
    reports = normalize_records(raw_records + raw_records[:3])
    assert len(reports) == len(raw_records) - 1


def test_truth_is_separate_and_hidden_from_public(reports):
    r = next(r for r in reports if r.id == "2002")
    assert r.truth.outcome == "duplicate"
    assert r.truth.hours_to_close == pytest.approx(25.17, abs=0.01)
    assert "truth" not in r.public()


def test_missing_coordinates_become_none(reports):
    r = next(r for r in reports if r.id == "2012")
    assert r.lat is None and r.lon is None


def test_address_title_cased(reports):
    assert next(r for r in reports if r.id == "2001").address == "West 42 Street"


@pytest.mark.parametrize(
    ("text", "status", "expected"),
    [
        (
            "... determined that this complaint is a duplicate of a previously filed complaint",
            "Closed",
            "duplicate",
        ),
        ("inspected the location and the condition was not found.", "Closed", "not_found"),
        ("inspected the condition and repaired the problem.", "Closed", "repaired"),
        ("This complaint was referred to another agency.", "Closed", "referred"),
        (None, "Open", "open"),
        ("Something unusual happened.", "Closed", "other"),
        (
            "found that the condition meets its standards and/or there is a valid permit",
            "Closed",
            "not_found",
        ),
        ("issued a Corrective Action Repair (CAR) to the contractor", "Closed", "repaired"),
        ("NYC Parks created a work order for the tree condition.", "Closed", "repaired"),
        ("Property owners must maintain, repair, and install the sidewalks", "Closed", "referred"),
        ("Service Request status for this request is available on the website.", "Closed", "open"),
        ("could not find the problem. It you would like to pursue the complaint", "Closed", "not_found"),
    ],
)
def test_classify_outcome(text, status, expected):
    assert classify_outcome(text, status) == expected


def test_parse_ts_variants():
    assert parse_ts("2026-11-28T08:00:00.000") == datetime(2026, 11, 28, 8, tzinfo=UTC)
    assert parse_ts("2026-11-28T08:00:00Z").tzinfo is not None
    assert parse_ts("not a date") is None
    assert parse_ts("") is None


def test_closed_before_created_has_no_duration():
    r = normalize_record(
        {"unique_key": "9", "created_date": "2026-11-28T10:00:00", "closed_date": "2026-11-27T10:00:00"}
    )
    assert r is not None and r.truth.hours_to_close is None


def test_socrata_query_is_scoped():
    client = SocrataClient("example.org", "abcd-1234")
    where = client._where(datetime(2026, 11, 1, tzinfo=UTC), None)
    assert "Street Light Condition" in where and "created_date > '2026-11-01T00:00:00'" in where


def test_geo_helpers():
    d = haversine_m(40.7571, -73.9899, 40.7580, -73.9855)
    assert 350 < d < 420
    assert valid_coords(40.7, -73.9)
    assert not valid_coords(0, 0)
    assert not valid_coords(None, 1)
    assert not valid_coords(float("nan"), 1)
    assert not valid_coords(91, 0)
    assert centroid([(0, 0), (2, 2)]) == (1, 1)
    with pytest.raises(ValueError):
        centroid([])
    assert travel_minutes(0, 20) == 8.0
    with pytest.raises(ValueError):
        travel_minutes(100, 0)
