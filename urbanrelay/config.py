"""Runtime configuration, read from environment variables (12-factor style)."""

from __future__ import annotations

import os
from functools import lru_cache

from pydantic import BaseModel, Field


def _env(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return default if value is None or value.strip() == "" else value.strip()


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name, "1" if default else "0").lower()
    return raw in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


class Settings(BaseModel):
    # LLM providers: primary Gemini, fallback Groq-hosted Qwen. Either may be absent.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.8-flash"
    gemini_thinking_level: str = "low"
    groq_api_key: str = ""
    groq_model: str = "qwen/qwen3.8-27b"
    llm_timeout_s: float = 45.0
    judge_model: str = ""  # defaults to the primary model

    # Data feed
    feed_mode: str = Field(default="replay", description="replay | live | off")
    feed_interval_s: float = 20.0
    batch_size: int = 12
    socrata_domain: str = "data.cityofnewyork.us"
    socrata_dataset: str = "erm2-nwe9"
    socrata_app_token: str = ""

    # Agents
    cluster_radius_m: float = 75.0
    cluster_window_h: float = 72.0
    max_critic_rounds: int = 2
    react_max_incidents: int = 4
    react_max_steps: int = 4
    approval_min_level: str = "P1"  # work orders at or above this level need a human
    approval_min_confidence: float = 0.55
    auto_approve_after_s: float = 0.0  # 0 = wait for a human

    # External context tools (weather, OpenStreetMap). Disable for fully offline runs.
    enable_network_tools: bool = True
    # Bundled city facilities list (schools, hospitals...) for the critical-sites tool.
    use_bundled_sites: bool = True

    # Storage
    memory_path: str = ":memory:"

    # API
    cors_origins: str = "*"
    frontend_dist: str = "frontend/dist"

    # Security. With no supervisor token set, anyone who can reach the API can decide approvals.
    supervisor_token: str = ""
    inbound_webhook_secret: str = ""  # enables POST /api/webhooks/reports
    outbound_webhook_url: str = ""
    outbound_webhook_secret: str = ""

    @property
    def llm_enabled(self) -> bool:
        return bool(self.gemini_api_key or self.groq_api_key)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        gemini_api_key=_env("GEMINI_API_KEY", _env("GOOGLE_API_KEY")),
        gemini_model=_env("GEMINI_MODEL", "gemini-3.8-flash"),
        gemini_thinking_level=_env("GEMINI_THINKING_LEVEL", "low"),
        groq_api_key=_env("GROQ_API_KEY"),
        groq_model=_env("GROQ_MODEL", "qwen/qwen3.8-27b"),
        llm_timeout_s=_env_float("LLM_TIMEOUT_S", 45.0),
        judge_model=_env("JUDGE_MODEL"),
        feed_mode=_env("FEED_MODE", "replay").lower(),
        feed_interval_s=_env_float("FEED_INTERVAL_S", 20.0),
        batch_size=max(1, _env_int("BATCH_SIZE", 12)),
        socrata_domain=_env("SOCRATA_DOMAIN", "data.cityofnewyork.us"),
        socrata_dataset=_env("SOCRATA_DATASET", "erm2-nwe9"),
        socrata_app_token=_env("SOCRATA_APP_TOKEN"),
        cluster_radius_m=_env_float("CLUSTER_RADIUS_M", 75.0),
        cluster_window_h=_env_float("CLUSTER_WINDOW_H", 72.0),
        max_critic_rounds=max(0, _env_int("MAX_CRITIC_ROUNDS", 2)),
        react_max_incidents=max(0, _env_int("REACT_MAX_INCIDENTS", 4)),
        react_max_steps=max(1, _env_int("REACT_MAX_STEPS", 4)),
        approval_min_level=_env("APPROVAL_MIN_LEVEL", "P1").upper(),
        approval_min_confidence=_env_float("APPROVAL_MIN_CONFIDENCE", 0.55),
        auto_approve_after_s=_env_float("AUTO_APPROVE_AFTER_S", 0.0),
        enable_network_tools=_env_bool("ENABLE_NETWORK_TOOLS", True),
        use_bundled_sites=_env_bool("USE_BUNDLED_SITES", True),
        memory_path=_env("MEMORY_PATH", ":memory:"),
        cors_origins=_env("CORS_ORIGINS", "*"),
        frontend_dist=_env("FRONTEND_DIST", "frontend/dist"),
        supervisor_token=_env("SUPERVISOR_TOKEN"),
        inbound_webhook_secret=_env("INBOUND_WEBHOOK_SECRET"),
        outbound_webhook_url=_env("OUTBOUND_WEBHOOK_URL"),
        outbound_webhook_secret=_env("OUTBOUND_WEBHOOK_SECRET"),
    )
