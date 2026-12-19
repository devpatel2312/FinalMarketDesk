"""Closing price of the underlying on its last expiry day: the base of the order-flow chart's last-expiry lines.

Asked for when those lines are switched on. Expired contracts are gone from today's list, so the date comes from the contract
list of an earlier day; the price is the exchange's official close. NSE and BSE publish it some minutes after the last trade,
so the 1-minute history is read until SETTLE after the bell. MCX has no such value in its history: its last traded price is used.
A found value is kept on disk and never asked again.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import date, datetime, time as dtime, timedelta

from fastapi import HTTPException

from . import tradingcal
from .orderflow.instruments import Segment
from .orderflow.normalize.nubra import PAISE
from .settings import IST

log = logging.getLogger("last_expiry")
LOOK_BACK = (8, 36)                # days: finds a weekly, then a monthly expiry
PRICE_WINDOW_MS = 3 * 3_600_000
SETTLE = timedelta(minutes=30)     # the official close is out by then (seen at 15:39 - 15:42)
VERSION = 2                        # of the saved file; 1 held last traded prices


class LastExpiry:
    def __init__(self, replay):
        self.replay = replay
        self.path = replay.dir.parent / "last_expiry.json"
        self.locks: dict[str, asyncio.Lock] = {}
        try:
            saved = json.loads(self.path.read_text("utf-8"))
            self.known: dict[str, dict] = saved["closes"] if saved.get("version") == VERSION else {}
        except (OSError, ValueError, KeyError, AttributeError):
            self.known = {}

    async def get(self, symbol: str, day: str | None, future: str | None = None) -> dict:
        """{expiry, close} as known on the session `day` (None = now: an expiry counts once its official close is out).
        future: the MCX future of that session, when the caller knows it."""
        u = symbol.upper()
        rt = self.replay._rt(u)
        info = rt.source.store.info(u)
        close = dtime.fromisoformat(self.replay.of.s.sessions.get(info.exchange, ("09:15", "15:30"))[1])
        settle = timedelta(0) if info.segment is Segment.COMMODITY else SETTLE
        if day:
            try:
                before = date.fromisoformat(day)
            except ValueError:
                raise HTTPException(400, "date must be YYYY-MM-DD")
        else:
            now = datetime.fromtimestamp(time.time(), IST)
            before = now.date() + timedelta(days=int(now >= datetime.combine(now.date(), close, IST) + settle))
        typ, sym = ("FUT", future) if future else self._underlying(rt, u, info, day)
        k = f"{sym}|{before}"
        async with self.locks.setdefault(u, asyncio.Lock()):
            if k not in self.known:
                expiry = await self._expiry(rt, u, info, before)
                end = int((datetime.combine(expiry, close, IST) + settle).timestamp() * 1000)
                got = await rt.backfill._fetch(info.exchange, typ, [sym], ["close"], end - PRICE_WINDOW_MS, end, "1m")
                t, p = next(iter(got.values()), {}).get("close", ((), ()))
                if not len(t):
                    raise HTTPException(502, f"Nubra has no {u} price for its last expiry ({expiry:%d %b %Y})")
                self.known[k] = {"expiry": expiry.isoformat(), "close": round(float(p[-1]) / PAISE, 2)}
                self._save()
            return {"symbol": u, **self.known[k]}

    def _underlying(self, rt, u: str, info, day: str | None) -> tuple[str, str]:
        """The price the chart shows; for MCX the same future, so that a roll-over does not move the lines."""
        if info.segment is not Segment.COMMODITY:
            return ("INDEX" if info.segment is Segment.INDEX else "STOCK"), u
        if day:
            fut = next((d.fut_symbol for d in self.replay.sets.values() if d.symbol == u and d.day.isoformat() == day), None)
        else:
            today = datetime.fromtimestamp(time.time(), IST).date()
            fut = next((f[1] for f in rt.source.futures.get(u, []) if f[0] >= today), None)
        if fut is None:
            raise HTTPException(503, f"no {u} future is loaded yet")
        return "FUT", fut

    async def _expiry(self, rt, u: str, info, before: date) -> date:
        for back in LOOK_BACK:
            listed = tradingcal.prev_trading_day(before - timedelta(days=back - 1))
            opts, _ = await self.replay._contracts(rt, u, info, listed)
            past = {i.expiry for i in opts if i.expiry < before}
            if past:
                return max(past)
        raise HTTPException(502, f"the last {u} expiry could not be found")

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            while len(self.known) > 500:
                self.known.pop(next(iter(self.known)))
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": VERSION, "closes": self.known}), "utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.warning("could not save %s: %s", self.path.name, e)
