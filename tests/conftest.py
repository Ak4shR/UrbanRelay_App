from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from urbanrelay.agents.deps import Deps
from urbanrelay.config import Settings
from urbanrelay.data.sources import normalize_records
from urbanrelay.llm.base import LLMError, LLMResponse
from urbanrelay.llm.router import LLMRouter
from urbanrelay.mcp_server import ToolContext
from urbanrelay.memory import VectorMemory
from urbanrelay.models import Report
from urbanrelay.store import Store

FIXTURE = Path(__file__).parent / "fixtures" / "records.json"


@pytest.fixture
def raw_records() -> list[dict[str, Any]]:
    return json.loads(FIXTURE.read_text())["records"]


@pytest.fixture
def reports(raw_records) -> list[Report]:
    return normalize_records(raw_records)


@pytest.fixture
def history(reports) -> list[Report]:
    return [r for r in reports if r.id.startswith("10")]


@pytest.fixture
def batch(reports) -> list[Report]:
    return [r for r in reports if r.id.startswith("20")]


@pytest.fixture
def settings() -> Settings:
    # Deterministic: no network and no bundled facilities list (its data changes with each refresh).
    return Settings(
        enable_network_tools=False,
        use_bundled_sites=False,
        feed_mode="off",
        react_max_incidents=2,
        max_critic_rounds=2,
    )


class FakeProvider:
    """Scripted provider: each call pops the next response (or calls a function of the request)."""

    def __init__(self, name: str, script: list[Any] | Callable[..., Any]):
        self.name = name
        self.script = script
        self.calls: list[dict[str, Any]] = []

    def complete(self, system, messages, *, json_schema=None, tools=None) -> LLMResponse:
        self.calls.append(
            {"system": system, "messages": messages, "json_schema": json_schema, "tools": tools}
        )
        item = (
            self.script(system, messages, json_schema, tools) if callable(self.script) else self.script.pop(0)
        )
        if isinstance(item, Exception):
            raise item
        if isinstance(item, LLMResponse):
            item.provider = item.provider or self.name
            return item
        return LLMResponse(text=item if isinstance(item, str) else json.dumps(item), provider=self.name)


class FailingProvider(FakeProvider):
    def __init__(self, name: str = "broken"):
        super().__init__(name, lambda *a: LLMError("HTTP 503"))


@pytest.fixture
def make_deps(settings):
    def _make(llm: LLMRouter | None = None, with_history: list[Report] | None = None) -> Deps:
        store = Store()
        memory = VectorMemory(":memory:")
        if with_history:
            from urbanrelay.engine import seed_history

            seed_history(store, memory, with_history, None)
        return Deps(settings, llm or LLMRouter([]), store, memory, ToolContext(store=store, memory=memory))

    return _make


@pytest.fixture
def deps(make_deps, history):
    return make_deps(with_history=history)


def dump(reports: list[Report]) -> list[dict[str, Any]]:
    return [r.model_dump(mode="json") for r in reports]
