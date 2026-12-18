"""Algo signals on the order-flow chart: the same algo as the testing page, run on the session so far.

The session is put together from what the app already has:
  price    1-second history of the chart's backfill, then the live price recorded every second (SRManager.track)
  levels   support / resistance rebuilt per minute from the open (SRHistory), then the live engine's own levels
Only finished seconds are used, so a shown BUY / SELL does not vanish while the page is open.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, time as dtime
from types import SimpleNamespace

import numpy as np

from .algos import ALGOS
from .orderflow.backfill import _at
from .settings import IST

LEVEL_STEP = 10
KEEP_S = 4                    # several open pages share one calculation


class AlgoLive:
    def __init__(self, core, orderflow, sr_history):
        self.core, self.of, self.history = core, orderflow, sr_history
        self.cache: dict[tuple, tuple] = {}
        self.locks: dict[tuple, asyncio.Lock] = {}

    async def signals(self, symbol: str, expiry: str, algo: str, cfg: dict) -> dict:
        k = (symbol, expiry, algo, tuple(sorted(cfg.items())))
        async with self.locks.setdefault(k, asyncio.Lock()):
            hit = self.cache.get(k)
            if hit and time.time() - hit[0] < KEEP_S:
                return hit[1]
            loading = self.history.events(symbol, expiry)["history"]           # starts or extends the rebuilt levels
            day = self.day(symbol, expiry)
            out = {"trades": [], "notes": [], "now": None} if day is None else await asyncio.to_thread(ALGOS[algo].run, day, cfg)
            out = {"trades": out["trades"], "notes": out["notes"], "now": out["now"], "history": loading, "until": None if day is None else day.until}
            if len(self.cache) > 50:
                self.cache.clear()
                self.locks = {k: v for k, v in self.locks.items() if v.locked()}
            self.cache[k] = (time.time(), out)
            return out

    def day(self, symbol: str, expiry: str) -> SimpleNamespace | None:
        book = self.history.books.get((symbol, expiry))
        if book is None or not book.snaps:
            return None                                                        # without the morning a signal would be a guess
        rt = self.of.runtime_for(symbol)
        close = dtime.fromisoformat(self.of.s.sessions.get(rt.source.store.info(symbol).exchange, ("09:15", "15:30"))[1])
        end = int(datetime.combine(book.day, close, IST).timestamp() * 1000)
        now = int(time.time()) * 1000
        track = self.core.sr.track.get(self.core.sr.key(symbol, expiry, self.core.sr.default_basis))
        hist = rt.backfill.hist.get(symbol)
        if hist is not None and hist.day == book.day and hist.idx_t.size:
            t, p = hist.idx_t, hist.idx_p
        else:                                                                  # no 1-second prices: minute closes
            t, p = book.price[0] + 60_000, book.price[1]
        levels = list(book.snaps)
        if track:
            tt, tp = np.array(track["t"], np.int64), np.array(track["p"], float)
            new = tt > t[-1]
            t, p = np.concatenate([t, tt[new]]), np.concatenate([p, tp[new]])
            levels += [x for x in track["levels"] if x[0] > book.end]
        until = min(end, now, int(t[-1]))
        if until <= book.start:
            return None
        in_day = t >= book.start
        price = _at(t[in_day], p[in_day], np.arange(book.start, until + 1000, 1000))
        at = [x[0] for x in levels]
        pick = np.searchsorted(at, np.arange(book.start, until + 1000, LEVEL_STEP * 1000), side="right") - 1
        return SimpleNamespace(start=book.start, price=price, levels=[levels[i][1] if i >= 0 else None for i in pick],
                               level_step=LEVEL_STEP, until=until, live=until < end - 1000)
