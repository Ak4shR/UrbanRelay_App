"""Offline evaluation: replay real reports through the multi-agent system and an LLM-only baseline,
then score both against the city's own repair records.

    urbanrelay-eval --batches 20 --batch-size 15 --out reports
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from urbanrelay.agents.intake import rules_category
from urbanrelay.config import Settings, get_settings
from urbanrelay.data.sources import bundled_snapshot_path, load_records_file, normalize_records
from urbanrelay.engine import Engine
from urbanrelay.eval.baseline import run_baseline
from urbanrelay.eval.judge import judge
from urbanrelay.eval.metrics import ReportDecision, compute_metrics
from urbanrelay.eval.stats import compare
from urbanrelay.memory import VectorMemory
from urbanrelay.models import Report
from urbanrelay.store import Store


def system_decisions(
    engine: Engine, evaluated: list[Report], scores: dict[str, float]
) -> list[ReportDecision]:
    by_report: dict[str, Any] = {}
    for inc in engine.store.incidents.values():
        for rid in inc.report_ids:
            by_report[rid] = inc
    dispatched_incidents = {
        wo.incident_id for wo in engine.store.work_orders.values() if wo.status in {"dispatched", "completed"}
    }
    out = []
    for r in evaluated:
        inc = by_report.get(r.id)
        truth = r.truth
        if inc is None:  # rejected at intake
            cat, score, dup, disp = rules_category(r)[0], 0.0, False, False
        else:
            cat = inc.category
            score = scores.get(inc.id, 0.0)
            dup = inc.report_ids[0] != r.id
            disp = (not dup) and inc.id in dispatched_incidents
        out.append(
            ReportDecision(
                report_id=r.id,
                category=cat,
                score=score,
                duplicate=dup,
                dispatched=disp,
                truth_agency=truth.agency if truth else None,
                truth_outcome=truth.outcome if truth else "open",
                hours_to_close=truth.hours_to_close if truth else None,
                covered=inc is not None and inc.id in dispatched_incidents,
            )
        )
    return out


async def _run_system(engine: Engine, batches: list[list[Report]]) -> list[float]:
    """Process batches in order. Crews are released as *report time* advances between batches.

    Every approval is granted straight away: there is no supervisor in a replay, and an unanswered
    approval would leave that run paused with its crews locked.
    """
    latencies = []
    for i, b in enumerate(batches):
        if i:
            engine.store.clock_offset += max(timedelta(0), b[0].created_at - batches[i - 1][0].created_at)
            engine.store.complete_due_orders(engine.store.now(), sim_speed=1.0)
            engine.store.assign_queued()
        start = time.perf_counter()
        run_id = await engine.process(b)
        pending = [w for w in engine.pending() if w["run_id"] == run_id]
        if pending:
            approve = {"decision": "approve", "reviewer": "evaluation"}
            await engine.resolve(run_id, [{"work_order_id": w["id"], **approve} for w in pending])
        if engine.store.runs.get(run_id, {}).get("status") not in {"completed", None}:
            raise RuntimeError(f"evaluation batch {i + 1} did not finish: {engine.store.runs[run_id]}")
        latencies.append(time.perf_counter() - start)
    return latencies


def evaluate(
    reports: list[Report],
    settings: Settings,
    batch_size: int = 15,
    max_batches: int | None = None,
    history_fraction: float = 0.5,
    judge_sample: int = 20,
    seed: int = 7,
) -> dict[str, Any]:
    settings = settings.model_copy(update={"feed_mode": "off", "auto_approve_after_s": 0.0})
    engine = Engine(settings, store=Store(), memory=VectorMemory())
    engine.bootstrap(reports, history_fraction)
    queue = engine.replay_queue
    batches = [queue[i : i + batch_size] for i in range(0, len(queue), batch_size)][:max_batches]
    evaluated = [r for b in batches for r in b]

    scores: dict[str, float] = {}
    counters = {"revisions": 0}

    def listen(ev: dict[str, Any]) -> None:
        for a in ev.get("data", {}).get("assessments", []) or []:
            scores[a["incident_id"]] = a["score"]
        if ev["kind"] == "revision" and ev["agent"] == "prioritizer":
            counters["revisions"] += 1

    engine.bus.listeners.append(listen)
    latencies = asyncio.run(_run_system(engine, batches))
    sys_dec = system_decisions(engine, evaluated, scores)

    base_dec: list[ReportDecision] = []
    base_rationales: list[dict[str, Any]] = []
    base_served = "n/a"
    for b in batches:
        d, rats, base_served = run_baseline(engine.llm, b)
        base_dec += d
        base_rationales += rats

    rng = random.Random(seed)
    orders = [
        w for w in engine.store.work_orders.values() if w.status in {"dispatched", "completed", "queued"}
    ]
    sample = rng.sample(orders, min(judge_sample, len(orders)))
    incidents = engine.store.incidents
    sys_items = [
        {
            "item_id": w.id,
            "fault": incidents[w.incident_id].summary if w.incident_id in incidents else "",
            "hazards": incidents[w.incident_id].hazards if w.incident_id in incidents else [],
            "level": w.level,
            "rationale": w.rationale,
            "instructions": w.instructions,
        }
        for w in sample
    ]
    base_items = [
        {
            "item_id": x["report_id"],
            "fault": x["text"],
            "level_score": x["score"],
            "rationale": x["rationale"],
            "instructions": "",
        }
        for x in rng.sample(base_rationales, min(judge_sample, len(base_rationales)))
    ]

    truth_counts: dict[str, int] = {}
    for r in evaluated:
        o = r.truth.outcome if r.truth else "open"
        truth_counts[o] = truth_counts.get(o, 0) + 1

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "data": {
            "reports_evaluated": len(evaluated),
            "batches": len(batches),
            "batch_size": batch_size,
            "history_reports": len(engine.store.history),
            "window": [evaluated[0].created_at.isoformat(), evaluated[-1].created_at.isoformat()]
            if evaluated
            else None,
            "truth_outcomes": truth_counts,
        },
        "llm": {"providers": engine.llm.names or ["offline rules"], "stats": engine.llm.snapshot()},
        "comparison": compare(sys_dec, base_dec),
        "system": {
            "metrics": compute_metrics(sys_dec),
            "latency_s": {
                "mean_per_batch": round(sum(latencies) / len(latencies), 3) if latencies else None,
                "max_per_batch": round(max(latencies), 3) if latencies else None,
            },
            "critic_revisions": counters["revisions"],
            "judge": judge(engine.llm, sys_items),
        },
        "baseline": {
            "name": "Single LLM call" if engine.llm.available else "Simple rules, no agents",
            "served_by": base_served,
            "metrics": compute_metrics(base_dec),
            "judge": judge(engine.llm, base_items),
        },
    }


def _comparison_lines(report: dict[str, Any]) -> list[str]:
    """Say plainly whether the gap between the two systems is larger than chance."""
    labels = {"dispatch_precision": "Dispatch precision", "actionability_auc": "Actionability AUC"}

    def ci(v: list[float] | None) -> str:
        return f"{v[0]:.2f} to {v[1]:.2f}" if v else "n/a"

    lines = [
        "",
        "## How sure are we? (95% intervals)",
        "",
        f"| Metric | Multi-agent system | {report['baseline']['name']} | Difference | Reading |",
        "|---|---|---|---|---|",
    ]
    for key, c in report.get("comparison", {}).items():
        lines.append(
            f"| {labels[key]} | {ci(c['system_ci'])} | {ci(c['baseline_ci'])} "
            f"| {ci(c['difference_ci'])} | {c['verdict']} |"
        )
    known = report["system"]["metrics"].get("dispatches_with_known_outcome")
    lines += ["", f"Dispatch precision for the system rests on {known} dispatches with a known outcome."]
    if report["llm"]["providers"] == ["offline rules"]:
        lines.append("No language model was used in this run: both columns are rule-based.")
    return lines


def to_markdown(report: dict[str, Any]) -> str:
    s, b = report["system"]["metrics"], report["baseline"]["metrics"]

    def fmt(v: Any) -> str:
        if v is None:
            return "n/a"
        if isinstance(v, float):
            return f"{v:.3f}"
        return str(v)

    rows = [
        (
            "Routing accuracy (vs. responding agency)",
            s.get("routing_accuracy"),
            b.get("routing_accuracy"),
            "↑",
        ),
        ("Duplicate detection F1", s["duplicate_detection"]["f1"], b["duplicate_detection"]["f1"], "↑"),
        (
            "Duplicate detection precision",
            s["duplicate_detection"]["precision"],
            b["duplicate_detection"]["precision"],
            "↑",
        ),
        (
            "Duplicate detection recall",
            s["duplicate_detection"]["recall"],
            b["duplicate_detection"]["recall"],
            "↑",
        ),
        ("Crew dispatches", s.get("crew_dispatches"), b.get("crew_dispatches"), "↓"),
        (
            "Dispatch precision (led to a repair)",
            s.get("dispatch_precision"),
            b.get("dispatch_precision"),
            "↑",
        ),
        (
            "Wasted dispatch rate (no fault, duplicate or not the city's job)",
            s.get("wasted_dispatch_rate"),
            b.get("wasted_dispatch_rate"),
            "↓",
        ),
        ("Real faults that got a crew in the window", s.get("fault_coverage"), b.get("fault_coverage"), "↑"),
        ("Reports merged as duplicates", s.get("merged_reports"), b.get("merged_reports"), ""),
        (
            "Actionability AUC (score vs. repaired)",
            s.get("actionability_auc"),
            b.get("actionability_auc"),
            "↑",
        ),
        (
            "Urgency Spearman (score vs. time-to-repair)",
            s.get("urgency_spearman"),
            b.get("urgency_spearman"),
            "↑",
        ),
    ]
    lines = [
        "# Evaluation",
        "",
        f"Generated {report['generated_at'][:16].replace('T', ' ')} UTC from {report['data']['reports_evaluated']} "
        f"real reports in {report['data']['batches']} batches. Model: {', '.join(report['llm']['providers'])}.",
        "",
        f"| Metric | Multi-agent system | {report['baseline']['name']} | Better |",
        "|---|---|---|---|",
    ]
    lines += [f"| {name} | {fmt(sv)} | {fmt(bv)} | {arrow} |" for name, sv, bv, arrow in rows]
    lines += _comparison_lines(report)
    sj, bj = report["system"]["judge"], report["baseline"]["judge"]
    lines += ["", "## LLM-as-judge (1-5)", ""]
    if sj.get("status") == "ok":
        lines += [
            "| Criterion | System | Baseline |",
            "|---|---|---|",
            *[
                f"| {c} | {sj.get(c)} | {bj.get(c, 'n/a')} |"
                for c in ("evidence", "priority_fit", "actionability", "overall")
            ],
        ]
    else:
        lines.append(f"Judge {sj.get('status')}: {sj.get('reason', '')}")
    lines += [
        "",
        f"Critic revisions: {report['system']['critic_revisions']}. Mean batch latency "
        f"{report['system']['latency_s']['mean_per_batch']} s.",
        "",
        *(
            [
                f"Duplicate detection: {s['duplicate_detection']['note']} ({s['duplicate_detection']['support']} labelled)."
            ]
            if s["duplicate_detection"].get("note")
            else []
        ),
        "Dispatch precision and waste only count dispatches whose real outcome is known.",
        "",
        "Ground truth comes from each request's closure record (responding agency, resolution text and "
        "time to close). Time-to-close is a proxy for how urgently the city treated a fault.",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Evaluate UrbanRelay against real repair records.")
    parser.add_argument(
        "--snapshot", help="records file (.json or .json.gz); defaults to the bundled snapshot"
    )
    parser.add_argument("--batches", type=int, default=0, help="0 replays every held-out report")
    parser.add_argument("--batch-size", type=int, default=15)
    parser.add_argument("--history-fraction", type=float, default=0.5)
    parser.add_argument("--judge-sample", type=int, default=20)
    parser.add_argument("--out", default="reports")
    args = parser.parse_args(argv)

    path = Path(args.snapshot) if args.snapshot else bundled_snapshot_path()
    if path is None or not path.exists():
        raise SystemExit("No snapshot found. Run scripts/fetch_snapshot.py first.")
    reports = normalize_records(load_records_file(path))
    report = evaluate(
        reports,
        get_settings(),
        args.batch_size,
        args.batches or None,
        args.history_fraction,
        args.judge_sample,
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "eval_report.json").write_text(json.dumps(report, indent=2, default=str))
    (out / "eval_report.md").write_text(to_markdown(report))
    print(to_markdown(report))


if __name__ == "__main__":  # pragma: no cover
    main()
