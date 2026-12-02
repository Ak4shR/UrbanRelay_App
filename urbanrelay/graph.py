"""The LangGraph workflow wiring the agents together.

intake → clustering → context → prioritizer → dispatcher → critic ─┬→ human_review → commit
                                    ↑              ↑               │
                                    └──────────────┴─── revise ────┘
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from urbanrelay.agents.clustering import run_clustering
from urbanrelay.agents.context import run_context
from urbanrelay.agents.critic import route_after_critic, run_critic
from urbanrelay.agents.deps import Deps
from urbanrelay.agents.dispatcher import run_dispatcher
from urbanrelay.agents.intake import run_intake
from urbanrelay.agents.prioritizer import run_prioritizer
from urbanrelay.agents.review import apply_decisions, commit, pending_approvals
from urbanrelay.models import event

NODE_ORDER = [
    "intake",
    "clustering",
    "context",
    "prioritizer",
    "dispatcher",
    "critic",
    "human_review",
    "commit",
]


class PipelineState(TypedDict, total=False):
    run_id: str
    reports: list[dict[str, Any]]
    intake: list[dict[str, Any]]
    incidents: list[dict[str, Any]]
    contexts: dict[str, Any]
    assessments: dict[str, Any]
    work_orders: list[dict[str, Any]]
    verdicts: Annotated[list[dict[str, Any]], operator.add]
    critic_round: int
    pending_issues: list[dict[str, Any]]
    last_issue_target: str
    events: Annotated[list[dict[str, Any]], operator.add]


def build_graph(deps: Deps, checkpointer: Any | None = None):
    def intake(state: PipelineState) -> dict[str, Any]:
        return run_intake(deps, state["run_id"], state.get("reports", []))

    def clustering(state: PipelineState) -> dict[str, Any]:
        return run_clustering(deps, state["run_id"], state.get("reports", []), state.get("intake", []))

    async def context(state: PipelineState) -> dict[str, Any]:
        return await run_context(deps, state["run_id"], state.get("incidents", []))

    def prioritizer(state: PipelineState) -> dict[str, Any]:
        revision = state.get("critic_round", 0)
        issues = state.get("pending_issues", [])
        return run_prioritizer(
            deps,
            state["run_id"],
            state.get("incidents", []),
            state.get("contexts", {}),
            previous=state.get("assessments") if revision else None,
            issues=issues if revision else None,
            revision=revision,
        )

    def dispatcher(state: PipelineState) -> dict[str, Any]:
        revision = state.get("critic_round", 0)
        return run_dispatcher(
            deps,
            state["run_id"],
            state.get("incidents", []),
            state.get("assessments", {}),
            issues=state.get("pending_issues", []) if revision else None,
            revision=revision,
        )

    def critic(state: PipelineState) -> dict[str, Any]:
        return run_critic(
            deps,
            state["run_id"],
            state.get("incidents", []),
            state.get("contexts", {}),
            state.get("assessments", {}),
            state.get("work_orders", []),
            state.get("critic_round", 0),
        )

    def human_review(state: PipelineState) -> dict[str, Any]:
        orders = state.get("work_orders", [])
        pending = pending_approvals(orders)
        if not pending:
            return {}
        # Execution pauses here until the API resumes the thread with Command(resume=[...decisions]).
        decisions = interrupt({"run_id": state["run_id"], "work_orders": pending})
        updated, events = apply_decisions(
            state["run_id"], orders, decisions if isinstance(decisions, list) else []
        )
        return {"work_orders": updated, "events": events}

    def commit_node(state: PipelineState) -> dict[str, Any]:
        out = commit(
            deps,
            state["run_id"],
            state.get("incidents", []),
            state.get("assessments", {}),
            [
                o if o.get("status") != "proposed" else {**o, "status": "approved"}
                for o in state.get("work_orders", [])
            ],
        )
        out["events"].append(
            event(
                state["run_id"],
                "system",
                "run_completed",
                "Run complete.",
                critic_rounds=state.get("critic_round", 0),
            )
        )
        return out

    def after_critic(state: PipelineState) -> str:
        return route_after_critic(state.get("pending_issues", []))

    def after_clustering(state: PipelineState) -> str:
        return "context" if state.get("incidents") else "commit"

    g = StateGraph(PipelineState)
    g.add_node("intake", intake)
    g.add_node("clustering", clustering)
    g.add_node("context", context)
    g.add_node("prioritizer", prioritizer)
    g.add_node("dispatcher", dispatcher)
    g.add_node("critic", critic)
    g.add_node("human_review", human_review)
    g.add_node("commit", commit_node)

    g.add_edge(START, "intake")
    g.add_edge("intake", "clustering")
    g.add_conditional_edges("clustering", after_clustering, {"context": "context", "commit": "commit"})
    g.add_edge("context", "prioritizer")
    g.add_edge("prioritizer", "dispatcher")
    g.add_edge("dispatcher", "critic")
    g.add_conditional_edges(
        "critic",
        after_critic,
        {"prioritizer": "prioritizer", "dispatcher": "dispatcher", "human_review": "human_review"},
    )
    g.add_edge("human_review", "commit")
    g.add_edge("commit", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())
