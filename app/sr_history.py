"""Support / resistance changes from the previous session's close until now, for the events drawer of a live chain.

Asked for only when the drawer is opened: Nubra 1-minute history (OI and volume per option, price of the underlying) is run
through the same S/R engine as the live chain. One evaluation at the previous close, then one per minute of the session.
From the end of that history the live engine's own changes are appended. Opening the drawer again costs nothing, unless
the chain was closed in between: then only the missing minutes are fetched.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime

import numpy as np

from . import tradingcal
from .orderflow.models import OptType
from .orderflow.normalize.nubra import PAISE
from .settings import IST
from .sr_engine import SREngine

log = logging.getLogger("sr.history")
FIELDS = ["cumulative_oi", "cumulative_volume"]
MIN = 60_000
BEFORE_CLOSE_MS = 15 * MIN        # history is asked for from here, to have the closing values of the previous session
MAX_OPTIONS = 150
PER_REQUEST = 10                  # 1-minute data is small


def _join(old, new):
    """Append a newer piece of a series; the last stored minute may have been incomplete and is replaced."""
    if old is None or not old[0].size:
        return new
    if not new[0].size:
        return old
    keep = old[0] < new[0][0]
    return np.concatenate([old[0][keep], new[0]]), np.concatenate([old[1][keep], new[1]])


@dataclass
class _Book:
    """What was fetched for one symbol + expiry."""
    day: date
    start: int = 0                                     # session start, ms
    prev_close: int = 0                                # previous session's close, ms
    end: int = 0                                       # the rows below are complete up to here
    price: tuple | None = None
    legs: dict = field(default_factory=dict)           # option key -> {"inst", "oi", "volume", "end"}
    rows: list[dict] = field(default_factory=list)
    snaps: list[tuple] = field(default_factory=list)   # (ms, levels) per minute of the session, for the algo signals
    n: int = 0                                         # strikes each side the rows were made with (0 = all)


class SRHistory:
    def __init__(self, core, orderflow):
        self.core, self.of = core, orderflow
        self.books: dict[tuple[str, str], _Book] = {}
        self.jobs: dict[tuple[str, str], asyncio.Task] = {}
        self.state: dict[tuple[str, str], dict] = {}

    def events(self, symbol: str, expiry: str) -> dict:
        """Rows so far (oldest first) and the progress of the history; starts or extends the history when needed."""
        k = (symbol, expiry)
        live = self.core.sr.day_events(symbol, expiry)
        rt = self._runtime(symbol)
        if rt is not None and k not in self.jobs and self._needed(rt, k):
            self.state[k] = {"state": "running", "error": None}
            t = self.jobs[k] = asyncio.create_task(self._job(rt, k), name=f"sr-history-{symbol}")
            t.add_done_callback(lambda _: self.jobs.pop(k, None))
        b = self.books.get(k)
        rows = (b.rows if b else []) + live["events"]
        return {**live, "events": rows, "history": self.state.get(k), "day_start": b.start if b else None}

    def _runtime(self, symbol: str):
        try:
            rt = self.of.runtime_for(symbol)
        except KeyError:
            return None
        return rt if rt.backfill is not None else None

    def _needed(self, rt, k) -> bool:
        b, st = self.books.get(k), self.state.get(k) or {}
        if st.get("state") == "error" and time.time() < st.get("retry", 0):
            return False
        day = rt.source.last_session_date(rt.source.store.info(k[0]).exchange)
        if b is None or b.day != day or not b.end or b.n != self._strikes(k[0]):
            return True
        # the live engine only knows what happened since the chain was (re)opened
        opened = self.core.loaded_at.get(k[0], 0) * 1000
        return b.end < min(opened, self._close_ms(rt, k[0], day)) - MIN

    def _strikes(self, symbol: str) -> int:
        return 0 if symbol in self.core.all_strikes else int(self.core.s.c("chain", "strikes", default=10))

    def _hours(self, rt, symbol: str) -> tuple[dtime, dtime]:
        o, c = self.of.s.sessions.get(rt.source.store.info(symbol).exchange, ("09:15", "15:30"))
        return dtime.fromisoformat(o), dtime.fromisoformat(c)

    def _close_ms(self, rt, symbol: str, day: date) -> int:
        return int(datetime.combine(day, self._hours(rt, symbol)[1], IST).timestamp() * 1000)

    async def _job(self, rt, k) -> None:
        try:
            await self._load(rt, k)
            self.state[k] = {"state": "done", "error": None}
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("S/R history %s %s: %s", *k, e)
            self.state[k] = {"state": "error", "error": str(e)[:160], "retry": time.time() + 60}

    async def _load(self, rt, k) -> None:
        u, expiry = k
        info, day = rt.source.store.info(u), rt.source.last_session_date(rt.source.store.info(u).exchange)
        opens = int(datetime.combine(day, self._hours(rt, u)[0], IST).timestamp() * 1000)
        b = self.books.get(k)
        if b is None or b.day != day:
            b = _Book(day, opens, self._close_ms(rt, u, tradingcal.prev_trading_day(day)))
        end = min(int(time.time() * 1000), self._close_ms(rt, u, day))
        since = lambda done: max(b.prev_close - BEFORE_CLOSE_MS, done - 2 * MIN)
        exp = date.fromisoformat(expiry)
        typ, sym = self._underlying(rt, u, exp)
        bf = rt.backfill
        got = await bf._fetch(info.exchange, typ, [sym], ["close"], since(b.price[0][-1] if b.price is not None else 0), end, "1m")
        new = next(iter(got.values()), {}).get("close")
        if new is not None:
            b.price = _join(b.price, (new[0], new[1] / PAISE))
        if b.price is None or not b.price[0].size:
            raise RuntimeError(f"Nubra has no minute prices for {u}")
        # the strikes a live chain would have followed over the whole range
        opts = rt.source.store.options(u, exp)
        ks = sorted({i.strike for i in opts})
        if not ks:
            raise RuntimeError(f"{u} has no options for {expiry}")
        b.n = self._strikes(u)
        n = b.n or len(ks)
        lo, hi = float(b.price[1].min()), float(b.price[1].max())
        near = lambda p: min(range(len(ks)), key=lambda j: abs(ks[j] - p))
        keep = set(ks[max(0, near(lo) - n): near(hi) + n + 1])
        want = sorted((i for i in opts if i.strike in keep), key=lambda i: abs(i.strike - b.price[1][-1]))[:MAX_OPTIONS]
        groups: dict[int, list] = {}
        for i in want:
            groups.setdefault(b.legs.get(i.key, {}).get("end", 0), []).append(i)
        for done, part_all in groups.items():
            async for part, data in bf._options(info.exchange, part_all, since(done), end, FIELDS, "1m", PER_REQUEST):
                for i in part:
                    leg, ser = b.legs.setdefault(i.key, {"inst": i, "end": 0}), data.get(i.symbol) or {}
                    for f, name in (("cumulative_oi", "oi"), ("cumulative_volume", "volume")):
                        if f in ser:
                            leg[name] = _join(leg.get(name), ser[f])
                    leg["end"] = end
        if not any("oi" in x or "volume" in x for x in b.legs.values()):
            raise RuntimeError(f"Nubra has no option history for {u} {expiry}")
        b.rows, ended = await asyncio.to_thread(self._run, u, expiry, b, n, end)
        b.end = min(end, int(b.price[0][-1]) + MIN)
        # the live engine started when the chain was opened: it learns here where the levels came from
        live = self.core.sr.engine(u, expiry, self.core.sr.default_basis)
        if live is not None:
            for s, side in live.event_sides.items():
                side.take_over(ended.event_sides[s])
            live.changes()
            self.core.sr.events.pop(self.core.sr.key(u, expiry, self.core.sr.default_basis), None)     # in b.rows now
        self.books[k] = b
        while len(self.books) > 8:
            self.books.pop(next(iter(self.books)))

    def _underlying(self, rt, u: str, exp: date) -> tuple[str, str]:
        seg = str(rt.source.store.info(u).segment).upper()
        if "COMMODITY" not in seg:
            return ("INDEX" if "INDEX" in seg else "STOCK"), u
        fut = next((f for f in rt.source.futures.get(u, []) if f[0] >= exp), None)
        if fut is None:
            raise RuntimeError(f"no {u} future for the expiry {exp}")
        return "FUT", fut[1]

    def _run(self, u: str, expiry: str, b: _Book, n: int, now: int) -> tuple[list[dict], SREngine]:
        """The live engine over the stored minutes. A minute bar counts from its end."""
        e = SREngine(u, expiry, "spot", "HISTORY", self.core.sr.cfg)
        legs = [x for x in b.legs.values() if "oi" in x or "volume" in x]
        ks = np.array(sorted({x["inst"].strike for x in legs}))
        e.set_step(list(ks))
        pt, pp = b.price
        bars = [int(t) for t in pt[pt < b.prev_close][-1:]] + [int(t) for t in pt[pt >= b.start]]
        rows: list[dict] = []
        snaps: list[tuple] = []
        # the algo test starts its levels at the open, without the previous close: do the same for the signals
        plain = SREngine(u, expiry, "spot", "HISTORY", self.core.sr.cfg)
        plain.set_step(list(ks))
        hold = int(min(50, self.core.sr.cfg.min_hold_s + 1) * 1000)
        for t in bars:
            price, today = float(pp[np.searchsorted(pt, t)]), t >= b.start
            j = int(np.argmin(np.abs(ks - price)))
            lo, hi = ks[max(0, j - n)], ks[min(ks.size - 1, j + n)]
            calls, puts = {}, {}
            for x in legs:
                i = x["inst"]
                if lo <= i.strike <= hi:
                    # volume starts at zero every day; OI carries over until the first update
                    v = (_last(x.get("oi"), t, 0), _last(x.get("volume"), t, b.start if today else 0))
                    (calls if i.opt is OptType.CE else puts)[i.strike] = v
            ts, trade_day = min(t + MIN, now), (b.day if today else date.min).isoformat()
            # a shift must hold for min_hold_s: look at the minute twice, or it would only be booked one minute later
            e.evaluate(calls, puts, price, ts - hold, trade_day)
            e.evaluate(calls, puts, price, ts, trade_day)
            rows += [{**r, "ts": min(-(-r["ts"] // MIN) * MIN, now), "previous_close": not today} for r in e.changes()]
            if today:
                plain.evaluate(calls, puts, price, ts - hold, trade_day)
                plain.evaluate(calls, puts, price, ts, trade_day)
                snaps.append((ts, {s: plain.sides[c].snapshot or None for s, c in (("support", "S"), ("resistance", "R"))}))
        b.snaps = snaps
        return rows, e


def _last(ser, t: int, not_before: int) -> float:
    if ser is None:
        return 0.0
    i = int(np.searchsorted(ser[0], t, side="right")) - 1
    return float(ser[1][i]) if i >= 0 and ser[0][i] >= not_before else 0.0

