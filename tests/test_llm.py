from __future__ import annotations

import json

import pytest
from conftest import FailingProvider, FakeProvider
from pydantic import BaseModel

from urbanrelay.config import Settings
from urbanrelay.llm.base import LLMError, LLMUnavailable, extract_json, inline_schema, strip_reasoning
from urbanrelay.llm.gemini import GeminiProvider
from urbanrelay.llm.groq import GroqProvider
from urbanrelay.llm.router import LLMRouter, build_router


class Item(BaseModel):
    name: str
    score: float


class Wrapper(BaseModel):
    items: list[Item]
    title: str = ""


class FakeResp:
    def __init__(self, status: int, payload):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload) if not isinstance(payload, str) else payload

    def json(self):
        if isinstance(self._payload, str):
            raise ValueError("not json")
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.sent = []

    def post(self, url, headers=None, data=None, timeout=None):
        self.sent.append({"url": url, "headers": headers, "body": json.loads(data)})
        return self.responses.pop(0)


def test_extract_json_variants():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('<think>hmm {"x":0}</think>\n```json\n{"a": 2}\n```') == {"a": 2}
    assert extract_json('Sure! Here it is: {"a": 3} hope that helps') == {"a": 3}
    assert extract_json("[1, 2]") == [1, 2]
    with pytest.raises(LLMError):
        extract_json("no json here")
    assert strip_reasoning("<THINK>x</THINK>ok") == "ok"


def test_inline_schema_resolves_refs_and_keeps_title_property():
    schema = inline_schema(Wrapper.model_json_schema())
    assert "$defs" not in schema and "$ref" not in json.dumps(schema)
    assert "title" in schema["properties"]  # a property literally named "title" survives
    assert schema["properties"]["items"]["items"]["properties"]["score"]["type"] == "number"


def test_router_falls_back_and_records_stats():
    primary = FailingProvider("gemini")
    backup = FakeProvider("groq", [{"items": [{"name": "a", "score": 1}]}])
    router = LLMRouter([primary, backup])
    out, served = router.structured("sys", "prompt", Wrapper)
    assert served == "groq" and out.items[0].name == "a"
    snap = router.snapshot()
    assert snap["gemini"]["failures"] == 1 and snap["groq"]["calls"] == 1


def test_router_repairs_invalid_json_once():
    p = FakeProvider("m", ['{"items": [{"name": "a"}]}', '{"items": [{"name": "a", "score": 2}]}'])
    out, _ = LLMRouter([p]).structured("sys", "prompt", Wrapper)
    assert out.items[0].score == 2
    assert "invalid" in p.calls[1]["messages"][-1]["content"]


def test_router_circuit_breaker_skips_failing_provider():
    clock = [1000.0]
    primary = FailingProvider("gemini")
    backup = FakeProvider("groq", lambda *a: '{"items": []}')
    router = LLMRouter([primary, backup], breaker_threshold=2, breaker_cooldown_s=30, clock=lambda: clock[0])
    for _ in range(4):
        router.structured("s", "p", Wrapper)
    assert len(primary.calls) == 2  # skipped once the circuit opened
    clock[0] += 31
    router.structured("s", "p", Wrapper)
    assert len(primary.calls) == 3


def test_router_without_providers_is_unavailable():
    router = LLMRouter([])
    assert not router.available
    with pytest.raises(LLMUnavailable):
        router.structured("s", "p", Wrapper)


def test_build_router_respects_keys():
    assert build_router(Settings()).names == []
    names = build_router(Settings(gemini_api_key="g", groq_api_key="q")).names
    assert names == ["gemini:gemini-3.8-flash", "groq:qwen/qwen3.8-27b"]


def test_gemini_structured_request_and_parse():
    reply = {"candidates": [{"content": {"role": "model", "parts": [{"text": '{"items": []}'}]}}]}
    session = FakeSession([FakeResp(200, reply)])
    g = GeminiProvider("key", session=session)
    resp = g.complete("sys", [{"role": "user", "content": "hi"}], json_schema={"type": "object"})
    body = session.sent[0]["body"]
    assert session.sent[0]["headers"]["x-goog-api-key"] == "key"
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "low"
    assert "temperature" not in body["generationConfig"]
    assert resp.text == '{"items": []}'


def test_gemini_function_calling_round_trip_keeps_thought_signature():
    call_part = {
        "functionCall": {"name": "get_weather", "args": {"lat": 1}, "id": "fc1"},
        "thoughtSignature": "sig",
    }
    reply = {
        "candidates": [
            {"content": {"role": "model", "parts": [{"text": "thinking", "thought": True}, call_part]}}
        ]
    }
    session = FakeSession([FakeResp(200, reply)])
    g = GeminiProvider("key", session=session)
    tools = [{"name": "get_weather", "description": "w", "parameters": {"type": "object"}}]
    resp = g.complete("sys", [{"role": "user", "content": "go"}], tools=tools)
    assert resp.tool_calls[0].name == "get_weather" and resp.tool_calls[0].id == "fc1"
    assert resp.text == ""  # thought parts are not surfaced
    msgs = [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "fc1", "name": "get_weather", "args": {}}],
            "raw": resp.raw,
        },
        {"role": "tool", "tool_call_id": "fc1", "name": "get_weather", "content": "{}"},
        {"role": "tool", "tool_call_id": "fc2", "name": "x", "content": "{}"},
    ]
    contents = GeminiProvider._contents(msgs)
    assert contents[1]["parts"][1]["thoughtSignature"] == "sig"
    assert len(contents) == 3 and len(contents[2]["parts"]) == 2  # parallel responses share one turn
    assert contents[2]["parts"][0]["functionResponse"]["id"] == "fc1"


@pytest.mark.parametrize(
    "resp",
    [
        FakeResp(429, {"error": "quota"}),
        FakeResp(200, {"candidates": []}),
        FakeResp(200, "<html>"),
        FakeResp(200, {"candidates": [{"content": {"parts": []}, "finishReason": "SAFETY"}]}),
    ],
)
def test_gemini_errors_raise_llm_error(resp):
    with pytest.raises(LLMError):
        GeminiProvider("k", session=FakeSession([resp])).complete("s", [{"role": "user", "content": "x"}])


def test_groq_request_shapes_and_reasoning_strip():
    reply = {"choices": [{"message": {"content": '<think>long</think>{"items": []}'}}]}
    session = FakeSession([FakeResp(200, reply)])
    q = GroqProvider("k", session=session)
    resp = q.complete("sys", [{"role": "user", "content": "x"}], json_schema={"type": "object"})
    body = session.sent[0]["body"]
    assert body["response_format"] == {"type": "json_object"}
    assert "JSON Schema" in body["messages"][0]["content"]
    assert resp.text == '{"items": []}'


def test_groq_tool_calls_parsed_and_bad_arguments_tolerated():
    reply = {
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [
                        {"id": "t1", "function": {"name": "get_weather", "arguments": '{"lat": 1}'}},
                        {"id": "t2", "function": {"name": "x", "arguments": "{broken"}},
                    ],
                }
            }
        ]
    }
    q = GroqProvider("k", session=FakeSession([FakeResp(200, reply)]))
    resp = q.complete("s", [{"role": "user", "content": "x"}], tools=[{"name": "get_weather"}])
    assert [c.name for c in resp.tool_calls] == ["get_weather", "x"]
    assert resp.tool_calls[1].args == {}
    msgs = GroqProvider._messages(
        "s",
        [
            {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "name": "a", "args": {"k": 1}}]},
            {"role": "tool", "tool_call_id": "t1", "name": "a", "content": "ok"},
        ],
        None,
    )
    assert msgs[1]["tool_calls"][0]["function"]["arguments"] == '{"k": 1}'
    assert msgs[2] == {"role": "tool", "tool_call_id": "t1", "content": "ok"}


def test_providers_require_keys():
    with pytest.raises(ValueError):
        GeminiProvider("")
    with pytest.raises(ValueError):
        GroqProvider("")


def test_router_waits_and_retries_once_when_rate_limited():
    waits: list[float] = []
    p = FakeProvider(
        "groq",
        [LLMError("groq HTTP 429: Rate limit reached. Please try again in 12.5s."), '{"items": []}'],
    )
    router = LLMRouter([p], sleep=waits.append)
    out, served = router.structured("s", "p", Wrapper)
    assert served == "groq" and out.items == []
    assert waits and 13 <= waits[0] <= 14
    assert router.snapshot()["groq"]["failures"] == 0


def test_gemini_replays_other_providers_tool_calls_as_text():
    messages = [
        {"role": "user", "content": "Incident"},
        {"role": "assistant", "content": "", "raw": None,
         "tool_calls": [{"id": "call_1", "name": "get_weather", "args": {"lat": 1}}]},
        {"role": "tool", "tool_call_id": "call_1", "name": "get_weather", "content": "{\"rain\": 0}"},
    ]
    contents = GeminiProvider._contents(messages)
    parts = [part for c in contents for part in c["parts"]]
    assert all("functionCall" not in part and "functionResponse" not in part for part in parts)
    assert "get_weather" in contents[1]["parts"][0]["text"]
    assert contents[2]["role"] == "user" and "rain" in contents[2]["parts"][0]["text"]
