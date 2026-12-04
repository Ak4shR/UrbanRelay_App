"""Groq provider (OpenAI-compatible Chat Completions), used as the fallback model host."""

from __future__ import annotations

import json
from typing import Any

import requests

from urbanrelay.llm.base import LLMError, LLMResponse, ToolRequest, strip_reasoning
from urbanrelay.tracing import traceable

API = "https://api.groq.com/openai/v1/chat/completions"


class GroqProvider:
    def __init__(
        self,
        api_key: str,
        model: str = "qwen/qwen3.8-27b",
        timeout: float = 45.0,
        session: requests.Session | None = None,
    ):
        if not api_key:
            raise ValueError("Groq API key is required")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.session = session or requests.Session()
        self.name = f"groq:{model}"

    @staticmethod
    def _messages(system: str, messages: list[dict[str, Any]], json_schema: dict[str, Any] | None):
        sys_text = system
        if json_schema is not None:
            sys_text += (
                "\n\nRespond with a single JSON object only (no prose, no code fences) that validates "
                f"against this JSON Schema:\n{json.dumps(json_schema)}"
            )
        out: list[dict[str, Any]] = [{"role": "system", "content": sys_text}]
        for msg in messages:
            role = msg["role"]
            if role == "user":
                out.append({"role": "user", "content": msg.get("content") or ""})
            elif role == "assistant":
                entry: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
                if msg.get("tool_calls"):
                    entry["tool_calls"] = [
                        {
                            "id": c["id"],
                            "type": "function",
                            "function": {"name": c["name"], "arguments": json.dumps(c.get("args", {}))},
                        }
                        for c in msg["tool_calls"]
                    ]
                out.append(entry)
            elif role == "tool":
                out.append(
                    {"role": "tool", "tool_call_id": msg["tool_call_id"], "content": msg.get("content", "")}
                )
        return out

    @traceable(name="groq.chat_completions", run_type="llm")
    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        *,
        json_schema: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": self._messages(system, messages, json_schema if not tools else None),
            "temperature": 0.2,
        }
        if json_schema is not None and not tools:
            body["response_format"] = {"type": "json_object"}
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t.get("description", ""),
                        "parameters": t.get("parameters") or {"type": "object", "properties": {}},
                    },
                }
                for t in tools
            ]
            body["tool_choice"] = "auto"
        try:
            resp = self.session.post(
                API,
                headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                data=json.dumps(body),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise LLMError(f"groq request failed: {exc}") from exc
        if resp.status_code != 200:
            raise LLMError(f"groq HTTP {resp.status_code}: {resp.text[:800]}")
        try:
            message = resp.json()["choices"][0]["message"]
        except (ValueError, KeyError, IndexError) as exc:
            raise LLMError(f"groq returned no choice: {resp.text[:800]}") from exc
        calls: list[ToolRequest] = []
        for tc in message.get("tool_calls") or []:
            fn = tc.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append(ToolRequest(id=tc.get("id", ""), name=fn.get("name", ""), args=args))
        text = strip_reasoning(message.get("content") or "")
        if not text and not calls:
            raise LLMError("groq returned an empty reply")
        return LLMResponse(text=text, tool_calls=calls, raw=None, provider=self.name)
