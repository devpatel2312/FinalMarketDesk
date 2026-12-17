"""The expected top / bottom reversal algo on hand-made price paths, and the test runner around it."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.algo_test import AlgoTests, clean
from app.algos import reversal


def levels(res=25100.0, sup=24900.0, rcode="R_STRONG", scode="S_STRONG", **kw):
    side = lambda k, c: {"strike": k, "state": {"code": c}, "up_strike": None, "up_pct": 0, "down_strike": None, "down_pct": 0}
    r, s = side(res, rcode), side(sup, scode)
    r.update(kw.get("r", {})), s.update(kw.get("s", {}))
    return {"resistance": r, "support": s}


def day(minutes, lv=None):
    """One price per minute, held for its 60 seconds."""
    price = [p for p in minutes for _ in range(60)]
    return SimpleNamespace(start=0, price=price, level_step=10, levels=lv or [levels()] * (len(price) // 10))


RUN = {"skip_minutes": 0}


def test_lines_use_the_chart_formula():
    assert reversal.expected_price(25000, 24900, 75, 40) == 24944
    assert reversal.expected_price(25000, 25100, 75, 40) == 25056
    lv = levels(rcode="R_WTT", scode="S_SHIFT_DOWN_WTB", r={"up_strike": 25200.0, "up_pct": 75}, s={"down_strike": 24800.0, "down_pct": 90})
    assert reversal.expected_lines(lv) == (25156, 24820)
    assert reversal.expected_lines(levels()) == (25100, 24900)                    # strong: the level itself
    assert reversal.expected_lines(levels(res=24900.0)) is None and reversal.expected_lines(None) is None


def test_top_goes_above_comes_back_and_reaches_the_bottom():
    r = reversal.run(day([25000, 25110, 25130, 25090, 25000, 24895]), RUN)
    t, = r["trades"]
    assert (t["side"], t["action"], t["line"], t["beyond"]) == ("TOP", "SELL", 25100, 30)
    assert (t["touch_time"], t["entry_time"], t["entry"]) == (60_000, 239_000, 25090)     # only after the candle closed below
    assert (t["target"], t["exit"], t["result"], t["points"]) == (24900, 24895, "TARGET", 195)
    assert r["summary"]["win_pct"] == 100


def test_bottom_is_the_mirror_and_day_end():
    r = reversal.run(day([25000, 24880, 24910, 24990]), RUN)
    t, = r["trades"]
    assert (t["side"], t["action"], t["entry"], t["result"], t["points"]) == ("BOTTOM", "BUY", 24910, "DAY END", 80)


def test_breaking_the_high_fails_and_can_become_solid_again():
    path = [25000, 25110, 25090, 25150, 25095, 24890]
    r = reversal.run(day(path), RUN)
    assert [(t["result"], t["points"]) for t in r["trades"]] == [("FAILED", -60), ("TARGET", 205)]
    assert [n["side"] for n in r["notes"]] == ["TOP", "BOTTOM"]                   # the target is a touch of the other line
    assert r["trades"][1]["beyond"] == 50
    held = reversal.run(day(path), RUN | {"exit_on_break": False})["trades"]
    assert [(t["result"], t["points"], t["worst"]) for t in held] == [("TARGET", 200, -60)]


def test_touch_without_return_is_only_a_note():
    r = reversal.run(day([25000, 25110, 25200]), RUN)
    assert r["trades"] == [] and [(n["side"], n["outcome"], n["beyond"]) for n in r["notes"]] == [("TOP", "NO RETURN", 100)]


def test_no_touch_reports_how_close_it_came():
    r = reversal.run(day([25000, 25080, 24950]), RUN)
    assert r["trades"] == r["notes"] == [] and r["nearest"] == {"top": 20, "bottom": 50} and r["between_pct"] == 100


def test_a_line_jumping_over_the_price_is_not_a_touch():
    lv = [levels()] * 6 + [levels(res=24990.0)] * 12
    assert reversal.run(day([25000, 25000, 25000], lv), RUN)["notes"] == []


def test_the_first_minutes_are_skipped():
    assert reversal.run(day([25000, 25110, 25000, 25000]), {"skip_minutes": 3})["notes"] == []


def test_runner_reports_every_day_and_survives_a_bad_one(monkeypatch):
    class Replay:
        def key(self, symbol, d, expiry, strikes):
            return symbol.upper(), d, expiry, strikes

        def status(self, key):
            return {"state": "error", "error": "no data"} if key[1] == "2026-12-10" else {"state": "done"}

        def get(self, key):
            import datetime
            return SimpleNamespace(expiry=datetime.date(2026, 12, 15), complete=True)
    svc = AlgoTests(Replay())
    monkeypatch.setattr(svc, "day_of", lambda ds: day([25000] * 5 + [25000, 25110, 25130, 25090, 25000, 24895]))

    async def go():
        run = svc.start("nifty", ["2026-12-11", "2026-12-10", "2026-12-11"], "reversal", {"junk": 1})
        while run["state"] == "running":
            await asyncio.sleep(0.01)
        return run
    run = asyncio.run(go())
    assert [(d["date"], d["state"]) for d in run["days"]] == [("2026-12-10", "error"), ("2026-12-11", "done")]
    assert run["total"]["trades"] == 1 and run["total"]["points"] == 195 and "junk" not in run["settings"]


def test_settings_are_checked():
    from fastapi import HTTPException
    assert clean(reversal.DEFAULTS, {"exit_on_break": 0, "weakness_base": 50}) == {"weakness_base": 50, "skip_minutes": 5, "exit_on_break": False}
    with pytest.raises(HTTPException):
        clean(reversal.DEFAULTS, {"skip_minutes": "x"})
