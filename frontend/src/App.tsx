import { useEffect, useMemo, useState } from "react";
import { LiveControls, Legend, ReplayControls, ReportForm, TopBar } from "./components/Chrome";
import IncidentDrawer from "./components/IncidentDrawer";
import MapView from "./components/MapView";
import PipelineRail from "./components/PipelineRail";
import SidePanel, { type Tab } from "./components/SidePanel";
import { dayTime } from "./lib/format";
import { useClock } from "./lib/useClock";
import { useLive } from "./state/useLive";
import { useReplay } from "./state/useReplay";

const BASE = import.meta.env.BASE_URL;
const API = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, "") ?? "";
const FORCED = import.meta.env.VITE_MODE as "demo" | "live" | undefined;

type Mode = "probing" | "demo" | "live";

function useMode(): Mode {
  const [mode, setMode] = useState<Mode>(FORCED ?? "probing");
  useEffect(() => {
    if (FORCED) return;
    const ctrl = new AbortController();
    const t = window.setTimeout(() => ctrl.abort(), 2500);
    fetch(`${API}/api/health`, { signal: ctrl.signal })
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then((j) => setMode(j?.status === "ok" ? "live" : "demo"))
      .catch(() => setMode("demo"))
      .finally(() => window.clearTimeout(t));
    return () => ctrl.abort();
  }, []);
  return mode;
}

export default function App() {
  const mode = useMode();
  const replay = useReplay(`${BASE}demo/replay.json`, mode === "demo");
  const live = useLive(API, mode === "live");
  const state = mode === "live" ? live.state : replay.state;
  const now = useClock();

  const [selected, setSelected] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("decisions");
  const [follow, setFollow] = useState(true);
  const [overviewTick, setOverviewTick] = useState(0);
  const [placing, setPlacing] = useState(false);
  const [draft, setDraft] = useState<{ lat: number; lon: number } | null>(null);

  const incident = selected ? state.incidents[selected] ?? null : null;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setSelected(null);
        setPlacing(false);
        setDraft(null);
      }
      if (e.key === " " && mode === "demo" && (e.target as HTMLElement)?.tagName !== "INPUT") {
        e.preventDefault();
        replay.setPlaying((p) => !p);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [mode, replay]);

  const windowLabel = useMemo(() => {
    if (mode !== "demo") return "";
    const meta = replay.file?.meta;
    if (!meta) return replay.load === "missing" ? "No recording found" : "Loading recording";
    const latest = Object.values(state.reports).at(-1)?.created_at;
    return latest
      ? `Replaying requests filed ${dayTime(latest)}`
      : `${meta.reports ?? 0} real requests in ${meta.batches ?? 0} batches`;
  }, [mode, replay.file, replay.load, state.reports]);

  const modeDetail =
    mode === "live"
      ? `Connected to ${API || "this server"}`
      : `Replay of a recorded run on real public service requests. Model: ${(replay.file?.meta.llm ?? []).join(", ")}`;

  if (mode === "probing") {
    return <div className="boot">Connecting to the dispatch service</div>;
  }

  return (
    <div className="app">
      <MapView
        state={state}
        selected={selected}
        onSelect={setSelected}
        follow={follow}
        placing={placing}
        onPlace={(lat, lon) => {
          setDraft({ lat, lon });
          setPlacing(false);
        }}
        draft={draft}
        overviewTick={overviewTick}
      />
      <TopBar
        stats={state.stats}
        mode={mode}
        modeDetail={modeDetail}
        follow={follow}
        onFollow={setFollow}
        onOverview={() => setOverviewTick((t) => t + 1)}
      />
      <PipelineRail state={state} now={now} />
      <SidePanel
        state={state}
        tab={tab}
        onTab={setTab}
        onSelect={setSelected}
        live={mode === "live"}
        onDecide={mode === "live" ? live.decide : undefined}
        evalUrl={mode === "live" ? `${API}/api/eval` : `${BASE}demo/eval.json`}
      />
      <IncidentDrawer state={state} incident={incident} onClose={() => setSelected(null)} />
      <footer className="bottom">
        {mode === "demo" ? (
          replay.load === "missing" ? (
            <p className="controls controls__label">
              The recorded run is missing. Run <code>python scripts/build_demo.py</code> to create it.
            </p>
          ) : (
            <ReplayControls
              playing={replay.playing}
              onPlay={replay.setPlaying}
              speed={replay.speed}
              onSpeed={replay.setSpeed}
              index={replay.index}
              total={replay.total}
              onSeek={replay.seek}
              onRestart={replay.restart}
              windowLabel={windowLabel}
              done={replay.done}
            />
          )
        ) : (
          <LiveControls
            connection={live.connection}
            placing={placing}
            onReport={() => {
              setPlacing((p) => !p);
              setDraft(null);
            }}
            detail={live.status ? `Feed: ${String(live.status.feed_mode)}` : ""}
          />
        )}
        <Legend />
      </footer>
      {draft && mode === "live" && (
        <ReportForm
          draft={draft}
          onCancel={() => setDraft(null)}
          onSubmit={(text, address) => live.submitReport({ text, address, lat: draft.lat, lon: draft.lon })}
        />
      )}
    </div>
  );
}
