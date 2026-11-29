"""Telegram / webhook alerts. Both optional. Same alert key is sent at most once per 5 minutes."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque

import httpx

log = logging.getLogger("alerts")


class Alerter:
    def __init__(self, settings, cooldown: float = 300.0):
        self.s = settings
        self.cooldown = cooldown
        self._last: dict[str, float] = {}
        self.recent: deque[dict] = deque(maxlen=100)

    def alert(self, key: str, message: str, level: str = "error") -> None:
        """Fire-and-forget. Safe from any thread that has a running loop or none."""
        now = time.time()
        self.recent.appendleft({"ts": int(now * 1000), "key": key, "level": level, "message": message})
        if now - self._last.get(key, 0) < self.cooldown:
            return
        self._last[key] = now
        log.warning("ALERT %s: %s", key, message)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self._send(f"[{self.s.env}] {message}"))

    async def _send(self, text: str) -> None:
        async with httpx.AsyncClient(timeout=10) as c:
            if self.s.telegram_bot_token and self.s.telegram_chat_id:
                try:
                    await c.post(f"https://api.telegram.org/bot{self.s.telegram_bot_token}/sendMessage",
                                 json={"chat_id": self.s.telegram_chat_id, "text": text})
                except httpx.HTTPError as e:
                    log.error("telegram alert failed: %s", type(e).__name__)
            if self.s.alert_webhook_url:
                try:
                    await c.post(self.s.alert_webhook_url, json={"text": text})
                except httpx.HTTPError as e:
                    log.error("webhook alert failed: %s", type(e).__name__)
