"""Days for the algo: loaded in pieces, the same levels as the historical view, news to the page, and the running session."""
from __future__ import annotations

import asyncio
import math
import types
from datetime import date, datetime

import numpy as np
import pytest

from app import algo_days, settings
from app.algo_days import AlgoDays
from app.algo_test import AlgoTests
from app.algos import expiry_lines as algo
from app.core import LiveCore
from app.orderflow.backfill import Backfill
from app.orderflow.config import load_settings
from app.orderflow.instruments import InstrumentStore
from app.orderflow.models import Instrument, OptType, Venue
from app.replay import ReplayService
from app.settings import IST
from app.sr_engine import SRConfig

S = load_settings()
DAY, PREV, EXP = date(2026, 12, 14), date(2026, 12, 11), date(2026, 12, 15)
MIN = 60_000


def at(d, h, m, s=0):
    return int(datetime(d.year, d.month, d.day, h, m, s, tzinfo=IST).timestamp() * 1000)


T0, T1 = at(DAY, 9, 15), at(DAY, 15, 30)
price_at = lambda t: 24000 + 60 * math.sin((t - T0) / 400_000) + 25 * math.sin((t - T0) / 1_700_000)      # swings through the lines all day


class Limiter:
    async def acquire(self):
        return None


class Source:
    """A whole session of a small chain; the highest strike of each side moves during the day. `until`: how far history reaches."""

    def __init__(self, store):
        self.store, self.futures, self._hist, self.asked, self.until = store, {}, Limiter(), [], T1

    def last_session_date(self, ex):
        return DAY

    def history_json(self, query):
        q = query["query"][0]
        a, b = (int(datetime.fromisoformat(q[k].replace("Z", "+00:00")).timestamp() * 1000) for k in ("startDate", "endDate"))
        step = 1000 if q["interval"] == "1s" else MIN
        self.asked.append((q["type"], q["interval"], tuple(q["fields"]), len(q["values"]), a, b))
        whole = [*range(at(PREV, 9, 15), at(PREV, 15, 30), step), *range(T0, self.until + 1, step)]
        ts = [t for t in whole if a <= t <= b]
        out = []
        for sym in q["values"]:
            if sym == "NIFTY":
                v = {f: [{"ts": t * 1_000_000, "v": round(price_at(t) * 100)} for t in ts] for f in q["fields"]}
            else:
                k, put = int(sym[:5]), sym.endswith("PE")

                def size(t):
                    top = (24000 if put else 24100) + 50 * (((t - T0) // 4_500_000) % 2 if t >= T0 else 0)
                    return 1000 - abs(k - top) * (3 if put else 2) + (t // 1000) % 7
                grow = lambda t: max(1, (t - (T0 if t >= T0 else at(PREV, 9, 15))) // 1000)
                one = {"cumulative_oi": lambda t: max(0, size(t)) * 10, "cumulative_volume": lambda t: max(0, size(t)) * grow(t),
                       "iv_mid": lambda t: 0.15}
                cum = one["cumulative_volume"]                      # the first tick_volume of a window holds everything before it
                one["tick_volume"] = lambda t: cum(t) if t == ts[0] else cum(t) - cum(t - step)
                v = {f: [{"ts": t * 1_000_000, "v": one.get(f, lambda t: 10000)(t)} for t in ts] for f in q["fields"]}
            out.append({sym: v})
        return {"result": [{"values": out}]}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    s = settings.load()
    monkeypatch.setattr(type(s), "data_dir", property(lambda self: tmp_path))
    core = LiveCore(s)
    insts = [Instrument(f"nubra:{k}{t}", Venue.NUBRA, "NSE", "NIFTY", f"{k}{t}", EXP, at(EXP, 15, 30), float(k), OptType(t), 65.0,
                        native={"asset_type": "INDEX_FO"}) for k in range(23000, 25001, 50) for t in ("CE", "PE")]
    src = Source(InstrumentStore(Venue.NUBRA).load(insts))
    rt = types.SimpleNamespace(source=src, backfill=Backfill(S, src))
    rp = ReplayService(core, types.SimpleNamespace(s=S, runtime_for=lambda u: rt))

    async def contracts(rt_, u, info, day):
        return insts, []
    monkeypatch.setattr(rp, "_contracts", contracts)

    class Last:
        async def get(self, symbol, day, future=None):
            return {"expiry": "2026-12-08", "close": 24010.0}
    return rp, src, Last()


CFG = algo.clean({"check": "side", "never_today": [], "use_chain": False, "exit_on_event": False, "exit_on": "index", "target_points": 25, "stop_points": 15})


def feed(d, prices, levels, job=None):
    job = job or algo.Run(d.start, CFG, d.last_expiry["close"], 10)
    job.feed(prices, levels)
    return job


async def collect(days, key, rise=5):
    out, job, shown = [], None, []
    async for d, prices, levels, live in days.stream(key, rise, lambda n, of: None):
        out.append((d, prices, levels, live))
        job = feed(d, prices, levels, job)
        shown.append(len(job.trades))
    job.finish()
    return out, job.view(), shown


def small(levels, rise=5):
    """What an algo uses of the historical view's levels."""
    def one(side):
        e = next(x for x in side["events"] if x["rises"] is None or rise in x["rises"])
        return side["strike"], e["state"], e["origin"], e["challenger"] if e["state"] in ("WTT", "WTB") else None, e["moving"]
    return None if levels is None else tuple(one(levels[s]) for s in ("support", "resistance"))


def test_pieces_give_the_levels_and_trades_of_the_historical_view(rig, monkeypatch):
    rp, src, last = rig
    monkeypatch.setattr(algo_days.time, "time", lambda: at(DAY, 20, 0) / 1000)

    async def go():
        key = rp.key("NIFTY", DAY.isoformat(), "current", "10")
        days = AlgoDays(rp, last)
        out, view, shown = await collect(days, key)
        assert len(out) == 3 and not any(x[3] for x in out)                                   # three pieces, nothing live
        assert len(view["trades"]) > 5 and 0 < shown[0] < len(view["trades"])                 # trades are there before the day is loaded
        asked = list(src.asked)
        options = [x for x in asked if x[0] == "OPT" and x[1] == "1s"]
        assert all(x[2] == ("cumulative_oi", "cumulative_volume", "l1bid", "l1ask") and x[3] <= 10 for x in options)
        # tested again: from memory; after a restart: from disk; other rise: from disk
        assert (await collect(days, key))[1] == view and (await collect(AlgoDays(rp, last), key))[1] == view and src.asked == asked
        # the historical view's own levels
        while rp.status(key)["state"] == "running":
            await asyncio.sleep(0.02)
        ds = rp.get(key)
        mine = [x for o in out for x in o[2]]
        assert [small(x) for x in mine] == [small(x) for x in ds.derived["sr"]]
        # looking further past the price is another calculation from the same saved data
        wide = [x async for x in days.stream(key, 5, lambda *a: None, 3)]
        assert [small(x) for w in wide for x in w[2]] != [small(x) for x in mine]
        assert (await collect(days, key))[1] == view
        prices = np.concatenate([o[1] for o in out])
        assert prices.size == (T1 - T0) // 1000 + 1
        whole = algo.run(types.SimpleNamespace(start=T0, price=prices, levels=ds.derived["sr"], level_step=10, expiry_close=24010.0), CFG)
        assert whole == view
        # and from a day the historical view has saved
        days = AlgoDays(rp, last)
        days._path(key).unlink()
        n = len(src.asked)
        assert (await collect(days, key))[1] == view and len(src.asked) == n
    asyncio.run(go())


def test_the_cut_into_pieces_does_not_matter():
    levels = [{s: {"strike": 24000.0 + 100 * (s == "resistance"), "events": [{"state": "STRONG", "origin": "BOTTOM" if i // 300 % 2 else "TOP",
              "challenger": None, "moving": False, "rises": None}]} for s in ("support", "resistance")} for i in range(2251)]
    price = [price_at(T0 + s * 1000) for s in range(22501)]
    whole = algo.Run(T0, CFG, 24010.0, 10)
    whole.feed(price, levels)
    cut, s = algo.Run(T0, CFG, 24010.0, 10), 0
    for n in (1, 9, 59, 60, 61, 500, 7, 10_000, 30_000):
        cut.feed(price[s:s + n], levels[-(-s // 10):-(-min(s + n, 22501) // 10)])
        s += n
    assert cut.view() == whole.view() and len(whole.trades) > 5


def test_an_open_trade_shows_its_profit_until_it_closes():
    bull = {s: {"strike": 23900.0 if s == "support" else 24200.0, "events": [{"state": "WTT", "origin": None, "challenger": 1, "moving": False, "rises": None}]}
            for s in ("support", "resistance")}
    r = algo.Run(T0, algo.clean({"from_time": "09:15", "target_points": 40, "stop_points": 20}), 24010.0, 10)
    r.feed([24000, 23980], [bull])
    v = r.view()
    assert v["trades"] == [] and (v["open"]["action"], v["open"]["entry"], v["open"]["points"], v["open"]["result"]) == ("BUY", 23980, 0, "OPEN")
    assert v["summary"]["trades"] == 0
    r.feed([23995], [])
    assert (r.view()["open"]["points"], r.view()["open"]["exit"], r.view()["at"]) == (15, 23995, T0 + 2000)
    r.feed([float("nan"), 24021], [])
    v = r.view()
    assert v["open"] is None and v["trades"][0]["result"] == "TARGET" and v["trades"][0]["points"] == 41 and "way" not in v["trades"][0]


def test_the_page_gets_news_at_once_and_only_what_changed(rig, monkeypatch):
    rp, src, last = rig
    monkeypatch.setattr(algo_days.time, "time", lambda: at(DAY, 20, 0) / 1000)

    async def go():
        svc = AlgoTests(rp, last)
        run = svc.start("nifty", [DAY.isoformat()], algo.ID, CFG)
        assert run["days"][0]["state"] == "waiting" and run["state"] == "running"
        have, states, counts = run, [], []
        day = dict(run["days"][0])
        while have["state"] == "running":
            v = have["v"]
            have = await svc.wait(svc.runs[run["id"]], v)
            assert have["v"] > v
            for d in have["days"]:
                day.update(d)
            states.append(day["state"])
            if day["state"] == "testing" and day.get("trades"):
                counts.append(len(day["trades"]))
        assert have["state"] == "done" and day["state"] == "done" and {"loading", "testing"} <= set(states)
        assert 0 < counts[0] < len(day["trades"])                                          # trades were shown while the day was loading
        assert svc.view(svc.runs[run["id"]])["days"][0]["trades"] == day["trades"] and have["total"]["trades"] == len(day["trades"])
        assert svc.view(svc.runs[run["id"]], have["v"])["days"] == []
        # a price that only moves the open trade does not send the trades again
        r = svc.runs[run["id"]]
        r["state"] = "running"
        svc._set(r, r["days"][0], open={"points": 3}, at=5)
        assert set(svc.view(r, have["v"])["days"][0]) == {"date", "state", "open", "at", "progress", "summary", "ignored"}
    asyncio.run(go())


def test_stop_and_a_new_start_end_the_old_run(rig, monkeypatch):
    rp, src, last = rig
    monkeypatch.setattr(algo_days.time, "time", lambda: at(DAY, 20, 0) / 1000)

    async def go():
        svc = AlgoTests(rp, last)
        a = svc.start("nifty", [DAY.isoformat()], algo.ID, CFG)
        await asyncio.sleep(0.05)
        waiting = asyncio.create_task(svc.wait(svc.runs[a["id"]], svc.runs[a["id"]]["v"]))
        await asyncio.sleep(0)
        svc.stop(a["id"])
        out = await asyncio.wait_for(waiting, 1)
        assert out["state"] == "stopped" and svc.runs[a["id"]]["days"][0]["state"] == "stopped"
    asyncio.run(go())


def test_the_running_session_goes_on_live_without_history_requests(rig, monkeypatch):
    rp, src, last = rig
    src.until = at(DAY, 11, 0)                                                                # Nubra's history ends here
    clock = {"ms": at(DAY, 11, 0, 20)}
    monkeypatch.setattr(algo_days.time, "time", lambda: clock["ms"] / 1000)
    monkeypatch.setattr("app.replay.time.time", lambda: clock["ms"] / 1000)
    core = rp.core
    core.loaded_symbols.add("NIFTY")
    monkeypatch.setattr(core.sr, "_price", lambda sym, basis: price_at(clock["ms"]))
    chain = lambda top: {float(k): (1000.0 - abs(k - top), 5000.0 - abs(k - top)) for k in range(23500, 24501, 50)}
    monkeypatch.setattr(core.sr, "_vals", lambda sym, exp: (chain(24100), chain(24000)))
    real = asyncio.sleep

    async def sleep(s, *a):
        if 0 < s <= 1.02 and s > 0.0201:                                                      # the wait for the next live second
            clock["ms"] += 1000 if clock["ms"] < at(DAY, 11, 2) else 3600_000
            s = 0
        await real(s, *a)
    monkeypatch.setattr(algo_days.asyncio, "sleep", sleep)

    async def go():
        key = rp.key("NIFTY", DAY.isoformat(), "current", "10")
        days = AlgoDays(rp, last)
        out, n = [], None
        async for d, prices, levels, live in days.stream(key, 5, lambda *a: None):
            if live and n is None:
                n = len(src.asked)
            out.append((prices, levels, live))
        history = sum(p.size for p, _, live in out if not live)
        assert history == (src.until - T0) // 1000 + 1
        follow = [x for x in out if x[2]]
        assert len(follow) >= 100 and len(src.asked) == n                                     # live: not one more request
        assert follow[0][0].size == 20 and np.isnan(follow[0][0][:-1]).all() and follow[0][0][-1] == price_at(at(DAY, 11, 0, 20))
        secs, steps = sum(p.size for p, *_ in out), sum(len(lv) for _, lv, _ in out)
        assert steps == -(-secs // 10)                                                        # one level per 10 seconds, also over the gap
        assert key not in {k for k, *_ in days.memory} and not days._path(key).exists()        # an unfinished day is not kept
    asyncio.run(go())


def test_wrong_index_prices_are_left_out_wherever_the_day_comes_from(rig, monkeypatch):
    """The index shows 60 points less for 20 seconds while the options stay: the algo does not see it, the levels do as before."""
    rp, src, last = rig
    monkeypatch.setattr(algo_days.time, "time", lambda: at(DAY, 20, 0) / 1000)
    bad = range(at(DAY, 12, 0), at(DAY, 12, 0, 20), 1000)
    real = src.history_json

    def history(query):
        out, q = real(query), query["query"][0]
        for d in out["result"][0]["values"]:
            for sym, v in d.items():
                if sym == "NIFTY" and "close" in v:
                    v["close"] = [{**x, "v": x["v"] - 6000} if x["ts"] // 1_000_000 in bad else x for x in v["close"]]
                for f in ("l1bid", "l1ask"):
                    if f in v:                                                                # put and call differ by what the index is above the strike
                        k = int(sym[:5])
                        v[f] = [{**x, "v": round((100 + (price_at(x["ts"] // 1_000_000) - k) * (0.5 if sym.endswith("CE") else -0.5)) * 100)} for x in v[f]]
        return out
    src.history_json = history

    async def go():
        key = rp.key("NIFTY", DAY.isoformat(), "current", "10")
        days = AlgoDays(rp, last)
        out, view, _ = await collect(days, key)
        assert len({x[2] for x in src.asked if x[0] == "OPT" and x[1] == "1s"}) == 1                 # no request of its own for the check
        quotes = out[-1][0].quotes.data.copy()
        prices = np.concatenate([o[1] for o in out])
        gone = np.flatnonzero(np.isnan(prices))
        assert gone.tolist() == [(t - T0) // 1000 for t in bad] and out[-1][0].ignored == 20
        n = len(src.asked)
        again = await collect(days, key)                                                      # memory
        assert again[1] == view and again[0][0][0].ignored == 20
        disk = await collect(AlgoDays(rp, last), key)
        assert disk[1] == view and len(src.asked) == n
        assert all(np.array_equal(x[0][-1][0].quotes.data, quotes) for x in (again, disk)) and (quotes[:, :, 100:] > 0).any()
        while rp.status(key)["state"] == "running":                                           # a day of the historical view
            await asyncio.sleep(0.02)
        days = AlgoDays(rp, last)
        days._path(key).unlink()
        full = await collect(days, key)
        assert full[1] == view and np.array_equal(np.concatenate([o[1] for o in full[0]]), prices, equal_nan=True)
    asyncio.run(go())


def test_the_percentage_of_a_wtt_strike_is_compared_with_the_past():
    """Support 24,000; the put strike above it goes from 80 % to 90 %, stays there and falls again. OI and volume alike."""
    strikes = [23900.0, 23950.0, 24000.0, 24050.0, 24100.0]
    d = types.SimpleNamespace(symbol="NIFTY", date=DAY, expiry=EXP, strikes=np.array(strikes), n=10)

    def run(trend, pcts):
        maker, out = algo_days.Levels(SRConfig(), d, 5, trend), []
        for m, pct in enumerate(pcts):
            puts = {k: (1000, 1000) if k == 24000 else (pct * 10, pct * 10) if k == 24050 else (100, 100) for k in strikes}
            out.append(maker.at(T0 + m * MIN, 24030.0, {k: (1000, 1000) if k == 24100 else (100, 100) for k in strikes}, puts)["support"]["events"][0])
        return out
    path = [80] * 5 + [90] * 20 + [85] * 5
    got = run(10, path)
    assert {e["state"] for e in got[1:]} == {"WTT"} and got[-1]["challenger"] == 24050
    assert [got[m]["trend"] for m in (4, 5, 14, 15, 24, 25)] == ["flat", "rising", "rising", "flat", "flat", "falling"]
    assert {e["trend"] for e in run(0, path)} == {None} and run(10, [80] * 5 + [80.9] * 5)[-1]["trend"] == "flat"


def test_steady_compares_with_the_longer_time_once_the_level_is_that_old():
    """Support 24,000 (24,050 from minute 40 on); the strike above it goes from 80 % to 85 % at minute 5."""
    strikes = [23900.0, 23950.0, 24000.0, 24050.0, 24100.0]
    d = types.SimpleNamespace(symbol="NIFTY", date=DAY, expiry=EXP, strikes=np.array(strikes), n=10)

    def run(hold):
        maker, out = algo_days.Levels(SRConfig(), d, 5, 10, 0, hold), []
        for m in range(65):
            top, other = (24050, 24000) if m >= 40 else (24000, 24050)
            puts = {k: (1000, 1000) if k == top else ((800, 800) if m < 5 else (850, 850)) if k == other else (100, 100) for k in strikes}
            out.append(maker.at(T0 + m * MIN, 24030.0, {k: (1000, 1000) if k == 24100 else (100, 100) for k in strikes}, puts)["support"]["events"][0])
        return out
    got = run(20)
    assert got[19]["steady"] is None and [got[m]["steady"][0] for m in (20, 24, 25, 39)] == ["rising", "rising", "flat", "flat"]
    assert [got[m]["trend"] for m in (20, 25)] == ["flat", "flat"] and got[25]["steady"][1] == "flat"           # the strike above, as well
    assert got[45]["steady"] is got[60]["steady"] is None and got[61]["steady"][2] == "flat"                    # the level moved at minute 41
    assert {e["steady"] for e in run(0)} == {None}


def test_the_strongest_strikes_above_and_below_are_followed():
    """Support 24,000, then 24,050 from minute 5 on."""
    strikes = [23900.0, 23950.0, 24000.0, 24050.0, 24100.0]
    d = types.SimpleNamespace(symbol="NIFTY", date=DAY, expiry=EXP, strikes=np.array(strikes), n=10)

    def run(steps, other=None):
        maker, out = algo_days.Levels(SRConfig(), d, 5, 10), []
        for m, oi in enumerate(steps):
            puts = {k: (float(oi.get(k, 100)), float((other or steps)[m].get(k, 100))) for k in strikes}
            s = maker.at(T0 + m * MIN, 24030.0, {k: (1000, 1000) if k == 24100 else (100, 100) for k in strikes}, puts)["support"]
            out.append((s["strike"], s["events"][0]["up"], s["events"][0]["down"]))
        return out
    still = [{24000: 1000, 24050: 300, 23950: 300}] * 3
    assert run(still)[-1] == (24000, "flat", "flat")
    assert run(still + [{24000: 1000, 24050: 295, 23950: 400}])[-1] == (24000, "flat", "rising")
    assert run(still + [{24000: 1000, 24050: 250, 23950: 300}])[-1] == (24000, "falling", "flat")
    # OI alone gains: enough, and it is not compared with the volume
    assert run(still + [{24000: 1000, 24050: 300, 23950: 400}], still + [{24000: 1000, 24050: 300, 23950: 300}])[-1][2] == "rising"
    # after a shift the old level is compared with the moment of the shift, not with the time when it was the level
    moved = still + [{24000: 1000, 24050: 1100}] * 4
    got = run(moved)
    assert got[-1] == (24050, None, "flat")       # no strike above it is looked at
    assert run(moved + [{24000: 1060, 24050: 1100}])[-1] == (24050, None, "rising") and run(moved + [{24000: 900, 24050: 1100}])[-1] == (24050, None, "falling")


def test_where_the_oi_moves():
    """CE from 25,000 up and PE from 25,000 down, 50 apart; price 24,990. First OI of the day, then more at some strikes."""
    calls, puts = {25000.0: 1000, 25050.0: 1000, 25100.0: 1000}, {24900.0: 1000, 24950.0: 1000, 25000.0: 1000}

    def run(*steps, minutes=10, price=24990.0):
        o = algo_days.OIShift(minutes, SRConfig(), 50.0)
        return [o.at(T0 + m * MIN, price, *({k: (float(v), 1.0) for k, v in {**side, **more}.items()} for side, more in zip((calls, puts), x))) for m, x in enumerate(steps)]
    same = ({}, {})
    assert run(same, same)[-1] == ((0, 0), (0, 0))
    assert run(same, ({25100.0: 1500}, {24900.0: 1500}))[-1][0] == (1, -1)                                    # both away from the price
    assert run(same, ({25000.0: 1500}, {25000.0: 1500}))[-1][0] == (-1, 1)                                    # both to the price
    assert run(same, ({25100.0: 1100}, {}))[-1][0] == (0, 0)                                                  # 1.6 points: stable
    # OI change: what was added first at 25,000 and then at 25,100. By all OI the last minute still is "up"
    a, b = ({25000.0: 1200}, {}), ({25000.0: 1200, 25100.0: 1900}, {})
    assert run(same, a)[-1][1] == (0, 0) and run(a, a, b, minutes=1)[-1][1] == (0, 0)                         # nothing to compare with yet
    assert run(same, a, b, minutes=1)[-1] == ((1, 0), (1, 0))
    # after the minutes it is compared with the new place: stable again
    assert [x[0][0] for x in run(same, b, b, b, minutes=1)] == [0, 1, 0, 0]
    # a moving price alone shifts nothing, and no OI is no shift
    o = algo_days.OIShift(10, SRConfig(), 50.0)
    book = [{k: (float(v), 1.0) for k, v in x.items()} for x in (calls, puts)]
    assert [o.at(T0 + m * MIN, p, *book) for m, p in enumerate((24990.0, 25060.0, 24910.0))] == [((0, 0), (0, 0))] * 3
    assert o.at(T0 + 4 * MIN, 24990.0, {}, {}) == ((0, 0), (0, 0))
