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


def side(state="STRONG", origin=None, moving=False, rises=None, strike=25000.0, challenger=None, **more):
    return {"strike": strike, "events": [{"state": state, "origin": origin, "prev": None, "challenger": challenger, "pct": None,
                                           "metric": "oi", "moving": moving, "rises": rises, **more}]}


def levels(s=BULL, r=BULL):
    """Support strike 24,900 and resistance strike 25,100 unless given."""
    return {"support": side(**{"strike": 24900.0, **s}), "resistance": side(**{"strike": 25100.0, **r})}


def day(minutes, *lv, close=CLOSE):
    """One price per minute, held for its 60 seconds; `lv`: the levels per minute, the last one stays."""
    lv = lv or (levels(),)
    return SimpleNamespace(start=T0, price=[p for p in minutes for _ in range(60)], level_step=10, expiry_close=close,
                           levels=[lv[min(m, len(lv) - 1)] for m in range(len(minutes)) for _ in range(6)])


def go(d, **cfg):
    return algo.run(d, algo.clean({"from_time": "09:15", "never_today": [], "decreasing": [], "use_chain": False, "exit_on_event": False, **cfg}))


def brief(r):
    return [(t["action"], t["line"], t["entry"], t["target"], t["exit"], t["result"], t["points"]) for t in r["trades"]]


def why(r):
    return [(n["action"], n["line"], n["reason"]) for n in r["notes"]]


def test_there_are_11_events_for_each_side():
    assert len(algo.EVENTS) == 22 and sorted({k[0] for k in algo.EVENTS}) == ["R", "S"]
    assert (algo.EVENTS["S_STRONG"], algo.EVENTS["R_STRONG"], algo.EVENTS["S_BOTTOM_WTB"], algo.EVENTS["R_TOP_WTT"]) == (1, -1, -1, 1)
    assert len(algo.DEFAULTS["bullish"]) == len(algo.DEFAULTS["bearish"]) == 11


def test_the_lines_add_up():
    """A close of 25,000: 30 from it, then 60, 90, 120, 180, 270, 300, 360 and 450 further."""
    up = [25030, 25090, 25180, 25300, 25480, 25750, 26050, 26410, 26860]
    lines = [x for way, x, _ in algo.expiry_lines(25000) if way == algo.BUY]
    assert lines == [50000 - x for x in reversed(up)] + up and lines[0] == 23140


def test_a_line_is_support_from_above_and_resistance_from_below():
    assert brief(go(day([25000, 24989, 25052]))) == [("BUY", 24990, 24989, 25050, 25052, "TARGET", 63)]
    assert brief(go(day([25000, 25051, 24988], levels(BEAR, BEAR)))) == [("SELL", 25050, 25051, 24990, 24988, "TARGET", 63)]


def test_both_events_must_agree_or_only_the_own_side():
    mixed = levels(BULL, BEAR)
    r = go(day([25000, 24989], mixed))
    assert r["trades"] == [] and why(r) == [("BUY", 24990, "RESISTANCE STILL BEARISH")]
    assert why(go(day([25000, 24989], levels(BEAR, BEAR)))) == [("BUY", 24990, "EVENTS")]
    assert brief(go(day([25000, 24989, 25052], mixed), check="side"))[0][0] == "BUY"
    assert go(day([25000, 24989], levels(BEAR, BULL)), check="side")["trades"] == []


def test_when_the_sides_disagree_the_other_one_must_be_stable_or_lose_control():
    """Every case, for SELL against a bullish support; BUY against a bearish resistance is its mirror image."""
    flip = {"WTT": "WTB", "TOP": "BOTTOM", "BOTTOM": "TOP", "STRONG": "STRONG", "SHIFT": "SHIFT", None: None}
    ways = ("rising", "flat", "falling")

    def trades(way, origin, state, up=None, down=None, trend=None, age=6, steady=None, **cfg):
        """The event is there from the open and `age` minutes old at the touch; stable: 5 minutes."""
        lv = levels(BULL, BULL) if way == "BUY" else levels(BEAR, BEAR)
        against = "resistance" if way == "BUY" else "support"
        if way == "BUY":
            origin, state, up, down, steady = flip[origin], flip[state], down, up, steady and (steady[0], steady[2], steady[1])
        e = side(state, origin, strike=lv[against]["strike"])
        e["events"][0].update(up=up, down=down, trend=trend, steady=steady)
        r = go(day([25000] * age + [24989 if way == "BUY" else 25051], {**lv, against: e}), use_trend=False, trend_minutes=5, **cfg)
        assert r["trades"] or why(r)[0][2] == f"{against.upper()} STILL {'BEARISH' if way == 'BUY' else 'BULLISH'}"
        return len(r["trades"]) == 1
    for way in ("SELL", "BUY"):
        ask = lambda *a, **kw: trades(way, *a, **kw)
        for origin, state in ((None, "STRONG"), ("BOTTOM", "STRONG"), ("BOTTOM", "SHIFT")):
            for up in ways:
                for down in ways:
                    losing, stable = down == "rising" and up != "rising", up != "rising" and down != "falling"
                    assert ask(origin, state, up, down) == (losing or stable)
                    assert ask(origin, state, up, down, age=4) == ask(origin, state, up, down, use_stable=False) == losing       # not long enough
        wtt = lambda **kw: [ask(None, "WTT", trend=x, **kw) for x in ways]
        assert (wtt(), wtt(age=4), wtt(use_stable=False)) == ([False, True, True], [False, False, True], [False, False, True])
        # "decreasing" goes before friendly: the strike that pulls the level against the trade, or the WTT %, must fall
        every = [k for k in algo.EVENTS]
        assert [ask(None, "STRONG", up, down, decreasing=every) for up in ways for down in ways] == [False] * 6 + [True] * 3
        assert wtt(decreasing=every) == [False, False, True] and ask("TOP", "WTT", trend="falling", decreasing=every)
        # ... or be the same as an hour ago (steady: WTT %, strike above, strike below) and not rise now
        assert [ask(None, "STRONG", up, "rising", decreasing=every, steady=(None, x, "rising")) for x in ways for up in ways] == [False, False, True, False, True, True, False, False, True]
        assert [ask(None, "WTT", trend=x, decreasing=every, steady=("flat", None, None)) for x in ways] == [False, True, True]
        assert not ask(None, "STRONG", "flat", decreasing=every, steady=(None, "flat", None), or_stable=False)
        # only the friendly events
        assert not ask("BOTTOM", "WTT", trend="falling") and ask("BOTTOM", "WTT", trend="falling", friendly=["S_BOTTOM_WTT", "R_TOP_WTB"])
        assert not ask(None, "STRONG", "flat", "rising", friendly=["S_WTT", "R_WTB"])


def test_the_own_side_must_agree():
    """Support bearish and resistance bullish is no trade, also while both are weak."""
    e = lambda state, origin: levels({"state": state}, {"state": origin})
    weak = e("WTB", "WTT")
    for name in ("support", "resistance"):
        weak[name]["events"][0].update(trend="falling", up="flat", down="flat")
    assert why(go(day([25000, 24989], weak))) == [("BUY", 24990, "EVENTS")]
    assert why(go(day([25000, 25051], weak))) == [("SELL", 25050, "EVENTS")]


def test_own_side_but_never_against_a_run():
    e = lambda state, origin=None: {"state": state, "origin": origin}
    buy = lambda s, r, **kw: go(day([25000, 24989, 25052], levels(s, r)), check="guard", **kw)
    sell = lambda s, r, **kw: go(day([25000, 25051, 24988], levels(s, r)), check="guard", **kw)
    for other in (e("SHIFT", "TOP"), e("STRONG", "TOP"), e("WTB", "TOP"), {**e("SHIFT", "TOP"), "moving": True}):    # 2x Bearish, Blood Bath, 2x Blood Bath
        assert why(buy(e("WTT"), other))[0] == ("BUY", 24990, "BLOOD BATH")
    for other in (e("WTT", "TOP"), e("WTB"), e("WTB", "BOTTOM"), e("STRONG")):                              # bearish, but not a run: own side only
        assert len(buy(e("WTT"), other)["trades"]) == 1
    for other in (e("SHIFT", "BOTTOM"), e("STRONG", "BOTTOM"), e("WTT", "BOTTOM")):                           # 2x Bullish, Bull Run, 2x Bull Run
        assert why(sell(other, e("WTB")))[0] == ("SELL", 25050, "BULL RUN")
    for other in (e("WTB", "BOTTOM"), e("WTT"), e("WTT", "TOP")):
        assert len(sell(other, e("WTB"))["trades"]) == 1
    # by the signal itself: also when the event was moved to another list, and on the own side
    moved = [k for k in algo.DEFAULTS["bullish"] if k != "S_BOTTOM_STRONG"]
    assert why(sell(e("STRONG", "BOTTOM"), e("WTB"), bullish=moved))[0][2] == "BULL RUN"
    assert why(buy(e("STRONG", "TOP"), e("WTT"), bullish=["S_TOP_STRONG"], bearish=[]))[0][2] == "BLOOD BATH"


def test_a_price_that_jumped_over_the_line_is_no_touch():
    """SENSEX, 17 Dec 2026, 12:17:44: from 83,476.31 to 83,525.20 in a second, 45 points past the line at 83,479.77."""
    r = algo.Run(T0, algo.clean({"from_time": "09:15"}), 83509.77, 10)
    far = levels({**BEAR, "strike": 83000.0}, {**BEAR, "strike": 83600.0})
    r.feed([83476.31, 83525.20], [far])
    assert r.trade is None and why(r.view()) == [("SELL", 83479.77, "JUMPED")]
    r = algo.Run(T0, algo.clean({"from_time": "09:15"}), 83509.77, 10)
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


def test_the_oi_shift_allows_one_side_only():
    up, down, flat = 1, -1, 0
    table = {(up, flat): "BUY", (down, flat): "SELL", (down, up): "both", (down, down): "SELL", (up, up): "BUY", (up, down): "BUY",       # (CE, PE)
             (flat, up): "BUY", (flat, down): "SELL", (flat, flat): "both"}

    def trades(shift, mode):
        buy, sell = (go(day(path, {**levels(e, e), "oi_shift": shift}), oi_shift=mode) for path, e in (([25000, 24989], BULL), ([25000, 25051], BEAR)))
        return (buy, sell), {(True, True): "both", (True, False): "BUY", (False, True): "SELL", (False, False): "none"}[bool(buy["trades"]), bool(sell["trades"])]
    for moved, want in table.items():
        other = {"oi": (flat, flat), "change": moved}
        assert trades({"oi": moved, "change": (flat, flat)}, "oi")[1] == trades(other, "change")[1] == trades(other, "both")[1] == want
        assert trades(other, "oi")[1] == trades({"oi": moved, "change": moved}, "off")[1] == "both"
    assert trades({"oi": (up, up), "change": (down, down)}, "both")[1] == "none"                              # they disagree: no trade
    assert why(trades({"oi": (down, flat), "change": (up, up)}, "oi")[0][0])[0][2] == "OI DOWN"
    assert why(trades({"oi": (down, flat), "change": (up, up)}, "change")[0][1])[0][2] == "OI CHANGE UP"
    assert trades(None, "both")[1] == "both"                                                                  # not known
    for bad in ({"oi_shift": "x"}, {"shift_minutes": 0}):
        with pytest.raises(ValueError):
            algo.clean(bad)


def test_the_stop_can_be_a_part_of_the_target():
    stop = lambda path, lv=levels(), **kw: (lambda t: (t["target"], t["stop"], t["result"], t["points"]))(go(day(path, lv), **kw)["trades"][0])
    assert stop([25000, 24990, 24961, 24959], stop_pct=50) == (25050, 24960, "STOP", -31)                     # 60 to the next line: half is 30
    assert stop([25000, 24990, 24985, 24984], stop_pct=10) == (25050, 24984, "STOP", -6)
    assert stop([25000, 24990, 24979], stop_pct=50, target_points=20) == (25010, 24980, "STOP", -11)          # own target
    assert stop([25000, 25050, 25080], levels(BEAR, BEAR), stop_pct=50) == (24990, 25080, "STOP", -30)
    assert stop([25000, 24990, 24980], stop_pct=50, stop_points=5)[1] == 24960                                # instead of the points
    with pytest.raises(ValueError):
        algo.clean({"stop_pct": -1})


def test_a_target_that_is_too_near_is_no_trade():
    buy = lambda path, n, **kw: go(day(path, levels({**BULL, "strike": path[1]}, {**BULL, "strike": 25600.0})), min_target=n, **kw)
    middle, wide, sizes = [25000, 24990, 25052], [24850, 24840, 24931], (0, 30, 40, 50, 60, 90)               # next line 60 and 90 points away
    assert [len(buy(middle, n)["trades"]) for n in sizes] == [1, 1, 1, 1, 1, 0]
    assert [len(buy(wide, n)["trades"]) for n in sizes] == [1, 1, 1, 1, 1, 1]
    assert why(buy(middle, 90))[0] == ("BUY", 24990, "SMALL TARGET")
    sell = lambda n: go(day([25000, 25050, 24988], levels(BEAR, BEAR)), min_target=n)
    assert len(sell(60)["trades"]) == 1 and why(sell(90))[0] == ("SELL", 25050, "SMALL TARGET")
    assert [len(buy(middle, n, target_points=45)["trades"]) for n in sizes] == [1, 1, 1, 0, 0, 0]             # own target
    with pytest.raises(ValueError):
        algo.clean({"min_target": -30})


def test_the_event_turning_closes_only_when_asked():
    lv = [levels()] * 2 + [levels(BEAR, BULL)]
    path = [25000, 24990, 24985, 25052]
    assert go(day(path, *lv))["trades"][0]["result"] == "TARGET"
    assert brief(go(day(path, *lv), exit_on_event=True))[0][5:] == ("EVENT", -5)
    unused = {"exit_on_event": True, "bearish": [k for k in algo.DEFAULTS["bearish"] if k != "S_TOP_STRONG"]}
    assert go(day(path, *lv), **unused)["trades"][0]["result"] == "TARGET"                                   # an unused event closes nothing


def test_after_the_event_turned_a_losing_trade_can_wait_for_its_entry_price():
    turned = [levels()] * 2 + [levels(BEAR, BULL)]                                                            # the support event turns at 2 min
    out = lambda path, wait, lv=turned, **kw: [(t["result"], (t["exit_time"] - T0) // 1000, t["points"]) for t in go(day(path, *lv), exit_on_event=True, turn_wait=wait, **kw)["trades"]]
    back = [25000, 24990, 24985, 24980, 24991, 24995]
    assert out(back, 0) == [("EVENT", 120, -5)]                                                               # at once
    assert out(back, 5) == [("EVENT", 240, 1)]                                                                # back at the entry
    assert out(back, 1) == [("EVENT", 180, -10)]                                                              # the minutes are over first
    assert out([25000, 24990, 24995], 5) == [("EVENT", 120, 5)]                                               # not losing: nothing to wait for
    assert out(back, 5, stop_points=10)[0][:2] == ("STOP", 180)                                               # the stop loss stays
    again = [levels()] * 2 + [levels(BEAR, BULL)] + [levels()] * 6
    assert out([25000, 24990, 24985, 24985, 24991, 25052], 5, again)[0][0] == "TARGET"                        # the event turned back: the trade goes on
    sell = [levels(BEAR, BEAR)] * 2 + [levels(BEAR, BULL)]
    assert out([25000, 25050, 25060, 25049], 5, sell) == [("EVENT", 180, 1)]
    assert "turned" not in go(day(back, *turned), exit_on_event=True)["trades"][0]


def test_no_trade_while_the_percentage_of_a_wtt_or_wtb_is_rising():
    def first(way, sup, res, trend, **kw):
        lv = levels({"state": sup}, {"state": res})
        for s, name in ((sup, "support"), (res, "resistance")):
            lv[name]["events"][0]["trend"] = trend if s in ("WTT", "WTB") else None
        every = [k for k in algo.EVENTS if k[0] == ("S" if way == "BUY" else "R")]
        lists = {"bullish": every, "bearish": []} if way == "BUY" else {"bullish": [], "bearish": every}
        r = go(day([25000, 24989] if way == "BUY" else [25000, 25051], lv), check="side", **lists, **kw)
        return why(r)[0][2] if r["notes"] else r["trades"][0]["action"]
    assert first("BUY", "STRONG", "WTB", "rising") == "RESISTANCE WTB RISING" and first("BUY", "WTB", "STRONG", "rising") == "SUPPORT WTB RISING"
    assert first("SELL", "STRONG", "WTT", "rising") == "RESISTANCE WTT RISING" and first("SELL", "WTT", "STRONG", "rising") == "SUPPORT WTT RISING"
    for trend in ("flat", "falling", None):                                                                   # stable, falling or not known
        assert first("BUY", "WTB", "WTB", trend) == "BUY" and first("SELL", "WTT", "WTT", trend) == "SELL"
    assert first("BUY", "WTT", "WTT", "rising") == "BUY" and first("SELL", "WTB", "WTB", "rising") == "SELL"  # the other direction does not block
    assert first("BUY", "WTB", "WTB", "rising", use_trend=False) == "BUY"
    with pytest.raises(ValueError):
        algo.clean({"trend_minutes": 0})


def test_a_direction_is_over_once_the_other_side_was_against_it_for_long():
    bull, bear = levels(), levels(BEAR, BEAR)
    path = [25000] * 5 + [25051, 24988]                                                                       # bearish again when the line is touched
    sell = lambda *lv, **kw: go(day(path, *lv, bear), use_day=True, **kw)
    assert why(sell(bull, bull, bull, day_minutes=3))[0] == ("SELL", 25050, "DAY BULLISH")
    assert why(sell(bull, bear, bull, bear, bull, day_minutes=3))[0] == ("SELL", 25050, "DAY BULLISH")         # added together
    assert why(sell(*[levels(BULL, BEAR)] * 3, day_minutes=3))[0][2] == "DAY BULLISH"                         # only the support counts
    assert len(sell(bull, bull, bull, day_minutes=4)["trades"]) == len(sell(*[levels(BEAR, BULL)] * 4, day_minutes=1)["trades"]) == 1
    assert len(go(day(path, bull, bull, bull, bear), day_minutes=1)["trades"]) == 1                           # off at first
    r = go(day([25000] * 5 + [24989, 25052], bear, bear, bear, bull), use_day=True, day_minutes=3)
    assert why(r)[0] == ("BUY", 24990, "DAY BEARISH")
    with pytest.raises(ValueError):
        algo.clean({"day_minutes": 0})


def test_an_event_of_the_other_side_can_end_a_direction_for_the_day():
    bull, bear, path = levels(), levels(BEAR, BEAR), [25000] * 5 + [25051, 24988]
    sell = lambda first, *events: go(day(path, first, bear), never_today=list(events))
    assert why(sell(bull, "S_WTT", "S_BOTTOM_STRONG"))[0] == ("SELL", 25050, "NEVER TODAY")                    # it was there for one minute only
    assert len(sell(bull, "S_WTT")["trades"]) == len(sell(bull, "R_BOTTOM_STRONG")["trades"]) == len(sell(bull)["trades"]) == 1
    assert len(sell(levels({**BULL, "moving": True}, BEAR), "S_BOTTOM_STRONG")["trades"]) == 1                # not in the events list yet
    r = go(day([25000] * 5 + [24989, 25052], bear, bull), never_today=["R_TOP_STRONG"])
    assert why(r)[0] == ("BUY", 24990, "NEVER TODAY")
    # at first: Bull Run and 2x Bull Run of the support, Blood Bath and 2x Blood Bath of the resistance
    first = algo.DEFAULTS["never_today"]
    assert [algo.strong({"origin": k.split("_")[1], "state": k.split("_")[2]}) for k in first] == [1, 1, -1, -1]
    assert why(sell(bull, *first))[0][2] == "NEVER TODAY" and len(sell(levels({"state": "WTT"}, BEAR), *first)["trades"]) == 1
    with pytest.raises(ValueError):
        algo.clean({"never_today": ["X"]})


def test_lines_are_used_one_by_one_and_again_after_a_candle_closed_back():
    r = go(day([25000, 24989, 24965, 24929]), stop_points=20)
    assert [(t["line"], t["result"]) for t in r["trades"]] == [(24990, "STOP"), (24930, "DAY END")]
    price = [25000] * 60 + [24990, 24974] + [24991, 24989] * 29 + [24995] * 60 + [24989] * 60
    d = SimpleNamespace(start=T0, price=price, level_step=10, levels=[levels()] * 24, expiry_close=CLOSE)
    assert [t["entry_time"] - T0 for t in go(d, stop_points=15)["trades"]] == [60_000, 180_000]


def test_the_outermost_line_needs_own_target_points():
    top = day([26885, 26879, 26910])                                                                          # 26,880 is the highest line
    assert why(go(top))[0] == ("BUY", 26880, "NO TARGET") and brief(go(top, target_points=20))[0][4:] == (26910, "TARGET", 31)
    assert len(algo.expiry_lines(300)) == 2 * 12 and algo.expiry_lines(None) == []                            # no prices at or below zero


def test_unsettled_and_missing_levels_do_not_trade():
    assert go(day([25000, 24989], levels({**BULL, "moving": True})))["trades"] == []
    assert go(day([25000, 24989], {"support": None, "resistance": None}))["trades"] == []


def test_the_rise_of_the_events_list_is_used():
    lv = levels()
    lv["support"]["events"] = [{**lv["support"]["events"][0], "rises": [6, 7]}, side("WTB", "BOTTOM", rises=[4, 5])["events"][0]]
    assert len(go(day([25000, 24989], lv), rise=7)["trades"]) == 1 and go(day([25000, 24989], lv), rise=5)["trades"] == []


def test_only_the_expiry_lines_are_support_and_resistance():
    """Where the option chain's support and resistance strikes are does not matter at first: they are there for the events."""
    for sup, res in ((24900.0, 25100.0), (25000.0, 25000.0), (24000.0, 24990.0), (25050.0, 25060.0)):
        at = lambda e: levels({**e, "strike": sup}, {**e, "strike": res})
        assert brief(go(day([25000, 24989, 25052], at(BULL)))) == [("BUY", 24990, 24989, 25050, 25052, "TARGET", 63)]
        assert brief(go(day([25000, 25051, 24988], at(BEAR)))) == [("SELL", 25050, 25051, 24990, 24988, "TARGET", 63)]


def test_the_option_chain_strikes_are_checked_only_when_asked():
    """A buy only below the resistance strike, a sell only above the support strike. How far away they are does not matter."""
    def ask(e, path):
        return lambda sup, res, on=True: go(day(path, levels({**e, "strike": sup}, {**e, "strike": res})), use_chain=on)
    buy, sell = ask(BULL, [25000, 24989, 25052]), ask(BEAR, [25000, 25051, 24988])
    first = lambda r: why(r)[0][2] if r["notes"] else r["trades"][0]["action"]
    assert [first(buy(24800.0, x)) for x in (24800.0, 24989.0, 24990.0, 25100.0, 26000.0)] == ["ABOVE RESISTANCE"] * 2 + ["BUY"] * 3
    assert [first(sell(x, 26000.0)) for x in (25300.0, 25051.0, 25050.0, 24900.0, 24000.0)] == ["BELOW SUPPORT"] * 2 + ["SELL"] * 3
    assert first(buy(25300.0, 25400.0)) == "BUY" and first(sell(24000.0, 24500.0)) == "SELL"                  # the other strike is not asked
    assert first(buy(24800.0, 24800.0, on=False)) == "BUY" and algo.DEFAULTS["use_chain"] is True


def test_the_limit_follows_a_wtt_or_wtb_that_is_growing():
    """Resistance 25,100, WTT 25,200 at 75 %: 56 points up, expected top 25,156. Support is the mirror image."""
    cfg = algo.clean({"use_chain": True})

    def limit(code, state, other, trend, pct=75.0, **more):
        name = {"R": "resistance", "S": "support"}[code]
        lv = levels({"state": "STRONG"}, {"state": "STRONG"})
        lv[name] = side(state, more.get("origin"), more.get("moving", False), strike=25100.0, challenger=other)
        lv[name]["events"][0].update(trend=trend, pct=pct)
        return algo.limit(algo.read(lv, cfg, algo.Ages(), 0)[code], cfg)
    assert limit("R", "WTT", 25200, "rising") == limit("R", "WTT", 25200, "rising", origin="TOP") == 25152.0      # (25,100 + 25,200 + 25,156) / 3
    assert limit("S", "WTB", 25000, "rising") == 25048.0
    assert limit("R", "WTB", 25000, "rising") == 25000 and limit("S", "WTT", 25200, "rising") == 25200            # the line nearest to the price
    assert {limit(c, s, o, x) for c in "RS" for s, o in (("WTT", 25200), ("WTB", 25000)) for x in ("falling", "flat", None)} == {25100.0}
    assert limit("R", "STRONG", 25200, None) == limit("R", "SHIFT", 25200, "rising", moving=True, origin="BOTTOM") == 25100.0
    assert limit("R", "WTT", 25200, "rising", pct=30.0) == round((25100 + 25200 + 25100) / 3, 2)                  # too small for an expected top
    # in a trade: a buy at 25,110 is above the resistance, but below the limit
    def buy(trend):
        lv = levels({**BULL, "strike": 24900.0}, {"state": "WTT", "strike": 25100.0, "challenger": 25200.0})
        lv["resistance"]["events"][0].update(trend=trend, pct=75.0)
        r = go(day([25140, 25109, 25200], lv), use_chain=True)
        return why(r)[0][2] if r["notes"] else r["trades"][0]["action"]
    assert [buy(x) for x in ("rising", "falling")] == ["BUY", "ABOVE RESISTANCE"]


def test_the_lines_can_be_chosen():
    """Support 24,900 with WTB 24,800 at 75 %: expected bottom 24,844, average 24,848. Resistance 25,100 strong."""
    sup, res = {**BULL, "strike": 24900.0}, {**BULL, "strike": 25100.0}
    lv = levels({**sup, "state": "WTB", "origin": None, "challenger": 24800.0}, res)
    lv["support"]["events"][0].update(pct=75.0, trend="falling")
    now = lambda x: algo.read(x, algo.clean({}), algo.Ages(), 0)
    of = lambda x, *kinds: [(way, line, kind) for way, line, _, kind in algo.chain_lines(now(x), algo.clean({"lines": list(kinds)}))]
    assert of(lv, "level", "weak", "expected", "average") == [(1, 24900, "level"), (1, 24800, "weak"), (1, 24844, "expected"), (1, 24848, "average"), (-1, 25100, "level")]
    assert of(lv, "weak") == [(1, 24800, "weak")] and of(lv, "average") == [(1, 24848, "average"), (-1, 25100, "average")] and of(lv, "expiry") == []
    assert of(levels({**sup, "moving": True}, res), "level") == [(-1, 25100, "level")]
    # traded: the support strike, up to the resistance strike or the next expiry line (24,930 is nearer)
    strong, path = levels(sup, res), [24950, 24899, 25101]
    assert brief(go(day(path, strong), lines=["level"])) == [("BUY", 24900, 24899, 25100, 25101, "TARGET", 202)]
    both = go(day([24950, 24929, 24991], strong), lines=["expiry", "level"])["trades"]
    assert [(t["line"], t["target"], t["kind"]) for t in both][0] == (24930, 24990, "expiry")
    assert brief(go(day([24920, 24899, 24931], strong), lines=["expiry", "level"]))[0][1:4] == (24900, 24899, 24930)
    assert go(day(path, strong), lines=["weak"])["trades"] == []
    bear = levels({**BEAR, "strike": 24900.0}, {**BEAR, "strike": 25100.0})
    assert brief(go(day([25050, 25101, 24899], bear), lines=["level"])) == [("SELL", 25100, 25101, 24900, 24899, "TARGET", 202)]
    # a line that moves over the price is not touched, and it is used once until a candle closed back
    assert go(day([24950, 24950, 24950], strong, levels({**sup, "strike": 25000.0}, res)), lines=["level"])["trades"] == []
    r = go(day([24950, 24899, 24880, 24899, 24950, 24899], strong), lines=["level"], stop_points=15)
    assert [(t["entry_time"] - T0) // 60000 for t in r["trades"]] == [1, 5]
    for bad in ([], "level", ["x"]):
        with pytest.raises(ValueError):
            algo.clean({"lines": bad})


def test_a_not_used_event_counts_while_it_is_new():
    off = {"bullish": [k for k in algo.DEFAULTS["bullish"] if k != "S_BOTTOM_STRONG"], "target_points": 200}
    before = levels({"state": "WTB"}, BULL)
    late = lambda **kw: go(day([25000] * 8 + [24989, 24995], *[before] * 5, levels()), **off, **kw)           # created at 5 min, touched at 8
    assert late()["trades"] == [] and len(late(use_new=True)["trades"]) == 1 and late(use_new=True, new_minutes=3)["trades"] == []
    weak = {"bullish": [], "bearish": [], "use_new": True, "target_points": 200}                              # by its own signal
    assert [t["action"] for t in go(day([25000, 25051, 25052], levels(BEAR, BEAR)), **weak)["trades"]] == ["SELL"]


def test_a_not_used_event_counts_once_it_is_old_enough():
    off = {"bullish": [k for k in algo.DEFAULTS["bullish"] if k != "S_BOTTOM_STRONG"], "target_points": 200}
    before = levels({"state": "WTB"}, BULL)
    late = lambda **kw: len(go(day([25000] * 8 + [24989, 24995], *[before] * 5, levels()), **off, **kw)["trades"])           # 3 minutes old at the touch
    assert [late(use_old=True, old_minutes=n) for n in (2, 3, 4, 30)] == [1, 1, 0, 0] and late(old_minutes=2) == 0
    # both: new or old, but not in between
    assert [late(use_new=True, new_minutes=a, use_old=True, old_minutes=b) for a, b in ((1, 10), (4, 10), (1, 2))] == [0, 1, 1]
    # it grows old while a trade is open and can close it
    lv, path = [levels()] * 2 + [levels(BEAR, BULL)], [25000, 24990] + [24985] * 6
    old = {"exit_on_event": True, "use_old": True, "old_minutes": 3, "bearish": [k for k in algo.DEFAULTS["bearish"] if k != "S_TOP_STRONG"]}
    r = go(day(path, *lv), **old)["trades"][0]
    assert (r["result"], r["exit_time"] - T0) == ("EVENT", 5 * 60_000)


def test_when_an_event_was_created():
    a, e = algo.Ages(), lambda state, moving=False, challenger=None: side(state, "TOP", moving, challenger=challenger)["events"][0]
    assert [a.since("S", 100, e("STRONG"), 0), a.since("S", 100, e("STRONG"), 60)] == [0, 0]
    a.since("S", 90, e("SHIFT", True), 100)
    assert a.since("S", 100, e("STRONG"), 110) == 0                                                           # the move did not last: not a new event
    a.since("S", 90, e("SHIFT", True), 200), a.since("S", 90, e("SHIFT", True), 210)
    assert a.since("S", 90, e("SHIFT"), 230) == 200                                                           # listed at the time it began
    assert [a.since("S", 90, e("WTB", challenger=80), 300), a.since("S", 90, e("WTB", challenger=80), 400), a.since("S", 90, e("WTB", challenger=70), 500)] == [300, 300, 500]


def test_settings_are_checked():
    assert algo.clean({"junk": 1, "check": "side", "stop_points": 2.5}) == algo.DEFAULTS | {"checks": ["side"], "stop_points": 2.5}   # one, as saved before
    assert algo.clean({"checks": ["delta", "both"]})["checks"] == ["both", "delta"]
    for bad in ({"checks": []}, {"checks": ["x"]}, {"checks": "both"}):
        with pytest.raises(ValueError):
            algo.clean(bad)
    for bad in ({"check": "none"}, {"checks": []}, {"stop_points": -1}, {"target_points": "x"}, {"bullish": ["X"]}, {"bullish": "S_WTT"}, {"bullish": [["S_WTT"]]},
                {"bullish": ["S_WTT"], "bearish": ["S_WTT"]}, {"from_time": "9:20"}, {"from_time": "15:30", "to_time": "09:20"}, {"rise": 0}, {"new_minutes": 0}, {"old_minutes": 0}, {"turn_wait": -1}):
        with pytest.raises(ValueError):
            algo.clean(bad)


def test_runner_reports_every_day_and_survives_a_bad_one():
    class Replay:
        dir = Path("replay")
        key = staticmethod(lambda symbol, d, expiry, strikes: (symbol.upper(), d, expiry, strikes))

    svc = AlgoTests(Replay(), None)

    async def stream(key, rise, progress, across, trend, shift, hold):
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


def test_the_number_of_strikes_past_the_price_is_checked():
    assert algo.clean({})["across"] == 1 and algo.clean({"across": 3})["across"] == 3
    for bad in (0, 11, "2", True):
        with pytest.raises(ValueError):
            algo.clean({"across": bad})


def test_the_game_of_percentage_can_be_added():
    """Off at first. On: no buy while a strike below a level is rising; no sell while one above is rising."""
    down, up = [25000, 24989, 25052], [25000, 25051, 24988]
    below = levels({**BULL, "down": "rising"}, BULL)
    assert algo.DEFAULTS["use_game"] is False
    assert len(go(day(down, below))["trades"]) == 1                                   # off: traded
    assert go(day(down, below), use_game=True)["trades"] == [] and why(go(day(down, below), use_game=True))[0][2] == "GAME PRESSURE DOWN"
    above = levels(BEAR, {**BEAR, "up": "rising"})
    assert why(go(day(up, above), use_game=True))[0][2] == "GAME PRESSURE UP"
    # the whole-day stop: support shifts down 24,900 -> 24,800, then WTB toward 24,700
    first, shifted = levels(), levels({**BULL, "strike": 24800.0, "up": "flat"})
    wtb = levels({"state": "WTB", "origin": None, "challenger": 24700.0, "strike": 24800.0}, BULL)
    r = go(day([25000, 25000, 25000, 25000, 24989], first, shifted, wtb, levels({**BULL, "strike": 24800.0})), use_game=True, game_stop="day")
    assert r["trades"] == [] and why(r)[0][2] == "GAME NO BUY TODAY"
    assert algo.DEFAULTS["game_stop"] == "strong"


def test_a_touch_without_a_trade_says_what_would_have_happened():
    """Refused by the events (both bearish), then the price goes on to the buy's target, 25,050."""
    r = go(day([25000, 24989, 24980, 25052], levels(BEAR, BEAR)))
    n = r["notes"][0]
    assert (n["reason"], n["entry"], n["would_target"]) == ("EVENTS", 24989, 25050)
    assert (n["would"], n["would_points"], n["worst"]) == ("TARGET", 63, -9)
    r = go(day([25000, 24989, 24970], levels(BEAR, BEAR)))
    assert (r["notes"][0]["would"], r["notes"][0]["would_points"], r["notes"][0]["best"]) == ("DAY END", -19, 0)


def test_a_sell_line_needs_the_resistance_there():
    """Sell line 25,050. Resistance 25,100 is 50 away (too far); 25,060 is near."""
    up = [25000, 25051, 24988]
    far, near = levels(BEAR, {**BEAR, "strike": 25100.0}), levels(BEAR, {**BEAR, "strike": 25060.0})
    assert why(go(day(up, far), own_there=1))[0][2] == "NO RESISTANCE THERE"
    assert brief(go(day(up, near), own_there=1))[0][0] == "SELL"
    assert brief(go(day(up, far)))[0][0] == "SELL"                                       # off
    assert why(go(day([25000, 24989, 25052], levels({**BULL, "strike": 24900.0}, BULL)), own_there=1))[0][2] == "NO SUPPORT THERE"


def test_no_sell_where_the_resistance_has_just_arrived():
    far, near = levels(BEAR, {**BEAR, "strike": 25100.0}), levels(BEAR, {**BEAR, "strike": 25060.0})
    assert why(go(day([25000, 25051, 24988], far, near), own_arrived=1))[0][2] == "RESISTANCE JUST ARRIVED"
    assert brief(go(day([25000, 25051, 24988], near, near), own_arrived=1))[0][0] == "SELL"


def test_no_buy_just_after_the_support_moved_down_but_a_sell_may_be_allowed():
    first, down = levels(), levels({**BULL, "strike": 24850.0})
    assert why(go(day([25000, 25000, 24989], first, down), shift_wait=2))[0][2] == "SUPPORT JUST SHIFTED DOWN"
    assert brief(go(day([25000, 25000, 24989], first, down), shift_wait=1))[0][0] == "BUY"   # 1 minute later: over
    # bullish events refuse the sell, but just after support moved down it is allowed
    assert why(go(day([25000, 25000, 25051], first, down)))[0][2] == "EVENTS"
    assert brief(go(day([25000, 25000, 25051], first, down), flip_minutes=5))[0][0] == "SELL"


def test_only_while_the_levels_are_stable():
    first, moved = levels(), levels(BULL, {**BULL, "strike": 25150.0})
    assert why(go(day([25000, 25000, 24989], first, moved), stable_minutes_lv=2))[0][2] == "LEVELS NOT STABLE"
    assert brief(go(day([25000, 25000, 25000, 24989], first, moved), stable_minutes_lv=1))[0][0] == "BUY"


def test_a_touch_can_wait_for_confirmation():
    r = go(day([25000, 24989, 24992, 25052]), confirm=1)
    assert [(t["entry"], (t["entry_time"] - T0) // 1000) for t in r["trades"]] == [(24992, 120)]
    r = go(day([25000, 24989, 25030, 25031]), confirm=1)
    assert r["trades"] == [] and ("BUY", 24990, "NOT CONFIRMED") in why(r)
    assert all(algo.DEFAULTS[k] == 0 for k in ("own_there", "own_arrived", "shift_wait", "flip_minutes", "stable_minutes_lv", "confirm"))


def test_a_smaller_wtb_move_stops_sells():
    """Support 24,900 WTB toward 24,700, then toward 24,850 (nearer: a smaller move). The sell line 25,050 is touched after it."""
    wtb = lambda ch, trend=None: levels({"state": "WTB", "origin": None, "challenger": ch, "strike": 24900.0, "trend": trend}, BEAR)
    path = [25000, 25000, 25051, 24988]
    assert brief(go(day(path, wtb(24700.0), wtb(24850.0))))[0][0] == "SELL"                               # off
    assert why(go(day(path, wtb(24700.0), wtb(24850.0)), shrink="wait"))[0][2] == "WTB MOVE SMALLER"
    assert brief(go(day(path, wtb(24700.0), wtb(24850.0, "rising")), shrink="wait"))[0][0] == "SELL"     # its % rises again
    assert brief(go(day(path, wtb(24850.0), wtb(24700.0)), shrink="wait"))[0][0] == "SELL"               # farther: a bigger move
    # exit: an open sell is closed when its WTB move gets smaller
    r = go(day([25000, 25051, 25040, 25030, 24988], wtb(24700.0), wtb(24700.0), wtb(24850.0)), shrink="exit")
    assert [(t["result"], (t["exit_time"] - T0) // 60000) for t in r["trades"]][0] == ("SMALLER MOVE", 2)
    with pytest.raises(ValueError):
        algo.clean({"shrink": "x"})


def test_the_target_can_be_a_delta_box_line():
    """A buy at 24,990: next expiry line 25,050; with box_target the nearest box line above (25,030) instead."""
    class Boxes:
        def __init__(self, lines): self.l = lines
        def lines(self, s): return self.l

    def run(lines, **cfg):
        d = day([25000, 24989, 25040, 25060])
        r = algo.Run(d.start, algo.clean({"from_time": "09:15", "never_today": [], "use_chain": False, "exit_on_event": False, "exit_on": "index", **cfg}), CLOSE, 10)
        r.boxes = Boxes(lines) if lines is not None else None
        r.feed(d.price, d.levels); r.finish()
        return r.view()
    assert brief(run([24900, 25030, 25100], box_target=True))[0][3:6] == (25030, 25040, "TARGET")
    assert brief(run([24900, 25030, 25100]))[0][3] == 25050                                # off: the next line
    assert brief(run([24995, 25030], box_target=True))[0][3] == 25030                      # 24,995 is too near (GOAL_GAP)
    assert why(run([24900], box_target=True))[0][2] == "NO TARGET"                        # nothing above: no trade
    assert brief(run(None, box_target=True))[0][3] == 25050                                # no boxes (Nubra): as before


def test_the_delta_box_check():
    """Last close box 24,900-24,950 (below the price): only sells. Above the price: only buys. Inside: nothing."""
    def run(path, box, checks):
        d = day(path, levels(BEAR, BEAR) if path[1] > path[0] else levels())
        r = algo.Run(d.start, algo.clean({"from_time": "09:15", "never_today": [], "use_chain": False, "exit_on_event": False, "exit_on": "index", "checks": checks}), CLOSE, 10)
        r.close_box = box
        r.feed(d.price, d.levels); r.finish()
        return r.view()
    below, above = {"lo": 24900, "hi": 24950, "ce": 24950, "pe": 24900}, {"lo": 25100, "hi": 25150, "ce": 25150, "pe": 25100}
    up, down = [25000, 25051, 24988], [25000, 24989, 25052]
    assert brief(run(up, below, ["delta"]))[0][0] == "SELL" and why(run(down, below, ["delta"]))[0][2] == "DELTA BOX BELOW"
    assert brief(run(down, above, ["delta"]))[0][0] == "BUY" and why(run(up, above, ["delta"]))[0][2] == "DELTA BOX ABOVE"
    inside = {"lo": 24950, "hi": 25060, "ce": 25060, "pe": 24950}
    assert why(run(down, inside, ["delta"]))[0][2] == "INSIDE DELTA BOX" and why(run(down, None, ["delta"]))[0][2] == "NO DELTA BOX"
    # with the events too: both must allow it (bullish events refuse the sell the box would allow)
    r = run([25000, 25051, 24988], below, ["both", "delta"])
    assert "SELL" in [x[0] for x in brief(r)]                                                       # bearish events + box below
    d = day([25000, 25051, 24988], levels())
    q = algo.Run(d.start, algo.clean({"from_time": "09:15", "never_today": [], "use_chain": False, "exit_on_event": False, "exit_on": "index", "checks": ["both", "delta"]}), CLOSE, 10)
    q.close_box = below
    q.feed(d.price, d.levels); q.finish()
    assert ("SELL", 25050, "EVENTS") in why(q.view())                                              # bullish events: no sell
