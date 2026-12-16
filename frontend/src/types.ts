export type Category =
  | "pothole_road"
  | "street_light"
  | "traffic_signal"
  | "sidewalk_curb"
  | "water_main_hydrant"
  | "sewer_drainage"
  | "tree_hazard"
  | "other";

export type Level = "P1" | "P2" | "P3" | "P4";

export type AgentName =
  | "intake"
  | "clustering"
  | "context"
  | "prioritizer"
  | "dispatcher"
  | "critic"
  | "human"
  | "system";

export type EventKind =
  | "run_started"
  | "reports_ingested"
  | "intake_done"
  | "intake_flagged"
  | "incidents_formed"
  | "tool_call"
  | "context_ready"
  | "priorities_set"
  | "dispatch_planned"
  | "critique"
  | "revision"
  | "approval_required"
  | "approval_resolved"
  | "work_orders_committed"
  | "run_completed"
  | "crew_update"
  | "error";

export interface AgentEvent {
  id: string;
  ts: string;
  run_id: string;
  agent: AgentName | string;
  kind: EventKind;
  message: string;
  incident_id: string | null;
  data: Record<string, unknown>;
}

export interface Report {
  id: string;
  source: string;
  created_at: string;
  text: string;
  complaint_type: string;
  descriptor: string;
  address: string;
  borough: string;
  lat: number | null;
  lon: number | null;
}

export interface IntakeResult {
  report_id: string;
  valid: boolean;
  reject_reason: string | null;
  category: Category;
  hazards: string[];
  severity: number;
  summary: string;
  confidence: number;
  served_by: string;
}

export interface Incident {
  id: string;
  category: Category;
  lat: number;
  lon: number;
  address: string;
  borough: string;
  report_ids: string[];
  report_count: number;
  first_seen: string;
  last_seen: string;
  hazards: string[];
  severity: number;
  summary: string;
  merged_into_existing: boolean;
}

export interface ToolCall {
  tool: string;
  ok: boolean;
  summary?: string;
  ms?: number;
  mode?: string;
}

export interface Context {
  incident_id: string;
  weather: Record<string, unknown> | null;
  critical_sites: { name: string; kind: string; distance_m: number }[];
  nearby_open: number;
  repeat_requests: number;
  similar_cases: { summary: string; category: string; level: string | null; outcome: string | null; similarity: number }[];
  risk_factors: string[];
  notes: string;
  mode: "react" | "plan";
  served_by: string;
}

export interface Assessment {
  incident_id: string;
  score: number;
  level: Level;
  rationale: string;
  factors: string[];
  confidence: number;
  revision: number;
  served_by: string;
}

export type OrderStatus =
  | "proposed"
  | "pending_approval"
  | "approved"
  | "rejected"
  | "dispatched"
  | "queued"
  | "completed";

export interface WorkOrder {
  id: string;
  run_id: string;
  incident_id: string;
  category: Category;
  department: string;
  crew_id: string | null;
  crew_name: string | null;
  level: Level;
  score: number;
  eta_minutes: number | null;
  distance_km: number | null;
  lat: number;
  lon: number;
  address: string;
  report_ids: string[];
  instructions: string;
  rationale: string;
  status: OrderStatus;
  requires_approval: boolean;
  approval_reason: string | null;
  reviewer: string | null;
  review_note: string | null;
  critic_notes: string[];
  served_by: string;
}

export interface Crew {
  id: string;
  name: string;
  department: string;
  skills: Category[];
  depot: string;
  lat: number;
  lon: number;
  capacity: number;
}

export interface CriticIssue {
  target: "prioritizer" | "dispatcher";
  incident_id: string | null;
  rule: string;
  message: string;
  suggestion: string;
  blocking: boolean;
}

export interface ReplayFile {
  meta: Record<string, unknown> & { llm?: string[]; reports?: number; batches?: number; fetched_at?: string; window?: string[] };
  crews: Crew[];
  events: AgentEvent[];
}
