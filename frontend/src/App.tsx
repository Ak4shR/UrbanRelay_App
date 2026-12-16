import { useCallback, useEffect, useMemo, useState } from "react";
import { LiveControls, Legend, ReplayControls, type SiteView, TopBar, TryControls } from "./components/Chrome";
import Composer from "./components/Composer";
import ErrorBoundary from "./components/ErrorBoundary";
import IncidentDrawer from "./components/IncidentDrawer";
import MapView from "./components/MapView";
import PipelineRail from "./components/PipelineRail";
import SidePanel, { type Tab } from "./components/SidePanel";
import Tickets from "./components/Tickets";
import type { NewReport } from "./engine/sandbox";
import { dayTime } from "./lib/format";
import { useClock } from "./lib/useClock";
import { useLive } from "./state/useLive";
import { useReplay } from "./state/useReplay";
import { useSandbox } from "./state/useSandbox";

const BASE = import.meta.env.BASE_URL;
const API = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, "") ?? "";
const FORCED = import.meta.env.VITE_MODE as "demo" | "live" | undefined;

type Mode = "probing" | "static" | "live";

function useMode(): Mode {
  const [mode, setMode] = useState<Mode>(FORCED === "demo" ? "static" : FORCED === "live" ? "live" : "probing");
  useEffect(() => {
    if (FORCED) return;
    const ctrl = new AbortController();
    const t = window.setTimeout(() => ctrl.abort(), 2500);
    fetch(`${API}/api/health`, { signal: ctrl.signal })
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then((j) => setMode(j?.status === "ok" ? "live" : "static"))
      .catch(() => setMode("static"))
      .finally(() => window.clearTimeout(t));
    return () => ctrl.abort();
  }, []);
  return mode;
}

function useView(): [SiteView, (v: SiteView) => void] {
  const [view, setView] = useState<SiteView>(() => (window.location.hash === "#watch" ? "watch" : "try"));
  const change = useCallback((v: SiteView) => {
    setView(v);
    window.history.replaceState(null, "", v === "watch" ? "#watch" : "#try");
  }, []);
  return [view, change];
}

export default function App() {
  const mode = useMode();
  const [view, setView] = useView();
  const trying = mode === "static" && view === "try";
  const watching = mode === "static" && view === "watch";

  const replay = useReplay(`${BASE}demo/replay.json`, watching);
  const sandbox = useSandbox(BASE, trying);
  const live = useLive(API, mode === "live");
  const state = mode === "live" ? live.state : trying ? sandbox.state : replay.state;
  const now = useClock();

  const [selected, setSelected] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("requests");
  const [follow, setFollow] = useState(true);
  const [overviewTick, setOverviewTick] = useState(0);
  const [composing, setComposing] = useState(false);
  const [pin, setPin] = useState<{ lat: number; lon: number } | null>(null);
  const [flyTo, setFlyTo] = useState<{ lat: number; lon: number; tick: number } | null>(null);
  const [liveTickets, setLiveTickets] = useState<{ id: string; filedAt: number }[]>([]);

  const interactive = trying || mode === "live";
  const tickets = mode === "live" ? liveTickets : sandbox.tickets;
  const speed = trying ? sandbox.speed : watching ? replay.speed : 1;

  useEffect(() => {
    setSelected(null);
    setComposing(false);
    setPin(null);
    setTab(interactive ? "requests" : "decisions");
  }, [interactive, view]);

  const incident = selected ? state.incidents[selected] ?? null : null;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (e.key === "Escape") {
        setSelected(null);
        setComposing(false);
        setPin(null);
      }
      if (e.key === " " && watching && tag !== "INPUT" && tag !== "TEXTAREA") {
        e.preventDefault();
        replay.setPlaying((p) => !p);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [watching, replay]);

  const submit = useCallback(
    async (reports: NewReport[], scenario?: string) => {
      if (mode === "live") {
        const ids: string[] = [];
        for (const r of reports) {
          ids.push(await live.submitReport({ text: r.text, lat: r.lat, lon: r.lon, address: r.address }));
        }
        setLiveTickets((t) => [...ids.map((id) => ({ id, filedAt: performance.now() })), ...t]);
      } else {
        sandbox.submit(reports, scenario);
      }
      setTab("requests");
      setPin(null);
      setComposing(false);
      setFollow(true);
    },
    [mode, live, sandbox],
  );

  const showOnMap = useCallback((incidentId: string | null, lat?: number, lon?: number) => {
    if (incidentId) setSelected(incidentId);
    if (lat != null && lon != null) setFlyTo({ lat, lon, tick: performance.now() });
  }, []);

  const windowLabel = useMemo(() => {
    if (!watching) return "";
    const meta = replay.file?.meta;
    if (!meta) return replay.load === "missing" ? "No recording found" : "Loading recording";
    const latest = Object.values(state.reports).at(-1)?.created_at;
    return latest
      ? `Replaying requests filed ${dayTime(latest)}`
      : `${meta.reports ?? 0} real requests in ${meta.batches ?? 0} batches`;
  }, [watching, replay.file, replay.load, state.reports]);

  const modeDetail =
    mode === "live"
      ? `Connected to ${API || "this server"}`
      : trying
        ? "The agents run in your browser on their rules, with live weather and OpenStreetMap lookups"
        : `Replay of a recorded run on real public service requests. Model: ${(replay.file?.meta.llm ?? []).join(", ")}`;

  if (mode === "probing") return <div className="boot">Connecting to the dispatch service</div>;

  const tryStatus =
    sandbox.load === "loading"
      ? "Starting the agents"
      : sandbox.load === "failed"
        ? "Could not load the city data. Reload the page to try again."
        : "Agents run in your browser on their rules";

  return (
    <div className="app">
      <ErrorBoundary
        fallback={
          <div className="map map--fallback">
            The 3D map needs WebGL, which this browser has turned off. Everything else still works.
          </div>
        }
      >
        <MapView
          state={state}
          selected={selected}
          onSelect={setSelected}
          follow={follow}
          placing={interactive && composing}
          onPlace={(lat, lon) => setPin({ lat, lon })}
          draft={interactive && composing ? pin : null}
          overviewTick={overviewTick}
          speed={speed}
          flyTo={flyTo}
        />
      </ErrorBoundary>
      <TopBar
        stats={state.stats}
        mode={mode === "live" ? "live" : "demo"}
        modeDetail={modeDetail}
        follow={follow}
        onFollow={setFollow}
        onOverview={() => setOverviewTick((t) => t + 1)}
        view={mode === "static" ? view : undefined}
        onView={mode === "static" ? setView : undefined}
      />
      {interactive && composing ? (
        <Composer
          pin={pin}
          onPin={(p, fly) => {
            setPin(p);
            if (p && fly) setFlyTo({ ...p, tick: performance.now() });
          }}
          onClose={() => {
            setComposing(false);
            setPin(null);
          }}
          onSubmit={submit}
          inServiceArea={sandbox.inServiceArea}
        />
      ) : (
        <PipelineRail state={state} now={now} />
      )}
      <SidePanel
        state={state}
        tab={tab}
        onTab={setTab}
        onSelect={(id) => {
          setSelected(id);
          const inc = state.incidents[id];
          if (inc) setFlyTo({ lat: inc.lat, lon: inc.lon, tick: performance.now() });
        }}
        live={interactive}
        onDecide={mode === "live" ? live.decide : trying ? sandbox.decide : undefined}
        evalUrl={mode === "live" ? `${API}/api/eval` : `${BASE}demo/eval.json`}
        requests={
          interactive ? (
            <Tickets
              state={state}
              tickets={tickets}
              now={now}
              speed={speed}
              onShow={showOnMap}
              onReport={() => setComposing(true)}
              onScenario={(reports, id) => void submit(reports, id).catch(() => setComposing(true))}
            />
          ) : undefined
        }
        requestCount={tickets.length}
        needsCode={mode === "live" && live.status?.approvals_protected === true}
        approvalNote={
          trying
            ? sandbox.autoApprove
              ? "Auto-approve is on, so urgent dispatches go out without waiting for you."
              : "You are the supervisor. P1 and P2 dispatches wait here for your decision."
            : undefined
        }
      />
      <IncidentDrawer state={state} incident={incident} onClose={() => setSelected(null)} />
      <footer className="bottom">
        {watching ? (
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
        ) : trying ? (
          <TryControls
            composing={composing}
            onReport={() => {
              setComposing((c) => !c);
              setPin(null);
            }}
            speed={sandbox.speed}
            onSpeed={sandbox.setSpeed}
            cityFeed={sandbox.cityFeed}
            onCityFeed={sandbox.setCityFeed}
            autoApprove={sandbox.autoApprove}
            onAutoApprove={sandbox.setAutoApprove}
            status={tryStatus}
          />
        ) : (
          <LiveControls
            connection={live.connection}
            placing={composing}
            onReport={() => {
              setComposing((c) => !c);
              setPin(null);
            }}
            detail={live.status ? `Feed: ${String(live.status.feed_mode)}` : ""}
          />
        )}
        <Legend />
      </footer>
    </div>
  );
}
