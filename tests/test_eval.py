from __future__ import annotations

import json
import py_compile
from pathlib import Path

import pytest

from urbanrelay.eval.metrics import ReportDecision, compute_metrics, prf


def d(
    rid, dup=False, disp=True, outcome="repaired", score=50.0, agency="DOT", cat="pothole_road", hours=10.0
):
    return ReportDecision(rid, cat, score, dup, disp, agency, outcome, hours)


def test_prf_edge_cases():
    assert prf([], [])["f1"] is None
    assert prf([False, False], [True, False])["f1"] == 0.0
    assert prf([True], [True]) == {"precision": 1.0, "recall": 1.0, "f1": 1.0, "support": 1}


def test_compute_metrics_basic():
    decisions = [
        d("a", score=90, hours=2),
        d("b", dup=True, disp=False, outcome="duplicate"),
        d("c", outcome="not_found", score=10),
        d("e", agency="DEP", cat="pothole_road"),
    ]
    m = compute_metrics(decisions)
    assert m["routing_accuracy"] == 0.75
    assert m["duplicate_detection"]["f1"] is None  # too few duplicate labels to score
    many = compute_metrics(
        [d(str(i), dup=True, disp=False, outcome="duplicate") for i in range(6)] + decisions
    )
    assert many["duplicate_detection"]["f1"] == 1.0
    assert m["crew_dispatches"] == 3
    assert m["wasted_dispatch_rate"] == pytest.approx(1 / 3, abs=1e-3)
    assert m["actionability_auc"] == 1.0
    assert compute_metrics([]) == {"reports": 0}


def test_eval_end_to_end(settings, reports):
    pytest.importorskip("langgraph")
    from urbanrelay.eval.run import evaluate, to_markdown

    report = evaluate(reports, settings, batch_size=5, max_batches=5, history_fraction=0.2)
    assert report["data"]["reports_evaluated"] > 0
    assert report["system"]["metrics"]["duplicate_detection"]["support"] >= 1
    assert report["system"]["metrics"]["merged_reports"] >= 1
    assert report["system"]["judge"]["status"] == "skipped"
    md = to_markdown(report)
    assert "| Duplicate detection F1 |" in md
    json.dumps(report, default=str)


def test_dashboard_compiles():
    py_compile.compile(str(Path(__file__).parents[1] / "dashboard" / "app.py"), doraise=True)


def test_dashboard_runs(tmp_path, monkeypatch):
    pytest.importorskip("streamlit")
    pytest.importorskip("plotly")
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("EVAL_REPORT", str(tmp_path / "missing.json"))
    monkeypatch.setenv("URBANRELAY_API", "http://127.0.0.1:9")
    at = AppTest.from_file(str(Path(__file__).parents[1] / "dashboard" / "app.py"), default_timeout=30).run()
    assert not at.exception
