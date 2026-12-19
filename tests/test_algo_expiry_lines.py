"""The events + last expiry lines algo on hand-made price paths, and the test runner around it."""
from __future__ import annotations

import asyncio
import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.algo_test import AlgoTests
from app.algos import expiry_lines as algo
from app.settings import IST

T0 = int(datetime.datetime(2026, 12, 11, 9, 15, tzinfo=IST).timestamp() * 1000)
CLOSE = 25020                                        # lines around 25,000: 24,990 and 25,050
BULL, BEAR = {"state": "STRONG", "origin": "BOTTOM"}, {"state": "STRONG", "origin": "TOP"}


def side(state="STRONG", origin=None, moving=False, rises=None, strike=25000.0, challenger=None):
    return {"strike": strike, "events": [{"state": state, "origin": origin, "prev": None, "challenger": challenger, "pct": None,
                                           "metric": "oi", "moving": moving, "rises": rises}]}


def levels(s=BULL, r=BULL):
    """Support strike 24,900 and resistance strike 25,100 unless given: the lines below 25,000 are nearer to the support."""
    return {"support": side(**{"strike": 24900.0, **s}), "resistance": side(**{"strike": 25100.0, **r})}


def day(minutes, *lv, close=CLOSE):
    """One price per minute, held for its 60 seconds; `lv`: the levels per minute, the last one stays."""
    lv = lv or (levels(),)
    return SimpleNamespace(start=T0, price=[p for p in minutes for _ in range(60)], level_step=10, expiry_close=close,
                           levels=[lv[min(m, len(lv) - 1)] for m in range(len(minutes)) for _ in range(6)])


def go(d, **cfg):
    return algo.run(d, algo.clean({"from_time": "09:15", **cfg}))


def brief(r):
    return [(t["action"], t["line"], t["entry"], t["target"], t["exit"], t["result"], t["points"]) for t in r["trades"]]


def why(r):
    return [(n["action"], n["line"], n["reason"]) for n in r["notes"]]


def test_there_are_11_events_for_each_side():
    assert len(algo.EVENTS) == 22 and sorted({k[0] for k in algo.EVENTS}) == ["R", "S"]
    assert (algo.EVENTS["S_STRONG"], algo.EVENTS["R_STRONG"], algo.EVENTS["S_BOTTOM_WTB"], algo.EVENTS["R_TOP_WTT"]) == (1, -1, -1, 1)
    assert len(algo.DEFAULTS["bullish"]) == len(algo.DEFAULTS["bearish"]) == 11


def test_a_line_is_support_from_above_and_resistance_from_below():
    assert brief(go(day([25000, 24989, 25052]))) == [("BUY", 24990, 24989, 25050, 25052, "TARGET", 63)]
    assert brief(go(day([25000, 25051, 24988], levels(BEAR, BEAR)))) == [("SELL", 25050, 25051, 24990, 24988, "TARGET", 63)]


def test_both_events_must_agree_or_only_the_own_side():
    mixed = levels(BULL, BEAR)
    r = go(day([25000, 24989], mixed))
    assert r["trades"] == [] and why(r) == [("BUY", 24990, "EVENTS")]
    assert brief(go(day([25000, 24989, 25052], mixed), check="side"))[0][0] == "BUY"
    assert go(day([25000, 24989], levels(BEAR, BULL)), check="side")["trades"] == []


def test_own_side_but_never_against_a_run():
    e = lambda state, origin=None: {"state": state, "origin": origin}
    buy = lambda s, r, **kw: go(day([25000, 24989, 25052], levels(s, r)), check="guard", **kw)
    sell = lambda s, r, **kw: go(day([25000, 25051, 24988], levels(s, r)), check="guard", **kw)
    for other in (e("STRONG", "TOP"), e("WTB", "TOP")):                                                       # Blood Bath, 2x Blood Bath
        assert why(buy(e("WTT"), other))[0] == ("BUY", 24990, "BLOOD BATH")
    for other in (e("SHIFT", "TOP"), e("WTB"), e("WTB", "BOTTOM"), e("STRONG")):                              # bearish, but not a run: own side only
        assert len(buy(e("WTT"), other)["trades"]) == 1
    for other in (e("STRONG", "BOTTOM"), e("WTT", "BOTTOM")):                                                 # Bull Run, 2x Bull Run
        assert why(sell(other, e("WTB")))[0] == ("SELL", 25050, "BULL RUN")
    for other in (e("SHIFT", "BOTTOM"), e("WTT"), e("WTT", "TOP")):
        assert len(sell(other, e("WTB"))["trades"]) == 1
    # by the signal itself: also when the event was moved to another list, and on the own side
    moved = [k for k in algo.DEFAULTS["bullish"] if k != "S_BOTTOM_STRONG"]
    assert why(sell(e("STRONG", "BOTTOM"), e("WTB"), bullish=moved))[0][2] == "BULL RUN"
    assert why(buy(e("STRONG", "TOP"), e("WTT"), bullish=["S_TOP_STRONG"], bearish=[]))[0][2] == "BLOOD BATH"


def test_a_price_that_jumped_over_the_line_is_no_touch():
    """SENSEX, 17 Dec 2026, 12:17:44: from 83,476.31 to 83,525.20 in a second, 45 points past the line at 83,479.77."""
    r = algo.Run(T0, algo.clean({"from_time": "09:15"}), 83839.77, 10)
    far = levels({**BEAR, "strike": 83000.0}, {**BEAR, "strike": 83600.0})
    r.feed([83476.31, 83525.20], [far])
    assert r.trade is None and why(r.view()) == [("SELL", 83479.77, "JUMPED")]
    r = algo.Run(T0, algo.clean({"from_time": "09:15"}), 83839.77, 10)
    r.feed([83476.31, 83495.0], [far])
    assert r.trade["entry"] == 83495.0                                                                        # 15 points: a fast but tradable touch


def test_the_chosen_events_decide():
    path = [25000, 24989, 25052]
    everything = algo.DEFAULTS["bullish"]
    assert go(day(path), bullish=[k for k in everything if k != "S_BOTTOM_STRONG"])["trades"] == []          # taken off the list
    assert len(go(day(path), bullish=["S_BOTTOM_STRONG", "R_BOTTOM_STRONG"])["trades"]) == 1                  # only these two
    moved = {"bullish": [k for k in everything if not k.endswith("BOTTOM_STRONG")], "bearish": ["S_BOTTOM_STRONG", "R_BOTTOM_STRONG"]}
    assert brief(go(day([25000, 25051, 24988]), **moved))[0][0] == "SELL"                                     # moved to the other list


def test_new_trades_only_between_the_two_times():
    path = [25000, 24989, 25000, 24989, 25052]                                                                # touches at 09:16 and 09:18
    at = lambda **t: [x["entry_time"] - T0 for x in go(day(path), target_points=200, **t)["trades"]]
    assert [at(), at(from_time="09:17"), at(from_time="09:18"), at(to_time="09:16")] == [[60_000], [180_000], [180_000], []]
    r = go(day([25000, 24989, 24995, 25052]), to_time="09:17")                                                # an open trade runs on
    assert (r["trades"][0]["result"], r["trades"][0]["exit_time"] - T0) == ("TARGET", 180_000)


def test_own_target_and_stop_points():
    assert brief(go(day([25000, 24990, 25010, 25015]), target_points=20)) == [("BUY", 24990, 24990, 25010, 25010, "TARGET", 20)]
    assert brief(go(day([25000, 24990, 24975]), stop_points=15)) == [("BUY", 24990, 24990, 25050, 24975, "STOP", -15)]
    assert go(day([25000, 24990, 24500]))["trades"][0]["result"] == "DAY END"                                # 0 = no stop


def test_the_event_turning_closes_only_when_asked():
    lv = [levels()] * 2 + [levels(BEAR, BULL)]
    path = [25000, 24990, 24985, 25052]
    assert go(day(path, *lv))["trades"][0]["result"] == "TARGET"
    assert brief(go(day(path, *lv), exit_on_event=True))[0][5:] == ("EVENT", -5)
    unused = {"exit_on_event": True, "bearish": [k for k in algo.DEFAULTS["bearish"] if k != "S_TOP_STRONG"]}
    assert go(day(path, *lv), **unused)["trades"][0]["result"] == "TARGET"                                   # an unused event closes nothing


def test_lines_are_used_one_by_one_and_again_after_a_candle_closed_back():
    r = go(day([25000, 24989, 24965, 24959]), stop_points=20)
    assert [(t["line"], t["result"]) for t in r["trades"]] == [(24990, "STOP"), (24960, "DAY END")]
    price = [25000] * 60 + [24990, 24974] + [24991, 24989] * 29 + [24995] * 60 + [24989] * 60
    d = SimpleNamespace(start=T0, price=price, level_step=10, levels=[levels()] * 24, expiry_close=CLOSE)
    assert [t["entry_time"] - T0 for t in go(d, stop_points=15)["trades"]] == [60_000, 180_000]


def test_the_outermost_line_needs_own_target_points():
    top = day([25475, 25469, 25500], levels({**BULL, "strike": 25450.0}, {**BULL, "strike": 25600.0}))                                                                          # 25,470 is the highest line
    assert why(go(top))[0] == ("BUY", 25470, "NO TARGET") and brief(go(top, target_points=20))[0][4:] == (25500, "TARGET", 31)
    assert len(algo.expiry_lines(300)) == 2 * 13 and algo.expiry_lines(None) == []                            # no prices at or below zero


def test_unsettled_and_missing_levels_do_not_trade():
    assert go(day([25000, 24989], levels({**BULL, "moving": True})))["trades"] == []
    assert go(day([25000, 24989], {"support": None, "resistance": None}))["trades"] == []


def test_the_rise_of_the_events_list_is_used():
    lv = levels()
    lv["support"]["events"] = [{**lv["support"]["events"][0], "rises": [6, 7]}, side("WTB", "BOTTOM", rises=[4, 5])["events"][0]]
    assert len(go(day([25000, 24989], lv), rise=7)["trades"]) == 1 and go(day([25000, 24989], lv), rise=5)["trades"] == []


def test_a_buy_needs_distance_to_the_resistance_strike():
    path = [25000, 24989, 25052]
    at = lambda strike, **kw: go(day(path, levels(BULL, {**BULL, "strike": strike})), near_points=25, **kw)
    assert len(at(25100.0)["trades"]) == len(at(24900.0)["trades"]) == 1                                      # far above, or left behind
    assert why(at(25010.0)) == why(at(24970.0)) == [("BUY", 24990, "NEAR RESISTANCE"), ("SELL", 24990, "EVENTS")]


def test_a_sell_needs_the_resistance_strike_near_and_the_support_strike_not():
    path = [25000, 25051, 24988]
    at = lambda sup, res: go(day(path, levels({**BEAR, "strike": sup}, {**BEAR, "strike": res})), near_points=25)
    assert brief(at(24900.0, 25050.0))[0][0] == "SELL"
    assert why(at(24900.0, 25100.0))[0] == ("SELL", 25050, "FAR FROM RESISTANCE")
    assert why(at(25050.0, 25050.0))[0] == ("SELL", 25050, "NEAR SUPPORT")


def test_without_a_distance_the_two_strikes_are_compared():
    buy = lambda sup, res: go(day([25000, 24989, 25052], levels({**BULL, "strike": sup}, {**BULL, "strike": res})))
    assert len(buy(24950.0, 25050.0)["trades"]) == len(buy(25000.0, 24950.0)["trades"]) == 1                  # 39 to 61, 11 to 39
    assert why(buy(24900.0, 25050.0))[0] == ("BUY", 24990, "NEARER RESISTANCE")                               # 89 to 61
    assert why(buy(25000.0, 25000.0))[0] == ("BUY", 24990, "NEARER RESISTANCE")                               # the same strike: no trade
    sell = lambda sup, res: go(day([25000, 25051, 24988], levels({**BEAR, "strike": sup}, {**BEAR, "strike": res})))
    assert len(sell(24950.0, 25100.0)["trades"]) == 1 and why(sell(25000.0, 25150.0))[0] == ("SELL", 25050, "NEARER SUPPORT")


def test_a_not_used_event_counts_while_it_is_new():
    off = {"bullish": [k for k in algo.DEFAULTS["bullish"] if k != "S_BOTTOM_STRONG"], "target_points": 200}
    before = levels({"state": "WTB"}, BULL)
    late = lambda **kw: go(day([25000] * 8 + [24989, 24995], *[before] * 5, levels()), **off, **kw)           # created at 5 min, touched at 8
    assert late()["trades"] == [] and len(late(use_new=True)["trades"]) == 1 and late(use_new=True, new_minutes=3)["trades"] == []
    weak = {"bullish": [], "bearish": [], "use_new": True, "target_points": 200}                              # by its own signal
    assert [t["action"] for t in go(day([25000, 25051, 25052], levels(BEAR, BEAR)), **weak)["trades"]] == ["SELL"]


def test_when_an_event_was_created():
    a, e = algo.Ages(), lambda state, moving=False, challenger=None: side(state, "TOP", moving, challenger=challenger)["events"][0]
    assert [a.since("S", 100, e("STRONG"), 0), a.since("S", 100, e("STRONG"), 60)] == [0, 0]
    a.since("S", 90, e("SHIFT", True), 100)
    assert a.since("S", 100, e("STRONG"), 110) == 0                                                           # the move did not last: not a new event
    a.since("S", 90, e("SHIFT", True), 200), a.since("S", 90, e("SHIFT", True), 210)
    assert a.since("S", 90, e("SHIFT"), 230) == 200                                                           # listed at the time it began
    assert [a.since("S", 90, e("WTB", challenger=80), 300), a.since("S", 90, e("WTB", challenger=80), 400), a.since("S", 90, e("WTB", challenger=70), 500)] == [300, 300, 500]


def test_settings_are_checked():
    assert algo.clean({"junk": 1, "check": "side", "stop_points": 2.5}) == algo.DEFAULTS | {"check": "side", "stop_points": 2.5}
    for bad in ({"check": "none"}, {"stop_points": -1}, {"target_points": "x"}, {"bullish": ["X"]}, {"bullish": "S_WTT"}, {"bullish": [["S_WTT"]]},
                {"bullish": ["S_WTT"], "bearish": ["S_WTT"]}, {"from_time": "9:20"}, {"from_time": "15:30", "to_time": "09:20"}, {"rise": 0}, {"near_points": -5}, {"new_minutes": 0}):
        with pytest.raises(ValueError):
            algo.clean(bad)


def test_runner_reports_every_day_and_survives_a_bad_one():
    class Replay:
        dir = Path("replay")
        key = staticmethod(lambda symbol, d, expiry, strikes: (symbol.upper(), d, expiry, strikes))

    svc = AlgoTests(Replay(), None)

    async def stream(key, rise, progress):
        if key[1] == "2026-12-10":
            raise RuntimeError("no data")
        d = day([25000] * 6 + [24989, 25052])
        info = SimpleNamespace(start=T0, expiry=datetime.date(2026, 12, 15), complete=True, index=True, ignored=0, last_expiry={"expiry": "2026-12-08", "close": CLOSE})
        yield info, d.price[:240], d.levels[:24], False
        yield info, d.price[240:], d.levels[24:], False
    svc.days.stream = stream

    async def start():
        run = svc.runs[svc.start("nifty", ["2026-12-11", "2026-12-10", "2026-12-11"], algo.ID, {"junk": 1})["id"]]
        while run["state"] == "running":
            await asyncio.sleep(0.01)
        return run
    run = asyncio.run(start())
    assert [(d["date"], d["state"]) for d in run["days"]] == [("2026-12-10", "error"), ("2026-12-11", "done")]
    assert run["total"]["trades"] == 1 and run["total"]["points"] == 63 and run["days"][1]["last_expiry"]["close"] == CLOSE
    with pytest.raises(HTTPException) as e:
        svc.start("nifty", ["2026-12-11"], algo.ID, {"from_time": "15:00", "to_time": "10:00"})
    assert e.value.status_code == 400 and "before" in e.value.detail
