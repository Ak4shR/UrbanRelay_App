"""Provider-neutral LLM types and helpers."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel


class LLMError(RuntimeError):
    """A provider call failed (network, HTTP, quota, malformed output...)."""


class LLMUnavailable(LLMError):
    """No provider is configured or every provider failed."""


@dataclass
class ToolRequest:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolRequest] = field(default_factory=list)
    raw: Any = None
    provider: str = ""


class Provider(Protocol):
    name: str

    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        *,
        json_schema: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse: ...


_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def strip_reasoning(text: str) -> str:
    return _THINK.sub("", text or "").strip()


def extract_json(text: str) -> Any:
    """Parse JSON from a model reply, tolerating code fences, reasoning tags and surrounding prose."""
    cleaned = strip_reasoning(text)
    candidates = [cleaned]
    candidates += [m.strip() for m in _FENCE.findall(cleaned)]
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = cleaned.find(opener), cleaned.rfind(closer)
        if start != -1 and end > start:
            candidates.append(cleaned[start : end + 1])
    for cand in candidates:
        try:
            return json.loads(cand)
        except (json.JSONDecodeError, TypeError):
            continue
    raise LLMError(f"model reply was not valid JSON: {cleaned[:200]!r}")


def inline_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Resolve local ``$ref``s and drop keywords some providers reject, for structured output."""
    schema = copy.deepcopy(schema)
    defs = schema.pop("$defs", {}) or schema.pop("definitions", {})

    def resolve(node: Any, depth: int = 0) -> Any:
        if depth > 20:
            return {}
        if isinstance(node, dict):
            if "$ref" in node:
                name = str(node["$ref"]).split("/")[-1]
                return resolve(copy.deepcopy(defs.get(name, {})), depth + 1)
            # Drop annotation keywords, but keep *properties* that happen to be called "title"/"default".
            return {
                k: resolve(v, depth + 1)
                for k, v in node.items()
                if not (k in {"title", "default"} and not isinstance(v, dict))
            }
        if isinstance(node, list):
            return [resolve(v, depth + 1) for v in node]
        return node

    return resolve(schema)


def schema_for(model: type[BaseModel]) -> dict[str, Any]:
    return inline_schema(model.model_json_schema())
