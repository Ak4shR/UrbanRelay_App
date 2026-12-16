"""Domain models shared by every agent. Everything crossing an agent boundary is validated here."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Category = Literal[
    "pothole_road",
    "street_light",
    "traffic_signal",
    "sidewalk_curb",
    "water_main_hydrant",
    "sewer_drainage",
    "tree_hazard",
    "other",
]
CATEGORIES: tuple[str, ...] = (
    "pothole_road",
    "street_light",
    "traffic_signal",
    "sidewalk_curb",
    "water_main_hydrant",
    "sewer_drainage",
    "tree_hazard",
    "other",
)
CATEGORY_LABELS: dict[str, str] = {
    "pothole_road": "Road surface / pothole",
    "street_light": "Street lighting",
    "traffic_signal": "Traffic signal",
    "sidewalk_curb": "Sidewalk / curb",
    "water_main_hydrant": "Water main / hydrant",
    "sewer_drainage": "Sewer / drainage",
    "tree_hazard": "Tree hazard",
    "other": "Other",
}
# Which city department owns repairs for each category (used for routing accuracy).
CATEGORY_DEPARTMENT: dict[str, str] = {
    "pothole_road": "DOT",
    "street_light": "DOT",
    "traffic_signal": "DOT",
    "sidewalk_curb": "DOT",
    "water_main_hydrant": "DEP",
    "sewer_drainage": "DEP",
    "tree_hazard": "DPR",
    "other": "DOT",
}

PriorityLevel = Literal["P1", "P2", "P3", "P4"]
LEVEL_ORDER: dict[str, int] = {"P1": 1, "P2": 2, "P3": 3, "P4": 4}
LEVEL_TARGET_HOURS: dict[str, int] = {"P1": 4, "P2": 24, "P3": 72, "P4": 336}

Outcome = Literal["repaired", "duplicate", "not_found", "referred", "other", "open"]


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def level_for_score(score: float) -> PriorityLevel:
    if score >= 80:
        return "P1"
    if score >= 60:
        return "P2"
    if score >= 35:
        return "P3"
    return "P4"


def level_floor_score(level: str) -> float:
    return {"P1": 80.0, "P2": 60.0, "P3": 35.0, "P4": 0.0}[level]


class GroundTruth(BaseModel):
    """What the city actually did. Never shown to agents; used only for evaluation."""

    agency: str | None = None
    status: str | None = None
    resolution: str | None = None
    outcome: Outcome = "open"
    closed_at: datetime | None = None
    hours_to_close: float | None = None


class Report(BaseModel):
    id: str
    source: str = "open311"
    created_at: datetime
    text: str = ""
    complaint_type: str = ""
    descriptor: str = ""
    address: str = ""
    borough: str = ""
    lat: float | None = None
    lon: float | None = None
    truth: GroundTruth | None = Field(default=None, exclude=False)

    @field_validator("text", "complaint_type", "descriptor", "address", "borough", mode="before")
    @classmethod
    def _none_to_empty(cls, v: Any) -> str:
        return "" if v is None else str(v).strip()

    def public(self) -> dict[str, Any]:
        """Representation safe to show to agents (no ground truth)."""
        return self.model_dump(mode="json", exclude={"truth"})


class IntakeResult(BaseModel):
    report_id: str
    valid: bool = True
    reject_reason: str | None = None
    category: Category = "other"
    hazards: list[str] = Field(default_factory=list)
    severity: int = Field(default=2, ge=1, le=5)
    summary: str = ""
    confidence: float = Field(default=0.7, ge=0, le=1)
    injection_suspected: bool = False
    served_by: str = "rules"


class Incident(BaseModel):
    id: str
    category: Category
    lat: float
    lon: float
    address: str = ""
    borough: str = ""
    report_ids: list[str]
    report_count: int = 1
    first_seen: datetime
    last_seen: datetime
    hazards: list[str] = Field(default_factory=list)
    severity: int = 2
    summary: str = ""
    spread_m: float = 0.0
    merged_into_existing: bool = False

    @model_validator(mode="after")
    def _count(self) -> Incident:
        self.report_count = len(self.report_ids)
        return self


class ToolCall(BaseModel):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    ok: bool = True
    summary: str = ""
    ms: float = 0.0
    via: str = "mcp"


class CriticalSite(BaseModel):
    name: str
    kind: str
    distance_m: float


class SimilarCase(BaseModel):
    summary: str
    category: str
    level: str | None = None
    outcome: str | None = None
    similarity: float


class Context(BaseModel):
    incident_id: str
    weather: dict[str, Any] | None = None
    critical_sites: list[CriticalSite] = Field(default_factory=list)
    nearby_open: int = 0
    repeat_requests: int = 0
    similar_cases: list[SimilarCase] = Field(default_factory=list)
    risk_factors: list[str] = Field(default_factory=list)
    notes: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    mode: Literal["react", "plan"] = "plan"
    served_by: str = "rules"


class PriorityAssessment(BaseModel):
    incident_id: str
    score: float = Field(ge=0, le=100)
    level: PriorityLevel
    rationale: str
    factors: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.7, ge=0, le=1)
    revision: int = 0
    served_by: str = "rules"

    @model_validator(mode="after")
    def _consistent(self) -> PriorityAssessment:
        # A level must agree with its score band; the score is the source of truth.
        self.level = level_for_score(self.score)
        return self


class Crew(BaseModel):
    id: str
    name: str
    department: str
    skills: list[Category]
    depot: str
    lat: float
    lon: float
    capacity: int = 4
    speed_kmh: float = 22.0


class WorkOrder(BaseModel):
    id: str
    run_id: str
    incident_id: str
    category: Category
    department: str
    crew_id: str | None = None
    crew_name: str | None = None
    level: PriorityLevel
    score: float
    eta_minutes: float | None = None
    distance_km: float | None = None
    lat: float
    lon: float
    address: str = ""
    report_ids: list[str] = Field(default_factory=list)
    instructions: str = ""
    rationale: str = ""
    status: Literal[
        "proposed", "pending_approval", "approved", "rejected", "dispatched", "queued", "completed"
    ] = "proposed"
    requires_approval: bool = False
    approval_reason: str | None = None
    reviewer: str | None = None
    review_note: str | None = None
    critic_notes: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utcnow)
    dispatched_at: datetime | None = None
    served_by: str = "rules"


class CriticIssue(BaseModel):
    target: Literal["prioritizer", "dispatcher"]
    incident_id: str | None = None
    rule: str
    message: str
    suggestion: str = ""
    min_level: PriorityLevel | None = None
    blocking: bool = True


class CriticVerdict(BaseModel):
    round: int
    approved: bool
    issues: list[CriticIssue] = Field(default_factory=list)
    summary: str = ""
    served_by: str = "rules"


class ApprovalDecision(BaseModel):
    work_order_id: str
    decision: Literal["approve", "reject", "override"]
    level: PriorityLevel | None = None
    note: str | None = None
    reviewer: str = "dispatcher-on-duty"


EventKind = Literal[
    "run_started",
    "reports_ingested",
    "intake_done",
    "intake_flagged",
    "incidents_formed",
    "tool_call",
    "context_ready",
    "priorities_set",
    "dispatch_planned",
    "critique",
    "revision",
    "approval_required",
    "approval_resolved",
    "work_orders_committed",
    "run_completed",
    "crew_update",
    "error",
]


class AgentEvent(BaseModel):
    id: str = Field(default_factory=lambda: new_id("ev"))
    ts: datetime = Field(default_factory=utcnow)
    run_id: str
    agent: str
    kind: EventKind
    message: str
    incident_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)


def event(run_id: str, agent: str, kind: EventKind, message: str, **kw: Any) -> dict[str, Any]:
    """Build a JSON-ready event dict (graph state must stay serialisable)."""
    incident_id = kw.pop("incident_id", None)
    return AgentEvent(
        run_id=run_id, agent=agent, kind=kind, message=message, incident_id=incident_id, data=kw
    ).model_dump(mode="json")
