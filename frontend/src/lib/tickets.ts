import { jobMs, travelMs } from "../engine/sandbox";
import { CATEGORY_LABEL, LEVEL_TEXT } from "./colors";
import { humanize, minutes } from "./format";
import type { IncidentView, OrderView, ReportView, State } from "../state/reducer";

export type Stage =
  | "received"
  | "checking"
  | "rejected"
  | "prioritising"
  | "awaiting_approval"
  | "declined"
  | "queued"
  | "en_route"
  | "on_site"
  | "repaired";

export interface Step {
  key: string;
  label: string;
  state: "done" | "active" | "todo" | "failed";
}

export interface TicketView {
  id: string;
  stage: Stage;
  headline: string;
  detail: string;
  steps: Step[];
  progress: number; // 0..1, for the bar
  report?: ReportView;
  incident?: IncidentView;
  order?: OrderView;
}

const ORDER: Stage[] = ["received", "checking", "prioritising", "awaiting_approval", "en_route", "on_site", "repaired"];

function pickOrder(state: State, incidentId: string): OrderView | undefined {
  const all = Object.values(state.orders).filter((o) => o.incident_id === incidentId);
  const rank = (o: OrderView) =>
    ({ completed: 0, dispatched: 1, approved: 2, pending_approval: 3, proposed: 4, queued: 5, rejected: 6 })[o.status] ?? 7;
  return all.sort((a, b) => rank(a) - rank(b))[0];
}

/** Where a citizen's request stands, derived only from the shared dashboard state. */
export function ticketView(state: State, reportId: string, now: number, speed = 1): TicketView {
  const report = state.reports[reportId];
  const intake = report?.intake;
  const incident = report?.incidentId ? state.incidents[report.incidentId] : undefined;
  const order = incident ? pickOrder(state, incident.id) : undefined;
  const a = incident?.assessment;
  const what = intake?.valid ? CATEGORY_LABEL[intake.category] : "Your report";
  const where = incident?.address || report?.address || "";
  const headline = where ? `${what}, ${where}` : what;

  let stage: Stage = "received";
  let detail = "Waiting for the intake agent.";
  if (!report) {
    detail = "Sending to the dispatch service.";
  } else if (!intake) {
    stage = "checking";
    detail = "The intake agent is reading your report.";
  } else if (!intake.valid) {
    stage = "rejected";
    detail = `Not accepted: ${intake.reject_reason}. ${hint(intake.reject_reason)}`;
  } else if (!a) {
    stage = "prioritising";
    detail = incident && incident.report_count > 1
      ? `Matched with ${incident.report_count - 1} other report${incident.report_count > 2 ? "s" : ""} of the same fault. Gathering evidence.`
      : "Gathering evidence: weather, nearby schools and hospitals, earlier requests here.";
  } else if (!order) {
    stage = "prioritising";
    detail = `${a.level}: ${LEVEL_TEXT[a.level].toLowerCase()}. Planning a crew.`;
  } else if (order.status === "pending_approval" || order.status === "proposed") {
    stage = order.status === "pending_approval" ? "awaiting_approval" : "prioritising";
    detail = order.status === "pending_approval"
      ? `Waiting for a supervisor to approve ${order.crew_name ?? "a crew"} (${order.approval_reason}).`
      : `${a.level}. The critic is reviewing the plan.`;
  } else if (order.status === "rejected") {
    stage = "declined";
    detail = `A supervisor declined this dispatch${order.review_note ? `: ${order.review_note}` : ""}.`;
  } else if (order.status === "queued") {
    stage = "queued";
    detail = `${a.level}. Every qualified crew is busy; first in line when one frees up.`;
  } else if (order.status === "completed") {
    stage = "repaired";
    detail = `${order.crew_name} repaired it.`;
  } else {
    const travel = travelMs(order.eta_minutes) / Math.max(0.25, speed);
    const since = order.committedAt != null ? now - order.committedAt : travel + 1;
    if (since < travel) {
      stage = "en_route";
      detail = `${order.crew_name} is on the way, about ${minutes(order.eta_minutes)} out.`;
    } else {
      stage = "on_site";
      detail = `${order.crew_name} is on site working on it.`;
    }
  }

  const failed = stage === "rejected" || stage === "declined";
  const reached = failed ? (stage === "rejected" ? 1 : 3) : stage === "queued" ? 3 : ORDER.indexOf(stage);
  const steps: Step[] = [
    { key: "received", label: "Received" },
    { key: "checking", label: intake?.valid ? humanize(intake.category) : "Checked" },
    { key: "prioritising", label: a ? `${a.level} priority` : "Prioritised" },
    { key: "awaiting_approval", label: order?.requires_approval ? "Supervisor" : "Approved" },
    { key: "en_route", label: stage === "queued" ? "Queued" : "Crew on the way" },
    { key: "on_site", label: "On site" },
    { key: "repaired", label: "Repaired" },
  ].map((s, i) => ({
    ...s,
    state: failed && i === reached ? "failed" : i < reached || stage === "repaired" ? "done" : i === reached ? "active" : "todo",
  }));

  let progress = (reached + (stage === "repaired" ? 1 : 0.5)) / ORDER.length;
  if (stage === "on_site" && order?.committedAt != null) {
    const travel = travelMs(order.eta_minutes) / Math.max(0.25, speed);
    const job = jobMs(order.category) / Math.max(0.25, speed);
    progress = (5 + Math.min(1, (now - order.committedAt - travel) / job)) / ORDER.length;
  }
  return { id: reportId, stage, headline, detail, steps, progress: Math.min(1, progress), report, incident, order };
}

function hint(reason: string | null): string {
  if (!reason) return "";
  if (reason.includes("outside")) return "Drop the pin inside the city's service area.";
  if (reason.includes("infrastructure")) return "Say what is broken, for example a pothole, a dark traffic light or a leaking hydrant.";
  if (reason.includes("location")) return "Pick a point on the map.";
  return "";
}

export const STAGE_LABEL: Record<Stage, string> = {
  received: "Received",
  checking: "Being checked",
  rejected: "Not accepted",
  prioritising: "Being prioritised",
  awaiting_approval: "Waiting for approval",
  declined: "Declined",
  queued: "Queued for a crew",
  en_route: "Crew on the way",
  on_site: "Crew on site",
  repaired: "Repaired",
};

export { humanize };
