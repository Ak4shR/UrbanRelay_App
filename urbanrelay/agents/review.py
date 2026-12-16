"""Human-in-the-loop review and final commit of work orders."""

from __future__ import annotations

from typing import Any

from urbanrelay.agents.deps import Deps
from urbanrelay.models import (
    LEVEL_ORDER,
    ApprovalDecision,
    Incident,
    PriorityAssessment,
    WorkOrder,
    event,
    level_floor_score,
)

PAST = {"approve": "approved", "reject": "rejected", "override": "re-prioritised and approved"}


def pending_approvals(work_orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        o for o in work_orders if o.get("requires_approval") and o.get("status") in {"proposed", "queued"}
    ]


def apply_decisions(
    run_id: str, work_orders: list[dict[str, Any]], decisions: list[dict[str, Any]] | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply reviewer decisions. Orders that needed approval but got no decision are held back."""
    parsed: dict[str, ApprovalDecision] = {}
    for d in decisions or []:
        try:
            dec = ApprovalDecision.model_validate(d)
        except Exception:
            continue
        parsed[dec.work_order_id] = dec
    out: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    for raw in work_orders:
        wo = WorkOrder.model_validate(raw)
        if not wo.requires_approval:
            if wo.status == "proposed":
                wo.status = "approved"
            out.append(wo.model_dump(mode="json"))
            continue
        dec = parsed.get(wo.id)
        if dec is None:
            wo.status = "queued"
            wo.review_note = "No reviewer decision; held in queue."
        elif dec.decision == "reject":
            wo.status = "rejected"
            wo.reviewer, wo.review_note = dec.reviewer, dec.note
        else:
            if dec.decision == "override" and dec.level and dec.level != wo.level:
                raised = LEVEL_ORDER[dec.level] < LEVEL_ORDER[wo.level]
                floor = level_floor_score(dec.level)
                wo.score = max(wo.score, floor + 2) if raised else min(wo.score, floor + 10)
                wo.level = dec.level
            wo.status = "approved" if wo.crew_id else "queued"
            wo.reviewer, wo.review_note = dec.reviewer, dec.note
        if dec is not None:
            events.append(
                event(
                    run_id,
                    "human",
                    "approval_resolved",
                    f"{dec.reviewer} {PAST[dec.decision]} {wo.id} ({wo.level}, {wo.category.replace('_', ' ')})",
                    incident_id=wo.incident_id,
                    work_order=wo.model_dump(mode="json"),
                    decision=dec.decision,
                )
            )
        out.append(wo.model_dump(mode="json"))
    return out, events


def commit(
    deps: Deps,
    run_id: str,
    incidents: list[dict[str, Any]],
    assessments: dict[str, Any],
    work_orders: list[dict[str, Any]],
) -> dict[str, Any]:
    orders = [WorkOrder.model_validate(o) for o in work_orders]
    for wo in orders:
        if wo.status == "approved":
            wo.status = "dispatched"
            wo.dispatched_at = deps.store.now()
    deps.store.put_work_orders(orders)
    by_inc = {o.incident_id: o for o in orders}
    memory_items = []
    for raw in incidents:
        inc = Incident.model_validate(raw)
        a = assessments.get(inc.id)
        level = PriorityAssessment.model_validate(a).level if a else None
        wo = by_inc.get(inc.id)
        status = (
            {"dispatched": "assigned", "queued": "queued", "rejected": "open"}.get(wo.status, "open")
            if wo
            else "assigned"
        )
        deps.store.set_incident_status(inc.id, status, level)
        memory_items.append(
            (
                inc.id,
                inc.summary,
                {"category": inc.category, "level": level, "outcome": wo.status if wo else "merged"},
            )
        )
    deps.memory.add_many(memory_items)
    counts = {s: sum(1 for o in orders if o.status == s) for s in ("dispatched", "queued", "rejected")}
    return {
        "work_orders": [o.model_dump(mode="json") for o in orders],
        "events": [
            event(
                run_id,
                "dispatcher",
                "work_orders_committed",
                f"Committed: {counts['dispatched']} dispatched, {counts['queued']} queued, {counts['rejected']} rejected.",
                work_orders=[o.model_dump(mode="json") for o in orders],
            )
        ],
    }
