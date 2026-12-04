"""Gemini provider over the REST ``generateContent`` API (no SDK needed).

Handles structured JSON output and function calling. Gemini 3 models return a
``thoughtSignature`` with function calls that must be echoed back on the next turn, so the raw
model content is preserved on assistant messages and replayed verbatim.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import requests

from urbanrelay.llm.base import LLMError, LLMResponse, ToolRequest
from urbanrelay.tracing import traceable

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiProvider:
    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.8-flash",
        thinking_level: str = "low",
        timeout: float = 45.0,
        session: requests.Session | None = None,
    ):
        if not api_key:
            raise ValueError("Gemini API key is required")
        self.api_key = api_key
        self.model = model
        self.thinking_level = thinking_level
        self.timeout = timeout
        self.session = session or requests.Session()
        self.name = f"gemini:{model}"

    @staticmethod
    def _contents(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = []
        # Tool calls made by another provider carry no thoughtSignature, which Gemini 3 rejects.
        # Replay those turns (and their tool results) as plain text instead of function parts.
        foreign_calls: set[str] = set()
        for msg in messages:
            role = msg["role"]
            raw = msg.get("raw")
            if role == "assistant" and msg.get("tool_calls") and not (
                isinstance(raw, dict) and raw.get("_provider") == "gemini"
            ):
                lines = [msg["content"]] if msg.get("content") else []
                for call in msg["tool_calls"]:
                    foreign_calls.add(str(call.get("id")))
                    lines.append(f"[called tool {call['name']} with {json.dumps(call.get('args', {}))}]")
                contents.append({"role": "model", "parts": [{"text": "\n".join(lines)}]})
                continue
            if role == "tool" and str(msg.get("tool_call_id")) in foreign_calls:
                text = f"[result of {msg['name']}]: {msg.get('content', '')}"
                if contents and contents[-1]["role"] == "user" and "text" in contents[-1]["parts"][0]:
                    contents[-1]["parts"].append({"text": text})
                else:
                    contents.append({"role": "user", "parts": [{"text": text}]})
                continue
            if role == "user":
                contents.append({"role": "user", "parts": [{"text": msg.get("content") or " "}]})
            elif role == "assistant":
                raw = msg.get("raw")
                if isinstance(raw, dict) and raw.get("_provider") == "gemini":
                    contents.append(raw["content"])
                    continue
                parts: list[dict[str, Any]] = []
                if msg.get("content"):
                    parts.append({"text": msg["content"]})
                for call in msg.get("tool_calls") or []:
                    parts.append({"functionCall": {"name": call["name"], "args": call.get("args", {})}})
                contents.append({"role": "model", "parts": parts or [{"text": " "}]})
            elif role == "tool":
                response_part: dict[str, Any] = {
                    "functionResponse": {"name": msg["name"], "response": {"result": msg.get("content", "")}}
                }
                if msg.get("tool_call_id") and not str(msg["tool_call_id"]).startswith("local-"):
                    response_part["functionResponse"]["id"] = msg["tool_call_id"]
                # Parallel function responses must share a single user turn.
                if (
                    contents
                    and contents[-1]["role"] == "user"
                    and "functionResponse" in contents[-1]["parts"][0]
                ):
                    contents[-1]["parts"].append(response_part)
                else:
                    contents.append({"role": "user", "parts": [response_part]})
        return contents

    @traceable(name="gemini.generate_content", run_type="llm")
    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        *,
        json_schema: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": self._contents(messages),
            "generationConfig": {"thinkingConfig": {"thinkingLevel": self.thinking_level}},
        }
        if json_schema is not None and not tools:
            body["generationConfig"]["responseMimeType"] = "application/json"
            body["generationConfig"]["responseJsonSchema"] = json_schema
        if tools:
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": t["name"],
                            "description": t.get("description", ""),
                            "parametersJsonSchema": t.get("parameters")
                            or {"type": "object", "properties": {}},
                        }
                        for t in tools
                    ]
                }
            ]
        try:
            resp = self.session.post(
                API.format(model=self.model),
                headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
                data=json.dumps(body),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise LLMError(f"gemini request failed: {exc}") from exc
        if resp.status_code != 200:
            raise LLMError(f"gemini HTTP {resp.status_code}: {resp.text[:800]}")
        try:
            data = resp.json()
            candidate = data["candidates"][0]
            content = candidate.get("content") or {"role": "model", "parts": []}
        except (ValueError, KeyError, IndexError) as exc:
            raise LLMError(f"gemini returned no candidate: {str(resp.text)[:300]}") from exc

        texts: list[str] = []
        calls: list[ToolRequest] = []
        for part in content.get("parts", []):
            if part.get("thought"):
                continue
            if "text" in part:
                texts.append(part["text"])
            if "functionCall" in part:
                fc = part["functionCall"]
                calls.append(
                    ToolRequest(
                        id=fc.get("id") or f"local-{uuid.uuid4().hex[:8]}",
                        name=fc["name"],
                        args=dict(fc.get("args") or {}),
                    )
                )
        if not texts and not calls:
            reason = candidate.get("finishReason", "unknown")
            raise LLMError(f"gemini returned an empty reply (finishReason={reason})")
        content.setdefault("role", "model")
        return LLMResponse(
            text="".join(texts).strip(),
            tool_calls=calls,
            raw={"_provider": "gemini", "content": content},
            provider=self.name,
        )
