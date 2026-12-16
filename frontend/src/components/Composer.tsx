import { MapPin, Search, Send, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { classify, hazards as findHazards, severity } from "../engine/rules";
import type { NewReport } from "../engine/sandbox";
import { CATEGORY_HEX, CATEGORY_LABEL } from "../lib/colors";
import { humanize } from "../lib/format";

export interface Scenario {
  id: string;
  label: string;
  what: string;
  reports: NewReport[];
}

/** Ready-made reports at real places, each showing off a different part of the pipeline. */
export const SCENARIOS: Scenario[] = [
  {
    id: "manhole-school",
    label: "Open manhole by a school",
    what: "Critic raises it to P1 when a school is nearby",
    reports: [{ text: "Manhole cover missing outside the school gate, children walking past the open hole", lat: 40.71785, lon: -74.01372, address: "345 Chambers Street" }],
  },
  {
    id: "water-main",
    label: "Water main gushing",
    what: "Severe hazard, routed to the water department",
    reports: [{ text: "Water gushing up through the road from a broken main, street flooding", lat: 40.75895, lon: -73.98513, address: "Broadway & West 45 Street" }],
  },
  {
    id: "signal",
    label: "Dark traffic signal",
    what: "Signal outage at a busy junction",
    reports: [{ text: "Traffic lights are dark at the junction, cars not stopping", lat: 40.68449, lon: -73.97763, address: "Flatbush Avenue & Atlantic Avenue" }],
  },
  {
    id: "pothole-neighbours",
    label: "Three neighbours, one pothole",
    what: "Duplicates merged into one job",
    reports: [
      { text: "Deep pothole outside number 12, cars swerving", lat: 40.67822, lon: -73.94418, address: "12 Kingston Avenue" },
      { text: "Pothole by the bus stop burst my tyre", lat: 40.67836, lon: -73.94407, address: "Kingston Avenue bus stop" },
      { text: "Big pothole on Kingston Ave near the corner", lat: 40.67811, lon: -73.94431, address: "Kingston Avenue & Park Place" },
    ],
  },
  {
    id: "tree-wires",
    label: "Tree down on wires",
    what: "Two severe hazards at once",
    reports: [{ text: "Tree has come down across the road and the wires are down with it", lat: 40.72853, lon: -73.79482, address: "Parsons Boulevard" }],
  },
  {
    id: "not-a-fault",
    label: "Something that isn't a fault",
    what: "Intake turns it away with a reason",
    reports: [{ text: "Hello, is anyone there? Just testing", lat: 40.7484, lon: -73.9857, address: "West 34 Street" }],
  },
];

interface Props {
  pin: { lat: number; lon: number } | null;
  onPin: (p: { lat: number; lon: number } | null, fly?: boolean) => void;
  onClose: () => void;
  onSubmit: (reports: NewReport[], scenario?: string) => Promise<void> | void;
  inServiceArea: (lat: number, lon: number) => boolean;
}

interface Suggestion {
  label: string;
  lat: number;
  lon: number;
}

/** NYC's public geocoder (keyless, browser-friendly). Failures just mean no suggestions. */
async function geosearch(text: string, signal: AbortSignal): Promise<Suggestion[]> {
  const res = await fetch(`https://geosearch.planninglabs.nyc/v2/autocomplete?text=${encodeURIComponent(text)}`, { signal });
  if (!res.ok) return [];
  const j = (await res.json()) as { features?: { geometry: { coordinates: [number, number] }; properties: { label: string } }[] };
  return (j.features ?? []).slice(0, 5).map((f) => ({ label: f.properties.label, lon: f.geometry.coordinates[0], lat: f.geometry.coordinates[1] }));
}

export default function Composer({ pin, onPin, onClose, onSubmit, inServiceArea }: Props) {
  const [text, setText] = useState("");
  const [address, setAddress] = useState("");
  const [query, setQuery] = useState("");
  const [suggestions, setSuggestions] = useState<Suggestion[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const textRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    if (query.trim().length < 3) {
      setSuggestions([]);
      return;
    }
    const ctrl = new AbortController();
    const t = window.setTimeout(() => geosearch(query, ctrl.signal).then(setSuggestions).catch(() => setSuggestions([])), 250);
    return () => {
      ctrl.abort();
      window.clearTimeout(t);
    };
  }, [query]);

  // Live preview of what the intake agent will make of the text.
  const preview = useMemo(() => {
    if (text.trim().length < 3) return null;
    const { category } = classify("", text.slice(0, 80), text);
    const hz = findHazards(text);
    return { category, hz, sev: severity(hz), unknown: category === "other" && hz.length === 0 };
  }, [text]);

  const outside = pin != null && !inServiceArea(pin.lat, pin.lon);
  const canSend = !!pin && text.trim().length >= 3 && !busy;

  const send = async () => {
    if (!pin) {
      setError("Drop a pin on the map first.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await onSubmit([{ text: text.trim(), lat: pin.lat, lon: pin.lon, address: address.trim() }]);
      setText("");
      setAddress("");
      setQuery("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "The report was not sent.");
    } finally {
      setBusy(false);
    }
  };

  const runScenario = async (s: Scenario) => {
    setError(null);
    const first = s.reports[0];
    onPin({ lat: first.lat, lon: first.lon }, true);
    try {
      await onSubmit(s.reports, s.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : "The scenario could not be sent.");
    }
  };

  return (
    <section className="composer" aria-label="Report a fault">
      <header className="composer__head">
        <h2>Report a fault</h2>
        <button className="iconbtn" onClick={onClose} aria-label="Close the report form">
          <X size={18} />
        </button>
      </header>

      <div className="composer__body">
        <h3 className="composer__label">Try a scenario</h3>
        <ul className="scenarios">
          {SCENARIOS.map((s) => (
            <li key={s.id}>
              <button className="scenario" onClick={() => runScenario(s)} data-scenario={s.id}>
                <span>{s.label}</span>
                <small>{s.what}</small>
              </button>
            </li>
          ))}
        </ul>

        <h3 className="composer__label">Or describe your own</h3>
        <div className="composer__where">
          <MapPin size={16} aria-hidden className={pin ? "pin pin--set" : "pin"} />
          <p>
            {pin ? (
              <>
                Pin at {pin.lat.toFixed(5)}, {pin.lon.toFixed(5)}.{" "}
                <button className="linkbtn" onClick={() => onPin(null)}>
                  Move it
                </button>
              </>
            ) : (
              "Click anywhere on the map to drop a pin, or search for an address."
            )}
          </p>
        </div>
        {outside && <p className="warn">That point is outside the service area, so the intake agent will reject it.</p>}

        <div className="search">
          <Search size={15} aria-hidden />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search a New York address"
            aria-label="Search a New York address"
          />
        </div>
        {suggestions.length > 0 && (
          <ul className="suggestions" role="listbox">
            {suggestions.map((s) => (
              <li key={s.label}>
                <button
                  role="option"
                  aria-selected={false}
                  onClick={() => {
                    onPin({ lat: s.lat, lon: s.lon }, true);
                    setAddress(s.label.split(",")[0]);
                    setQuery("");
                    setSuggestions([]);
                    textRef.current?.focus();
                  }}
                >
                  {s.label}
                </button>
              </li>
            ))}
          </ul>
        )}

        <label className="field">
          What is wrong?
          <textarea
            ref={textRef}
            value={text}
            maxLength={600}
            rows={3}
            onChange={(e) => setText(e.target.value)}
            placeholder="Traffic light dark at the junction, cars not stopping"
          />
        </label>
        {preview && (
          <div className="detect" aria-live="polite">
            {preview.unknown ? (
              <span className="detect__unknown">New type of issue. A person will check it before a crew goes.</span>
            ) : (
              <>
                <span className="detect__cat">
                  <i style={{ background: CATEGORY_HEX[preview.category] }} />
                  {CATEGORY_LABEL[preview.category]}
                </span>
                {preview.hz.map((h) => (
                  <span key={h} className="chip chip--hazard">
                    {humanize(h)}
                  </span>
                ))}
              </>
            )}
          </div>
        )}
        <label className="field">
          Street or landmark (optional)
          <input value={address} maxLength={200} onChange={(e) => setAddress(e.target.value)} />
        </label>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
      </div>
      <footer className="composer__foot">
        <button className="btn btn--attention" disabled={!canSend} onClick={send}>
          <Send size={15} aria-hidden /> {busy ? "Sending report" : "Send report"}
        </button>
      </footer>
    </section>
  );
}
