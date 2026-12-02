"""LLM providers: Gemini (primary) and Groq-hosted Qwen (fallback), behind one router."""

from urbanrelay.llm.base import LLMError, LLMResponse, LLMUnavailable, ToolRequest
from urbanrelay.llm.router import LLMRouter, build_router

__all__ = ["LLMError", "LLMResponse", "LLMRouter", "LLMUnavailable", "ToolRequest", "build_router"]
