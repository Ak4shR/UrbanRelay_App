import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import type { EventKind, ReplayFile } from "../types";
import { initialState, reducer } from "./reducer";

/** Pause after each kind of event at 1x speed, so the replay reads like the agents thinking. */
const DELAY: Record<EventKind, number> = {
  run_started: 1500,
  reports_ingested: 600,
  intake_done: 900,
  intake_flagged: 900,
  incidents_formed: 1200,
  tool_call: 80,
  context_ready: 200,
  priorities_set: 1300,
  dispatch_planned: 1200,
  critique: 1200,
  revision: 1100,
  approval_required: 2600,
  approval_resolved: 900,
  work_orders_committed: 1000,
  run_completed: 1400,
  crew_update: 700,
  error: 600,
};

export type LoadState = "loading" | "ready" | "missing";

export function useReplay(url: string, enabled: boolean) {
  const [file, setFile] = useState<ReplayFile | null>(null);
  const [load, setLoad] = useState<LoadState>("loading");
  const [state, dispatch] = useReducer(reducer, undefined, () => initialState());
  const [index, setIndex] = useState(0);
  const [playing, setPlaying] = useState(true);
  const [speed, setSpeed] = useState(1);
  const timer = useRef<number | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    fetch(url)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
      .then((f: ReplayFile) => {
        if (cancelled) return;
        setFile(f);
        dispatch({ type: "reset", crews: f.crews });
        setIndex(0);
        setLoad(f.events.length ? "ready" : "missing");
      })
      .catch(() => !cancelled && setLoad("missing"));
    return () => {
      cancelled = true;
    };
  }, [url, enabled]);

  useEffect(() => {
    if (!file || !playing || index >= file.events.length) return;
    const ev = file.events[index];
    const wait = (DELAY[ev.kind] ?? 500) / speed;
    timer.current = window.setTimeout(() => {
      dispatch({ type: "event", ev, at: performance.now() });
      setIndex((i) => i + 1);
    }, wait);
    return () => {
      if (timer.current) window.clearTimeout(timer.current);
    };
  }, [file, playing, index, speed]);

  const seek = useCallback(
    (to: number) => {
      if (!file) return;
      const target = Math.max(0, Math.min(file.events.length, Math.round(to)));
      dispatch({ type: "reset", crews: file.crews });
      // Fast-forward with old timestamps so nothing pulses or animates for skipped events.
      dispatch({ type: "events", evs: file.events.slice(0, target), at: performance.now() - 120_000 });
      setIndex(target);
    },
    [file],
  );

  const restart = useCallback(() => {
    seek(0);
    setPlaying(true);
  }, [seek]);

  return {
    file,
    load,
    state,
    index,
    total: file?.events.length ?? 0,
    playing,
    setPlaying,
    speed,
    setSpeed,
    seek,
    restart,
    done: !!file && index >= file.events.length,
  };
}
