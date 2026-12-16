import {
  Bot,
  ClipboardCheck,
  Combine,
  FileSearch,
  Gauge,
  Inbox,
  ShieldAlert,
  Truck,
  UserCheck,
  Wrench,
} from "lucide-react";
import { type ReactNode, useMemo, useState } from "react";
import { CATEGORY_HEX, CATEGORY_LABEL, LEVEL_HEX } from "../lib/colors";
import { clockTime, minutes } from "../lib/format";
import type { OrderView, State } from "../state/reducer";
import type { Decision } from "../state/useLive";
import type { AgentEvent, Level } from "../types";
import EvalPanel from "./EvalPanel";

export type Tab = "requests" | "decisions" | "orders" | "approvals" | "evaluation";

const AGENT_ICON: Record<string, typeof Bot> = {
  intake: Inbox,
  clustering: Combine,
  context: FileSearch,
  prioritizer: Gauge,
  dispatcher: Truck,
  critic: ShieldAlert,
  human: UserCheck,
  system: Bot,
};
const AGENT_NAME: Record<string, string> = {
  intake: "Intake",
  clustering: "Clustering",
  context: "Context",
  prioritizer: "Prioritiser",
  dispatcher: "Dispatcher",
  critic: "Critic",
  human: "Supervisor",
  system: "System",
};

interface Props {
  state: State;
  tab: Tab;
  onTab: (t: Tab) => void;
  onSelect: (id: string) => void;
  live: boolean;
  onDecide?: (runId: string, decisions: Decision[], code?: string) => Promise<void>;
  evalUrl: string;
  /** "My requests" content; the tab only shows when this is given. */
  requests?: ReactNode;
  requestCount?: number;
  /** Explains who makes approval decisions when the person cannot. */
  approvalNote?: string;
  /** The server asks for a supervisor access code before it accepts decisions. */
  needsCode?: boolean;
}

export function LevelBadge({ level }: { level: Level | undefined }) {
  if (!level) return <span className="level level--none">Triage</span>;
  return (
    <span className="level" style={{ ["--lvl" as string]: LEVEL_HEX[level] }} data-level={level}>
      {level}
    </span>
  );
}

function FeedItem({ ev, onSelect }: { ev: AgentEvent; onSelect: (id: string) => void }) {
  const Icon = AGENT_ICON[ev.agent] ?? Bot;
  const tone =
    ev.kind === "error"
      ? "error"
      : ev.kind === "critique" && ev.message.includes("sending back")
        ? "warn"
        : ev.kind === "approval_required"
          ? "attention"
          : ev.kind === "revision"
            ? "warn"
            : "";
  const clickable = !!ev.incident_id;
  return (
    <li className={`feed__item ${tone ? `feed__item--${tone}` : ""}`}>
      <Icon size={15} strokeWidth={2} className="feed__icon" aria-hidden />
      <div className="feed__body">
        <div className="feed__meta">
          <span className="feed__agent">{AGENT_NAME[ev.agent] ?? ev.agent}</span>
          <time>{clockTime(ev.ts)}</time>
        </div>
        {clickable ? (
          <button className="feed__msg feed__msg--link" onClick={() => onSelect(ev.incident_id as string)}>
            {ev.message}
          </button>
        ) : (
          <p className="feed__msg">{ev.message}</p>
        )}
      </div>
    </li>
  );
}

function OrderRow({ o, onSelect }: { o: OrderView; onSelect: (id: string) => void }) {
  return (
    <li>
      <button className="order" onClick={() => onSelect(o.incident_id)}>
        <span className="order__swatch" style={{ background: CATEGORY_HEX[o.category] }} aria-hidden />
        <span className="order__main">
          <span className="order__title">
            {CATEGORY_LABEL[o.category]}
            {o.address ? <span className="order__addr">{o.address}</span> : null}
          </span>
          <span className="order__sub">
            {o.crew_name ? `${o.crew_name}, ETA ${minutes(o.eta_minutes)}` : "No crew free, waiting in queue"}
          </span>
        </span>
        <span className="order__side">
          <LevelBadge level={o.level} />
          <span className={`status status--${o.status}`}>{statusText(o.status)}</span>
        </span>
      </button>
    </li>
  );
}

export function statusText(s: OrderView["status"]): string {
  return {
    proposed: "Proposed",
    pending_approval: "Needs approval",
    approved: "Approved",
    rejected: "Rejected",
    dispatched: "Crew sent",
    queued: "Queued",
    completed: "Repaired",
  }[s];
}

type Choice = "approve" | "reject" | "raise";

function Approvals({
  state,
  live,
  onDecide,
  onSelect,
  approvalNote,
  needsCode,
}: Pick<Props, "state" | "live" | "onDecide" | "onSelect" | "approvalNote" | "needsCode">) {
  const [code, setCode] = useState("");
  const groups = useMemo(() => {
    const g: Record<string, OrderView[]> = {};
    for (const [id, run] of Object.entries(state.pending)) {
      const o = state.orders[id];
      if (o) (g[run] ??= []).push(o);
    }
    return Object.entries(g);
  }, [state.pending, state.orders]);
  const [choices, setChoices] = useState<Record<string, Choice>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const decided = useMemo(
    () =>
      Object.values(state.orders)
        .filter((o) => o.reviewer)
        .slice(-8)
        .reverse(),
    [state.orders],
  );

  const send = async (runId: string, orders: OrderView[]) => {
    if (!onDecide) return;
    setBusy(runId);
    setError(null);
    try {
      await onDecide(
        runId,
        orders.map((o): Decision => {
          const c = choices[o.id] ?? "approve";
          return c === "raise"
            ? { work_order_id: o.id, decision: "override", level: "P1" }
            : { work_order_id: o.id, decision: c };
        }),
        code.trim() || undefined,
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "Decisions were not sent.");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="approvals">
      {(approvalNote || !live) && (
        <p className="note">
          {approvalNote ??
            "In this recording a scripted supervisor makes the call. Switch to Try it yourself to make the decisions."}
        </p>
      )}
      {groups.length === 0 && <p className="empty">Nothing is waiting for a supervisor right now.</p>}
      {needsCode && groups.length > 0 && (
        <label className="code">
          Supervisor access code
          <input type="password" autoComplete="off" value={code} onChange={(e) => setCode(e.target.value)} />
        </label>
      )}
      {groups.map(([runId, orders]) => (
        <section key={runId} className="approval">
          <ul>
            {orders.map((o) => (
              <li key={o.id} className="approval__item">
                <button className="approval__what" onClick={() => onSelect(o.incident_id)}>
                  <LevelBadge level={o.level} />
                  <span>
                    <b>{CATEGORY_LABEL[o.category]}</b> {o.address}
                  </span>
                </button>
                <p className="approval__why">{o.approval_reason}</p>
                <p className="approval__crew">
                  {o.crew_name ? `${o.crew_name}, ETA ${minutes(o.eta_minutes)}` : "No crew free"}
                </p>
                {live && (
                  <div className="seg" role="radiogroup" aria-label={`Decision for ${o.id}`}>
                    {(["approve", "reject", "raise"] as Choice[]).map((c) => (
                      <button
                        key={c}
                        role="radio"
                        aria-checked={(choices[o.id] ?? "approve") === c}
                        className={(choices[o.id] ?? "approve") === c ? "on" : ""}
                        onClick={() => setChoices((s) => ({ ...s, [o.id]: c }))}
                      >
                        {c === "approve" ? "Approve" : c === "reject" ? "Reject" : "Raise to P1"}
                      </button>
                    ))}
                  </div>
                )}
              </li>
            ))}
          </ul>
          {live && (
            <button className="btn btn--attention" disabled={busy === runId || (needsCode && !code.trim())} onClick={() => send(runId, orders)}>
              <ClipboardCheck size={16} aria-hidden />
              {busy === runId ? "Sending decisions" : `Send ${orders.length} decision${orders.length === 1 ? "" : "s"}`}
            </button>
          )}
        </section>
      ))}
      {error && <p className="error" role="alert">{error}</p>}
      {decided.length > 0 && (
        <>
          <h3 className="subhead">Recent supervisor decisions</h3>
          <ul className="decided">
            {decided.map((o) => (
              <li key={o.id}>
                <button onClick={() => onSelect(o.incident_id)}>
                  <span className={`status status--${o.status}`}>{statusText(o.status)}</span>
                  <span>
                    {CATEGORY_LABEL[o.category]}, {o.address || o.level}
                  </span>
                  {o.review_note && <em>{o.review_note}</em>}
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

export default function SidePanel({
  state,
  tab,
  onTab,
  onSelect,
  live,
  onDecide,
  evalUrl,
  requests,
  requestCount,
  approvalNote,
  needsCode,
}: Props) {
  const orders = useMemo(
    () =>
      Object.values(state.orders)
        .filter((o) => o.status !== "proposed")
        .sort((a, b) => (a.level === b.level ? b.score - a.score : a.level.localeCompare(b.level))),
    [state.orders],
  );
  const tabs: { id: Tab; label: string; count?: number; icon: typeof Bot }[] = [
    ...(requests ? [{ id: "requests" as Tab, label: "My requests", count: requestCount, icon: Inbox }] : []),
    { id: "decisions", label: "Decisions", icon: Bot },
    { id: "orders", label: "Orders", count: orders.length, icon: Wrench },
    { id: "approvals", label: "Approvals", count: state.stats.approvals, icon: UserCheck },
    { id: "evaluation", label: "Evaluation", icon: Gauge },
  ];

  return (
    <aside className="panel" aria-label="Agent decisions">
      <div className="tabs" role="tablist">
        {tabs.map((t) => (
          <button
            key={t.id}
            role="tab"
            aria-selected={tab === t.id}
            className={`tab ${tab === t.id ? "tab--on" : ""} ${t.id === "approvals" && t.count ? "tab--attention" : ""}`}
            onClick={() => onTab(t.id)}
          >
            {t.label}
            {t.count ? <span className="tab__count">{t.count}</span> : null}
          </button>
        ))}
      </div>
      <div className="panel__body" role="tabpanel">
        {tab === "decisions" &&
          (state.feed.length ? (
            <ol className="feed">
              {state.feed.slice(0, 120).map((ev) => (
                <FeedItem key={ev.id} ev={ev} onSelect={onSelect} />
              ))}
            </ol>
          ) : (
            <p className="empty">Waiting for the first batch of reports.</p>
          ))}
        {tab === "orders" &&
          (orders.length ? (
            <ul className="orders">
              {orders.map((o) => (
                <OrderRow key={o.id} o={o} onSelect={onSelect} />
              ))}
            </ul>
          ) : (
            <p className="empty">No work orders yet. They appear once the dispatcher plans the first batch.</p>
          ))}
        {tab === "requests" && requests}
        {tab === "approvals" && (
          <Approvals state={state} live={live} onDecide={onDecide} onSelect={onSelect} approvalNote={approvalNote} needsCode={needsCode} />
        )}
        {tab === "evaluation" && <EvalPanel url={evalUrl} />}
      </div>
    </aside>
  );
}
