"""One-session backfill on REAL captured Nubra 1-second history (tests/fixtures/nubra/*/hist1s_*)."""
from __future__ import annotations

import asyncio
from datetime import date

import numpy as np
import pytest

from app.orderflow.backfill import Backfill, Trades, classify_seconds, parse
from app.orderflow.config import load_settings
from app.orderflow.flow import UnderlyingFlow
from app.orderflow.instruments import InstrumentStore
from app.orderflow.models import OptionQuote, Venue
from app.orderflow.normalize import nubra as nb

S = load_settings()
S = S.model_copy(update={"backfill": S.backfill.model_copy(update={"settle_s": 0, "lag_retry_s": 0})})
SYMS = ("NIFTY26D1525900CE", "NIFTY26D1525900PE")


class Limiter:
    async def acquire(self):
        return None


class Source:
    """The parts of NubraSource the backfill uses, answering from the fixtures."""

    def __init__(self, fx, store, lists=True):
        self.store, self.futures, self._hist, self.lists = store, {}, Limiter(), lists
        self.bodies = {"NIFTY": fx.load("hist1s_NIFTY_index"), **{s: fx.load(f"hist1s_{s}") for s in SYMS}}
        self.asked = []

    def last_session_date(self, exchange):
        return date(2026, 12, 11)

    def history_json(self, query):
        values = query["query"][0]["values"]
        self.asked.append(values)
        if len(values) > 1 and not self.lists:
            values = values[:1]
        return {"result": [{"values": [d for s in values for d in self.bodies[s]["result"][0]["values"]]}]}


@pytest.fixture
def setup(nubra_fx):
    master = nb.instruments(nubra_fx.load("instruments_NIFTY"))
    store = InstrumentStore(Venue.NUBRA).load(master.values())
    insts = [next(i for i in master.values() if i.symbol == s) for s in SYMS]
    src = Source(nubra_fx, store)
    idx_t, idx_p = parse(src.bodies["NIFTY"])["NIFTY"]["close"]

    def flow(live_at):
        f = UnderlyingFlow(S, "india", "NIFTY", store)
        f.set_expiries([insts[0].expiry])
        f.set_keys(frozenset(i.key for i in insts))
        f.spot = float(idx_p[-1]) / 100
        for i in insts:
            f.on_event(OptionQuote(i.key, live_at, ltp=100.0, volume=1_000_000, source="chain"))
        return f
    return src, insts, flow, idx_t, idx_p / 100


def volume(f, tf="1m"):
    return sum(c.volume for c in f.fp.series(tf))


def expected(src, insts, idx_t, idx_p, until):
    out = 0.0
    for i in insts:
        tr = classify_seconds(i, parse(src.bodies[i.symbol])[i.symbol], idx_t, idx_p, 0.065, int(idx_t[-1]))
        out += float((tr.units * tr.delta)[tr.t < until].sum()) / i.lot_size
    return out


async def run(bf, f):
    bf.start("NIFTY", f)
    await bf.jobs["NIFTY"]
    assert bf.state["NIFTY"]["state"] == "done", bf.state


def test_fills_every_timeframe_and_the_profiles(setup):
    src, insts, make, idx_t, idx_p = setup
    f, bf = make(int(idx_t[-1]) + 5000), Backfill(S, src)
    asyncio.run(run(bf, f))
    want = expected(src, insts, idx_t, idx_p, 10 ** 15)
    assert want > 0
    for tf in S.orderflow.timeframes:
        assert volume(f, tf) == pytest.approx(want)
    assert src.asked == [["NIFTY"], sorted(SYMS)] or src.asked == [["NIFTY"], list(SYMS)]        # two requests in all
    c = f.fp.series("1m")[3]
    d = c.to_dict(3.0)
    assert d["backfilled"] and d["l"] <= d["c"] <= d["h"] and all(x["val"]["bull"] >= 0 for x in d["cells"].values())
    assert sum(x["val"]["bull"] + x["val"]["bear"] for x in d["cells"].values()) > 0
    p = f.profile_candle("1m", c.ts_ms)
    assert p["TOTAL"]["volume"]["dq"] == pytest.approx(c.volume) and p["delta"] == pytest.approx(c.delta)
    day = f.fp.day_totals()
    assert day["date"] == "2026-12-11" and day["buy"] + day["sell"] == pytest.approx(want, abs=0.02)
    assert day["delta"] == pytest.approx(sum(c.delta for c in f.fp.series("1m")), abs=0.02)
    assert not f.profile.pending                                           # a later live OI change must not touch history


def test_stops_where_live_begins_and_never_counts_twice(setup):
    src, insts, make, idx_t, idx_p = setup
    live_at = int(idx_t[600])
    f, bf = make(live_at), Backfill(S, src)

    async def go():
        await run(bf, f)
        once = volume(f)
        assert once == pytest.approx(expected(src, insts, idx_t, idx_p, live_at))
        n = len(src.asked)
        await run(bf, f)                                                    # nothing missing: no request, no change
        assert volume(f) == once and len(src.asked) == n
        # an option leaves the strike window and returns later: only the time it was away is added
        ce, pe = insts
        f._seen_ms = int(idx_t[800])
        f.set_keys(frozenset([pe.key]))
        f.set_keys(frozenset([ce.key, pe.key]))
        f.on_event(OptionQuote(ce.key, int(idx_t[1000]), ltp=100.0, volume=2_000_000, source="chain"))
        await run(bf, f)
        tr = bf.hist["NIFTY"].trades[ce.key]
        away = (tr.t >= idx_t[800]) & (tr.t < idx_t[1000])
        assert volume(f) - once == pytest.approx(float((tr.units * tr.delta)[away].sum()) / ce.lot_size)
        assert len(src.asked) == n                                          # already in memory
        # reopening the chart uses what was fetched
        g = make(live_at)
        await run(bf, g)
        assert volume(g) == pytest.approx(once) and len(src.asked) == n
    asyncio.run(go())


def test_changed_choice_starts_again_and_single_symbol_fallback(setup):
    src, insts, make, idx_t, idx_p = setup
    src.lists = False                                                       # Nubra answers only the first symbol
    f, bf = make(int(idx_t[-1]) + 5000), Backfill(S, src)
    asyncio.run(run(bf, f))
    want = volume(f)
    assert want == pytest.approx(expected(src, insts, idx_t, idx_p, 10 ** 15))
    assert [len(x) for x in src.asked] == [1, 2, 1, 1] and bf.batch == 1
    f.reset_history()
    assert volume(f) == 0
    asyncio.run(run(bf, f))
    assert volume(f) == pytest.approx(want) and src.asked[4:] == [["NIFTY"]]    # only the index top-up


def test_oi_change_books_money_flow(setup):
    src, insts, make, idx_t, idx_p = setup
    minute = np.arange(0, len(idx_t), 60)
    src.bodies[SYMS[0]]["result"][0]["values"][0][SYMS[0]]["cumulative_oi"] = \
        [{"ts": int(idx_t[k]) * 1_000_000, "v": 1_000_000 + 6500 * n} for n, k in enumerate(minute)]
    f, bf = make(int(idx_t[-1]) + 5000), Backfill(S, src)
    asyncio.run(run(bf, f))
    p = f.profile_candle("1m", f.fp.series("1m")[5].ts_ms)
    assert p["CE"]["oi"]["change_lots"] == pytest.approx(100)               # 6,500 units / lot 65
    assert p["CE"]["money"]["added"] > 0 and p["PE"]["money"]["added"] == 0


def oi_trades(t0, end=10**15):
    a = lambda *x: np.array(x, float)
    ms = lambda *x: np.array(x, np.int64) + t0
    # trades at 10 s (delta 0.5) and 70 s (0.4); OI 1000 -> 1300 (20 s) -> 1200 (80 s) -> 1260 (200 s, a minute without trades)
    return Trades(ms(10_000, 70_000), a(65, 65), a(100, 100), np.array([1, -1]), a(0.5, 0.4), a(25900, 25900),
                  ms(0, 20_000, 80_000, 200_000), a(1000, 1300, 1200, 1260), end)


def gained(f, t, tf="1m"):
    p = f.profile_candle(tf, t)
    return None if p is None else (round(p["PE"]["oi"]["change_dw"], 6), round(p["CE"]["oi"]["change_dw"], 6))


def test_delta_weighted_oi_counts_every_change_once(setup):
    src, insts, flow, *_ = setup
    ce, pe = insts
    t0 = 1_797_000_000_000 - 1_797_000_000_000 % 300_000
    f = flow(t0 + 3_600_000)
    f.add_history(pe, oi_trades(t0))
    f.add_history(pe, oi_trades(t0))                                       # asked again: nothing twice
    assert [gained(f, t0 + m * 60_000) for m in range(4)] == [(150, 0), (-40, 0), None, (24, 0)]
    f.add_history(ce, oi_trades(t0))
    assert gained(f, t0, "5m") == (134, 134)
    g = flow(t0 + 100_000)                                                 # live since 100 s: the rest is counted live
    g.add_history(pe, oi_trades(t0))
    assert gained(g, t0, "5m") == (110, 0)
    h = flow(t0 + 3_600_000)                                               # the running candle of the historical view
    d = oi_trades(t0)
    h.add_history(pe, Trades(d.t[:0], d.units[:0], d.price[:0], d.side[:0], d.delta[:0], d.spot[:0], d.oi_t, d.oi, t0 + 200_000), d, t0 + 180_000)
    assert gained(h, t0 + 180_000) == (24, 0) and gained(h, t0) is None


def test_live_oi_uses_the_same_units_and_a_returning_option_starts_again(setup):
    src, insts, flow, *_ = setup
    pe, t0 = insts[1], 1_797_000_000_000 - 1_797_000_000_000 % 60_000
    f = flow(t0)
    f.profile.on_oi(t0, pe, 1000.0, 100.0, 0.5)
    f.profile.on_oi(t0 + 1000, pe, 1300.0, 100.0, 0.5)
    assert gained(f, t0) == (150, 0)
    f.set_keys(frozenset())                                                # out of the strike window ...
    f.set_keys(frozenset(i.key for i in insts))
    f.profile.on_oi(t0 + 2000, pe, 9000.0, 100.0, 0.5)                     # ... and back: a baseline, not +7,700
    assert gained(f, t0) == (150, 0) and f.profile_now()["PE"]["oi_lots"] == pytest.approx(9000 / pe.lot_size)
