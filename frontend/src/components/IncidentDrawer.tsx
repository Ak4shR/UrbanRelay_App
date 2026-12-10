import { AnimatePresence, motion } from "motion/react";
import { X } from "lucide-react";
import { CATEGORY_HEX, CATEGORY_LABEL, LEVEL_TEXT, MARKING_NOTE } from "../lib/colors";
import { dayTime, humanize, minutes } from "../lib/format";
import { prefersReducedMotion } from "../lib/useClock";
import type { IncidentView, State } from "../state/reducer";
import { LevelBadge, statusText } from "./SidePanel";

const TOOL_NAME: Record<string, string> = {
  get_weather: "Weather",
  find_critical_sites: "Schools and hospitals nearby",
  get_location_history: "Earlier requests here",
  recall_similar_cases: "Similar past cases",
  count_open_incidents_nearby: "Open incidents nearby",
  get_crew_availability: "Crew availability",
};

interface Props {
  state: State;
  incident: IncidentView | null;
  onClose: () => void;
}

function Body({ state, inc }: { state: State; inc: IncidentView }) {
  const a = inc.assessment;
  const order = Object.values(state.orders)
    .filter((o) => o.incident_id === inc.id)
    .sort((x, y) => (x.status === "rejected" ? 1 : 0) - (y.status === "rejected" ? 1 : 0))[0];
  const reports = inc.report_ids.map((id) => state.reports[id]).filter(Boolean);
  const ctx = inc.context;
  const react = inc.tools.some((t) => t.mode === "react");

  return (
    <>
      <header className="drawer__head" style={{ ["--cat" as string]: CATEGORY_HEX[inc.category] }}>
        <span className="drawer__mark" aria-hidden />
        <div>
          <h2>{CATEGORY_LABEL[inc.category]}</h2>
          <p>
            {inc.address || "Address not given"}
            {inc.borough ? `, ${inc.borough}` : ""}
          </p>
          <p className="drawer__marking">Marking colour {MARKING_NOTE[inc.category]}</p>
        </div>
        <div className="drawer__level">
          <LevelBadge level={a?.level} />
          {a && <span className="drawer__score">{Math.round(a.score)}</span>}
          {a && <span className="drawer__due">{LEVEL_TEXT[a.level]}</span>}
        </div>
      </header>

      {inc.hazards.length > 0 && (
        <ul className="chips" aria-label="Hazards">
          {inc.hazards.map((h) => (
            <li key={h} className="chip chip--hazard">
              {humanize(h)}
            </li>
          ))}
        </ul>
      )}

      <section className="drawer__sec">
        <h3>Why this priority</h3>
        {a ? (
          <>
            <p className="prose">{a.rationale}</p>
            {inc.previousLevel && inc.previousLevel !== a.level && (
              <p className="revised">
                Revised from {inc.previousLevel} to {a.level} after the critic's review.
              </p>
            )}
            <p className="fine">
              Confidence {Math.round(a.confidence * 100)}%. Decided by {a.served_by === "rules" ? "the rule engine" : a.served_by}.
            </p>
          </>
        ) : (
          <p className="fine">The prioritiser has not scored this incident yet.</p>
        )}
      </section>

      {(inc.tools.length > 0 || ctx) && (
        <section className="drawer__sec">
          <h3>Evidence gathered</h3>
          <p className="fine">
            {react
              ? "The context agent chose which tools to call (ReAct loop over MCP)."
              : ctx?.served_by === "in-browser rules"
                ? "Standard checks, run in your browser with the same tools the MCP server exposes."
                : "Standard checks run through the MCP tool server."}
          </p>
          <ul className="tools">
            {inc.tools.map((t, i) => (
              <li key={`${t.tool}-${i}`} className={t.ok ? "" : "tools--err"}>
                <span>{TOOL_NAME[t.tool] ?? humanize(t.tool)}</span>
                <span>{t.summary}</span>
              </li>
            ))}
          </ul>
          {ctx?.risk_factors?.length ? (
            <ul className="chips" aria-label="Risk factors">
              {ctx.risk_factors.map((f) => (
                <li key={f} className="chip">
                  {f}
                </li>
              ))}
            </ul>
          ) : null}
          {ctx?.notes && react && <p className="prose">{ctx.notes}</p>}
        </section>
      )}

      {inc.issues.length > 0 && (
        <section className="drawer__sec">
          <h3>Critic review</h3>
          <ul className="issues">
            {inc.issues.map((i, k) => (
              <li key={k}>
                <b>{i.message}</b> {i.suggestion}
              </li>
            ))}
          </ul>
        </section>
      )}

      {order && (
        <section className="drawer__sec">
          <h3>Work order</h3>
          <dl className="facts">
            <div>
              <dt>Status</dt>
              <dd>
                <span className={`status status--${order.status}`}>{statusText(order.status)}</span>
              </dd>
            </div>
            <div>
              <dt>Crew</dt>
              <dd>{order.crew_name ?? "None free yet"}</dd>
            </div>
            <div>
              <dt>Travel</dt>
              <dd>
                {minutes(order.eta_minutes)}
                {order.distance_km != null ? `, ${order.distance_km.toFixed(1)} km` : ""}
              </dd>
            </div>
            <div>
              <dt>Department</dt>
              <dd>{order.department}</dd>
            </div>
          </dl>
          {order.approval_reason && <p className="fine">Needs a supervisor: {order.approval_reason}.</p>}
          {order.reviewer && (
            <p className="fine">
              {order.reviewer}: {order.review_note ?? statusText(order.status)}
            </p>
          )}
          <p className="instructions">{order.instructions}</p>
        </section>
      )}

      <section className="drawer__sec">
        <h3>{reports.length === 1 ? "The report" : `${reports.length} reports merged`}</h3>
        <ul className="reports">
          {reports.map((r) => (
            <li key={r.id}>
              <p>{r.text || r.descriptor}</p>
              <span className="fine">
                {dayTime(r.created_at)}, request {r.id}
              </span>
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}

export default function IncidentDrawer({ state, incident, onClose }: Props) {
  const reduce = prefersReducedMotion();
  return (
    <AnimatePresence>
      {incident && (
        <motion.section
          key={incident.id}
          className="drawer"
          role="dialog"
          aria-label={`${CATEGORY_LABEL[incident.category]} incident`}
          initial={reduce ? false : { x: 40, opacity: 0 }}
          animate={{ x: 0, opacity: 1 }}
          exit={reduce ? { opacity: 0 } : { x: 40, opacity: 0 }}
          transition={{ duration: 0.22, ease: "easeOut" }}
        >
          <button className="iconbtn drawer__close" onClick={onClose} aria-label="Close incident details">
            <X size={18} />
          </button>
          <div className="drawer__scroll">
            <Body state={state} inc={incident} />
          </div>
        </motion.section>
      )}
    </AnimatePresence>
  );
}
