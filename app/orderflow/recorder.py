"""Recorder: every normalised event plus per-second computed snapshots, for later replay.

Storage: SQLite in WAL mode, one file per venue per day
    data/<ENV>/orderflow/rec/<venue>/<YYYY-MM-DD>.sqlite      (day = IST for india, UTC for crypto)
Why SQLite (not Parquet): built into Python (no pyarrow), one writer + concurrent readers under WAL
(the API can read a day while it is being recorded), and replay/seek are indexed range scans.

The live path never blocks: put() is a non-blocking put on a bounded queue (oldest dropped and
counted when full); a writer THREAD batches inserts and commits every `flush_s`.

Row kinds: q/t/u/c/s = events (codec.py), "i" = instrument list of a watched underlying,
"snap" = per-second ladder + stats snapshot, "prof" = changed 1m candle profiles (both not replayed:
replay recomputes them from the events; they are for inspection / quick charts).
"""
from __future__ import annotations

import logging
import queue
import sqlite3
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo

import orjson

from . import codec
from .models import Instrument

log = logging.getLogger("orderflow.recorder")

SCHEMA = """
CREATE TABLE IF NOT EXISTS rec (
    seq     INTEGER PRIMARY KEY,
    recv_ms INTEGER NOT NULL,      -- wall clock when received (replay pacing)
    ts_ms   INTEGER NOT NULL,      -- exchange / event time
    kind    TEXT    NOT NULL,
    u       TEXT,
    payload BLOB    NOT NULL
);
CREATE INDEX IF NOT EXISTS rec_recv ON rec(recv_ms);
"""


def day_of(ms: int, tz: str) -> date:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).astimezone(ZoneInfo(tz)).date()


class OrderFlowRecorder:
    def __init__(self, base_dir: Path, venue: str, tz: str, queue_max: int = 500_000, flush_s: float = 0.5):
        self.dir = Path(base_dir) / "rec" / venue
        self.venue, self.tz = venue, tz
        self.q: queue.Queue = queue.Queue(maxsize=queue_max)
        self.flush_s = flush_s
        self.dropped = 0
        self.written = 0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._instruments_sent: set[str] = set()

    # ------------------------------------------------------------------------------ producer side
    def start(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(target=self._run, name=f"of-recorder-{self.venue}", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)

    def _put(self, row: tuple) -> None:
        try:
            self.q.put_nowait(row)
        except queue.Full:
            try:
                self.q.get_nowait()
            except queue.Empty:
                pass
            self.dropped += 1
            self.q.put_nowait(row)

    def record_event(self, ev, underlying: str | None, recv_ms: int | None = None) -> None:
        """`recv_ms` = the receive time the pipeline used for this event (replay reuses it for the
        pricing grid, so live and replay compute the same numbers)."""
        kind, ts, payload = codec.encode(ev)
        self._put((recv_ms or int(time.time() * 1000), ts, kind, underlying, payload))

    def record_instruments(self, underlying: str, instruments: list[Instrument], recv_ms: int | None = None) -> None:
        """Write the instrument list of an underlying (once per day file) so a replay is self-contained."""
        now = recv_ms or int(time.time() * 1000)
        tag = f"{underlying}:{day_of(now, self.tz)}"
        if tag in self._instruments_sent:
            return
        self._instruments_sent.add(tag)
        self._put((now, now, "i", underlying, orjson.dumps([codec.encode_instrument(i) for i in instruments])))

    def record_profile(self, underlying: str, candle_ts: int, profile: dict) -> None:
        self._put((int(time.time() * 1000), candle_ts, "prof", underlying,
                   orjson.dumps(profile, option=orjson.OPT_NON_STR_KEYS | orjson.OPT_SERIALIZE_NUMPY)))

    def record_snapshot(self, underlying: str, ts_ms: int, snap: dict) -> None:
        self._put((int(time.time() * 1000), ts_ms, "snap", underlying,
                   orjson.dumps(snap, option=orjson.OPT_NON_STR_KEYS | orjson.OPT_SERIALIZE_NUMPY)))

    # ------------------------------------------------------------------------------ writer thread
    def _conn(self, d: date, cache: dict) -> sqlite3.Connection:
        c = cache.get(d)
        if c is None:
            for old in list(cache):                       # daily rotation: close yesterday's file
                cache.pop(old).close()
            c = sqlite3.connect(self.dir / f"{d.isoformat()}.sqlite", check_same_thread=False)
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.executescript(SCHEMA)
            cache[d] = c
            self._instruments_sent = {t for t in self._instruments_sent if t.endswith(d.isoformat())}
        return c

    def _run(self) -> None:
        conns: dict[date, sqlite3.Connection] = {}
        batch: list[tuple] = []
        last = time.monotonic()
        while not (self._stop.is_set() and self.q.empty()):
            try:
                batch.append(self.q.get(timeout=0.1))
                while len(batch) < 20_000:
                    batch.append(self.q.get_nowait())
            except queue.Empty:
                pass
            if batch and (time.monotonic() - last >= self.flush_s or len(batch) >= 20_000 or self._stop.is_set()):
                try:
                    by_day: dict[date, list] = {}
                    for r in batch:
                        by_day.setdefault(day_of(r[0], self.tz), []).append(r)
                    for d, rows in sorted(by_day.items()):
                        c = self._conn(d, conns)
                        c.executemany("INSERT INTO rec(recv_ms, ts_ms, kind, u, payload) VALUES (?,?,?,?,?)", rows)
                        c.commit()
                    self.written += len(batch)
                except Exception as e:                       # never kill the thread; keep going
                    log.error("recorder write failed (%d rows lost): %s", len(batch), e)
                batch, last = [], time.monotonic()
        for c in conns.values():
            c.close()

    # ------------------------------------------------------------------------------------ reading
    def dates(self) -> list[str]:
        return sorted(p.stem for p in self.dir.glob("*.sqlite")) if self.dir.exists() else []

    def status(self) -> dict:
        return {"venue": self.venue, "queued": self.q.qsize(), "written": self.written, "dropped": self.dropped,
                "dir": str(self.dir)}


def open_day(base_dir: Path, venue: str, d: date) -> sqlite3.Connection:
    p = Path(base_dir) / "rec" / venue / f"{d.isoformat()}.sqlite"
    if not p.exists():
        raise FileNotFoundError(f"no {venue} recording for {d} ({p})")
    return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, check_same_thread=False)


def iter_rows(conn: sqlite3.Connection, from_recv_ms: int = 0, kinds: tuple[str, ...] | None = None,
              chunk: int = 5000) -> Iterator[tuple]:
    """(seq, recv_ms, ts_ms, kind, u, payload) in arrival order, streamed in chunks."""
    last = -1
    while True:
        rows = conn.execute("SELECT seq, recv_ms, ts_ms, kind, u, payload FROM rec WHERE seq > ? AND recv_ms >= ? "
                            "ORDER BY seq LIMIT ?", (last, from_recv_ms, chunk)).fetchall()
        if not rows:
            return
        for r in rows:
            if kinds is None or r[3] in kinds:
                yield r
        last = rows[-1][0]


def day_bounds(conn: sqlite3.Connection) -> tuple[int | None, int | None]:
    return conn.execute("SELECT MIN(recv_ms), MAX(recv_ms) FROM rec").fetchone()
