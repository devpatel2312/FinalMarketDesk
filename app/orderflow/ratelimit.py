"""Async rate limiters and backoff used by the sources (Nubra/Binance limits: docs/*_API_NOTES.md)."""
from __future__ import annotations

import asyncio
import random
import time
from collections import deque


class TokenBucket:
    """At most `rate` acquisitions per second on average, bursts up to `burst`."""

    def __init__(self, rate: float, burst: int = 1):
        self.rate, self.burst = rate, burst
        self._tokens = float(burst)
        self._t = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self._tokens = min(self.burst, self._tokens + (now - self._t) * self.rate)
                self._t = now
                if self._tokens >= 1:
                    self._tokens -= 1
                    return
                await asyncio.sleep((1 - self._tokens) / self.rate)


class SlidingWindow:
    """At most `limit` acquisitions in any `window_s` seconds (Nubra history: 60/min)."""

    def __init__(self, limit: int, window_s: float = 60.0):
        self.limit, self.window = limit, window_s
        self._ts: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                while self._ts and now - self._ts[0] >= self.window:
                    self._ts.popleft()
                if len(self._ts) < self.limit:
                    self._ts.append(now)
                    return
                await asyncio.sleep(self.window - (now - self._ts[0]) + 0.01)


class Backoff:
    """Exponential backoff with jitter: initial, 2x, ... capped at max_s; reset() after success."""

    def __init__(self, initial_s: float = 1.0, max_s: float = 30.0):
        self.initial, self.max = initial_s, max_s
        self.attempt = 0

    def next(self) -> float:
        d = min(self.max, self.initial * (2 ** self.attempt))
        self.attempt += 1
        return d * (0.8 + 0.4 * random.random())

    def reset(self) -> None:
        self.attempt = 0
