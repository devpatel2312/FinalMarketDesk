"""The events + lines algo on hand-made price paths, and the test runner around it."""
from __future__ import annotations

import asyncio
import datetime
from types import SimpleNamespace

import pytest

from app.algo_test import AlgoTests, clean
from app.algos import sr_lines
from app.sr_events import direction


def side(strike, state="STRONG", origin=None, challenger=None, pct=None, moving=False, rises=None):
    return {"strike": strike, "events": [{"state": state, "origin": origin, "prev": None, "challenger": challenger, "pct": pct,
                                          "metric": "oi", "moving": moving, "rises": rises}]}


BULL, BEAR = {"state": "STRONG", "origin": "BOTTOM"}, {"state": "STRONG", "origin": "TOP"}


def levels(s=BULL, r=BULL, sup=24900.0, res=25100.0):
    return {"support": side(sup, **s), "resistance": side(res, **r)}


def day(minutes, *lv):
    """One price per minute, held for its 60 seconds; `lv`: the levels per minute, the last one stays."""
    price = [p for p in minutes for _ in range(60)]
    lv = lv or (levels(),)
    return SimpleNamespace(start=0, price=price, level_step=10, levels=[lv[min(m, len(lv) - 1)] for m in range(len(minutes)) for _ in range(6)])


def go(d, **cfg):
    return sr_lines.run(d, {"skip_minutes": 0, **cfg})


def brief(r):
    return [(t["action"], t["kind"], t["line"], t["entry"], t["target"], t["exit"], t["result"], t["points"]) for t in r["trades"]]


def test_directions_are_those_of_the_events_list():
    states = ("STRONG", "WTT", "WTB")
    assert [direction("S", x, None) for x in states] == [1, 1, -1] and [direction("R", x, None) for x in states] == [-1, 1, -1]
    for s in "SR":
        assert [direction(s, x, "TOP") for x in ("SHIFT", *states)] == [-1, -1, 1, -1]
        assert [direction(s, x, "BOTTOM") for x in ("SHIFT", *states)] == [1, 1, 1, -1]


def test_buy_from_support_to_resistance_and_sell_back():
    assert brief(go(day([25000, 24899, 25000, 25101]))) == [("BUY", "LEVEL", 24900, 24899, 25100, 25101, "TARGET", 202)]
    assert brief(go(day([25000, 25102, 25000, 24898], levels(BEAR, BEAR)))) == [("SELL", "LEVEL", 25100, 25102, 24900, 24898, "TARGET", 204)]


def test_both_sides_must_agree_or_only_the_own_side():
    path, mixed = [25000, 24899, 25000, 25101, 25000], levels(BULL, BEAR)
    r = go(day(path, mixed))
    assert r["trades"] == [] and [(n["action"], n["kind"], n["reason"]) for n in r["notes"]] == [("BUY", "LEVEL", "EVENTS"), ("SELL", "LEVEL", "EVENTS")]
    assert r["now"] == {"buy": False, "sell": False}
    r = go(day(path, mixed), check="side")
    assert [(t["action"], t["result"]) for t in r["trades"]] == [("BUY", "TARGET")] and r["now"] == {"buy": True, "sell": True}
    assert go(day([25000, 25101, 24890], levels(BEAR, BULL)), check="side")["trades"] == []       # support bearish, resistance bullish: nothing


def test_weak_lines_need_the_right_side_and_space():
    wtt = {"state": "WTT", "challenger": 24950.0, "pct": 80}
    only = {"from_level": False, "from_expected": False}
    assert brief(go(day([25000, 24949, 25100], levels(wtt, BULL)), **only))[0][:5] == ("BUY", "WEAK", 24950, 24949, 25100)
    wtb = {"state": "WTB", "challenger": 25050.0, "pct": 80}
    assert brief(go(day([25000, 25051, 24900], levels(BEAR, wtb)), **only))[0][:5] == ("SELL", "WEAK", 25050, 25051, 24900)
    r = go(day([25000, 24949, 25100], levels(wtt, BULL)), **only, min_space=151)
    assert r["trades"] == [] and r["notes"][0]["reason"] == "NO SPACE"
    high = {"state": "WTT", "challenger": 25150.0, "pct": 80}                                       # WTT above the resistance: no space
    assert go(day([25160, 25149], levels(high, BULL)), **only)["notes"][0]["reason"] == "NO SPACE"
    assert go(day([25000, 24949], levels({**wtt, "state": "WTB"}, BEAR)), **only) ["trades"] == []


def test_support_and_resistance_on_one_strike_leave_no_space():
    r = go(day([25000, 24899, 24901], levels(sup=24900.0, res=24900.0)))
    assert r["trades"] == [] and r["notes"][0]["reason"] == "NO SPACE"


def test_expected_lines_use_the_chart_formula():
    assert sr_lines.expected_price(25000, 24900, 75, 40) == 24944 and sr_lines.expected_price(25000, 25100, 75, 40) == 25056
    s, r = {"state": "WTT", "challenger": 25000.0, "pct": 65}, {"state": "WTT", "challenger": 25200.0, "pct": 75}
    only = {"from_level": False, "from_weak": False}
    assert brief(go(day([25000, 24930, 25160], levels(s, r)), **only)) == [("BUY", "EXPECTED", 24940, 24930, 25156, 25160, "TARGET", 230)]


def test_own_target_and_stop_points():
    assert brief(go(day([25000, 24900, 24925, 24930]), target_points=25)) == [("BUY", "LEVEL", 24900, 24900, 24925, 24925, "TARGET", 25)]
    assert brief(go(day([25000, 24900, 24885, 25000]), stop_points=15)) == [("BUY", "LEVEL", 24900, 24900, 25100, 24885, "STOP", -15)]
    assert go(day([25000, 25100, 25120], levels(BEAR, BEAR)), stop_points=15)["trades"][0]["points"] == -20
    assert go(day([25000, 24900, 24500]))["trades"][0]["result"] == "DAY END"                      # 0 = no stop


def test_the_own_event_turning_closes_the_trade():
    lv = [levels()] * 2 + [levels(BEAR, BULL)]
    assert [(t["result"], t["points"]) for t in go(day([25000, 24900, 24890, 25100], *lv))["trades"]] == [("EVENT", -10)]
    assert go(day([25000, 24900, 24890, 25100], *lv), exit_on_opposite=False)["trades"][0]["result"] == "TARGET"
    lv[2] = levels(BULL, BEAR)
    assert go(day([25000, 24900, 24890, 25100], *lv))["trades"][0]["result"] == "TARGET"


def test_a_line_is_used_again_only_after_a_candle_closed_back():
    price = [25000] * 60 + [24900, 24885] + [24901, 24899] * 29 + [24905] * 60 + [24899] * 60
    d = SimpleNamespace(start=0, price=price, level_step=10, levels=[levels()] * 24)
    assert [t["entry_time"] for t in go(d, stop_points=15, from_weak=False, from_expected=False)["trades"]] == [60_000, 180_000]


def test_what_is_not_a_touch():
    assert go(day([25000, 25000, 25000], levels(), levels(sup=25010.0)))["trades"] == []            # the line jumped over the price
    assert go(day([24850, 24910, 24950]))["trades"] == []                                           # support reached from below
    assert go(day([25000, 24900, 25000]), skip_minutes=5)["trades"] == []
    assert go(day([25000, 24900], levels({**BULL, "moving": True})))["trades"] == []                # the shift is not listed yet
    assert go(day([25000, 24900], {"support": None, "resistance": None}))["trades"] == []


def test_an_old_previous_strike_counts_from_the_chosen_rise():
    lv = levels()
    lv["support"]["events"] = [{**lv["support"]["events"][0], "rises": [6, 7]}, side(1, "WTB", "BOTTOM", 24800.0, 90, rises=[4, 5])["events"][0]]
    assert len(go(day([25000, 24900], lv), rise=7)["trades"]) == 1 and go(day([25000, 24900], lv), rise=5)["trades"] == []


def test_runner_reports_every_day_and_survives_a_bad_one(monkeypatch):
    class Replay:
        def key(self, symbol, d, expiry, strikes):
            return symbol.upper(), d, expiry, strikes

        def status(self, key):
            return {"state": "error", "error": "no data"} if key[1] == "2026-12-10" else {"state": "done"}

        def get(self, key):
            return SimpleNamespace(expiry=datetime.date(2026, 12, 15), complete=True)

        async def with_before(self, key, ds):
            pass
    svc = AlgoTests(Replay())
    monkeypatch.setattr(svc, "day_of", lambda ds: day([25000] * 6 + [24899, 25000, 25101]))

    async def start():
        run = svc.start("nifty", ["2026-12-11", "2026-12-10", "2026-12-11"], "sr_lines", {"junk": 1})
        while run["state"] == "running":
            await asyncio.sleep(0.01)
        return run
    run = asyncio.run(start())
    assert [(d["date"], d["state"]) for d in run["days"]] == [("2026-12-10", "error"), ("2026-12-11", "done")]
    assert run["total"]["trades"] == 1 and run["total"]["points"] == 202 and "junk" not in run["settings"]


def test_settings_are_checked():
    from fastapi import HTTPException
    assert clean(sr_lines, {"exit_on_opposite": 0, "weakness_base": 50, "check": "side", "stop_points": 2.5}) == \
        sr_lines.DEFAULTS | {"exit_on_opposite": False, "weakness_base": 50, "check": "side", "stop_points": 2.5}
    for bad in ({"skip_minutes": "x"}, {"check": "none"}, {"stop_points": -1}):
        with pytest.raises(HTTPException):
            clean(sr_lines, bad)
