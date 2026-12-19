"""Line of the day for PE - CE Delta Wtd OI (the total under the option chain), one value per minute.

Live: Nubra 1-minute OI and delta of the strikes on the page, asked for when the total is clicked. Asking again costs nothing
within a minute, and later only the missing minutes; the page itself adds the live value. The historical view uses its loaded day.
"""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from datetime import date, datetime, time as dtime

import numpy as np
from fastapi import HTTPException

from .orderflow.backfill import _at
from .orderflow.models import OptType
from .settings import IST
from .sr_history import MIN, PER_REQUEST, _join

FIELDS = ["cumulative_oi", "delta"]
MAX_OPTIONS = 240
KEEP = 8                       # chains in memory


def difference(legs, at: np.ndarray) -> np.ndarray:
    """PE minus CE of OI x |delta| at the times `at`; legs: (is call, (t, oi), (t, delta)). A leg's first value also counts
    before it, or its late first update would look like new OI."""
    out = np.zeros(at.size)
    for call, (ot, oi), (dt, d) in legs:
        if ot.size and dt.size:
            v = _at(ot, oi, np.maximum(at, ot[0])) * np.abs(_at(dt, d, np.maximum(at, dt[0])))
            out += -v if call else v
    return out


def minute_marks(start: int, end: int) -> np.ndarray:
    """The ends of the minutes between start and end, and end itself."""
    t = np.arange(start + MIN, end + 1, MIN)
    return t if t.size and t[-1] == end else np.append(t, end)


class ChainLines:
    def __init__(self, orderflow):
        self.of = orderflow
        self.legs: OrderedDict[tuple, dict] = OrderedDict()        # (symbol, expiry, day) -> option key -> series
        self.locks: dict[tuple, asyncio.Lock] = {}

    async def line(self, symbol: str, expiry: date, lo: float, hi: float) -> dict:
        try:
            rt = self.of.runtime_for(symbol)
        except KeyError:
            rt = None
        if rt is None or rt.backfill is None:
            raise HTTPException(503, f"{symbol} is not available yet (waiting for the Nubra login)")
        src, info = rt.source, rt.source.store.info(symbol)
        day = src.last_session_date(info.exchange)
        o, c = (dtime.fromisoformat(x) for x in self.of.s.sessions.get(info.exchange, ("09:15", "15:30")))
        start, close = (int(datetime.combine(day, x, IST).timestamp() * 1000) for x in (o, c))
        end = min(int(time.time() * 1000), close)
        if end <= start:
            return {"points": [], "close": close}
        want = [i for i in src.store.options(symbol, expiry) if lo <= i.strike <= hi]
        if not want:
            raise HTTPException(404, "no options between these strikes")
        if len(want) > MAX_OPTIONS:
            raise HTTPException(400, f"too many strikes for the chart (at most {MAX_OPTIONS // 2}): choose 20 strikes")
        k = (symbol, expiry, day)
        async with self.locks.setdefault(k, asyncio.Lock()):
            book = self.legs.setdefault(k, {})
            self.legs.move_to_end(k)
            while len(self.legs) > KEEP:
                self.locks.pop(self.legs.popitem(last=False)[0], None)
            groups: dict[int, list] = {}
            for i in want:
                done = book.get(i.key, {}).get("end", 0)
                if done < end - MIN and done != close:
                    groups.setdefault(done, []).append(i)
            answered = not groups
            for done, part_all in groups.items():
                async for part, got in rt.backfill._options(info.exchange, part_all, max(start, done - 2 * MIN), end, FIELDS, "1m", PER_REQUEST):
                    for i in part:
                        ser = got.get(i.symbol)
                        if not ser:
                            continue                               # no answer: asked again next time
                        answered, leg = True, book.setdefault(i.key, {})
                        for f in FIELDS:
                            if f in ser:
                                leg[f] = _join(leg.get(f), ser[f])
                        leg["end"] = end
            have = [(i, book[i.key]) for i in want if i.key in book]
        if not answered and not have:
            raise HTTPException(502, "Nubra has no option history for this session")
        legs = [(i.opt is OptType.CE, x["cumulative_oi"], x["delta"]) for i, x in have if "cumulative_oi" in x and "delta" in x]
        if not legs:
            return {"points": [], "close": close}
        last = max(int(ot[-1]) for _, (ot, _), _ in legs) + MIN            # a minute bar holds the value at its end
        at = minute_marks(start, min(end, last))
        return {"points": [[int(t), round(v)] for t, v in zip(at, difference(legs, at - 1).tolist())], "close": close}
