import { Crosshair, MapPinPlus } from "lucide-react";
import { CATEGORY_HEX } from "../lib/colors";
import { STAGE_LABEL, ticketView } from "../lib/tickets";
import type { State } from "../state/reducer";
import { LevelBadge } from "./SidePanel";

interface Props {
  state: State;
  tickets: { id: string; filedAt: number }[];
  now: number;
  speed: number;
  onShow: (incidentId: string | null, lat?: number, lon?: number) => void;
  onReport: () => void;
}

export default function Tickets({ state, tickets, now, speed, onShow, onReport }: Props) {
  if (!tickets.length) {
    return (
      <div className="tickets-empty">
        <p>You haven't reported anything yet. File a fault and follow it from intake to repair.</p>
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
