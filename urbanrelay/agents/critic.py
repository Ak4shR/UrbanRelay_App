"""Critic agent: reviews the priority + dispatch plan and sends it back for revision.

Policy checks are deterministic (safety floors, skill and department match, capacity, P1 response
time). With an LLM available, a reviewer model adds qualitative issues (inconsistent scores between
similar incidents, rationales that do not cite evidence). Blocking issues route the graph back to
the prioritiser or dispatcher until ``max_critic_rounds`` is reached.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, Field

from urbanrelay.agents.deps import SAFETY_PREAMBLE, Deps
from urbanrelay.agents.intake import SEVERE_HAZARDS
from urbanrelay.agents.prioritizer import SENSITIVE_SITES
from urbanrelay.llm.base import LLMError
from urbanrelay.models import (
    CATEGORY_DEPARTMENT,
    LEVEL_ORDER,
    Context,
    CriticIssue,
    CriticVerdict,
    Incident,
    PriorityAssessment,
    WorkOrder,
    event,
)
from urbanrelay.tracing import traceable

P1_MAX_ETA_MIN = 90.0


def policy_issues(
    deps: Deps,
    incidents: dict[str, Incident],
    contexts: dict[str, Context],
    assessments: dict[str, PriorityAssessment],
    orders: list[WorkOrder],
) -> list[CriticIssue]:
    issues: list[CriticIssue] = []
    for inc in incidents.values():
        a = assessments.get(inc.id)
        if a is None:
            continue
        severe = [h for h in inc.hazards if h in SEVERE_HAZARDS]
        ctx = contexts.get(inc.id)
        near_sensitive = bool(ctx) and any(
            s.kind in SENSITIVE_SITES and s.distance_m <= 150
            for s in ctx.critical_sites  # type: ignore[union-attr]
        )
        if severe and near_sensitive and LEVEL_ORDER[a.level] > 1:
            issues.append(
                CriticIssue(
                    target="prioritizer",
                    incident_id=inc.id,
                    rule="severe_hazard_near_vulnerable_site",
                    message=f"Severe hazard ({', '.join(severe)}) next to a school/hospital is only {a.level}.",
                    suggestion="Life-safety hazard beside a vulnerable site must be P1.",
                    min_level="P1",
                )
            )
        elif severe and LEVEL_ORDER[a.level] > 2:
            issues.append(
                CriticIssue(
                    target="prioritizer",
                    incident_id=inc.id,
                    rule="hazard_floor",
                    message=f"Severe hazard ({', '.join(severe)}) scored {a.level}.",
                    suggestion="Severe hazards are at least P2.",
                    min_level="P2",
                )
            )
        if inc.report_count >= 4 and a.level == "P4":
            issues.append(
                CriticIssue(
                    target="prioritizer",
                    incident_id=inc.id,
                    rule="volume_floor",
                    message=f"{inc.report_count} independent reports but only P4.",
                    suggestion="Four or more reports indicate public impact; at least P3.",
                    min_level="P3",
                )
            )
        if len(a.rationale.strip()) < 25:
            issues.append(
                CriticIssue(
                    target="prioritizer",
                    incident_id=inc.id,
                    rule="unjustified_score",
                    message="Rationale too thin to audit.",
                    suggestion="Cite the evidence behind the score.",
                )
            )

    load = Counter(o.crew_id for o in orders if o.crew_id)
    base_load = deps.store.crew_load(exclude_run=orders[0].run_id if orders else None)
    for o in orders:
        if o.crew_id is None:
            if o.level == "P1":
                issues.append(
                    CriticIssue(
                        target="dispatcher",
                        incident_id=o.incident_id,
                        rule="p1_unassigned",
                        message="P1 incident left in the queue with no crew.",
                        suggestion="Authorise an overtime slot on the nearest qualified crew.",
                    )
                )
            continue
        crew = deps.store.crews.get(o.crew_id)
        if crew is None or o.category not in crew.skills:
            issues.append(
                CriticIssue(
                    target="dispatcher",
                    incident_id=o.incident_id,
                    rule="skill_mismatch",
                    message=f"Crew {o.crew_id} is not qualified for {o.category}.",
                    suggestion="Assign a qualified crew.",
                )
            )
        if o.department != CATEGORY_DEPARTMENT.get(o.category, o.department):
            issues.append(
                CriticIssue(
                    target="dispatcher",
                    incident_id=o.incident_id,
                    rule="department_mismatch",
                    message=f"{o.category} belongs to {CATEGORY_DEPARTMENT.get(o.category)}, not {o.department}.",
                )
            )
        if crew and load[o.crew_id] + base_load.get(o.crew_id, 0) > crew.capacity + 1:
            issues.append(
                CriticIssue(
                    target="dispatcher",
                    incident_id=o.incident_id,
                    rule="over_capacity",
                    message=f"{crew.name} is over capacity.",
                )
            )
        if (
            o.level == "P1"
            and (o.eta_minutes or 0) > P1_MAX_ETA_MIN
            and "overtime" not in (o.approval_reason or "")
        ):
            issues.append(
                CriticIssue(
                    target="dispatcher",
                    incident_id=o.incident_id,
                    rule="p1_slow_eta",
                    message=f"P1 response ETA {o.eta_minutes:.0f} min exceeds {P1_MAX_ETA_MIN:.0f} min.",
                    suggestion="Use a nearer crew with an overtime slot if none is free.",
                )
            )
    return issues


class _LLMIssue(BaseModel):
    incident_id: str
    target: Literal["prioritizer", "dispatcher"]
    message: str
    suggested_level: Literal["P1", "P2", "P3", "P4"] | None = None


class _LLMReview(BaseModel):
    approved: bool
    issues: list[_LLMIssue] = Field(default_factory=list)
    summary: str = ""


CRITIC_SYSTEM = f"""You are the critic agent reviewing a repair dispatch plan before it reaches a human
supervisor. Look for: incidents whose priority is inconsistent with similar incidents in the same plan,
rationales that do not cite evidence, under-prioritised safety risks, and over-prioritised trivial faults.
Only raise issues you can justify from the data; an empty list is fine. Keep messages under 25 words.
{SAFETY_PREAMBLE}"""


@traceable(name="critic_agent")
def run_critic(
    deps: Deps,
    run_id: str,
    incidents: list[dict[str, Any]],
    contexts: dict[str, Any],
    assessments: dict[str, Any],
    work_orders: list[dict[str, Any]],
    round_no: int,
) -> dict[str, Any]:
    incs = {i["id"]: Incident.model_validate(i) for i in incidents}
    ctxs = {k: Context.model_validate(v) for k, v in (contexts or {}).items()}
    assess = {k: PriorityAssessment.model_validate(v) for k, v in (assessments or {}).items()}
    orders = [WorkOrder.model_validate(o) for o in work_orders]
    issues = policy_issues(deps, incs, ctxs, assess, orders)
    served = "rules"
    events: list[dict[str, Any]] = []

    if deps.llm.available and assess and round_no == 0:
        plan = [
            {
                "incident_id": inc_id,
                "category": incs[inc_id].category if inc_id in incs else None,
                "summary": incs[inc_id].summary if inc_id in incs else "",
                "level": a.level,
                "score": a.score,
                "rationale": a.rationale[:300],
            }
            for inc_id, a in assess.items()
        ]
        try:
            review, served = deps.llm.structured(CRITIC_SYSTEM, "Plan:\n" + json.dumps(plan), _LLMReview)
            for li in review.issues[:6]:
                if li.incident_id not in incs:
                    continue
                current = assess.get(li.incident_id)
                raise_level = (
                    li.suggested_level
                    if li.suggested_level
                    and current
                    and LEVEL_ORDER[li.suggested_level] < LEVEL_ORDER[current.level]
                    else None
                )
                issues.append(
                    CriticIssue(
                        target=li.target,
                        incident_id=li.incident_id,
                        rule="llm_review",
                        message=li.message[:200],
                        suggestion=f"Consider {li.suggested_level}." if li.suggested_level else "",
                        min_level=raise_level if li.target == "prioritizer" else None,
                        # Model opinions trigger a revision, but cannot lower a priority on their own.
                        blocking=li.target == "prioritizer",
                    )
                )
        except LLMError as exc:
            events.append(
                event(run_id, "critic", "error", f"LLM review failed, policy checks only: {exc}"[:300])
            )

    final_round = round_no >= deps.settings.max_critic_rounds
    blocking = [i for i in issues if i.blocking]
    approved = not blocking or final_round
    if approved and blocking:
        summary = f"Round {round_no + 1}: {len(blocking)} issue(s) remain after max revisions; passed to human review."
    elif approved:
        summary = f"Round {round_no + 1}: plan passes all {len(orders)} order checks."
    else:
        targets = sorted({i.target for i in blocking})
        summary = f"Round {round_no + 1}: {len(blocking)} blocking issue(s); sending back to {' and '.join(targets)}."
    verdict = CriticVerdict(
        round=round_no + 1, approved=approved, issues=issues, summary=summary, served_by=served
    )

    if approved and issues:
        notes: dict[str, list[str]] = {}
        for i in issues:
            if i.incident_id:
                notes.setdefault(i.incident_id, []).append(i.message)
        for o in orders:
            if o.incident_id in notes:
                o.critic_notes = notes[o.incident_id][:4]
                if blocking and o.crew_id and not o.requires_approval:
                    o.requires_approval = True
                    o.approval_reason = "unresolved critic issue"
        deps.store.put_work_orders(orders)

    events.append(
        event(
            run_id,
            "critic",
            "critique",
            summary,
            verdict=verdict.model_dump(mode="json"),
            issues=[i.model_dump(mode="json") for i in issues],
        )
    )
    return {
        "verdicts": [verdict.model_dump(mode="json")],
        "critic_round": round_no + 1,
        "pending_issues": [] if approved else [i.model_dump(mode="json") for i in blocking],
        "work_orders": [o.model_dump(mode="json") for o in orders],
        "events": events,
    }


def route_after_critic(pending_issues: list[dict[str, Any]]) -> str:
    targets = {i.get("target") for i in pending_issues}
    if "prioritizer" in targets:
        return "prioritizer"
    if "dispatcher" in targets:
        return "dispatcher"
    return "human_review"
