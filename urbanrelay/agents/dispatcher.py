"""Dispatcher agent: assigns crews to incidents and writes Pydantic work orders.

Assignment is an optimisation, not a guess: a min-cost bipartite matching (Hungarian algorithm)
between incidents and free crew slots. Cost is travel time weighted by priority; each incident also
has a "leave queued" option whose cost grows steeply with priority, so scarce crews go to the most
urgent jobs. Crews that lack the skill are infeasible. The LLM (when available) only writes the
field instructions for urgent orders.
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np
from pydantic import BaseModel
from scipy.optimize import linear_sum_assignment

from urbanrelay.agents.deps import SAFETY_PREAMBLE, Deps
from urbanrelay.geo import haversine_m, travel_minutes
from urbanrelay.llm.base import LLMError
from urbanrelay.models import (
    CATEGORY_DEPARTMENT,
    LEVEL_ORDER,
    CriticIssue,
    Incident,
    PriorityAssessment,
    WorkOrder,
    event,
    new_id,
)
from urbanrelay.store import ACTIVE_ORDER_STATES
from urbanrelay.tracing import traceable

INFEASIBLE = 1e9
LEVEL_WEIGHT = {"P1": 4.0, "P2": 2.0, "P3": 1.0, "P4": 0.5}
QUEUE_PENALTY = {"P1": 100_000.0, "P2": 20_000.0, "P3": 2_000.0, "P4": 150.0}

INSTRUCTIONS = {
    "pothole_road": "Set up lane protection, cut and fill the defect (hot-mix if available, cold-patch otherwise), compact and photograph before/after.",
    "street_light": "Isolate the circuit, check lamp, photocell and fuse; replace faulty part; confirm illumination at dusk test.",
    "traffic_signal": "Put intersection on flash or deploy police/temporary stop control if dark; diagnose controller and heads; restore timing plan.",
    "sidewalk_curb": "Cone and tape the trip hazard, grind or temporary-patch; log for permanent slab replacement if needed.",
    "water_main_hydrant": "Locate and close the controlling valve, notify affected customers, assess for main break vs. hydrant leak, repair and flush.",
    "sewer_drainage": "Clear the catch basin/sewer with jet truck, check for collapse with CCTV if recurrent, secure any open manhole immediately.",
    "tree_hazard": "Secure the area, remove hanging or fallen limbs, assess remaining tree for structural failure, clear the carriageway.",
    "other": "Inspect, make safe and report findings for follow-up.",
}
SAFETY_PREFIX = {
    "exposed_wiring": "LIVE ELECTRICAL HAZARD - treat wires as energised, keep public 10 m back. ",
    "open_manhole": "OPEN MANHOLE - cover or barricade on arrival before anything else. ",
    "cave_in": "CAVE-IN - close the lane/road, check for undermined utilities before entering. ",
    "water_main_break": "MAIN BREAK - check for road undermining and nearby basements. ",
    "signal_outage": "DARK SIGNAL - request traffic control at the intersection. ",
    "fallen_tree": "FALLEN TREE - check for entangled wires before cutting. ",
}


def build_instructions(inc: Incident) -> str:
    prefix = "".join(SAFETY_PREFIX[h] for h in inc.hazards if h in SAFETY_PREFIX)
    return (prefix + INSTRUCTIONS.get(inc.category, INSTRUCTIONS["other"]))[:700]


class _LLMInstruction(BaseModel):
    work_order_id: str
    instructions: str


class _LLMInstructionBatch(BaseModel):
    items: list[_LLMInstruction]


INSTR_SYSTEM = f"""You write field instructions for city repair crews. For each work order write 2-3 short
imperative sentences: safety first (hazards), then the repair, then what to record. No preamble.
{SAFETY_PREAMBLE}"""


UNKNOWN_TYPE = "unfamiliar type of issue"


def needs_approval(
    level: str, confidence: float, overtime: bool, deps: Deps, category: str = ""
) -> tuple[bool, str | None]:
    reasons = []
    if category == "other":
        reasons.append(UNKNOWN_TYPE)
    if LEVEL_ORDER[level] <= LEVEL_ORDER.get(deps.settings.approval_min_level, 1):
        reasons.append(f"{level} emergency dispatch")
    if confidence < deps.settings.approval_min_confidence:
        reasons.append(f"low confidence ({confidence:.2f})")
    if overtime:
        reasons.append("overtime slot authorised")
    return (bool(reasons), "; ".join(reasons) or None)


@traceable(name="dispatcher_agent")
def run_dispatcher(
    deps: Deps,
    run_id: str,
    incidents: list[dict[str, Any]],
    assessments: dict[str, Any],
    issues: list[dict[str, Any]] | None = None,
    revision: int = 0,
) -> dict[str, Any]:
    incs = {i["id"]: Incident.model_validate(i) for i in incidents}
    assess = {k: PriorityAssessment.model_validate(v) for k, v in (assessments or {}).items()}
    crit = [CriticIssue.model_validate(i) for i in (issues or []) if i.get("target") == "dispatcher"]
    overtime_for = {
        i.incident_id for i in crit if i.rule in {"p1_unassigned", "p1_slow_eta"} and i.incident_id
    }

    # Re-planning replaces this run's previous proposals.
    deps.store.drop_work_orders(run_id, {"proposed", "pending_approval", "queued"})
    active_by_incident = {
        wo.incident_id: wo for wo in deps.store.work_orders.values() if wo.status in ACTIVE_ORDER_STATES
    }
    events: list[dict[str, Any]] = []
    skipped = [i for i in incs.values() if i.id in active_by_incident]
    todo = sorted(
        (i for i in incs.values() if i.id not in active_by_incident and i.id in assess),
        key=lambda i: (LEVEL_ORDER[assess[i.id].level], -assess[i.id].score),
    )

    load = deps.store.crew_load(exclude_run=run_id)
    slots: list[tuple[str, bool]] = []  # (crew_id, is_overtime)
    for crew in deps.store.crews.values():
        free = max(0, crew.capacity - load.get(crew.id, 0))
        slots += [(crew.id, False)] * free
        if overtime_for and any(
            crew.id and incs[i].category in crew.skills for i in overtime_for if i in incs
        ):
            slots.append((crew.id, True))

    orders: list[WorkOrder] = []
    if todo:
        n_rows, n_slots = len(todo), len(slots)
        cost = np.full((n_rows, n_slots + n_rows), INFEASIBLE)
        for r, inc in enumerate(todo):
            level = assess[inc.id].level
            for c, (crew_id, is_ot) in enumerate(slots):
                crew = deps.store.crews[crew_id]
                if inc.category not in crew.skills:
                    continue
                if is_ot and inc.id not in overtime_for:
                    continue
                eta = travel_minutes(haversine_m(inc.lat, inc.lon, crew.lat, crew.lon), crew.speed_kmh)
                cost[r, c] = eta * LEVEL_WEIGHT[level] + (250.0 if is_ot else 0.0)
            cost[r, n_slots + r] = QUEUE_PENALTY[level]
        rows, cols = linear_sum_assignment(cost)

        for r, c in zip(rows, cols, strict=True):
            inc = todo[r]
            a = assess[inc.id]
            base = {
                "run_id": run_id,
                "incident_id": inc.id,
                "category": inc.category,
                "department": CATEGORY_DEPARTMENT.get(inc.category, "DOT"),
                "level": a.level,
                "score": a.score,
                "lat": inc.lat,
                "lon": inc.lon,
                "address": inc.address,
                "report_ids": inc.report_ids,
                "rationale": a.rationale,
                "instructions": build_instructions(inc),
            }
            if c >= n_slots or cost[r, c] >= INFEASIBLE:
                approval, reason = needs_approval(a.level, a.confidence, False, deps, inc.category)
                held = a.level == "P1" or inc.category == "other"
                orders.append(
                    WorkOrder(
                        id=new_id("WO"),
                        status="queued",
                        requires_approval=approval and held,
                        approval_reason="no qualified crew free - " + (reason or "queued") if held else None,
                        **base,
                    )
                )
                continue
            crew_id, is_ot = slots[c]
            crew = deps.store.crews[crew_id]
            dist = haversine_m(inc.lat, inc.lon, crew.lat, crew.lon)
            approval, reason = needs_approval(a.level, a.confidence, is_ot, deps, inc.category)
            orders.append(
                WorkOrder(
                    id=new_id("WO"),
                    crew_id=crew.id,
                    crew_name=crew.name,
                    eta_minutes=round(travel_minutes(dist, crew.speed_kmh), 1),
                    distance_km=round(dist / 1000, 2),
                    status="proposed",
                    requires_approval=approval,
                    approval_reason=reason,
                    **base,
                )
            )

    urgent = [o for o in orders if o.level in {"P1", "P2"} and o.crew_id]
    if deps.llm.available and urgent:
        payload = [
            {
                "work_order_id": o.id,
                "category": o.category,
                "hazards": incs[o.incident_id].hazards,
                "summary": incs[o.incident_id].summary,
                "level": o.level,
            }
            for o in urgent
        ]
        try:
            batch, served = deps.llm.structured(
                INSTR_SYSTEM, "Work orders:\n" + json.dumps(payload), _LLMInstructionBatch
            )
            by_id = {o.id: o for o in orders}
            for item in batch.items:
                if item.work_order_id in by_id and item.instructions.strip():
                    wo = by_id[item.work_order_id]
                    # Keep the deterministic safety prefix even if the model forgets it.
                    prefix = "".join(
                        SAFETY_PREFIX[h] for h in incs[wo.incident_id].hazards if h in SAFETY_PREFIX
                    )
                    text = item.instructions.strip()
                    wo.instructions = (text if prefix and prefix.split(" - ")[0] in text else prefix + text)[
                        :700
                    ]
                    wo.served_by = served
        except LLMError as exc:
            events.append(
                event(run_id, "dispatcher", "error", f"LLM instructions failed, templates used: {exc}"[:300])
            )

    deps.store.drop_stale_queued({o.incident_id for o in orders}, keep_run=run_id)
    deps.store.put_work_orders(orders)
    assigned = [o for o in orders if o.crew_id]
    queued = [o for o in orders if not o.crew_id]
    msg = (
        f"{'Re-planned' if revision else 'Planned'} {len(assigned)} crew assignments, {len(queued)} queued"
        + (f", {len(skipped)} already covered by an active work order" if skipped else "")
        + (f", {sum(1 for o in assigned if o.requires_approval)} need approval" if assigned else "")
        + "."
    )
    events.append(
        event(
            run_id,
            "dispatcher",
            "revision" if revision else "dispatch_planned",
            msg,
            work_orders=[o.model_dump(mode="json") for o in orders],
            already_covered=[i.id for i in skipped],
            revision=revision,
        )
    )
    return {"work_orders": [o.model_dump(mode="json") for o in orders], "events": events}
