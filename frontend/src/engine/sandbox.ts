/**
 * In-browser dispatch engine for the "Try it yourself" mode.
 *
 * It runs the same pipeline as the Python service (intake → clustering → context → prioritiser →
 * dispatcher → critic loop → supervisor → commit) using the agents' deterministic rules, and emits
 * the same events, so every panel of the dashboard reacts to it exactly as it does to the live API.
 * Crews then travel, repair the fault and free up, which closes each citizen's ticket.
 */
import type { AgentEvent, Category, Crew, CriticIssue, Incident, Level, Report, WorkOrder } from "../types";
import { haversine, travelMinutes, validCoords } from "./geo";
import {
  CATEGORY_DEPARTMENT,
  JOB_MINUTES,
  LEVEL_FLOOR,
  LEVEL_ORDER,
  SENSITIVE_SITES,
  SEVERE_HAZARDS,
  classify,
  describesSomething,
  hazards as findHazards,
  instructionsFor,
  levelFor,
  ruleScore,
  severity,
} from "./rules";
import { type Fetch, type HistoryRecord, Memory, type SiteRecord, SitesTool, WeatherTool } from "./tools";

export interface NewReport {
  text: string;
  lat: number;
  lon: number;
  address?: string;
  complaint_type?: string;
  descriptor?: string;
  source?: string;
}

export interface Decision {
  work_order_id: string;
  decision: "approve" | "reject" | "override";
  level?: Level;
  note?: string;
}

export interface SandboxOptions {
  crews: Crew[];
  history?: HistoryRecord[];
  /** City facilities (schools, hospitals...) bundled with the site; OpenStreetMap is the fallback. */
  sites?: SiteRecord[] | null;
  fetch?: Fetch;
  network?: boolean;
  /** Orders at or above this level wait for the person using the page. */
  approvalLevel?: Level;
  /** Pause between agents, in ms, so people can follow the pipeline. 0 in tests. */
  stepMs?: number;
  now?: () => number;
}

interface Assessment {
  incident_id: string;
  score: number;
  level: Level;
  rationale: string;
  factors: string[];
  confidence: number;
  revision: number;
  served_by: string;
}

interface Ctx {
  incident_id: string;
  weather: Record<string, unknown> | null;
  critical_sites: { name: string; kind: string; distance_m: number }[];
  nearby_open: number;
  repeat_requests: number;
  similar_cases: { summary: string; category: string; level: string | null; outcome: string | null; similarity: number }[];
  risk_factors: string[];
  notes: string;
  mode: "plan";
  served_by: string;
}

export const NOT_A_FAULT = "not recognisable as an infrastructure fault";
const RADIUS_M = 75;
const WINDOW_MS = 72 * 3600_000;
const ACTIVE = new Set(["proposed", "pending_approval", "approved", "dispatched"]);
const LEVEL_WEIGHT: Record<Level, number> = { P1: 4, P2: 2, P3: 1, P4: 0.5 };
const SERVED = "in-browser rules";

const human = (s: string) => s.replace(/_/g, " ");
const normAddr = (a: string) =>
  a
    .toLowerCase()
    .replace(/\b(street|st\.?)\b/g, "st")
    .replace(/\b(avenue|ave\.?)\b/g, "ave")
    .replace(/[^a-z0-9 ]/g, "")
    .replace(/\s+/g, " ")
    .trim();

/** Same travel animation length as the map uses (MapView.travelMs), so tickets and vehicles agree. */
export function travelMs(etaMin: number | null | undefined): number {
  return Math.min(9000, Math.max(2500, (etaMin ?? 20) * 140));
}
export function jobMs(category: Category): number {
  return Math.min(9000, Math.max(3000, JOB_MINUTES[category] * 50));
}

export class SandboxEngine {
  onEvent: (ev: AgentEvent) => void = () => undefined;
  autoApprove = false;
  speed = 1;

  readonly crews: Crew[];
  private memory: Memory;
  private weather: WeatherTool;
  private sites: SitesTool;
  private approvalLevel: Level;
  private stepMs: number;
  private now: () => number;
  private seq = 0;
  private chain: Promise<unknown> = Promise.resolve();
  private incidents = new Map<string, Incident & { status: string }>();
  private orders = new Map<string, WorkOrder>();
  private waiting = new Map<string, { orders: WorkOrder[]; resolve: (d: Decision[]) => void }>();
  private timers = new Set<ReturnType<typeof setTimeout>>();
  private bbox: [number, number, number, number] | null;

  constructor(opts: SandboxOptions) {
    this.crews = opts.crews;
    this.memory = new Memory([...(opts.history ?? [])]);
    const f = opts.fetch ?? ((u: string, i?: RequestInit) => fetch(u, i));
    this.weather = new WeatherTool(f, opts.network ?? true);
    this.sites = new SitesTool(f, opts.network ?? true, opts.sites);
    this.approvalLevel = opts.approvalLevel ?? "P2";
    this.stepMs = opts.stepMs ?? 700;
    this.now = opts.now ?? Date.now;
    if (opts.crews.length) {
      const lats = opts.crews.map((c) => c.lat);
      const lons = opts.crews.map((c) => c.lon);
      this.bbox = [Math.min(...lats) - 0.35, Math.min(...lons) - 0.35, Math.max(...lats) + 0.35, Math.max(...lons) + 0.35];
    } else this.bbox = null;
  }

  /** Approx. service area, for the UI to warn before a report is sent. */
  inServiceArea(lat: number, lon: number): boolean {
    if (!this.bbox) return true;
    const [s, w, n, e] = this.bbox;
    return lat >= s && lat <= n && lon >= w && lon <= e;
  }

  toolHealth() {
    return {
      weather: { calls: this.weather.calls, failures: this.weather.failures },
      sites: { calls: this.sites.calls, failures: this.sites.failures },
    };
  }

  dispose() {
    for (const t of this.timers) clearTimeout(t);
    this.timers.clear();
    for (const w of this.waiting.values()) w.resolve([]);
    this.waiting.clear();
  }

  // ------------------------------------------------------------------ helpers
  private id(prefix: string) {
    this.seq += 1;
    return `${prefix}-${(this.seq + Math.floor(Math.random() * 1e6)).toString(16).padStart(6, "0")}`;
  }

  private emit(runId: string, agent: string, kind: AgentEvent["kind"], message: string, data: Record<string, unknown> = {}, incidentId: string | null = null) {
    this.onEvent({ id: this.id("ev"), ts: new Date(this.now()).toISOString(), run_id: runId, agent, kind, message, incident_id: incidentId, data });
  }

  private pause(factor = 1) {
    const ms = (this.stepMs * factor) / Math.max(0.25, this.speed);
    return ms > 0 ? new Promise((r) => setTimeout(r, ms)) : Promise.resolve();
  }

  private later(ms: number, fn: () => void) {
    const t = setTimeout(() => {
      this.timers.delete(t);
      fn();
    }, ms);
    this.timers.add(t);
  }

  private crewLoad(excludeRun?: string): Map<string, number> {
    const load = new Map(this.crews.map((c) => [c.id, 0]));
    for (const o of this.orders.values()) {
      if (o.crew_id && ACTIVE.has(o.status) && o.run_id !== excludeRun) load.set(o.crew_id, (load.get(o.crew_id) ?? 0) + 1);
    }
    return load;
  }

  // ------------------------------------------------------------------ public API
  /** File one or more reports. Resolves with the run id once the run is planned (approval may still be pending). */
  submit(reports: NewReport[]): { runId: string; reportIds: string[]; done: Promise<void> } {
    const runId = this.id("RUN");
    const stamped: Report[] = reports.map((r) => ({
      id: this.id(r.source === "feed" ? "feed" : "you"),
      source: r.source ?? "web",
      created_at: new Date(this.now()).toISOString(),
      text: (r.text ?? "").trim().slice(0, 600),
      complaint_type: r.complaint_type ?? "",
      descriptor: r.descriptor ?? (r.text ?? "").trim().slice(0, 80),
      address: r.address ?? "",
      borough: "",
      lat: r.lat,
      lon: r.lon,
    }));
    const done = (this.chain = this.chain.then(() => this.run(runId, stamped)).catch((err) => {
      this.emit(runId, "system", "error", `Run failed: ${String(err).slice(0, 200)}`);
    })) as Promise<void>;
    return { runId, reportIds: stamped.map((r) => r.id), done };
  }

  /** Supervisor decisions for a run waiting on approval. Returns false if nothing was waiting. */
  decide(runId: string, decisions: Decision[]): boolean {
    const w = this.waiting.get(runId);
    if (!w) return false;
    this.waiting.delete(runId);
    w.resolve(decisions);
    return true;
  }

  pendingRuns(): string[] {
    return [...this.waiting.keys()];
  }

  // ------------------------------------------------------------------ pipeline
  private async run(runId: string, reports: Report[]) {
    this.emit(runId, "system", "run_started", `Batch of ${reports.length} new report${reports.length === 1 ? "" : "s"} received.`, { reports });
    await this.pause();

    // Intake
    const results = reports.map((r) => this.intake(r));
    const accepted = results.filter((x) => x.valid);
    const rejected = results.length - accepted.length;
    this.emit(
      runId,
      "intake",
      "intake_done",
      `Validated ${results.length} report${results.length === 1 ? "" : "s"}: ${accepted.length} accepted, ${rejected} rejected, ${accepted.filter((a) => a.hazards.length).length} with hazards.`,
      { results },
    );
    await this.pause();
    if (!accepted.length) {
      this.emit(runId, "system", "run_completed", "Run complete. Nothing to dispatch.");
      return;
    }

    // Clustering
    const byId = new Map(reports.map((r) => [r.id, r]));
    const { incidents, merged, joined } = this.cluster(accepted, byId);
    this.emit(
      runId,
      "clustering",
      "incidents_formed",
      `Formed ${incidents.length} incident${incidents.length === 1 ? "" : "s"} from ${accepted.length} report${accepted.length === 1 ? "" : "s"} (${merged} duplicate report${merged === 1 ? "" : "s"} merged, ${joined} joined open incidents).`,
      { incidents, merged },
    );
    await this.pause();

    // Context through tools
    const contexts = new Map<string, Ctx>();
    for (const inc of incidents) {
      contexts.set(inc.id, await this.context(runId, inc));
      await this.pause(0.3);
    }

    // Prioritiser
    let assessments = new Map(incidents.map((i) => [i.id, this.score(i, contexts.get(i.id), 0)]));
    this.emit(runId, "prioritizer", "priorities_set", `Scored ${incidents.length} incident${incidents.length === 1 ? "" : "s"}: ${this.dist(assessments)}`, {
      assessments: [...assessments.values()],
    });
    await this.pause();

    // Dispatcher
    let orders = this.dispatch(runId, incidents, assessments, new Set());
    this.emit(runId, "dispatcher", "dispatch_planned", this.planMessage(orders, incidents, false), { work_orders: orders });
    await this.pause();

    // Critic loop
    for (let round = 0; ; round++) {
      const issues = this.critique(incidents, contexts, assessments, orders);
      const blocking = issues.filter((i) => i.blocking);
      const final = round >= 2;
      const pass = !blocking.length || final;
      const targets = [...new Set(blocking.map((i) => i.target))];
      const summary = pass
        ? blocking.length
          ? `Round ${round + 1}: ${blocking.length} issue(s) remain after max revisions; passed to human review.`
          : `Round ${round + 1}: plan passes all ${orders.length} order checks.`
        : `Round ${round + 1}: ${blocking.length} blocking issue(s); sending back to ${targets.join(" and ")}.`;
      this.emit(runId, "critic", "critique", summary, { issues, verdict: { round: round + 1, approved: pass } });
      await this.pause();
      if (pass) {
        if (blocking.length) {
          for (const o of orders) if (o.crew_id && blocking.some((b) => b.incident_id === o.incident_id)) {
            o.requires_approval = true;
            o.approval_reason = "unresolved critic issue";
          }
        }
        break;
      }
      const toPrio = blocking.filter((i) => i.target === "prioritizer");
      if (toPrio.length) {
        assessments = new Map(assessments);
        for (const issue of toPrio) {
          const a = issue.incident_id ? assessments.get(issue.incident_id) : undefined;
          const floor = (issue as CriticIssue & { min_level?: Level }).min_level;
          if (a && floor && LEVEL_ORDER[a.level] > LEVEL_ORDER[floor]) {
            const score = Math.max(a.score, LEVEL_FLOOR[floor] + 2);
            assessments.set(a.incident_id, {
              ...a,
              score,
              level: levelFor(score),
              revision: round + 1,
              rationale: `${a.rationale} Raised to ${floor} after critic review: ${issue.message} ${issue.suggestion}`.trim(),
            });
          }
        }
        const changed = [...new Set(toPrio.map((i) => i.incident_id))].map((id) => assessments.get(id as string)).filter(Boolean);
        this.emit(runId, "prioritizer", "revision", `Re-scored ${changed.length} incident${changed.length === 1 ? "" : "s"}: ${this.dist(assessments)}`, {
          assessments: changed,
          revision: round + 1,
        });
        await this.pause();
      }
      const overtime = new Set(blocking.filter((i) => i.rule === "p1_unassigned" || i.rule === "p1_slow_eta").map((i) => i.incident_id as string));
      orders = this.dispatch(runId, incidents, assessments, overtime);
      this.emit(runId, "dispatcher", "revision", this.planMessage(orders, incidents, true), { work_orders: orders, revision: round + 1 });
      await this.pause();
    }

    // Supervisor
    const pending = orders.filter((o) => o.requires_approval);
    let decisions: Decision[] = [];
    if (pending.length) {
      for (const o of pending) o.status = "pending_approval";
      this.emit(runId, "human", "approval_required", `${pending.length} work order${pending.length === 1 ? "" : "s"} need${pending.length === 1 ? "s" : ""} supervisor approval.`, {
        work_orders: pending.map((o) => ({ ...o })),
      });
      decisions = await new Promise<Decision[]>((resolve) => {
        this.waiting.set(runId, { orders: pending, resolve });
        if (this.autoApprove) {
          this.later(1800 / Math.max(0.25, this.speed), () =>
            this.decide(runId, pending.map((o) => ({ work_order_id: o.id, decision: "approve", note: "Auto-approval policy" }))),
          );
        }
      });
      this.applyDecisions(runId, orders, decisions);
      await this.pause(0.5);
    }
    this.commit(runId, orders);
  }

  // ------------------------------------------------------------------ agents
  private intake(r: Report) {
    const text = `${r.descriptor} ${r.text}`;
    let reject: string | null = null;
    if (!(r.text.trim() || r.descriptor.trim() || r.complaint_type.trim())) reject = "empty report text";
    else if (r.text.trim().length > 0 && r.text.trim().length < 3) reject = "report text too short";
    else if (!validCoords(r.lat, r.lon)) reject = "missing or invalid location";
    else if (!this.inServiceArea(r.lat as number, r.lon as number)) reject = "outside service area";
    const { category, confidence } = classify(r.complaint_type, r.descriptor, r.text);
    const hz = reject ? [] : findHazards(text);
    // Unfamiliar wording is kept as "other", which a person must approve before a crew goes.
    if (!reject && !describesSomething(`${r.complaint_type} ${text}`)) reject = NOT_A_FAULT;
    return {
      report_id: r.id,
      valid: !reject,
      reject_reason: reject,
      category,
      hazards: hz,
      severity: severity(hz),
      summary: (r.descriptor || r.text).slice(0, 160),
      confidence: reject ? 1 : confidence,
      served_by: SERVED,
      _report: r,
    } as const;
  }

  private cluster(accepted: ReturnType<SandboxEngine["intake"]>[], byId: Map<string, Report>) {
    const now = this.now();
    const out = new Map<string, Incident & { status: string }>();
    let merged = 0;
    let joined = 0;
    for (const res of accepted) {
      const r = byId.get(res.report_id) as Report;
      const lat = r.lat as number;
      const lon = r.lon as number;
      const addr = normAddr(r.address);
      const candidates = [...out.values(), ...[...this.incidents.values()].filter((i) => i.status !== "resolved" && i.status !== "rejected" && now - Date.parse(i.last_seen) < WINDOW_MS)];
      const match = candidates.find(
        // Two unfamiliar reports at one spot may be different problems, so "other" is never merged.
        (i) => res.category !== "other" && i.category === res.category && (haversine(lat, lon, i.lat, i.lon) <= RADIUS_M || (addr && normAddr(i.address) === addr)),
      );
      if (match) {
        const hz = [...new Set([...match.hazards, ...res.hazards])].sort();
        const ids = [...match.report_ids, r.id];
        const updated = {
          ...match,
          report_ids: ids,
          report_count: ids.length,
          last_seen: r.created_at,
          hazards: hz,
          severity: Math.max(match.severity, res.severity, severity(hz)),
          summary: `${human(res.category)}: ${match.summary.split(": ").slice(1).join(": ").replace(/ \(\d+ reports?\)$/, "")} (${ids.length} reports)`,
          merged_into_existing: !out.has(match.id),
        };
        if (!out.has(match.id)) joined += 1;
        out.set(match.id, updated);
        merged += 1;
      } else {
        const inc = {
          id: this.id("INC"),
          category: res.category as Category,
          lat,
          lon,
          address: r.address,
          borough: "",
          report_ids: [r.id],
          report_count: 1,
          first_seen: r.created_at,
          last_seen: r.created_at,
          hazards: [...res.hazards],
          severity: res.severity,
          summary: `${human(res.category)}: ${res.summary}${r.address ? ` at ${r.address}` : ""} (1 report)`,
          merged_into_existing: false,
          status: "open",
        };
        out.set(inc.id, inc);
      }
    }
    for (const inc of out.values()) this.incidents.set(inc.id, inc);
    const incidents = [...out.values()].map(({ status: _s, ...i }) => i as Incident);
    return { incidents, merged, joined };
  }

  private async context(runId: string, inc: Incident): Promise<Ctx> {
    const call = async <T,>(tool: string, fn: () => Promise<T>, summary: (v: T) => string, ok: (v: T) => boolean = () => true) => {
      const t0 = performance.now();
      let value: T | null = null;
      let good = false;
      try {
        value = await fn();
        good = ok(value);
      } catch {
        good = false;
      }
      this.emit(runId, "context", "tool_call", `${tool} → ${value == null || !good ? "unavailable" : summary(value)}`, { tool, ok: good, ms: Math.round(performance.now() - t0), mode: "plan" }, inc.id);
      return good ? value : null;
    };
    const weather = await call("get_weather", () => this.weather.at(inc.lat, inc.lon), (w) =>
      `${w?.temperature_c}°C, ${w?.condition}, ${w?.precip_24h_mm} mm/24h${w?.freeze_thaw ? ", freeze-thaw" : ""}`, (w) => w != null);
    const sites = await call("find_critical_sites", () => this.sites.near(inc.lat, inc.lon, 200), (s) =>
      (s ?? []).slice(0, 3).map((x) => `${x.name} (${Math.round(x.distance_m)} m)`).join(", ") || "none nearby", (s) => s != null);
    const history = (await call("get_location_history", async () => this.memory.locationHistory(inc.lat, inc.lon, 60, new Date(inc.first_seen)), (h) =>
      `${h.length} earlier requests at this spot`)) ?? [];
    const similar = (await call("recall_similar_cases", async () => this.memory.similar(inc.summary, inc.category), (c) =>
      `${c.length} similar past cases${c.length ? ` (top: ${c[0].rec.outcome})` : ""}`)) ?? [];
    const nearby = (await call("count_open_incidents_nearby", async () =>
      [...this.incidents.values()].filter((i) => i.status !== "resolved" && haversine(inc.lat, inc.lon, i.lat, i.lon) <= 400).length, (n) =>
      `${n} open incidents nearby`)) ?? 1;

    const factors: string[] = [];
    if (weather?.freeze_thaw && ["pothole_road", "water_main_hydrant", "sidewalk_curb"].includes(inc.category)) factors.push("freeze-thaw cycle in last 48h");
    if ((weather?.precip_24h_mm ?? 0) >= 10 && ["sewer_drainage", "pothole_road", "tree_hazard"].includes(inc.category)) factors.push(`heavy rain (${weather?.precip_24h_mm} mm in 24h)`);
    for (const s of (sites ?? []).slice(0, 2)) factors.push(`${human(s.kind)} within ${Math.round(s.distance_m)} m (${s.name})`);
    if (history.length >= 2) factors.push(`repeat location: ${history.length} earlier requests in 90 days`);
    if (nearby - 1 >= 3) factors.push(`${nearby - 1} other open incidents within 400 m`);
    const ctx: Ctx = {
      incident_id: inc.id,
      weather: weather as Record<string, unknown> | null,
      critical_sites: sites ?? [],
      nearby_open: Math.max(0, nearby - 1),
      repeat_requests: history.length,
      similar_cases: similar.map((c) => ({ summary: `${c.rec.type}: ${c.rec.detail}`, category: c.rec.category, level: null, outcome: c.rec.outcome, similarity: Math.round(c.sim * 1000) / 1000 })),
      risk_factors: factors,
      notes: "",
      mode: "plan",
      served_by: SERVED,
    };
    this.emit(runId, "context", "context_ready", `${inc.id}: ${factors.join("; ") || "no aggravating factors found"}`, { context: ctx }, inc.id);
    return ctx;
  }

  private score(inc: Incident, ctx: Ctx | undefined, revision: number): Assessment {
    const { score, factors } = ruleScore({
      category: inc.category,
      hazards: inc.hazards,
      report_count: inc.report_count,
      critical_sites: ctx?.critical_sites,
      weather: ctx?.weather as { freeze_thaw?: boolean; precip_24h_mm?: number | null } | null,
      repeat_requests: ctx?.repeat_requests,
      similar_outcomes: ctx?.similar_cases.map((c) => c.outcome),
    });
    return {
      incident_id: inc.id,
      score,
      level: levelFor(score),
      rationale: `Rule score from: ${factors.join("; ")}.`,
      factors,
      confidence: factors.length <= 2 ? 0.6 : 0.72,
      revision,
      served_by: SERVED,
    };
  }

  private dist(a: Map<string, Assessment>) {
    const c = { P1: 0, P2: 0, P3: 0, P4: 0 } as Record<Level, number>;
    for (const x of a.values()) c[x.level] += 1;
    return `P1 ${c.P1}, P2 ${c.P2}, P3 ${c.P3}, P4 ${c.P4}`;
  }

  private dispatch(runId: string, incidents: Incident[], assessments: Map<string, Assessment>, overtime: Set<string>): WorkOrder[] {
    for (const [id, o] of this.orders) if (o.run_id === runId && ["proposed", "pending_approval", "queued"].includes(o.status)) this.orders.delete(id);
    const covered = new Set([...this.orders.values()].filter((o) => ACTIVE.has(o.status)).map((o) => o.incident_id));
    const load = this.crewLoad(runId);
    const todo = incidents
      .filter((i) => !covered.has(i.id) && assessments.has(i.id))
      .sort((a, b) => {
        const x = assessments.get(a.id) as Assessment;
        const y = assessments.get(b.id) as Assessment;
        return LEVEL_ORDER[x.level] - LEVEL_ORDER[y.level] || y.score - x.score;
      });
    const orders: WorkOrder[] = [];
    // Most urgent first, each to the cheapest qualified crew with a free slot (optimal for one job at a time;
    // the server solves the batch jointly with the Hungarian algorithm).
    for (const inc of todo) {
      const a = assessments.get(inc.id) as Assessment;
      const options = this.crews
        .filter((c) => c.skills.includes(inc.category))
        .map((c) => {
          const free = c.capacity - (load.get(c.id) ?? 0);
          const dist = haversine(inc.lat, inc.lon, c.lat, c.lon);
          const eta = travelMinutes(dist);
          const ot = free <= 0;
          return { c, dist, eta, ot, cost: eta * LEVEL_WEIGHT[a.level] + (ot ? 250 : 0) };
        })
        .filter((o) => !o.ot || overtime.has(inc.id))
        .sort((x, y) => x.cost - y.cost);
      const pick = options[0];
      const unknown = inc.category === "other";
      const base: WorkOrder = {
        id: this.id("WO"),
        run_id: runId,
        incident_id: inc.id,
        category: inc.category,
        department: CATEGORY_DEPARTMENT[inc.category],
        crew_id: null,
        crew_name: null,
        level: a.level,
        score: a.score,
        eta_minutes: null,
        distance_km: null,
        lat: inc.lat,
        lon: inc.lon,
        address: inc.address,
        report_ids: inc.report_ids,
        instructions: instructionsFor(inc.category, inc.hazards),
        rationale: a.rationale,
        status: "queued",
        requires_approval: false,
        approval_reason: null,
        reviewer: null,
        review_note: null,
        critic_notes: [],
        served_by: SERVED,
      };
      if (!pick) {
        const held = a.level === "P1" || unknown;
        orders.push({ ...base, requires_approval: held, approval_reason: held ? `no qualified crew free${unknown ? "; unfamiliar type of issue" : ""}` : null });
        continue;
      }
      load.set(pick.c.id, (load.get(pick.c.id) ?? 0) + 1);
      const reasons: string[] = unknown ? ["unfamiliar type of issue"] : [];
      if (LEVEL_ORDER[a.level] <= LEVEL_ORDER[this.approvalLevel]) reasons.push(`${a.level} dispatch`);
      if (a.confidence < 0.55) reasons.push(`low confidence (${a.confidence.toFixed(2)})`);
      if (pick.ot) reasons.push("overtime slot authorised");
      orders.push({
        ...base,
        crew_id: pick.c.id,
        crew_name: pick.c.name,
        eta_minutes: Math.round(pick.eta * 10) / 10,
        distance_km: Math.round(pick.dist / 10) / 100,
        status: "proposed",
        requires_approval: reasons.length > 0,
        approval_reason: reasons.join("; ") || null,
      });
    }
    for (const o of orders) this.orders.set(o.id, o);
    return orders;
  }

  private planMessage(orders: WorkOrder[], incidents: Incident[], revision: boolean) {
    const assigned = orders.filter((o) => o.crew_id);
    const covered = incidents.length - orders.length;
    return (
      `${revision ? "Re-planned" : "Planned"} ${assigned.length} crew assignment${assigned.length === 1 ? "" : "s"}, ${orders.length - assigned.length} queued` +
      (covered > 0 ? `, ${covered} already covered by an active work order` : "") +
      (assigned.length ? `, ${assigned.filter((o) => o.requires_approval).length} need approval` : "") +
      "."
    );
  }

  private critique(incidents: Incident[], contexts: Map<string, Ctx>, assessments: Map<string, Assessment>, orders: WorkOrder[]) {
    type Issue = CriticIssue & { rule: string; min_level?: Level };
    const issues: Issue[] = [];
    for (const inc of incidents) {
      const a = assessments.get(inc.id);
      if (!a) continue;
      const severe = inc.hazards.filter((h) => SEVERE_HAZARDS.has(h));
      const nearSensitive = (contexts.get(inc.id)?.critical_sites ?? []).some((s) => SENSITIVE_SITES.has(s.kind) && s.distance_m <= 150);
      if (severe.length && nearSensitive && LEVEL_ORDER[a.level] > 1)
        issues.push({ target: "prioritizer", incident_id: inc.id, rule: "severe_hazard_near_vulnerable_site", message: `Severe hazard (${severe.map(human).join(", ")}) next to a school or hospital is only ${a.level}.`, suggestion: "Life-safety hazard beside a vulnerable site must be P1.", blocking: true, min_level: "P1" });
      else if (severe.length && LEVEL_ORDER[a.level] > 2)
        issues.push({ target: "prioritizer", incident_id: inc.id, rule: "hazard_floor", message: `Severe hazard (${severe.map(human).join(", ")}) scored ${a.level}.`, suggestion: "Severe hazards are at least P2.", blocking: true, min_level: "P2" });
      if (inc.report_count >= 4 && a.level === "P4")
        issues.push({ target: "prioritizer", incident_id: inc.id, rule: "volume_floor", message: `${inc.report_count} independent reports but only P4.`, suggestion: "Four or more reports indicate public impact; at least P3.", blocking: true, min_level: "P3" });
    }
    for (const o of orders) {
      if (!o.crew_id) {
        if (o.level === "P1")
          issues.push({ target: "dispatcher", incident_id: o.incident_id, rule: "p1_unassigned", message: "P1 incident left in the queue with no crew.", suggestion: "Authorise an overtime slot on the nearest qualified crew.", blocking: true });
        continue;
      }
      if (o.level === "P1" && (o.eta_minutes ?? 0) > 90 && !(o.approval_reason ?? "").includes("overtime"))
        issues.push({ target: "dispatcher", incident_id: o.incident_id, rule: "p1_slow_eta", message: `P1 response ETA ${Math.round(o.eta_minutes ?? 0)} min exceeds 90 min.`, suggestion: "Use a nearer crew with an overtime slot if none is free.", blocking: true });
    }
    return issues;
  }

  private applyDecisions(runId: string, orders: WorkOrder[], decisions: Decision[]) {
    const by = new Map(decisions.map((d) => [d.work_order_id, d]));
    for (const o of orders) {
      if (!o.requires_approval) continue;
      const d = by.get(o.id);
      const reviewer = d?.note === "Auto-approval policy" ? "Auto-approval policy" : "You (supervisor)";
      if (!d) {
        o.status = "queued";
        o.review_note = "No reviewer decision; held in queue.";
        continue;
      }
      if (d.decision === "reject") {
        o.status = "rejected";
      } else {
        if (d.decision === "override" && d.level && d.level !== o.level) {
          const raised = LEVEL_ORDER[d.level] < LEVEL_ORDER[o.level];
          o.score = raised ? Math.max(o.score, LEVEL_FLOOR[d.level] + 2) : Math.min(o.score, LEVEL_FLOOR[d.level] + 10);
          o.level = d.level;
        }
        o.status = o.crew_id ? "approved" : "queued";
      }
      o.reviewer = reviewer;
      o.review_note = d.note ?? null;
      const verb = d.decision === "approve" ? "approved" : d.decision === "reject" ? "rejected" : "re-prioritised and approved";
      this.emit(runId, "human", "approval_resolved", `${reviewer} ${verb} ${o.id} (${o.level}, ${human(o.category)})`, { work_order: { ...o }, decision: d.decision }, o.incident_id);
    }
  }

  private commit(runId: string, orders: WorkOrder[]) {
    for (const o of orders) {
      if (o.status === "proposed" || o.status === "approved") o.status = "dispatched";
      this.orders.set(o.id, o);
      const inc = this.incidents.get(o.incident_id);
      if (inc) inc.status = o.status === "dispatched" ? "assigned" : o.status === "rejected" ? "rejected" : "queued";
      if (o.status === "dispatched") this.scheduleCompletion(o);
    }
    const c = (s: string) => orders.filter((o) => o.status === s).length;
    this.emit(runId, "dispatcher", "work_orders_committed", `Committed: ${c("dispatched")} dispatched, ${c("queued")} queued, ${c("rejected")} rejected.`, {
      work_orders: orders.map((o) => ({ ...o })),
    });
    this.emit(runId, "system", "run_completed", "Run complete.");
  }

  private scheduleCompletion(o: WorkOrder) {
    const ms = (travelMs(o.eta_minutes) + jobMs(o.category)) / Math.max(0.25, this.speed);
    this.later(ms, () => {
      const cur = this.orders.get(o.id);
      if (!cur || cur.status !== "dispatched") return;
      cur.status = "completed";
      const inc = this.incidents.get(o.incident_id);
      if (inc) {
        inc.status = "resolved";
        for (const rid of inc.report_ids)
          this.memory.add({ id: rid, lat: inc.lat, lon: inc.lon, type: human(inc.category), detail: inc.summary, category: inc.category, outcome: "repaired", created_at: inc.first_seen });
      }
      this.emit("sim", "system", "crew_update", `${cur.crew_name} finished the repair${cur.address ? ` at ${cur.address}` : ""}; crew back in service.`, {
        work_orders: [{ ...cur }],
      }, cur.incident_id);
      this.assignQueued(cur.crew_id as string);
    });
  }

  /** A crew just freed up: give it the most urgent queued job it is qualified for. */
  private assignQueued(crewId: string) {
    const crew = this.crews.find((c) => c.id === crewId);
    if (!crew) return;
    const queued = [...this.orders.values()]
      .filter((o) => o.status === "queued" && (o.reviewer || !o.requires_approval) && crew.skills.includes(o.category))
      .sort((a, b) => LEVEL_ORDER[a.level] - LEVEL_ORDER[b.level] || b.score - a.score)[0];
    if (!queued) return;
    if ((this.crewLoad().get(crewId) ?? 0) >= crew.capacity) return;
    const dist = haversine(queued.lat, queued.lon, crew.lat, crew.lon);
    Object.assign(queued, {
      crew_id: crew.id,
      crew_name: crew.name,
      eta_minutes: Math.round(travelMinutes(dist) * 10) / 10,
      distance_km: Math.round(dist / 10) / 100,
      status: "dispatched",
    });
    const inc = this.incidents.get(queued.incident_id);
    if (inc) inc.status = "assigned";
    this.emit(queued.run_id, "dispatcher", "work_orders_committed", `${crew.name} is free again and takes queued job ${queued.id} (${queued.level}).`, {
      work_orders: [{ ...queued }],
    });
    this.scheduleCompletion(queued);
  }
}
