"""Lines of the day: PE - CE Delta Wtd OI of a live chain, and delta / revenue of the order-flow session."""
from __future__ import annotations

import asyncio
import types
from datetime import date

import numpy as np
import pytest
from fastapi import HTTPException

from app import day_lines
from app.day_lines import ChainLines, difference, minute_marks
from app.orderflow.backfill import Backfill
from app.orderflow.footprint import FootprintStore
from app.orderflow.instruments import InstrumentStore
from app.orderflow.models import Instrument, OptType, Venue
from tests.test_sr_history import DAY, EXP, MIN, S, Limiter, at

T0 = at(DAY, 9, 15)


class Source:
    """Puts gain 10 OI a minute from 1000, calls stay at 1000; delta 0.5 and -0.5."""

    def __init__(self, store):
        self.store, self._hist, self.asked = store, Limiter(), []

    def last_session_date(self, ex):
        return DAY

    def history_json(self, query):
        from datetime import datetime
        q = query["query"][0]
        assert q["interval"] == "1m" and q["fields"] == ["cumulative_oi", "delta"]
        a, b = (int(datetime.fromisoformat(q[k].replace("Z", "+00:00")).timestamp() * 1000) for k in ("startDate", "endDate"))
        self.asked.append((len(q["values"]), a))
        bars = [t for t in range(T0, at(DAY, 15, 30), MIN) if a <= t <= b]
        one = lambda f: [{"ts": t * 1_000_000, "v": f(t)} for t in bars]
        return {"result": [{"values": [{s: {"cumulative_oi": one(lambda t: 1000 + (10 * ((t - T0) // MIN) if s.endswith("PE") else 0)),
                                            "delta": one(lambda t: -0.5 if s.endswith("PE") else 0.5)}} for s in q["values"]]}]}


def test_chain_line_is_loaded_once_and_then_extended(monkeypatch):
    insts = [Instrument(f"nubra:{k}{t}", Venue.NUBRA, "NSE", "NIFTY", f"{k}{t}", EXP, at(EXP, 15, 30), float(k), OptType(t), 65.0,
                        native={"asset_type": "INDEX_FO"}) for k in range(23500, 24600, 100) for t in ("CE", "PE")]
    src = Source(InstrumentStore(Venue.NUBRA).load(insts))
    rt = types.SimpleNamespace(source=src, backfill=Backfill(S, src))
    lines = ChainLines(types.SimpleNamespace(s=S, runtime_for=lambda u: rt))
    clock = {"ms": T0 + 10 * MIN}
    monkeypatch.setattr(day_lines.time, "time", lambda: clock["ms"] / 1000)
    get = lambda lo=23900, hi=24100: asyncio.run(lines.line("NIFTY", EXP, lo, hi))
    p = get()["points"]
    assert len(p) == 10 and p[0] == [T0 + MIN, 0] and p[-1] == [T0 + 10 * MIN, 135]            # 3 puts x 90 x 0.5
    assert src.asked == [(6, T0)]
    get()
    assert len(src.asked) == 1                                                                # again within the minute: no request
    clock["ms"] += 5 * MIN
    assert get()["points"][-1] == [T0 + 15 * MIN, 210] and src.asked[-1] == (6, T0 + 8 * MIN)  # only the missing minutes
    get(23800, 24100)
    assert src.asked[-1] == (2, T0)                                                           # only the new strike
    clock["ms"] = at(DAY, 20, 0)
    out = get()
    n = len(src.asked)
    assert out["points"][-1][0] == out["close"] == at(DAY, 15, 30) and get() == out and len(src.asked) == n
    with pytest.raises(HTTPException):
        get(1, 2)


def test_difference_ignores_a_late_first_update():
    leg = lambda call, t, v, d: (call, (np.array(t), np.array(v, float)), (np.array([5]), np.array([d], float)))
    legs = [leg(False, [5, 20], [100, 300], -0.5), leg(True, [5], [100], 0.4)]
    assert difference(legs, np.array([1, 10, 30])).tolist() == [10, 10, 110]
    assert minute_marks(0, 150_000).tolist() == [60_000, 120_000, 150_000] and minute_marks(0, 120_000).tolist() == [60_000, 120_000]


def test_order_flow_day_line_ends_at_the_day_totals():
    f = FootprintStore(["1m", "5m"], 3.0)
    old, e = at(date(2026, 12, 11), 10, 0), EXP.isoformat()
    f.add_trade(old, 100, 1, 999, 1, expiry=e, opt="CE", val=999)
    f.add_trade(T0, 100, 1, 50, 1, expiry=e, opt="CE", val=1000)
    f.add_trade(T0 + 2 * MIN, 100, -1, 80, 1, expiry=e, opt="CE", val=400)
    f.add_trade(T0 + 2 * MIN, 100, 1, 5, 1, expiry="2026-12-22", opt="CE", val=70)
    assert f.day_line() == [[T0 + MIN, 50, 1000], [T0 + 3 * MIN, -25, 670]]
    tot = f.day_totals()
    assert f.day_line()[-1][1:] == [tot["delta"], tot["buy_val"] - tot["sell_val"]]
    assert f.day_line([EXP])[-1][1:] == [-30, 600]
