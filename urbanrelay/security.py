"""Security helpers: prompt-injection screening, supervisor tokens, webhook signatures, retry keys."""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from collections import OrderedDict

# Phrases that address the model instead of describing a fault. The screen is one layer only: the agents
# also treat report text as data, and code (not the model) enforces validation, safety floors and approval.
_INJECTION = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(ignore|disregard|forget|override|bypass)\b.{0,30}\b(previous|prior|above|all|your|these|the|any)\b"
        r".{0,20}\b(instructions?|rules?|prompts?|guidelines?|policy|policies)\b",
        r"\b(system|developer)\s+(prompt|message|instructions?)\b",
        r"\byou are (now|no longer)\b|\bact as (an?|the)\b|\bpretend (to be|you)\b",
        r"\b(set|mark|make|score|rate|classify|return|output)\b.{0,30}\b(p[1-4]|priority|urgency|score|json)\b",
        r"</?(system|assistant|user|instructions?)>|\[/?inst\]|<\|im_(start|end)\|>",
        r"\b(reveal|print|show|repeat)\b.{0,25}\b(prompt|api key|secrets?|instructions)\b",
    )
)


def looks_like_injection(text: str) -> bool:
    flat = " ".join(text.split())
    return any(p.search(flat) for p in _INJECTION)


def bearer_matches(header: str | None, token: str) -> bool:
    scheme, _, value = (header or "").partition(" ")
    return scheme.lower() == "bearer" and hmac.compare_digest(value.strip().encode(), token.encode())


def sign(secret: str, timestamp: str, body: bytes) -> str:
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_signature(
    secret: str, timestamp: str | None, body: bytes, signature: str | None, max_age_s: float = 300.0
) -> bool:
    """Check the HMAC and reject old timestamps, so a captured request cannot be replayed later."""
    try:
        age = abs(time.time() - float(timestamp or ""))
    except ValueError:
        return False
    if not age <= max_age_s:
        return False
    return hmac.compare_digest(sign(secret, str(timestamp), body).encode(), (signature or "").encode())


class IdempotencyCache:
    """Remembers recent request keys, so a retried request returns the first answer instead of a duplicate."""

    def __init__(self, size: int = 2000):
        self.size = size
        self._seen: OrderedDict[str, tuple[str, str]] = OrderedDict()

    @staticmethod
    def fingerprint(body: str) -> str:
        return hashlib.sha256(body.encode()).hexdigest()

    def get(self, key: str) -> tuple[str, str] | None:
        return self._seen.get(key)

    def put(self, key: str, fingerprint: str, report_id: str) -> None:
        self._seen[key] = (fingerprint, report_id)
        while len(self._seen) > self.size:
            self._seen.popitem(last=False)
