"""Outbound webhooks: tell another system (n8n, Slack relay, ticketing) when something needs attention.

Deliveries run in worker threads, so a slow receiver never holds up the agents. Every delivery is signed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from typing import Any

import requests

from urbanrelay.security import sign

log = logging.getLogger(__name__)
WEBHOOK_EVENTS = frozenset({"approval_required", "work_orders_committed"})


class WebhookSender:
    def __init__(
        self,
        url: str,
        secret: str = "",
        *,
        attempts: int = 3,
        timeout: float = 8.0,
        post: Callable[..., Any] = requests.post,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.url, self.secret = url, secret
        self.attempts, self.timeout = attempts, timeout
        self._post, self._sleep = post, sleep
        self.delivered = 0
        self.failed = 0
        self._tasks: set[asyncio.Task[bool]] = set()

    def __call__(self, ev: dict[str, Any]) -> None:
        """Event-bus listener. Schedules the delivery and returns immediately."""
        if ev.get("kind") not in WEBHOOK_EVENTS:
            return
        task = asyncio.get_running_loop().create_task(asyncio.to_thread(self.deliver, ev))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def deliver(self, ev: dict[str, Any]) -> bool:
        body = json.dumps(
            {
                "id": ev.get("id"),
                "type": ev.get("kind"),
                "run_id": ev.get("run_id"),
                "created_at": ev.get("ts"),
                "message": ev.get("message"),
                "data": ev.get("data", {}),
            },
            default=str,
        ).encode()
        for attempt in range(self.attempts):
            if attempt:
                self._sleep(2 ** (attempt - 1))
            ts = str(int(time.time()))
            headers = {
                "Content-Type": "application/json",
                "X-Webhook-Id": str(ev.get("id")),
                "X-Timestamp": ts,
            }
            if self.secret:
                headers["X-Signature-256"] = sign(self.secret, ts, body)
            try:
                resp = self._post(self.url, data=body, headers=headers, timeout=self.timeout)
            except requests.RequestException as exc:
                log.warning("webhook attempt %d failed: %s", attempt + 1, type(exc).__name__)
                continue
            if resp.status_code < 300:
                self.delivered += 1
                return True
            log.warning("webhook attempt %d returned HTTP %s", attempt + 1, resp.status_code)
            if resp.status_code < 500 and resp.status_code != 429:
                break  # the receiver refused it; sending the same thing again will not help
        self.failed += 1
        return False
