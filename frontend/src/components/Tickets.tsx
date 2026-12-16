import { Crosshair, MapPinPlus } from "lucide-react";
import { CATEGORY_HEX } from "../lib/colors";
import { STAGE_LABEL, ticketView } from "../lib/tickets";
import type { State } from "../state/reducer";
import type { NewReport } from "../engine/sandbox";
import { SCENARIOS } from "./Composer";
import { LevelBadge } from "./SidePanel";

interface Props {
  state: State;
  tickets: { id: string; filedAt: number }[];
  now: number;
  speed: number;
  onShow: (incidentId: string | null, lat?: number, lon?: number) => void;
  onReport: () => void;
  onScenario: (reports: NewReport[], scenario: string) => void;
}

/** The quickest ways to see the critic, duplicate merging and priority routing at work. */
const STARTERS = ["manhole-school", "pothole-neighbours", "water-main"];

export default function Tickets({ state, tickets, now, speed, onShow, onReport, onScenario }: Props) {
  if (!tickets.length) {
    return (
      <div className="tickets-empty">
        <h2>See the agents work on a fault</h2>
        <p>Pick an example, then watch it go from report to repair. You approve the urgent ones.</p>
        <ul className="scenarios">
          {SCENARIOS.filter((s) => STARTERS.includes(s.id)).map((s) => (
            <li key={s.id}>
              <button className="scenario" data-starter={s.id} onClick={() => onScenario(s.reports, s.id)}>
                <span>{s.label}</span>
                <small>{s.what}</small>
              </button>
            </li>
          ))}
        </ul>
        <p className="fine">Or describe your own:</p>
        <button className="btn btn--attention" onClick={onReport}>
          <MapPinPlus size={16} aria-hidden /> Report a fault
        </button>
      </div>
    );
  }
  return (
    <ul className="tickets">
      {tickets.map((t) => {
        const v = ticketView(state, t.id, now, speed);
        const cat = v.report?.intake?.valid ? v.report.intake.category : undefined;
        return (
          <li key={t.id} className={`ticket ticket--${v.stage}`} data-ticket={t.id} data-stage={v.stage}>
            <div className="ticket__top">
              <span className="ticket__swatch" style={{ background: cat ? CATEGORY_HEX[cat] : "var(--line)" }} aria-hidden />
              <div className="ticket__title">
                <b>{v.headline}</b>
                <span className="ticket__stage">{STAGE_LABEL[v.stage]}</span>
              </div>
              {v.incident?.assessment && <LevelBadge level={v.incident.assessment.level} />}
            </div>
            <ol className="stepper" aria-label="Progress">
              {v.steps.map((s) => (
                <li key={s.key} className={`stepper__step stepper__step--${s.state}`} title={s.label}>
                  <span className="sr-only">
                    {s.label}: {s.state}
                  </span>
                </li>
              ))}
            </ol>
            <div className="ticket__bar" aria-hidden>
              <span style={{ width: `${Math.round(v.progress * 100)}%` }} />
            </div>
            <p className="ticket__detail">{v.detail}</p>
            <div className="ticket__foot">
              <span className="fine">
                Request {t.id}
                {v.incident && v.incident.report_count > 1 ? `, one of ${v.incident.report_count} reports of this fault` : ""}
              </span>
              {v.report?.lat != null && (
                <button className="linkbtn" onClick={() => onShow(v.incident?.id ?? null, v.report?.lat ?? undefined, v.report?.lon ?? undefined)}>
                  <Crosshair size={13} aria-hidden /> Show on map
                </button>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}
