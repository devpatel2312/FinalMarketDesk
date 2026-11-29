"""Shared feed plumbing: generation switching for overlap reconnects, gap tracking, timestamps."""
from __future__ import annotations

import time


def now_ms() -> int:
    return int(time.time() * 1000)


def to_ms(ts) -> int:
    """Normalise s / ms / us / ns epoch timestamps to ms."""
    if not ts:
        return now_ms()
    ts = int(ts)
    if ts > 10**17:
        return ts // 1_000_000
    if ts > 10**14:
        return ts // 1_000
    if ts > 10**11:
        return ts
    return ts * 1000


class GenerationGate:
    """Overlap reconnect: a new session (generation) is opened while the old one keeps
    delivering. Events from the new generation are dropped until it is confirmed (first data
    seen on every shard); then it becomes active and the old one is closed. Exactly one
    generation's events pass at any time, so the overlap produces no duplicate rows."""

    def __init__(self):
        self.active: int | None = None
        self.pending: int | None = None
        self._seen: dict[int, set[str]] = {}
        self._need: dict[int, set[str]] = {}

    def open(self, gen: int, shards: set[str]) -> None:
        self._need[gen], self._seen[gen] = set(shards), set()
        if self.active is None:
            self.active = gen
        else:
            self.pending = gen

    def saw(self, gen: int, shard: str) -> bool:
        """Record data from (gen, shard). Returns True if the event should pass."""
        if gen == self.active:
            return True
        if gen == self.pending:
            self._seen[gen].add(shard)
            return False
        return False

    def ready(self, gen: int) -> bool:
        return gen in self._need and self._need[gen] <= self._seen.get(gen, set())

    def promote(self) -> int | None:
        """Make the pending generation active; returns the old one (to be closed)."""
        old, self.active, self.pending = self.active, self.pending, None
        self._need.pop(old, None)
        self._seen.pop(old, None)
        return old


class GapTracker:
    """Opens a gap when a shard goes silent, closes it when data resumes."""

    def __init__(self, env: str, source: str):
        self.env, self.source = env, source
        self.open_gaps: dict[str, dict] = {}
        self.closed: list[dict] = []

    def open(self, shard: str, start_ms: int, reason: str) -> bool:
        if shard in self.open_gaps:
            return False
        self.open_gaps[shard] = {"env": self.env, "source": self.source, "shard": shard, "start": start_ms,
                                 "end": None, "reason": reason, "backfilled": 0}
        return True

    def close(self, shard: str, end_ms: int) -> dict | None:
        g = self.open_gaps.pop(shard, None)
        if g:
            g["end"] = end_ms
            self.closed.append(g)
        return g

    def drain(self) -> list[dict]:
        c, self.closed = self.closed, []
        return c

    def outage_ms(self, now: int) -> int:
        return max((now - g["start"] for g in self.open_gaps.values()), default=0)
