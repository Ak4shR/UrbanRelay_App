import { motion } from "motion/react";
import type { State } from "../state/reducer";
import type { AgentName } from "../types";

const STEPS: { id: AgentName; name: string; job: string }[] = [
  { id: "intake", name: "Intake", job: "Checks each report and names the fault" },
  { id: "clustering", name: "Clustering", job: "Merges reports of the same fault" },
  { id: "context", name: "Context", job: "Looks up weather, nearby schools and history through MCP tools" },
  { id: "prioritizer", name: "Prioritiser", job: "Scores urgency and cites the evidence" },
  { id: "dispatcher", name: "Dispatcher", job: "Matches crews by skill, distance and load" },
  { id: "critic", name: "Critic", job: "Checks the plan and sends it back when it breaks a rule" },
  { id: "human", name: "Supervisor", job: "Approves urgent or uncertain dispatches" },
];

interface Props {
  state: State;
  now: number;
}

export default function PipelineRail({ state, now }: Props) {
  const active = state.active.agent && now - state.active.at < 6000 ? state.active.agent : null;
  const head = state.feed[0];
  const looping = !!head && (head.kind === "revision" || (head.kind === "critique" && head.message.includes("sending back"))) && now - state.active.at < 6000;
  const pending = state.stats.approvals;

  return (
    <nav className="rail" aria-label="Agent pipeline">
      <ol className="rail__steps">
        {STEPS.map((step, i) => {
          const st = state.agents[step.id];
          const isActive = active === step.id;
          const ran = !!st;
          const loop = step.id === "prioritizer" ? "loop-top" : step.id === "dispatcher" ? "loop-mid" : step.id === "critic" ? "loop-bottom" : "";
          return (
            <li
              key={step.id}
              className={`step ${isActive ? "step--active" : ""} ${ran ? "step--ran" : ""} ${loop} ${looping && loop ? "loop--on" : ""}`}
            >
              <div className="step__marker" aria-hidden>
                <span className="step__dot">
                  {isActive && (
                    <motion.span
                      className="step__halo"
                      initial={{ scale: 0.6, opacity: 0.7 }}
                      animate={{ scale: 2.2, opacity: 0 }}
                      transition={{ duration: 1.2, repeat: Infinity, ease: "easeOut" }}
                    />
                  )}
                </span>
                {i < STEPS.length - 1 && <span className="step__line" />}
              </div>
              <div className="step__body">
                <div className="step__head">
                  <span className="step__name">{step.name}</span>
                  {step.id === "human" && pending > 0 && (
                    <span className="badge badge--attention">{pending} waiting</span>
                  )}
                  {st && step.id !== "human" && <span className="step__count">{st.count}</span>}
                </div>
                <p className="step__msg" title={st?.lastMessage ?? step.job}>
                  {st?.lastMessage ?? step.job}
                </p>
              </div>
            </li>
          );
        })}
      </ol>
      <p className="rail__loopnote" data-on={looping}>
        {state.stats.revisions
          ? `Critic sent the plan back ${state.stats.revisions} time${state.stats.revisions === 1 ? "" : "s"}`
          : "Critic can send the plan back for revision"}
      </p>
    </nav>
  );
}
