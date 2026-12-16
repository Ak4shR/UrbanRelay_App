import { useEffect, useState } from "react";

interface Metrics {
  reports?: number;
  routing_accuracy?: number | null;
  duplicate_detection?: { precision: number | null; recall: number | null; f1: number | null; support: number; note?: string };
  merged_reports?: number;
  dispatches_with_known_outcome?: number;
  crew_dispatches?: number;
  dispatch_precision?: number | null;
  wasted_dispatch_rate?: number | null;
  actionability_auc?: number | null;
  urgency_spearman?: number | null;
  fault_coverage?: number | null;
}

type Range = [number, number] | null;

interface Comparison {
  system_ci: Range;
  baseline_ci: Range;
  difference_ci: Range;
  verdict: "system better" | "baseline better" | "no clear difference" | "not enough data";
}

interface Judge {
  status: string;
  reason?: string;
  overall?: number;
  evidence?: number;
  priority_fit?: number;
  actionability?: number;
  judge_model?: string;
}

interface EvalReport {
  generated_at: string;
  data: { reports_evaluated: number; batches: number; window?: string[] };
  llm: { providers: string[] };
  comparison?: Record<string, Comparison>;
  system: { metrics: Metrics; judge: Judge; critic_revisions: number };
  baseline: { name: string; metrics: Metrics; judge: Judge };
}

// Validated two-series palette (dark surface): system blue, baseline amber.
const SYS = "#5b8def";
const BASE = "#c98a55";

const ROWS: { key: string; label: string; better: "higher" | "lower"; get: (m: Metrics) => number | null | undefined; compare?: string }[] = [
  { key: "dup", label: "Duplicate reports caught (F1)", better: "higher", get: (m) => m.duplicate_detection?.f1 },
  { key: "prec", label: "Dispatches that led to a repair", better: "higher", get: (m) => m.dispatch_precision, compare: "dispatch_precision" },
  { key: "waste", label: "Dispatches wasted: no fault, duplicate or not the city's job", better: "lower", get: (m) => m.wasted_dispatch_rate },
  { key: "auc", label: "Urgency score separates real faults (AUC, 50% is chance)", better: "higher", get: (m) => m.actionability_auc, compare: "actionability_auc" },
  { key: "route", label: "Routed to the right department", better: "higher", get: (m) => m.routing_accuracy },
];

function Bar({ value, color, label }: { value: number | null | undefined; color: string; label: string }) {
  const v = value == null ? null : Math.max(0, Math.min(1, value));
  return (
    <div className="evbar" title={`${label}: ${v == null ? "not available" : v.toFixed(3)}`}>
      <span className="evbar__track">
        {v != null && <span className="evbar__fill" style={{ width: `${v * 100}%`, background: color }} />}
      </span>
      <span className="evbar__val">{v == null ? "n/a" : `${Math.round(v * 100)}%`}</span>
    </div>
  );
}

const VERDICT: Record<Comparison["verdict"], string> = {
  "system better": "The agents do better",
  "baseline better": "The baseline does better",
  "no clear difference": "No clear difference",
  "not enough data": "Not enough data to tell",
};

function Reading({ c }: { c?: Comparison }) {
  if (!c) return null;
  const pts = (v: number) => `${v > 0 ? "+" : ""}${Math.round(v * 100)}`;
  return (
    <p className={`reading reading--${c.verdict.replaceAll(" ", "-")}`}>
      <b>{VERDICT[c.verdict]}</b>
      {c.difference_ci && ` (gap ${pts(c.difference_ci[0])} to ${pts(c.difference_ci[1])} points, 95% interval)`}
    </p>
  );
}

export default function EvalPanel({ url }: { url: string }) {
  const [report, setReport] = useState<EvalReport | null>(null);
  const [state, setState] = useState<"loading" | "ok" | "missing">("loading");

  useEffect(() => {
    fetch(url)
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then((j: EvalReport) => {
        setReport(j);
        setState("ok");
      })
      .catch(() => setState("missing"));
  }, [url]);

  if (state === "loading") return <p className="empty">Loading the latest evaluation.</p>;
  if (!report)
    return (
      <p className="empty">
        No evaluation has been published yet. The weekly data workflow runs <code>urbanrelay-eval</code> and publishes
        the results here.
      </p>
    );
  const s = report.system.metrics;
  const b = report.baseline.metrics;
  return (
    <div className="eval">
      <p className="eval__lede">
        {report.data.reports_evaluated} real service requests replayed through the agents and through a simpler
        baseline, then checked against what the city actually did.
      </p>
      {report.llm.providers.includes("offline rules") && (
        <p className="note">No language model was used in this run. It compares the agents' rules with simpler rules.</p>
      )}
      <div className="legend-row" aria-hidden>
        <span>
          <i style={{ background: SYS }} /> Multi-agent system
        </span>
        <span>
          <i style={{ background: BASE }} /> {report.baseline.name}
        </span>
      </div>
      <dl className="evrows">
        {ROWS.filter((row) => row.get(s) != null || row.get(b) != null).map((row) => (
          <div key={row.key} className="evrow">
            <dt>
              {row.label}
              <small>{row.better === "higher" ? "higher is better" : "lower is better"}</small>
            </dt>
            <dd>
              <Bar value={row.get(s)} color={SYS} label="Multi-agent system" />
              <Bar value={row.get(b)} color={BASE} label={report.baseline.name} />
              <Reading c={row.compare ? report.comparison?.[row.compare] : undefined} />
            </dd>
          </div>
        ))}
      </dl>
      <table className="evtable">
        <caption>Raw numbers</caption>
        <thead>
          <tr>
            <th scope="col">Measure</th>
            <th scope="col">System</th>
            <th scope="col">Baseline</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <th scope="row">Reports merged as duplicates</th>
            <td>{s.merged_reports ?? "n/a"}</td>
            <td>{b.merged_reports ?? "n/a"}</td>
          </tr>
          <tr>
            <th scope="row">Real faults that got a crew in time</th>
            <td>{s.fault_coverage == null ? "n/a" : `${Math.round(s.fault_coverage * 100)}%`}</td>
            <td>{b.fault_coverage == null ? "n/a" : `${Math.round(b.fault_coverage * 100)}%`}</td>
          </tr>
          <tr>
            <th scope="row">Crew dispatches</th>
            <td>{s.crew_dispatches ?? "n/a"}</td>
            <td>{b.crew_dispatches ?? "n/a"}</td>
          </tr>
          <tr>
            <th scope="row">Urgency vs. real repair speed (Spearman)</th>
            <td>{s.urgency_spearman?.toFixed(2) ?? "n/a"}</td>
            <td>{b.urgency_spearman?.toFixed(2) ?? "n/a"}</td>
          </tr>
          <tr>
            <th scope="row">LLM-as-judge, overall (1 to 5)</th>
            <td>{report.system.judge.status === "ok" ? report.system.judge.overall : "not run"}</td>
            <td>{report.baseline.judge.status === "ok" ? report.baseline.judge.overall : "not run"}</td>
          </tr>
          <tr>
            <th scope="row">Critic revisions</th>
            <td>{report.system.critic_revisions}</td>
            <td>none</td>
          </tr>
        </tbody>
      </table>
      <p className="eval__foot">
        Model: {report.llm.providers.join(", ")}. Generated {new Date(report.generated_at).toLocaleDateString()}. Dispatch
        measures count only requests whose real outcome is known.
        {s.duplicate_detection?.note && ` Duplicate accuracy is not scored: the ${s.duplicate_detection.note}.`}
        {report.system.judge.status !== "ok" && ` LLM-as-judge needs an API key: ${report.system.judge.reason ?? ""}.`}
      </p>
    </div>
  );
}
