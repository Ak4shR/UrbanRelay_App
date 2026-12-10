import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { type Decision, type NewReport, SandboxEngine } from "../engine/sandbox";
import type { HistoryRecord, SiteRecord } from "../engine/tools";
import type { Crew, Level } from "../types";
import { initialState, reducer } from "./reducer";

export type SandboxLoad = "loading" | "ready" | "failed";

interface FeedItem {
  text: string;
  complaint_type: string;
  descriptor: string;
  address: string;
  lat: number;
  lon: number;
}

/**
 * Drives the in-browser engine. Crews come from the published replay file, real history and the
 * background feed from history.json / feed.json. Ticket ids are the report ids the visitor filed.
 */
export function useSandbox(base: string, enabled: boolean, opts: { approvalLevel?: Level; stepMs?: number } = {}) {
  const [state, dispatch] = useReducer(reducer, undefined, () => initialState());
  const [load, setLoad] = useState<SandboxLoad>("loading");
  const [tickets, setTickets] = useState<{ id: string; filedAt: number; scenario?: string }[]>([]);
  const [speed, setSpeedState] = useState(1);
  const [autoApprove, setAutoApproveState] = useState(false);
  const [cityFeed, setCityFeed] = useState(false);
  const engine = useRef<SandboxEngine | null>(null);
  const feed = useRef<FeedItem[]>([]);
  const feedPos = useRef(0);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    const get = (name: string) => fetch(`${base}demo/${name}`).then((r) => (r.ok ? r.json() : Promise.reject(new Error(name))));
    Promise.all([
      get("replay.json"),
      get("history.json").catch(() => []),
      get("feed.json").catch(() => []),
      get("sites.json").catch(() => null),
    ])
      .then(([replay, history, feedItems, sites]: [{ crews: Crew[] }, HistoryRecord[], FeedItem[], SiteRecord[] | null]) => {
        if (cancelled) return;
        const eng = new SandboxEngine({
          crews: replay.crews,
          history,
          sites,
          approvalLevel: opts.approvalLevel ?? "P2",
          stepMs: opts.stepMs ?? 650,
        });
        eng.onEvent = (ev) => dispatch({ type: "event", ev, at: performance.now() });
        engine.current = eng;
        feed.current = feedItems;
        dispatch({ type: "reset", crews: replay.crews });
        setLoad("ready");
      })
      .catch(() => !cancelled && setLoad("failed"));
    return () => {
      cancelled = true;
      engine.current?.dispose();
      engine.current = null;
    };
  }, [base, enabled, opts.approvalLevel, opts.stepMs]);

  // Optional background activity: real requests streamed in every ~25 s so the city is never empty.
  useEffect(() => {
    if (!cityFeed || load !== "ready") return;
    const push = () => {
      const eng = engine.current;
      const items = feed.current;
      if (!eng || !items.length) return;
      const batch = [0, 1, 2].map(() => items[feedPos.current++ % items.length]);
      eng.submit(batch.map((b) => ({ ...b, source: "feed" })));
    };
    push();
    const id = window.setInterval(push, 25_000 / speed);
    return () => window.clearInterval(id);
  }, [cityFeed, load, speed]);

  const submit = useCallback((reports: NewReport[], scenario?: string) => {
    const eng = engine.current;
    if (!eng) throw new Error("The dispatch engine is still loading.");
    const { reportIds } = eng.submit(reports);
    const filedAt = performance.now();
    setTickets((t) => [...reportIds.map((id) => ({ id, filedAt, scenario })), ...t]);
    return reportIds;
  }, []);

  const decide = useCallback(async (runId: string, decisions: Decision[]) => {
    const eng = engine.current;
    if (!eng || !eng.decide(runId, decisions)) throw new Error("That approval request has already been decided.");
  }, []);

  const setSpeed = useCallback((s: number) => {
    setSpeedState(s);
    if (engine.current) engine.current.speed = s;
  }, []);

  const setAutoApprove = useCallback((v: boolean) => {
    setAutoApproveState(v);
    if (engine.current) engine.current.autoApprove = v;
  }, []);

  const inServiceArea = useCallback((lat: number, lon: number) => engine.current?.inServiceArea(lat, lon) ?? true, []);

  return {
    state,
    load,
    tickets,
    submit,
    decide,
    speed,
    setSpeed,
    autoApprove,
    setAutoApprove,
    cityFeed,
    setCityFeed,
    inServiceArea,
    clearTickets: () => setTickets([]),
  };
}
