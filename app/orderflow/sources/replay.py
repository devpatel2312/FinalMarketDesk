"""ReplaySource: stream a recorded day through the SAME pipeline as live (docs/SPEC.md "RECORDING AND REPLAY").

Events come out in recorded arrival order, paced by their recorded receive time divided by `speed`
(1, 5, 20, ... or 0 = as fast as possible). Pause / resume / speed change apply immediately. A seek
emits a `ReplayReset` marker (consumers drop their state) and then fast-forwards from the start of the
day to the target at max speed, so footprints and ladders at the target are exactly what live had.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import AsyncIterator

import orjson

from .. import codec
from ..candles import resample
from ..config import Settings
from ..expiry_selector import ExpiryStats
from ..instruments import InstrumentStore
from ..models import Candle, ChainSnapshot, MarketState, SelectionEvent, UnderlyingTick, Venue
from ..recorder import day_bounds, iter_rows, open_day
from .base import MarketDataSource, SourceStatus

log = logging.getLogger("orderflow.replay")
VENUE_OF = {"india": Venue.NUBRA, "crypto": Venue.BINANCE}
YIELD_EVERY_S = 0.005        # hand the event loop back at least this often (WS handshakes, ticks, REST)


@dataclass(slots=True)
class ReplayEnd:
    """Marker: the recorded day has been fully replayed (a seek restarts it)."""
    position_ms: int | None


@dataclass(slots=True)
class ReplayReset:
    """Marker: drop all order-flow state (emitted on seek)."""
    target_ms: int


class ReplaySource(MarketDataSource):
    def __init__(self, settings: Settings, market: str, day: date, base_dir: Path, speed: float = 1.0):
        self.s, self.market, self.day, self.base = settings, market, day, Path(base_dir)
        self.venue = VENUE_OF[market]
        self.store = InstrumentStore(self.venue, settings.underlyings.stock_exchange)
        self.speed = speed
        self._paused = asyncio.Event()
        self._paused.set()                                  # set = running
        self._seek_to: int | None = None
        self.position_ms: int | None = None
        self.first_ms: int | None = None
        self.last_ms: int | None = None
        self.done = False
        self.emitted = 0
        self._conn = None
        self._chains: dict[tuple[str, date], ChainSnapshot] = {}
        self._ticks: dict[str, list[tuple[int, float]]] = {}

    async def start(self) -> None:
        self._conn = open_day(self.base, self.market, self.day)
        self.first_ms, self.last_ms = day_bounds(self._conn)
        insts = []
        for _, _, _, kind, u, payload in iter_rows(self._conn, kinds=("i",)):
            insts += [codec.decode_instrument(d) for d in orjson.loads(payload)]
        self.store.load({i.key: i for i in insts}.values())
        log.info("replay %s %s: %s underlyings, %s -> %s", self.market, self.day, self.store.underlyings(),
                 self.first_ms, self.last_ms)

    async def stop(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    # ------------------------------------------------------------------------------- control
    def pause(self) -> None:
        self._paused.clear()

    def resume(self) -> None:
        self._paused.set()

    def set_speed(self, speed: float) -> None:
        self.speed = max(0.0, speed)

    def seek(self, target_ms: int) -> None:
        self._seek_to = target_ms
        self._paused.set()

    # ---------------------------------------------------------------------------------- events
    async def events(self) -> AsyncIterator:
        start_from = None
        while True:
            fast_until = None
            if self._seek_to is not None:
                fast_until, self._seek_to = self._seek_to, None
                self._ticks.clear()
                self.done = False
                yield ReplayReset(fast_until)
            rows = iter_rows(self._conn, kinds=("q", "t", "u", "c", "s"))
            wall0 = time.monotonic()
            last_yield = wall0
            rec0 = None
            restarted = False
            for seq, recv_ms, ts_ms, kind, u, payload in rows:
                if self._seek_to is not None:
                    restarted = True
                    break
                if rec0 is None:
                    rec0 = recv_ms
                fast = fast_until is not None and recv_ms < fast_until
                if not fast:
                    if fast_until is not None:              # reached the seek target: re-anchor the clock
                        fast_until, rec0, wall0 = None, recv_ms, time.monotonic()
                    if not self._paused.is_set():
                        await self._paused.wait()
                        rec0, wall0 = recv_ms, time.monotonic()
                    if self.speed > 0:
                        wait = (recv_ms - rec0) / 1000 / self.speed - (time.monotonic() - wall0)
                        if wait > 0.002:
                            await asyncio.sleep(wait)
                            last_yield = time.monotonic()
                if time.monotonic() - last_yield > YIELD_EVERY_S:   # max speed / fast-forward: keep the API responsive
                    await asyncio.sleep(0)
                    last_yield = time.monotonic()
                ev = codec.decode(kind, payload, self.store.by_key)
                self.position_ms = recv_ms
                if isinstance(ev, ChainSnapshot):
                    self._chains[(ev.underlying, ev.expiry)] = ev
                elif isinstance(ev, UnderlyingTick):
                    self._ticks.setdefault(ev.underlying, []).append((ev.ts_ms, ev.price))
                self.emitted += 1
                yield ev
            if restarted:
                continue
            self.done = True
            log.info("replay %s %s finished (%d events)", self.market, self.day, self.emitted)
            yield ReplayEnd(self.position_ms)
            while self._seek_to is None:                    # stay alive; a seek restarts the day
                await asyncio.sleep(0.2)

    # ------------------------------------------------------------------------------- interface
    async def underlyings(self) -> list[str]:
        return self.store.underlyings()

    async def instruments(self, underlying: str):
        u = underlying.upper()
        return {i.key: i for e in self.store.expiries(u) for i in self.store.options(u, e)}

    async def chain(self, underlying: str, expiry: date) -> ChainSnapshot:
        return self._chains[(underlying.upper(), expiry)]

    async def expiry_stats(self, underlying: str) -> dict[date, ExpiryStats]:
        return {}                                           # replay follows the recorded selections

    async def watch(self, underlying: str, expiries: list[date]) -> None:
        return None

    async def unwatch(self, underlying: str) -> None:
        return None

    def market_state(self, underlying: str) -> MarketState:
        return MarketState.REPLAY

    async def candles(self, underlying: str, tf: str, start_ms: int, end_ms: int) -> list[Candle]:
        """OHLC from the recorded underlying ticks (the whole recorded day, not only what was replayed)."""
        out: list[Candle] = []
        for _, _, _, kind, u, payload in iter_rows(self._conn, kinds=("u",)):
            if u != underlying.upper():
                continue
            t = codec.decode(kind, payload)
            if not (start_ms <= t.ts_ms <= end_ms):
                continue
            b = t.ts_ms - t.ts_ms % 60_000
            if out and out[-1].ts_ms == b:
                c = out[-1]
                c.high, c.low, c.close = max(c.high, t.price), min(c.low, t.price), t.price
            else:
                out.append(Candle(b, "1m", t.price, t.price, t.price, t.price, None))
        return resample(out, tf)

    def status(self) -> SourceStatus:
        st = SourceStatus(self.venue, MarketState.REPLAY, True, snapshot_ts_ms=self.position_ms,
                          last_msg_ms=self.position_ms, subscriptions=0)
        return st

    def replay_info(self) -> dict:
        return {"date": self.day.isoformat(), "market": self.market, "speed": self.speed,
                "paused": not self._paused.is_set(), "position_ms": self.position_ms, "first_ms": self.first_ms,
                "last_ms": self.last_ms, "done": self.done, "emitted": self.emitted}
