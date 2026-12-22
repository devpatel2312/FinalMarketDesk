"""The simulated option orders of the algo: which option, and what becomes of an order."""
from __future__ import annotations

import datetime
from types import SimpleNamespace

import numpy as np
import pytest

from app import algo_options as ao
from app.algos import expiry_lines as algo
from app.orderflow.pricing.core import black76_price
from app.settings import IST

T0 = int(datetime.datetime(2026, 12, 11, 9, 15, tzinfo=IST).timestamp() * 1000)
CLOSE = T0 + 375 * 60_000
EXPIRY = datetime.date(2026, 12, 15)
STRIKES = [24700.0 + 50 * i for i in range(13)]
LEGS = [(k, c) for k in STRIKES for c in (True, False)]


def market(prices, iv=lambda s: 0.12, spread=0.2):
    """Options that cost exactly what the formula says, at every second."""
    q = ao.Quotes(len(LEGS), len(prices))
    end = int(datetime.datetime(2026, 12, 15, 15, 30, tzinfo=IST).timestamp() * 1000)
    k, c = np.array([x for x, _ in LEGS]), np.array([x for _, x in LEGS])
    for s, p in enumerate(prices):
        t = (end - T0 - s * 1000) / ao.YEAR_MS
        mid = black76_price(p, k, t, iv(s), c, np.exp(-ao.RATE * t))
        q.data[0, :, s], q.data[1, :, s] = ao.Quotes.paise(mid - spread / 2), ao.Quotes.paise(mid + spread / 2)
    return SimpleNamespace(quotes=q, start=T0, close=CLOSE, expiry=EXPIRY, legs=LEGS, lot=65)


def levels(state="STRONG", origin="BOTTOM"):
    side = lambda k: {"strike": k, "events": [{"state": state, "origin": origin, "challenger": None, "moving": False, "rises": None}]}
    return {"support": side(24900.0), "resistance": side(25100.0)}


def run(minutes, lv=(levels(),), **kw):
    """One price per minute; lines at 24,990 and 25,050."""
    prices = [float(p) for p in minutes for _ in range(60)]
    r = algo.Run(T0, algo.clean({"from_time": "09:15", "option_min": 0, "never_today": [], "use_chain": False, "exit_on_event": False, **kw.pop("cfg", {})}), 25020, 10, True, ao.Desk(market(prices, **kw), kw.pop("least", 0)))
    r.feed(prices, [lv[min(m, len(lv) - 1)] for m in range(len(minutes)) for _ in range(6)])
    return r


def test_quotes_are_packed_without_loss():
    q = ao.Quotes(3, 50)
    q.data[:] = np.random.default_rng(1).integers(-1, 90_000, q.data.shape)
    assert np.array_equal(ao.Quotes.unpack(q.pack()).data, q.data)
    assert ao.Quotes.paise([1.05, float("nan"), 0]).tolist() == [105, -1, -1]
    q.live = (50, q.data[:, :, 0])
    assert np.array_equal(q.at(60), q.at(0), equal_nan=True)


def test_the_calculated_prices_are_those_the_market_then_has():
    day = market([25000.0, 24990.0])
    got = {x["strike"]: x for x in ao.Desk(day, 0).returns(0, 25000.0, 1, 24990.0, 25050.0)}
    assert {x["type"] for x in got.values()} == {"CE"}
    real = day.quotes.at(1)[1]
    for k, x in got.items():
        assert x["price"] == pytest.approx(real[LEGS.index((k, True))], abs=0.06)
        assert x["aim_pct"] == pytest.approx((x["aim"] / x["price"] - 1) * 100, abs=0.2)
    puts = ao.Desk(day, 0).returns(0, 25000.0, -1, 25050.0, 24990.0)
    assert {x["type"] for x in puts} == {"PE"} and max(x["aim_pct"] for x in puts) > 0
    dear = ao.Desk(day, 100).returns(0, 25000.0, 1, 24990.0, 25050.0)
    cheap = ao.Desk(day, 0, 40).returns(0, 25000.0, 1, 24990.0, 25050.0)                 # a price range: none above Rs 40
    assert cheap and all(x["price"] <= 40 for x in cheap) and len(cheap) < len(got)
    assert dear and min(x["price"] for x in dear) >= 100


def test_the_option_with_the_highest_return_is_bought_at_the_line_and_sold_at_the_target():
    r = run([25000, 24989, 25052])
    first = r.desk.orders[0]
    every = r.desk.returns(0, 25000.0, 1, 24990.0, 25050.0)
    assert first["strike"] == max(every, key=lambda x: x["aim_pct"])["strike"] and first["placed"] == T0
    t = r.view()["trades"][0]
    o = next(x for x in r.view()["orders"] if x["id"] == t["option"]["id"])
    assert (o["status"], o["reason"], o["bought"], o["ended"], o["type"]) == ("SOLD", "TARGET", T0 + 60_000, T0 + 120_000, "CE")
    leg, q = LEGS.index((o["strike"], True)), r.desk.quotes
    assert (o["paid"], o["sold"]) == (round(q.at(60)[1][leg], 2), round(q.at(120)[0][leg], 2))                # the ask, then the bid
    assert o["pct"] == round((o["sold"] / o["paid"] - 1) * 100, 2) > 0 and o["money"] == round((o["sold"] - o["paid"]) * 65, 2)
    assert t["pct"] == round(63 / 24989 * 100, 3) and r.view()["summary"]["option"] == {"trades": 1, "wins": 1, "losses": 0, "average_pct": o["pct"], "money": o["money"]}
    sell = run([25000, 25051, 24988], (levels(origin="TOP"),)).view()["trades"][0]
    assert sell["action"] == "SELL" and sell["option"]["type"] == "PE" and sell["option"]["pct"] > 0          # a fall is traded with a bought PE


def test_an_open_option_shows_its_value_now():
    v = run([25000, 24989, 25010]).view()
    assert v["open"]["option"]["pct"] > 0 and v["orders"][-1]["status"] == "OPEN" and v["orders"][-1]["pct"] is None


def reasons(r):
    return [o["reason"] for o in r.view()["orders"] if o["status"] == "CANCELLED"]


def test_why_orders_are_cancelled():
    assert reasons(run([25000] * 4, (levels(), levels(origin="TOP")))) == ["EVENTS"]                             # bullish, then bearish
    short = run([25000] * 4, (levels(), levels(origin="TOP"), levels()))
    assert [x["status"] for x in short.desk.orders if x["type"] == "CE"] == ["WAITING"]                                                  # back within the grace time
    assert "PRICE CHANGED" in reasons(run([25000] * 4, iv=lambda s: 0.12 if s < 90 else 0.16))
    assert reasons(run([25000, 25000, 25060, 25060]))[:1] == ["NO LINE"]                                         # above 25,050 that is the next support
    late = run([25000] * 4, cfg={"to_time": "09:17"})
    assert reasons(late) == ["TIME OVER"]
    end = run([25000] * 2)
    assert reasons(end) == [] and end.view()["orders"][0]["status"] == "WAITING"
    end.finish()
    assert reasons(end) == ["DAY END"]


def test_a_trade_without_a_waiting_order_buys_at_once_and_without_quotes_buys_nothing():
    r = algo.Run(T0, algo.clean({"from_time": "09:15"}), 25020, 10, True, ao.Desk(market([25000.0, 24989.0]), 0))
    r.desk.plan = lambda *a: None
    r.feed([25000.0, 24989.0], [levels()])
    o = r.view()["orders"][0]
    assert (o["placed"], o["bought"], o["status"]) == (T0 + 1000, T0 + 1000, "OPEN")
    day = market([25000.0, 24989.0])
    day.quotes.data[:] = -1
    r = algo.Run(T0, algo.clean({"from_time": "09:15"}), 25020, 10, True, ao.Desk(day, 0))
    r.feed([25000.0, 24989.0], [levels()])
    r.finish()
    assert r.view()["orders"] == [] and r.view()["trades"][0]["option"] is None and r.view()["summary"]["option"] is None


def test_low_theta_and_undervalued_options_are_preferred():
    """One call strike (24,950) is quoted at a lower IV than its neighbours: it is undervalued, the others are fair."""
    cheap = np.array([0.09 if (k, c) == (24950.0, True) else 0.12 for k, c in LEGS])
    day = market([25000.0, 24990.0], iv=lambda s: cheap)
    got = {x["strike"]: x for x in ao.Desk(day, 0).returns(0, 25000.0, 1, 24990.0, 25050.0)}
    assert got[24950]["value_pct"] > 5 and all(abs(x["value_pct"]) < 1 for k, x in got.items() if k not in (24900, 24950, 25000))
    fair = {x["strike"]: x for x in ao.Desk(market([25000.0, 24990.0]), 0).returns(0, 25000.0, 1, 24990.0, 25050.0)}
    assert got[24950]["aim_pct"] > fair[24950]["aim_pct"]                                                    # it earns its value back
    # theta: the time value lost by the close; the strikes near the money lose the most
    assert all(x["theta"] > 0 for x in fair.values()) and max(fair.values(), key=lambda x: x["theta"])["strike"] in (24950, 25000, 25050)
    # held until the close: later in the day there is less time value left to lose
    late = ao.Desk(market([25000.0] * 2), 0)
    late.start = T0 + 5 * 3600_000
    assert max(x["theta"] for x in late.returns(0, 25000.0, 1, 24990.0, 25050.0)) < max(x["theta"] for x in fair.values())


def test_target_and_stop_loss_are_on_the_option_bought():
    def first(path, **cfg):
        r = run(path, cfg=cfg)
        r.finish()
        t = r.view()["trades"][0]
        return t, next(o for o in r.view()["orders"] if o["id"] == t["option"]["id"])
    t, o = first([25000, 24989, 25000, 25010, 25052], target_points=3)
    assert t["result"] == "TARGET" and t["opt_target"] == round(o["paid"] + 3, 2) and o["sold"] >= o["paid"] + 3 and t["target"] is None
    assert t["exit_time"] < T0 + 240_000                                                                     # before the index's line
    t, o = first([25000, 24989, 24975, 24960], stop_points=4)
    assert t["result"] == "STOP" and t["opt_stop"] == round(o["paid"] - 4, 2) and o["sold"] <= o["paid"] - 4
    # in points of the index, as before
    t, _ = first([25000, 24989, 24975, 24960], stop_points=4, exit_on="index")
    assert (t["result"], t["stop"], t.get("opt_stop")) == ("STOP", 24985, None)
    with pytest.raises(ValueError):
        algo.clean({"exit_on": "x"})


def test_the_trailing_stop_follows_the_option():
    """Bought at 24,989 (the line 24,990). The CE gains while the index rises, then gives some back."""
    def first(path, **cfg):
        r = run(path, cfg=cfg)
        r.finish()
        t = r.view()["trades"][0]
        return t, next(o for o in r.view()["orders"] if o["id"] == t["option"]["id"])
    up_down = [25000, 24989, 25010, 25030, 25045, 25020, 25000, 24990]
    t, o = first(up_down)                                                     # off: closes at the next line, 25,050? not reached: day end
    assert t["result"] == "DAY END"
    t, o = first(up_down, trail_from=10, trail_gap=5)
    assert t["result"] == "TRAIL" and o["pct"] > 0 and "opt_paid" not in t and t["target"] is None
    # never back below the price paid once it was 10 % up
    t, o = first([25000, 24989, 25010, 25005, 25000, 24996, 24993, 24990, 24985], trail_from=10, trail_gap=50)
    assert t["result"] == "TRAIL" and o["pct"] >= -5                          # the spread and one price step only
    # the safety stop alone
    t, o = first([25000, 24989, 24960, 24940, 24900], safety_pct=20)
    assert t["result"] == "STOP" and -30 < o["pct"] <= -20
    assert algo.clean({})["trail_from"] == 0 and algo.clean({})["safety_pct"] == 0
    for bad in ({"trail_gap": 0}, {"safety_pct": 101}, {"trail_from": -1}):
        with pytest.raises(ValueError):
            algo.clean(bad)
