import { Crosshair, GitBranch, Locate, MapPinPlus, Pause, Play, RotateCcw } from "lucide-react";
import { useState } from "react";
import { CATEGORY_HEX, CATEGORY_LABEL, MARKING_NOTE } from "../lib/colors";
import type { Stats } from "../state/reducer";
import type { Category } from "../types";

const REPO = "https://github.com/Ak4shR/UrbanRelay_App";

export function TopBar({
  stats,
  mode,
  modeDetail,
  follow,
  onFollow,
  onOverview,
}: {
  stats: Stats;
  mode: "demo" | "live";
  modeDetail: string;
  follow: boolean;
  onFollow: (v: boolean) => void;
  onOverview: () => void;
}) {
  const figures: [string, number, string?][] = [
    ["reports in", stats.reports],
    ["duplicates merged", stats.merged],
    ["tool calls", stats.toolCalls],
    ["critic send-backs", stats.revisions],
    ["crews sent", stats.dispatched],
    ["awaiting supervisor", stats.approvals, "attention"],
  ];
  return (
    <header className="top">
      <div className="brand">
        <svg viewBox="0 0 32 32" width="28" height="28" aria-hidden>
          <path d="M5 26 L16 5 L27 26" stroke="#f2c230" strokeWidth="3.4" fill="none" strokeLinejoin="round" />
          <circle cx="16" cy="20" r="3" fill="#e5322d" />
        </svg>
        <div>
          <h1>UrbanRelay</h1>
          <p>Agents triage real city repair requests and send crews</p>
        </div>
      </div>
      <dl className="figures">
        {figures.map(([label, value, tone]) => (
          <div key={label} className={tone && value ? `fig fig--${tone}` : "fig"}>
            <dd>{value.toLocaleString()}</dd>
            <dt>{label}</dt>
          </div>
        ))}
      </dl>
      <div className="top__tools">
        <span className={`mode mode--${mode}`} title={modeDetail}>
          <span className="mode__dot" aria-hidden />
          {mode === "live" ? "Live" : "Recorded run"}
        </span>
        <button
          className={`iconbtn ${follow ? "iconbtn--on" : ""}`}
          aria-pressed={follow}
          onClick={() => onFollow(!follow)}
          title="Fly to each new P1 incident"
        >
          <Crosshair size={17} />
          <span className="sr-only">Follow critical incidents</span>
        </button>
        <button className="iconbtn" onClick={onOverview} title="Show the whole city">
          <Locate size={17} />
          <span className="sr-only">Show the whole city</span>
        </button>
        <a className="iconbtn" href={REPO} target="_blank" rel="noreferrer" title="Source code">
          <GitBranch size={17} />
          <span className="sr-only">Source code on GitHub</span>
        </a>
      </div>
    </header>
  );
}

const SPEEDS = [0.5, 1, 2, 4];

export function ReplayControls({
  playing,
  onPlay,
  speed,
  onSpeed,
  index,
  total,
  onSeek,
  onRestart,
  windowLabel,
  done,
}: {
  playing: boolean;
  onPlay: (v: boolean) => void;
  speed: number;
  onSpeed: (v: number) => void;
  index: number;
  total: number;
  onSeek: (i: number) => void;
  onRestart: () => void;
  windowLabel: string;
  done: boolean;
}) {
  return (
    <div className="controls" role="group" aria-label="Replay controls">
      {done ? (
        <button className="btn" onClick={onRestart}>
          <RotateCcw size={16} aria-hidden /> Watch again
        </button>
      ) : (
        <button className="iconbtn iconbtn--solid" onClick={() => onPlay(!playing)} aria-label={playing ? "Pause" : "Play"}>
          {playing ? <Pause size={17} /> : <Play size={17} />}
        </button>
      )}
      <div className="seg seg--compact" role="radiogroup" aria-label="Replay speed">
        {SPEEDS.map((s) => (
          <button key={s} role="radio" aria-checked={speed === s} className={speed === s ? "on" : ""} onClick={() => onSpeed(s)}>
            {s}×
          </button>
        ))}
      </div>
      <input
        className="scrub"
        type="range"
        min={0}
        max={total}
        value={index}
        onChange={(e) => onSeek(Number(e.target.value))}
        aria-label="Replay position"
        style={{ ["--p" as string]: total ? `${(index / total) * 100}%` : "0%" }}
      />
      <span className="controls__label">{windowLabel}</span>
    </div>
  );
}

export function LiveControls({
  connection,
  placing,
  onReport,
  detail,
}: {
  connection: string;
  placing: boolean;
  onReport: () => void;
  detail: string;
}) {
  return (
    <div className="controls" role="group" aria-label="Live controls">
      <button className={`btn ${placing ? "btn--attention" : ""}`} onClick={onReport}>
        <MapPinPlus size={16} aria-hidden /> {placing ? "Click the map to place it" : "Report a fault"}
      </button>
      <span className={`conn conn--${connection}`}>
        {connection === "live" ? "Streaming agent events" : connection === "reconnecting" ? "Reconnecting" : connection === "connecting" ? "Connecting" : "Backend offline"}
      </span>
      <span className="controls__label">{detail}</span>
    </div>
  );
}

export function Legend() {
  const [open, setOpen] = useState(true);
  const cats: Category[] = [
    "traffic_signal",
    "street_light",
    "water_main_hydrant",
    "sewer_drainage",
    "pothole_road",
    "sidewalk_curb",
    "tree_hazard",
  ];
  return (
    <div className={`legend ${open ? "" : "legend--closed"}`}>
      <button className="legend__toggle" onClick={() => setOpen(!open)} aria-expanded={open}>
        Map key
      </button>
      {open && (
        <>
          <ul>
            {cats.map((c) => (
              <li key={c}>
                <i style={{ background: CATEGORY_HEX[c] }} />
                <span>{CATEGORY_LABEL[c]}</span>
              </li>
            ))}
          </ul>
          <p>
            Colours are the street-marking code crews spray before digging ({MARKING_NOTE.water_main_hydrant},{" "}
            {MARKING_NOTE.sewer_drainage}). Column height is urgency; a yellow ring marks P1. Arcs run from crew depots to
            jobs.
          </p>
        </>
      )}
    </div>
  );
}

export function ReportForm({
  draft,
  onCancel,
  onSubmit,
}: {
  draft: { lat: number; lon: number };
  onCancel: () => void;
  onSubmit: (text: string, address: string) => Promise<void>;
}) {
  const [text, setText] = useState("");
  const [address, setAddress] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState(false);
  return (
    <form
      className="reportform"
      onSubmit={async (e) => {
        e.preventDefault();
        if (text.trim().length < 3) {
          setError("Describe the fault in a few words.");
          return;
        }
        setBusy(true);
        setError(null);
        try {
          await onSubmit(text.trim(), address.trim());
          setSent(true);
        } catch (err) {
          setError(err instanceof Error ? err.message : "The report was not sent.");
        } finally {
          setBusy(false);
        }
      }}
    >
      <h2>Report a fault</h2>
      {sent ? (
        <>
          <p className="fine">Sent. Watch the agents pick it up in the pipeline and on the map.</p>
          <button type="button" className="btn" onClick={onCancel}>
            Close
          </button>
        </>
      ) : (
        <>
          <p className="fine">
            At {draft.lat.toFixed(5)}, {draft.lon.toFixed(5)}
          </p>
          <label>
            What is wrong?
            <textarea
              value={text}
              maxLength={600}
              rows={3}
              onChange={(e) => setText(e.target.value)}
              placeholder="Traffic light dark at the junction, cars not stopping"
              autoFocus
            />
          </label>
          <label>
            Street or landmark (optional)
            <input value={address} maxLength={200} onChange={(e) => setAddress(e.target.value)} />
          </label>
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          <div className="reportform__actions">
            <button type="button" className="btn btn--ghost" onClick={onCancel}>
              Cancel
            </button>
            <button type="submit" className="btn btn--attention" disabled={busy}>
              {busy ? "Sending report" : "Send report"}
            </button>
          </div>
        </>
      )}
    </form>
  );
}
