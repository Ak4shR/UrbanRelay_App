import { useCallback, useEffect, useReducer, useState } from "react";
import type { AgentEvent, Level } from "../types";
import { type ApiSnapshot, fromSnapshot, initialState, reducer, type State } from "./reducer";

export interface Decision {
  work_order_id: string;
  decision: "approve" | "reject" | "override";
  level?: Level;
  note?: string;
}

export type Connection = "connecting" | "live" | "reconnecting" | "offline";

function liveReducer(state: State, action: Parameters<typeof reducer>[1] | { type: "replace"; state: State }): State {
  return action.type === "replace" ? action.state : reducer(state, action);
}

export function useLive(apiBase: string, enabled: boolean) {
  const [state, dispatch] = useReducer(liveReducer, undefined, () => initialState());
  const [connection, setConnection] = useState<Connection>("connecting");
  const [status, setStatus] = useState<Record<string, unknown> | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let source: EventSource | null = null;
    let closed = false;
    const open = async () => {
      try {
        const [snap, st] = await Promise.all([
          fetch(`${apiBase}/api/state`).then((r) => r.json() as Promise<ApiSnapshot>),
          fetch(`${apiBase}/api/status`).then((r) => r.json()),
        ]);
        if (closed) return;
        dispatch({ type: "replace", state: fromSnapshot(snap, performance.now()) });
        setStatus(st);
      } catch {
        setConnection("offline");
      }
      source = new EventSource(`${apiBase}/api/stream`);
      source.addEventListener("hello", () => setConnection("live"));
      source.addEventListener("agent", (msg) => {
        try {
          dispatch({ type: "event", ev: JSON.parse((msg as MessageEvent).data) as AgentEvent, at: performance.now() });
        } catch {
          /* ignore malformed frames */
        }
      });
      source.onerror = () => setConnection(source?.readyState === EventSource.CLOSED ? "offline" : "reconnecting");
    };
    open();
    const poll = window.setInterval(() => {
      fetch(`${apiBase}/api/status`)
        .then((r) => r.json())
        .then(setStatus)
        .catch(() => undefined);
    }, 15_000);
    return () => {
      closed = true;
      source?.close();
      window.clearInterval(poll);
    };
  }, [apiBase, enabled]);

  const decide = useCallback(
    async (runId: string, decisions: Decision[], code?: string) => {
      const res = await fetch(`${apiBase}/api/runs/${encodeURIComponent(runId)}/decisions`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...(code ? { Authorization: `Bearer ${code}` } : {}) },
        body: JSON.stringify(decisions.map((d) => ({ ...d, reviewer: "Supervisor (dashboard)" }))),
      });
      if (!res.ok) throw new Error((await res.json().catch(() => ({})))?.detail ?? `Request failed (${res.status})`);
    },
    [apiBase],
  );

  const submitReport = useCallback(
    async (body: { text: string; lat: number; lon: number; address?: string }) => {
      // One key for every attempt, so a lost reply cannot file the same report twice.
      const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
      const send = () =>
        fetch(`${apiBase}/api/reports`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "Idempotency-Key": key },
          body: JSON.stringify(body),
        });
      const res = await send().catch(() => send());
      if (!res.ok) {
        const detail = (await res.json().catch(() => ({})))?.detail;
        throw new Error(typeof detail === "string" ? detail : `Report was not accepted (${res.status})`);
      }
      return String(((await res.json()) as { report_id: string }).report_id);
    },
    [apiBase],
  );

  return { state, connection, status, decide, submitReport };
}
