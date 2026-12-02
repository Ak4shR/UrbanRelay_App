"""Primary/fallback LLM routing with validation-repair and a simple circuit breaker."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from urbanrelay.config import Settings
from urbanrelay.llm.base import LLMError, LLMResponse, LLMUnavailable, Provider, extract_json, schema_for

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


@dataclass
class ProviderStats:
    calls: int = 0
    failures: int = 0
    consecutive_failures: int = 0
    total_ms: float = 0.0
    open_until: float = 0.0
    last_error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "failures": self.failures,
            "avg_ms": round(self.total_ms / self.calls, 1) if self.calls else None,
            "circuit_open": self.open_until > time.time(),
            "last_error": self.last_error,
        }


@dataclass
class LLMRouter:
    """Tries providers in order. A provider that fails 3 times in a row is skipped for a cool-down."""

    providers: list[Provider] = field(default_factory=list)
    breaker_threshold: int = 3
    breaker_cooldown_s: float = 60.0
    clock: Callable[[], float] = time.time
    stats: dict[str, ProviderStats] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        for p in self.providers:
            self.stats.setdefault(p.name, ProviderStats())

    @property
    def available(self) -> bool:
        return bool(self.providers)

    @property
    def names(self) -> list[str]:
        return [p.name for p in self.providers]

    def _call(self, fn: Callable[[Provider], Any]) -> tuple[Any, str]:
        if not self.providers:
            raise LLMUnavailable("no LLM provider configured")
        errors: list[str] = []
        for provider in self.providers:
            st = self.stats[provider.name]
            if st.open_until > self.clock():
                errors.append(f"{provider.name}: circuit open")
                continue
            start = self.clock()
            try:
                result = fn(provider)
            except (LLMError, ValidationError, ValueError, KeyError, TypeError) as exc:
                with self._lock:
                    st.calls += 1
                    st.failures += 1
                    st.consecutive_failures += 1
                    st.last_error = str(exc)[:300]
                    if st.consecutive_failures >= self.breaker_threshold:
                        st.open_until = self.clock() + self.breaker_cooldown_s
                errors.append(f"{provider.name}: {exc}")
                log.warning("LLM provider %s failed: %s", provider.name, exc)
                continue
            with self._lock:
                st.calls += 1
                st.consecutive_failures = 0
                st.total_ms += (self.clock() - start) * 1000
            return result, provider.name
        raise LLMUnavailable("; ".join(errors) or "all providers failed")

    def structured(self, system: str, prompt: str, schema: type[T]) -> tuple[T, str]:
        """Ask for JSON matching ``schema``; one repair round-trip on invalid output, per provider."""
        json_schema = schema_for(schema)

        def run(provider: Provider) -> T:
            messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
            resp = provider.complete(system, messages, json_schema=json_schema)
            try:
                return schema.model_validate(extract_json(resp.text))
            except (LLMError, ValidationError) as first:
                messages += [
                    {"role": "assistant", "content": resp.text},
                    {
                        "role": "user",
                        "content": f"That output was invalid: {str(first)[:600]}. "
                        "Return corrected JSON only, matching the schema exactly.",
                    },
                ]
                retry = provider.complete(system, messages, json_schema=json_schema)
                return schema.model_validate(extract_json(retry.text))

        return self._call(run)

    def chat(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> LLMResponse:
        resp, _ = self._call(lambda p: p.complete(system, messages, tools=tools))
        return resp

    def snapshot(self) -> dict[str, Any]:
        return {name: st.as_dict() for name, st in self.stats.items()}


def build_router(settings: Settings) -> LLMRouter:
    providers: list[Provider] = []
    if settings.gemini_api_key:
        from urbanrelay.llm.gemini import GeminiProvider

        providers.append(
            GeminiProvider(
                settings.gemini_api_key,
                settings.gemini_model,
                settings.gemini_thinking_level,
                settings.llm_timeout_s,
            )
        )
    if settings.groq_api_key:
        from urbanrelay.llm.groq import GroqProvider

        providers.append(GroqProvider(settings.groq_api_key, settings.groq_model, settings.llm_timeout_s))
    return LLMRouter(providers=providers)
