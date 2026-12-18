"""S/R events of a live chain: from the previous session's close to now, then the live engine's changes."""
from __future__ import annotations

import asyncio

import types
from datetime import date, datetime

import numpy as np
import pytest

from app import settings, sr_history
from app.core import LiveCore
from app.orderflow.backfill import Backfill
from app.orderflow.config import load_settings
from app.orderflow.instruments import InstrumentStore
from app.orderflow.models import Instrument, OptType, Venue
from app.settings import IST
from app.sr_engine import SREngine

S = load_settings()
DAY, PREV, EXP = date(2026, 12, 14), date(2026, 12, 11), date(2026, 12, 15)          # Monday after a Friday
MIN = 60_000


def at(d, h, m):
    return int(datetime(d.year, d.month, d.day, h, m, tzinfo=IST).timestamp() * 1000)


class Limiter:
    async def acquire(self):
        return None


class Source:
    """Minute history of a small chain. Support sits at 24000; from 10:00 the put volume at 23900 grows past 75 %, and
    from 10:30 it becomes the largest."""

    def __init__(self, store):
        self.store, self.futures, self._hist, self.asked = store, {}, Limiter(), []

    def last_session_date(self, ex):
        return DAY

    def history_json(self, query):
        q = query["query"][0]
        assert q["interval"] == "1m"
        a, b = (int(datetime.fromisoformat(q[k].replace("Z", "+00:00")).timestamp() * 1000) for k in ("startDate", "endDate"))
        self.asked.append((q["type"], len(q["values"]), a))
        bars = [t for t in [*range(at(PREV, 9, 15), at(PREV, 15, 30), MIN), *range(at(DAY, 9, 15), at(DAY, 15, 30), MIN)] if a <= t <= b]
        out = []
        for sym in q["values"]:
            if sym == "NIFTY":
                out.append({sym: {"close": [{"ts": t * 1_000_000, "v": 2401000} for t in bars]}})
                continue
            k, put = int(sym[:5]), sym.endswith("PE")

            def v(t):
                if k == (24000 if put else 24200):
                    return 1000
                if put and k == 23900 and t >= at(DAY, 10, 0):
                    return 800 if t < at(DAY, 10, 30) else 1500
                return 400
            pts = [{"ts": t * 1_000_000, "v": v(t)} for t in bars]
            out.append({sym: {"cumulative_oi": pts, "cumulative_volume": pts}})
        return {"result": [{"values": out}]}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    s = settings.load()
    monkeypatch.setattr(type(s), "data_dir", property(lambda self: tmp_path))
    core = LiveCore(s)
    insts = [Instrument(f"nubra:{k}{t}", Venue.NUBRA, "NSE", "NIFTY", f"{k}{t}", EXP, at(EXP, 15, 30), float(k), OptType(t), 65.0,
                        native={"asset_type": "INDEX_FO"}) for k in range(22000, 26001, 100) for t in ("CE", "PE")]
    src = Source(InstrumentStore(Venue.NUBRA).load(insts))
    rt = types.SimpleNamespace(source=src, backfill=Backfill(S, src))
    h = sr_history.SRHistory(core, types.SimpleNamespace(s=S, runtime_for=lambda u: rt))
    clock = {"ms": at(DAY, 10, 15)}
    monkeypatch.setattr(sr_history.time, "time", lambda: clock["ms"] / 1000)
    core.loaded_at["NIFTY"] = clock["ms"] / 1000
    return h, core, src, clock


async def ready(h):
    h.events("NIFTY", EXP.isoformat())
    while h.jobs:
        await asyncio.sleep(0.01)
    out = h.events("NIFTY", EXP.isoformat())
    assert out["history"]["state"] == "done", out["history"]
    return out


def rows(out, side="S"):
    return [(datetime.fromtimestamp(e["ts"] / 1000, IST).strftime("%d %H:%M"), e["strike"], e["state"], e["challenger"], e["pct"])
            for e in out["events"] if e["side"] == side]


def test_from_the_previous_close_to_now(rig):
    h, core, src, clock = rig

    async def go():
        out = await ready(h)
        assert rows(out)[0][:3] == ("11 15:30", 24000.0, "STRONG") and out["events"][0]["previous_close"] is True
        assert rows(out)[1:] == [("14 10:01", 24000.0, "WTB", 23900.0, 80.0)]          # nothing in between: no rows
        assert out["day_start"] == at(DAY, 9, 15)
        assert [a[0] for a in src.asked] == ["INDEX"] + ["OPT"] * 5                     # 42 options, 10 per request
        assert min(a[2] for a in src.asked) == at(PREV, 15, 15)
        n = len(src.asked)
        h.events("NIFTY", EXP.isoformat())
        assert not h.jobs and len(src.asked) == n                                      # opening it again costs nothing
    asyncio.run(go())


def test_live_changes_follow_and_a_gap_is_fetched(rig, monkeypatch):
    h, core, src, clock = rig

    async def go():
        await ready(h)
        row = lambda ts, state, strike=24000.0: {"ts": ts, "side": "S", "strike": strike, "state": state, "challenger": 23900.0, "pct": 81.0}
        live = SREngine("NIFTY", EXP.isoformat(), "spot", "T")
        monkeypatch.setattr(core.sr, "engine", lambda *a: live)
        key = core.sr.key("NIFTY", EXP.isoformat(), core.sr.default_basis)
        core.sr.events[key] = [row(at(DAY, 10, 20), "STRONG")]
        got = rows(h.events("NIFTY", EXP.isoformat()))
        assert [r[2] for r in got] == ["STRONG", "WTB", "STRONG"] and got[-1][0] == "14 10:20"
        # the chain was closed and is opened again later: only the missing minutes are asked for
        n = len(src.asked)
        clock["ms"] = at(DAY, 11, 0)
        core.loaded_at["NIFTY"] = clock["ms"] / 1000
        got = rows(await ready(h))
        assert [(r[0], r[1], r[2]) for r in got[1:]] == [("14 10:01", 24000.0, "WTB"), ("14 10:31", 23900.0, "SHIFT"), ("14 10:33", 23900.0, "STRONG")]
        assert key not in core.sr.events                                               # those minutes are in the history now
        assert (live.event_sides["S"].level, live.event_sides["S"].origin) == (23900.0, "TOP")    # the live engine goes on from there
        assert all(a[2] >= at(DAY, 10, 10) for a in src.asked[n:])
    asyncio.run(go())


def test_series_are_joined_without_duplicates():
    a = (np.array([1, 2, 3]), np.array([10.0, 20.0, 25.0]))
    t, v = sr_history._join(a, (np.array([3, 4]), np.array([30.0, 40.0])))
    assert t.tolist() == [1, 2, 3, 4] and v.tolist() == [10, 20, 30, 40]


def test_all_strikes_makes_the_events_again_from_every_strike(rig):
    h, core, src, clock = rig

    async def go():
        await ready(h)
        n = len(h.books[("NIFTY", EXP.isoformat())].legs)
        core.all_strikes.add("NIFTY")
        await ready(h)
        assert n == 42 and len(h.books[("NIFTY", EXP.isoformat())].legs) == 82 and not h.jobs
    asyncio.run(go())
