import { describe, expect, it } from "vitest";
import type { AgentEvent } from "../types";
import { apply, fromSnapshot, initialState, reducer } from "./reducer";

let n = 0;
const ev = (kind: AgentEvent["kind"], agent: string, data: Record<string, unknown> = {}, incident_id: string | null = null): AgentEvent => ({
  id: `ev-${n++}`,
  ts: "2026-11-28T09:00:00Z",
  run_id: "RUN-1",
  agent,
  kind,
  message: `${kind} happened`,
  incident_id,
  data,
});

const report = { id: "r1", source: "open311", created_at: "2026-11-28T08:00:00Z", text: "Pothole", complaint_type: "Street Condition", descriptor: "Pothole", address: "W 42 St", borough: "Manhattan", lat: 40.75, lon: -73.98 };
const incident = { id: "INC-1", category: "pothole_road", lat: 40.75, lon: -73.98, address: "W 42 St", borough: "Manhattan", report_ids: ["r1"], report_count: 1, first_seen: "", last_seen: "", hazards: [], severity: 2, summary: "Pothole", merged_into_existing: false };
const order = { id: "WO-1", run_id: "RUN-1", incident_id: "INC-1", category: "pothole_road", department: "DOT", crew_id: "RD-MN", crew_name: "Road Crew", level: "P1", score: 85, eta_minutes: 12, distance_km: 2, lat: 40.75, lon: -73.98, address: "W 42 St", report_ids: ["r1"], instructions: "", rationale: "", status: "proposed", requires_approval: true, approval_reason: "P1", reviewer: null, review_note: null, critic_notes: [], served_by: "rules" };

function run() {
  let s = initialState();
  s = apply(s, ev("run_started", "system", { reports: [report] }), 1);
  s = apply(s, ev("intake_done", "intake", { results: [{ report_id: "r1", valid: true, category: "pothole_road", hazards: [], severity: 2, summary: "", confidence: 1, served_by: "rules", reject_reason: null }] }), 2);
  s = apply(s, ev("incidents_formed", "clustering", { incidents: [incident], merged: 2 }), 3);
  s = apply(s, ev("tool_call", "context", { tool: "get_weather", ok: true }, "INC-1"), 4);
  s = apply(s, ev("priorities_set", "prioritizer", { assessments: [{ incident_id: "INC-1", score: 50, level: "P3", rationale: "x", factors: [], confidence: 0.7, revision: 0, served_by: "rules" }] }), 5);
  s = apply(s, ev("revision", "prioritizer", { assessments: [{ incident_id: "INC-1", score: 85, level: "P1", rationale: "y", factors: [], confidence: 0.7, revision: 1, served_by: "rules" }] }), 6);
  s = apply(s, ev("dispatch_planned", "dispatcher", { work_orders: [order] }), 7);
  return s;
}

describe("reducer", () => {
  it("builds reports, incidents, context and revisions", () => {
    const s = run();
    expect(s.reports.r1.incidentId).toBe("INC-1");
    expect(s.incidents["INC-1"].tools).toHaveLength(1);
    expect(s.incidents["INC-1"].assessment?.level).toBe("P1");
    expect(s.incidents["INC-1"].previousLevel).toBe("P3");
    expect(s.focus?.incidentId).toBe("INC-1");
    expect(s.stats.merged).toBe(2);
    expect(s.stats.revisions).toBe(1);
    expect(s.stats.toolCalls).toBe(1);
    expect(s.feed.find((e) => e.kind === "tool_call")).toBeUndefined();
  });

  it("tracks approvals through to dispatch and completion", () => {
    let s = run();
    s = apply(s, ev("approval_required", "human", { work_orders: [order] }), 8);
    expect(s.stats.approvals).toBe(1);
    expect(s.incidents["INC-1"].status).toBe("awaiting");
    s = apply(s, ev("approval_resolved", "human", { work_order: { ...order, status: "approved", reviewer: "me" } }), 9);
    expect(s.stats.approvals).toBe(0);
    s = apply(s, ev("work_orders_committed", "dispatcher", { work_orders: [{ ...order, status: "dispatched" }] }), 10);
    expect(s.orders["WO-1"].committedAt).toBe(10);
    expect(s.incidents["INC-1"].status).toBe("assigned");
    expect(s.stats.dispatched).toBe(1);
    s = apply(s, ev("crew_update", "system", { work_orders: [order] }), 11);
    expect(s.orders["WO-1"].status).toBe("completed");
    expect(s.incidents["INC-1"].status).toBe("resolved");
  });

  it("drops a run's superseded proposals when the dispatcher re-plans", () => {
    let s = run();
    expect(s.orders["WO-1"]).toBeTruthy();
    s = apply(s, ev("revision", "dispatcher", { work_orders: [{ ...order, id: "WO-2", level: "P1" }] }), 8);
    expect(s.orders["WO-1"]).toBeUndefined();
    expect(s.orders["WO-2"].level).toBe("P1");
    expect(Object.keys(s.orders)).toHaveLength(1);
  });

  it("ignores events for unknown entities and malformed data", () => {
    let s = initialState();
    s = apply(s, ev("tool_call", "context", { tool: "x" }, "INC-missing"), 1);
    s = apply(s, ev("priorities_set", "prioritizer", { assessments: "nope" }), 2);
    s = apply(s, ev("work_orders_committed", "dispatcher", {}), 3);
    expect(Object.keys(s.incidents)).toHaveLength(0);
    expect(s.feed).toHaveLength(2);
    s = apply(s, ev("context_ready", "context", { context: { risk_factors: [] } }, null), 4);
    expect(s.feed).toHaveLength(2);
  });

  it("does not mutate the previous state", () => {
    const before = run();
    const snapshot = JSON.stringify(before);
    apply(before, ev("crew_update", "system", { work_orders: [order] }), 99);
    expect(JSON.stringify(before)).toBe(snapshot);
  });

  it("supports reset, batch events and API snapshots", () => {
    const s = reducer(initialState(), { type: "events", evs: [ev("run_started", "system", { reports: [report] })], at: 0 });
    expect(Object.keys(s.reports)).toEqual(["r1"]);
    expect(reducer(s, { type: "reset" }).reports).toEqual({});
    const snap = fromSnapshot(
      { crews: [], reports: [report], incidents: [{ ...incident, category: "pothole_road", status: "assigned" }] as never, work_orders: [{ ...order, status: "dispatched" }] as never, pending: [] },
      1000,
    );
    expect(snap.incidents["INC-1"].status).toBe("assigned");
    expect(snap.incidents["INC-1"].assessment?.level).toBe("P1");
  });
});
