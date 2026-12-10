import type {
  AgentEvent,
  AgentName,
  Assessment,
  Context,
  Crew,
  CriticIssue,
  Incident,
  IntakeResult,
  Report,
  ToolCall,
  WorkOrder,
} from "../types";

export const PIPELINE: AgentName[] = ["intake", "clustering", "context", "prioritizer", "dispatcher", "critic", "human"];

export interface ReportView extends Report {
  arrivedAt: number;
  intake?: IntakeResult;
  incidentId?: string;
}

export interface IncidentView extends Incident {
  formedAt: number;
  updatedAt: number;
  assessment?: Assessment;
  previousLevel?: string;
  context?: Context;
  tools: ToolCall[];
  issues: CriticIssue[];
  status: "triage" | "assigned" | "queued" | "awaiting" | "resolved" | "rejected";
}

export interface OrderView extends WorkOrder {
  committedAt?: number;
  completedAt?: number;
}

export interface AgentStatus {
  lastMessage: string;
  lastAt: number;
  count: number;
}

export interface Stats {
  reports: number;
  rejected: number;
  incidents: number;
  merged: number;
  toolCalls: number;
  critiques: number;
  revisions: number;
  dispatched: number;
  queued: number;
  approvals: number;
  completed: number;
}

export interface State {
  reports: Record<string, ReportView>;
  incidents: Record<string, IncidentView>;
  orders: Record<string, OrderView>;
  crews: Crew[];
  feed: AgentEvent[];
  agents: Partial<Record<AgentName, AgentStatus>>;
  active: { agent: AgentName | null; at: number; runId: string | null };
  pending: Record<string, string>; // work order id -> run id
  focus: { incidentId: string; at: number } | null;
  stats: Stats;
  lastEventTs: string | null;
}

export type Action =
  | { type: "reset"; crews?: Crew[] }
  | { type: "event"; ev: AgentEvent; at: number }
  | { type: "events"; evs: AgentEvent[]; at: number };

const FEED_LIMIT = 250;

/** Events that update state but would only add noise to the decision feed. */
function quiet(ev: AgentEvent): boolean {
  if (ev.kind === "tool_call") return true;
  if (ev.kind === "context_ready") {
    const ctx = (ev.data?.context ?? {}) as { risk_factors?: unknown[] };
    return !Array.isArray(ctx.risk_factors) || ctx.risk_factors.length === 0;
  }
  return false;
}

export const emptyStats: Stats = {
  reports: 0,
  rejected: 0,
  incidents: 0,
  merged: 0,
  toolCalls: 0,
  critiques: 0,
  revisions: 0,
  dispatched: 0,
  queued: 0,
  approvals: 0,
  completed: 0,
};

export function initialState(crews: Crew[] = []): State {
  return {
    reports: {},
    incidents: {},
    orders: {},
    crews,
    feed: [],
    agents: {},
    active: { agent: null, at: 0, runId: null },
    pending: {},
    focus: null,
    stats: { ...emptyStats },
    lastEventTs: null,
  };
}

function list<T>(v: unknown): T[] {
  return Array.isArray(v) ? (v as T[]) : [];
}

function upsertOrders(s: State, orders: WorkOrder[], at: number, committed = false) {
  for (const o of orders) {
    const prev = s.orders[o.id];
    s.orders[o.id] = {
      ...prev,
      ...o,
      committedAt: committed && o.status === "dispatched" ? prev?.committedAt ?? at : prev?.committedAt,
      completedAt: o.status === "completed" ? prev?.completedAt ?? at : prev?.completedAt,
    };
  }
}

/** A (re)plan supersedes the run's earlier proposals, exactly as the dispatcher drops them server-side. */
function replacePlan(s: State, runId: string, orders: WorkOrder[], at: number) {
  const keep = new Set(orders.map((o) => o.id));
  for (const [id, o] of Object.entries(s.orders)) {
    if (o.run_id === runId && !keep.has(id) && (o.status === "proposed" || o.status === "queued" || o.status === "pending_approval")) {
      delete s.orders[id];
    }
  }
  upsertOrders(s, orders, at);
}

function setIncidentStatus(s: State, id: string, status: IncidentView["status"], at: number) {
  const inc = s.incidents[id];
  if (inc) s.incidents[id] = { ...inc, status, updatedAt: at };
}

function recount(s: State) {
  const orders = Object.values(s.orders);
  const reports = Object.values(s.reports);
  s.stats = {
    ...s.stats,
    reports: reports.length,
    rejected: reports.filter((r) => r.intake && !r.intake.valid).length,
    incidents: Object.keys(s.incidents).length,
    dispatched: orders.filter((o) => o.status === "dispatched" || o.status === "completed").length,
    queued: orders.filter((o) => o.status === "queued").length,
    completed: orders.filter((o) => o.status === "completed").length,
    approvals: Object.keys(s.pending).length,
  };
}

/** Pure reducer: (state, agent event) -> new state. Shared by the live stream and the demo replay. */
export function apply(prev: State, ev: AgentEvent, at: number): State {
  const s: State = {
    ...prev,
    reports: { ...prev.reports },
    incidents: { ...prev.incidents },
    orders: { ...prev.orders },
    agents: { ...prev.agents },
    pending: { ...prev.pending },
    stats: { ...prev.stats },
    feed: quiet(ev) ? prev.feed : [ev, ...prev.feed].slice(0, FEED_LIMIT),
    lastEventTs: ev.ts,
  };
  const agent = ev.agent as AgentName;
  if (agent !== "system") {
    const a = s.agents[agent];
    s.agents[agent] = { lastMessage: ev.message, lastAt: at, count: (a?.count ?? 0) + 1 };
    s.active = { agent, at, runId: ev.run_id };
  }
  const d = ev.data ?? {};

  switch (ev.kind) {
    case "run_started":
      for (const r of list<Report>(d.reports)) {
        if (!s.reports[r.id]) s.reports[r.id] = { ...r, arrivedAt: at };
      }
      s.active = { agent: "intake", at, runId: ev.run_id };
      break;
    case "intake_done":
      for (const res of list<IntakeResult>(d.results)) {
        const r = s.reports[res.report_id];
        if (r) s.reports[res.report_id] = { ...r, intake: res };
      }
      break;
    case "incidents_formed": {
      for (const inc of list<Incident>(d.incidents)) {
        const prevInc = s.incidents[inc.id];
        s.incidents[inc.id] = {
          ...prevInc,
          ...inc,
          formedAt: prevInc?.formedAt ?? at,
          updatedAt: at,
          tools: prevInc?.tools ?? [],
          issues: [],
          status: prevInc && prevInc.status !== "triage" ? prevInc.status : "triage",
        };
        for (const rid of inc.report_ids) {
          const r = s.reports[rid];
          if (r) s.reports[rid] = { ...r, incidentId: inc.id };
        }
      }
      s.stats.merged += Number(d.merged ?? 0);
      break;
    }
    case "tool_call": {
      s.stats.toolCalls += 1;
      const inc = ev.incident_id ? s.incidents[ev.incident_id] : undefined;
      if (inc) {
        const call: ToolCall = {
          tool: String(d.tool ?? ""),
          ok: Boolean(d.ok),
          ms: Number(d.ms ?? 0),
          mode: String(d.mode ?? "plan"),
          summary: ev.message.split("→ ").slice(1).join("→ ") || ev.message,
        };
        s.incidents[inc.id] = { ...inc, tools: [...inc.tools, call].slice(-12), updatedAt: at };
      }
      break;
    }
    case "context_ready": {
      const inc = ev.incident_id ? s.incidents[ev.incident_id] : undefined;
      if (inc && d.context) s.incidents[inc.id] = { ...inc, context: d.context as Context, updatedAt: at };
      break;
    }
    case "priorities_set":
    case "revision": {
      if (ev.kind === "revision" && agent === "prioritizer") s.stats.revisions += 1;
      for (const a of list<Assessment>(d.assessments)) {
        const inc = s.incidents[a.incident_id];
        if (!inc) continue;
        const previousLevel = inc.assessment && inc.assessment.level !== a.level ? inc.assessment.level : inc.previousLevel;
        s.incidents[a.incident_id] = { ...inc, assessment: a, previousLevel, updatedAt: at };
        if (a.level === "P1" && (!s.focus || s.focus.incidentId !== a.incident_id)) {
          s.focus = { incidentId: a.incident_id, at };
        }
      }
      if (ev.kind === "revision" && agent === "dispatcher") replacePlan(s, ev.run_id, list<WorkOrder>(d.work_orders), at);
      break;
    }
    case "dispatch_planned":
      replacePlan(s, ev.run_id, list<WorkOrder>(d.work_orders), at);
      break;
    case "critique": {
      s.stats.critiques += 1;
      const issues = list<CriticIssue>(d.issues);
      for (const issue of issues) {
        const inc = issue.incident_id ? s.incidents[issue.incident_id] : undefined;
        if (inc) s.incidents[inc.id] = { ...inc, issues: [...inc.issues, issue].slice(-6), updatedAt: at };
      }
      break;
    }
    case "approval_required":
      for (const o of list<WorkOrder>(d.work_orders)) {
        s.pending[o.id] = ev.run_id;
        s.orders[o.id] = { ...s.orders[o.id], ...o, status: "pending_approval" };
        setIncidentStatus(s, o.incident_id, "awaiting", at);
      }
      break;
    case "approval_resolved": {
      const wo = d.work_order as WorkOrder | undefined;
      if (wo) {
        delete s.pending[wo.id];
        upsertOrders(s, [wo], at);
        if (wo.status === "rejected") setIncidentStatus(s, wo.incident_id, "rejected", at);
      }
      break;
    }
    case "work_orders_committed":
      for (const o of list<WorkOrder>(d.work_orders)) {
        delete s.pending[o.id];
        upsertOrders(s, [o], at, true);
        const status =
          o.status === "dispatched" ? "assigned" : o.status === "queued" ? "queued" : o.status === "rejected" ? "rejected" : "triage";
        setIncidentStatus(s, o.incident_id, status, at);
      }
      break;
    case "crew_update":
      for (const o of list<WorkOrder>(d.work_orders)) {
        upsertOrders(s, [{ ...o, status: "completed" }], at);
        setIncidentStatus(s, o.incident_id, "resolved", at);
      }
      break;
    case "run_completed":
      s.active = { agent: null, at, runId: ev.run_id };
      break;
    default:
      break;
  }
  recount(s);
  return s;
}

export function reducer(state: State, action: Action): State {
  switch (action.type) {
    case "reset":
      return initialState(action.crews ?? state.crews);
    case "event":
      return apply(state, action.ev, action.at);
    case "events":
      return action.evs.reduce((acc, ev) => apply(acc, ev, action.at), state);
    default:
      return state;
  }
}

export interface ApiSnapshot {
  crews: Crew[];
  reports: Report[];
  incidents: (Incident & { status?: string; level?: string | null })[];
  work_orders: WorkOrder[];
  pending: (WorkOrder & { run_id: string })[];
}

/** Build state from the live API's /api/state snapshot (used before the event stream takes over). */
export function fromSnapshot(snap: ApiSnapshot, at: number): State {
  const s = initialState(snap.crews ?? []);
  for (const r of snap.reports ?? []) s.reports[r.id] = { ...r, arrivedAt: at - 60_000 };
  for (const inc of snap.incidents ?? []) {
    const status: IncidentView["status"] =
      inc.status === "assigned" ? "assigned" : inc.status === "queued" ? "queued" : inc.status === "resolved" ? "resolved" : "triage";
    s.incidents[inc.id] = { ...inc, formedAt: at - 60_000, updatedAt: at - 60_000, tools: [], issues: [], status };
    for (const rid of inc.report_ids) if (s.reports[rid]) s.reports[rid].incidentId = inc.id;
  }
  for (const o of snap.work_orders ?? []) {
    s.orders[o.id] = { ...o, committedAt: o.status === "dispatched" ? at - 600_000 : undefined };
    const inc = s.incidents[o.incident_id];
    if (inc && !inc.assessment) {
      inc.assessment = {
        incident_id: inc.id,
        score: o.score,
        level: o.level,
        rationale: o.rationale,
        factors: [],
        confidence: 0.7,
        revision: 0,
        served_by: o.served_by,
      };
    }
  }
  for (const p of snap.pending ?? []) s.pending[p.id] = p.run_id;
  recount(s);
  return s;
}
