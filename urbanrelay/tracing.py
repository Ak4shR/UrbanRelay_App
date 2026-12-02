"""LangSmith tracing that degrades to a no-op when langsmith is not installed or not configured.

Set ``LANGSMITH_TRACING=true`` and ``LANGSMITH_API_KEY`` to send traces. LangGraph runs are traced
automatically; ``traceable`` adds spans for each agent and each raw LLM provider call.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])

try:  # pragma: no cover - exercised only when langsmith is installed
    from langsmith import traceable as _traceable

    def traceable(*, name: str, run_type: str = "chain") -> Callable[[F], F]:
        return _traceable(name=name, run_type=run_type)  # type: ignore[return-value]

except Exception:  # pragma: no cover

    def traceable(*, name: str, run_type: str = "chain") -> Callable[[F], F]:
        def deco(fn: F) -> F:
            return fn

        return deco
