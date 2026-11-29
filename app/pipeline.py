"""Recording pipeline: bounded memory, WAL first, never blocks socket handlers.

put(event) is O(1) and never awaits. A background task flushes every `flush_seconds` or
`flush_rows`: the batch is written to a WAL segment, then inserted; the segment is deleted only
after the insert is confirmed. If the buffer reaches its byte cap (storage slow or down), the
buffer is spilled straight to a WAL segment and memory is released - those segments are
retried by the same loop, so nothing is lost and memory stays bounded.
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from .models import Event
from .wal import Wal

log = logging.getLogger("pipeline")
_IST_MS = 19_800_000


def _ist_day(ts_ms: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime((ts_ms + _IST_MS) / 1000))


class Pipeline:
    def __init__(self, store, wal: Wal, env: str, cap_bytes: int = 512 << 20, flush_seconds: float = 2.0,
                 flush_rows: int = 100_000, alerter=None):
        self.store, self.wal, self.env = store, wal, env
        self.cap_bytes, self.flush_seconds, self.flush_rows = cap_bytes, flush_seconds, flush_rows
        self.alerter = alerter
        self.buf: list[Event] = []
        self.buf_bytes = 0
        self.spilled: list[Path] = []
        self.stats = {"received": 0, "inserted": 0, "spilled_batches": 0, "insert_errors": 0,
                      "replayed_segments": 0, "last_flush_ms": 0, "last_error": None}
        self.rows_by_source: dict[str, int] = {}
        self.day_counts: dict[tuple[str, str], int] = {}     # (IST day, source) -> tick rows, for end-of-day verify
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._backoff = 1.0
        self._flush_lock = asyncio.Lock()

    # -------------------------------------------------------------- producer side
    def put(self, ev: Event) -> None:
        if ev.env != self.env:
            raise ValueError(f"event env {ev.env} != pipeline env {self.env}")
        self.buf.append(ev)
        self.buf_bytes += ev.approx_bytes()
        self.stats["received"] += 1
        self.rows_by_source[ev.source] = self.rows_by_source.get(ev.source, 0) + 1
        if ev.kind != "depth":
            k = (_ist_day(ev.ts_exchange), ev.source)
            self.day_counts[k] = self.day_counts.get(k, 0) + 1
        if self.buf_bytes >= self.cap_bytes:
            self._spill()
        elif len(self.buf) >= self.flush_rows:
            self._wake.set()

    def _spill(self) -> None:
        batch, self.buf, self.buf_bytes = self.buf, [], 0
        self.spilled.append(self.wal.append([e.to_wire() for e in batch]))
        self.stats["spilled_batches"] += 1
        self._wake.set()

    # -------------------------------------------------------------- consumer side
    async def replay(self, boot: bool = False) -> int:
        """Insert every WAL segment left over from a previous run (boot=True) or spilled earlier."""
        if boot:
            self.wal.check_env()
        done = 0
        for seg in self.wal.pending():
            _, rows = self.wal.read(seg)
            await self.store.insert_events([Event.from_wire(r) for r in rows])
            self.wal.commit(seg)
            done += 1
        self.spilled = [p for p in self.spilled if p.exists()]
        self.stats["replayed_segments"] += done
        return done

    async def flush(self) -> int:
        async with self._flush_lock:
            if self.spilled or self.wal.pending():
                await self.replay()
            if not self.buf:
                return 0
            batch, self.buf, self.buf_bytes = self.buf, [], 0
            seg = self.wal.append([e.to_wire() for e in batch])
            try:
                n = await self.store.insert_events(batch)
            except Exception:
                self.spilled.append(seg)      # keep the segment; retried next round
                raise
            self.wal.commit(seg)
            self.stats["inserted"] += n
            self.stats["last_flush_ms"] = int(time.time() * 1000)
            return n

    async def run(self) -> None:
        while not self._stopping:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.flush_seconds)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            try:
                await self.flush()
                self._backoff = 1.0
            except Exception as e:
                self.stats["insert_errors"] += 1
                self.stats["last_error"] = f"{type(e).__name__}: {e}"[:300]
                log.error("insert failed (data kept in WAL): %s", self.stats["last_error"])
                if self.alerter:
                    self.alerter.alert("storage", f"Storage insert failed, data kept in WAL: {self.stats['last_error']}")
                await asyncio.sleep(self._backoff)
                self._backoff = min(self._backoff * 2, 30)

    def start(self) -> None:
        self._task = asyncio.create_task(self.run(), name="pipeline")

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        if self._task:
            await asyncio.gather(self._task, return_exceptions=True)
        try:
            await self.flush()
        except Exception as e:
            log.error("final flush failed; rows remain in WAL for next boot: %s", e)
            if self.buf:
                self._spill()

    def status(self) -> dict:
        return {**self.stats, "buffer_rows": len(self.buf), "buffer_bytes": self.buf_bytes,
                "cap_bytes": self.cap_bytes, "wal_bytes": self.wal.size_bytes(),
                "wal_segments": len(self.wal.pending()), "rows_by_source": dict(self.rows_by_source)}
