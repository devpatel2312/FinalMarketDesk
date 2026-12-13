"""One sliding-window limiter for Nubra's historical API (60 requests / minute), shared by Compare and
the order-flow chart, plus the ISO timestamp format that API expects."""
from __future__ import annotations

import asyncio
import time
from collections import deque
from datetime import datetime, timezone


class RateLimiter:
    """Sliding window: at most `n` acquisitions per `per` seconds."""

    def __init__(self, n: int = 60, per: float = 60.0, clock=time.monotonic):
        self.n, self.per, self.clock = n, per, clock
        self.hits: deque[float] = deque()

    def wait_time(self) -> float:
        now = self.clock()
        while self.hits and now - self.hits[0] >= self.per:
            self.hits.popleft()
        return 0.0 if len(self.hits) < self.n else self.per - (now - self.hits[0])

    async def acquire(self) -> None:
        while (w := self.wait_time()) > 0:
            await asyncio.sleep(w)
        self.hits.append(self.clock())


def iso_utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
