import { describe, expect, it } from "vitest";
import crewsFile from "../../../urbanrelay/data/crews.json";
import { apply, initialState, type State } from "../state/reducer";
import { ticketView } from "../lib/tickets";
import type { AgentEvent, Crew } from "../types";
import { NOT_A_FAULT, SandboxEngine } from "./sandbox";
import type { Fetch } from "./tools";

const crews = crewsFile.crews as Crew[];
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

function rig(opts: { fetch?: Fetch; network?: boolean; crews?: Crew[] } = {}) {
  const eng = new SandboxEngine({ crews: opts.crews ?? crews, network: opts.network ?? false, fetch: opts.fetch, stepMs: 0 });
  eng.speed = 400; // crews finish jobs within a few ms
  const box: { s: State; evs: AgentEvent[] } = { s: initialState(eng.crews), evs: [] };
  eng.onEvent = (ev) => {
    box.evs.push(ev);
    box.s = apply(box.s, ev, performance.now());
  };
  const approveAll = () => {
    for (const run of eng.pendingRuns()) {
      const ids = Object.values(box.s.orders).filter((o) => o.run_id === run && o.status === "pending_approval").map((o) => o.id);
      eng.decide(run, ids.map((id) => ({ work_order_id: id, decision: "approve" as const })));
    }
  };
  return { eng, box, approveAll };
}

async function until(cond: () => boolean, ms = 3000) {
  const t0 = Date.now();
  while (!cond()) {
    if (Date.now() - t0 > ms) throw new Error("timed out waiting for condition");
    await wait(5);
  }
}

describe("in-browser engine", () => {
  it("takes a hazardous report through critic revision and supervisor approval to repair", async () => {
    const { eng, box, approveAll } = rig();
    const { reportIds } = eng.submit([{ text: "Manhole cover missing and sewer flooding the street", lat: 40.738, lon: -73.8776 }]);
    await until(() => eng.pendingRuns().length === 1);
    const kinds = box.evs.map((e) => e.kind);
    for (const k of ["run_started", "intake_done", "incidents_formed", "tool_call", "context_ready", "priorities_set", "dispatch_planned", "critique", "approval_required"])
      expect(kinds).toContain(k);
    expect(ticketView(box.s, reportIds[0], performance.now()).stage).toBe("awaiting_approval");
    approveAll();
    await until(() => ticketView(box.s, reportIds[0], performance.now()).stage === "repaired");
    const inc = box.s.incidents[box.s.reports[reportIds[0]].incidentId as string];
    expect(inc.category).toBe("sewer_drainage");
    expect(inc.status).toBe("resolved");
    expect(box.s.stats.completed).toBe(1);
    eng.dispose();
  });

  it("raises a severe hazard to at least P2 through the critic loop", async () => {
    const { eng, box } = rig();
    eng.submit([{ text: "Open manhole in the road", lat: 40.738, lon: -73.8776 }]);
    await until(() => eng.pendingRuns().length === 1);
    expect(box.evs.some((e) => e.kind === "critique" && e.message.includes("sending back"))).toBe(true);
    expect(box.evs.some((e) => e.kind === "revision" && e.agent === "prioritizer")).toBe(true);
    const a = Object.values(box.s.incidents)[0].assessment;
    expect(["P1", "P2"]).toContain(a?.level);
    eng.dispose();
  });

  it("merges duplicate reports into one incident and one crew", async () => {
    const { eng, box } = rig();
    const { reportIds, done } = eng.submit([
      { text: "Deep pothole, cars swerving", lat: 40.67822, lon: -73.94418 },
      { text: "Pothole burst my tyre", lat: 40.67836, lon: -73.94407 },
      { text: "Big pothole near the corner", lat: 40.67811, lon: -73.94431 },
    ]);
    await done;
    const incidents = new Set(reportIds.map((id) => box.s.reports[id].incidentId));
    expect(incidents.size).toBe(1);
    expect(Object.values(box.s.orders).filter((o) => o.status !== "rejected")).toHaveLength(1);
    expect(box.s.stats.merged).toBe(2);
    eng.dispose();
  });

  it("joins a later duplicate to the open incident without a second dispatch", async () => {
    const { eng, box } = rig();
    eng.speed = 1; // keep the first crew on the job while the second report arrives
    await eng.submit([{ text: "Street light out", lat: 40.70, lon: -73.95 }]).done;
    const { reportIds, done } = eng.submit([{ text: "Street lamp not working", lat: 40.7001, lon: -73.9501 }]);
    await done;
    expect(Object.keys(box.s.incidents)).toHaveLength(1);
    expect(box.s.incidents[box.s.reports[reportIds[0]].incidentId as string].report_count).toBe(2);
    expect(Object.values(box.s.orders)).toHaveLength(1);
    eng.dispose();
  });

  it("rejects bad reports with a reason the citizen can act on", async () => {
    const { eng, box } = rig();
    const { reportIds, done } = eng.submit([
      { text: "Pothole here", lat: 51.5, lon: -0.12 },
      { text: "hello there", lat: 40.75, lon: -73.98 },
      { text: "Pothole", lat: Number.NaN, lon: -73.98 },
    ]);
    await done;
    const reasons = reportIds.map((id) => box.s.reports[id].intake?.reject_reason);
    expect(reasons).toEqual(["outside service area", NOT_A_FAULT, "missing or invalid location"]);
    expect(ticketView(box.s, reportIds[0], 0).stage).toBe("rejected");
    expect(ticketView(box.s, reportIds[1], 0).detail).toContain("Say what is broken");
    eng.dispose();
  });

  it("sends unfamiliar wording to a person instead of rejecting it", async () => {
    const { eng, box } = rig();
    const { reportIds, done } = eng.submit([
      { text: "shops glass broken and glass pieces shattered on the footpath", lat: 40.75, lon: -73.98 },
      { text: "Oil spill on the road", lat: 40.75, lon: -73.98 },
    ]);
    await until(() => eng.pendingRuns().length === 1);
    const orders = Object.values(box.s.orders);
    expect(orders).toHaveLength(2);
    expect(orders.every((o) => o.status === "pending_approval" && o.approval_reason?.includes("unfamiliar"))).toBe(true);
    eng.decide(eng.pendingRuns()[0], orders.map((o) => ({ work_order_id: o.id, decision: "approve" as const })));
    await done;
    expect(reportIds.every((id) => box.s.reports[id].intake?.valid)).toBe(true);
    expect(Object.values(box.s.orders).every((o) => o.status === "dispatched" || o.status === "completed")).toBe(true);
    eng.dispose();
  });

  it("respects a supervisor rejection and override", async () => {
    const { eng, box } = rig();
    const a = eng.submit([{ text: "Water main break, road flooding", lat: 40.759, lon: -73.985 }]);
    const b = eng.submit([{ text: "Traffic lights are dark at the junction", lat: 40.6845, lon: -73.9776 }]);
    await until(() => eng.pendingRuns().length === 1);
    const first = eng.pendingRuns()[0];
    const wo = Object.values(box.s.orders).find((o) => o.run_id === first && o.status === "pending_approval");
    expect(eng.decide(first, [{ work_order_id: wo!.id, decision: "reject", note: "Already fixed" }])).toBe(true);
    expect(eng.decide(first, [])).toBe(false);
    await until(() => eng.pendingRuns().length === 1 && eng.pendingRuns()[0] !== first);
    const second = eng.pendingRuns()[0];
    const wo2 = Object.values(box.s.orders).find((o) => o.run_id === second && o.status === "pending_approval");
    eng.decide(second, [{ work_order_id: wo2!.id, decision: "override", level: "P1" }]);
    await Promise.all([a.done, b.done]);
    expect(ticketView(box.s, a.reportIds[0], performance.now()).stage).toBe("declined");
    expect(box.s.orders[wo2!.id].level).toBe("P1");
    eng.dispose();
  });

  it("queues work when every qualified crew is busy and assigns it when one frees up", async () => {
    const solo = crews.filter((c) => c.id === "TR-1").map((c) => ({ ...c, capacity: 1 }));
    const { eng, box } = rig({ crews: solo });
    eng.speed = 5; // the first job must still be running when the second report arrives
    await eng.submit([{ text: "Tree branch hanging low over the path", lat: 40.79, lon: -73.92 }]).done;
    const { reportIds, done } = eng.submit([{ text: "Tree limb blocking part of the path", lat: 40.80, lon: -73.93 }]);
    await done;
    expect(ticketView(box.s, reportIds[0], performance.now()).stage).toBe("queued");
    await until(() => ticketView(box.s, reportIds[0], performance.now(), 5).stage === "repaired", 10_000);
    expect(box.evs.some((e) => e.message.includes("takes queued job"))).toBe(true);
    eng.dispose();
  });

  it("auto-approves when the person turns it on", async () => {
    const { eng, box } = rig();
    eng.autoApprove = true;
    const { reportIds, done } = eng.submit([{ text: "Water gushing from a broken main", lat: 40.759, lon: -73.985 }]);
    await done;
    await until(() => ticketView(box.s, reportIds[0], performance.now()).stage === "repaired");
    expect(Object.values(box.s.orders)[0].reviewer).toBe("Auto-approval policy");
    eng.dispose();
  });

  it("uses live tool results: a school nearby turns a severe hazard into P1", async () => {
    const fetchFn: Fetch = async (url) => {
      if (url.includes("open-meteo")) {
        const time = Array.from({ length: 72 }, (_, i) => new Date(Date.now() - (71 - i) * 3600_000).toISOString().slice(0, 13) + ":00");
        return new Response(JSON.stringify({ hourly: { time, temperature_2m: time.map(() => 4), precipitation: time.map(() => 0), weather_code: time.map(() => 3) } }));
      }
      return new Response(JSON.stringify({ elements: [{ lat: 40.71795, lon: -74.0137, tags: { amenity: "school", name: "Stuyvesant High School" } }] }));
    };
    const { eng, box } = rig({ fetch: fetchFn, network: true });
    eng.submit([{ text: "Manhole cover missing outside the school gate", lat: 40.71785, lon: -74.01372 }]);
    await until(() => eng.pendingRuns().length === 1);
    const inc = Object.values(box.s.incidents)[0];
    expect(inc.context?.critical_sites[0].name).toBe("Stuyvesant High School");
    expect(inc.assessment?.level).toBe("P1");
    expect(box.evs.some((e) => e.kind === "critique" && JSON.stringify(e.data).includes("severe_hazard_near_vulnerable_site"))).toBe(true);
    eng.dispose();
  });

  it("keeps working when the public APIs fail", async () => {
    const fetchFn: Fetch = async () => {
      throw new Error("offline");
    };
    const { eng, box } = rig({ fetch: fetchFn, network: true });
    await eng.submit([{ text: "Pothole on the corner", lat: 40.70, lon: -73.95 }]).done;
    const calls = box.evs.filter((e) => e.kind === "tool_call");
    expect(calls.find((c) => c.data.tool === "get_weather")?.message).toContain("unavailable");
    expect(Object.values(box.s.orders)[0].status).toBe("dispatched");
    eng.dispose();
  });
});
