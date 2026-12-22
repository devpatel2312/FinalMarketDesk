import pytest

from app.algos.accuracy import decide, scenario


def side(state, up=None, down=None):
    return {"strike": 25000.0, "events": [{"state": state, "origin": None, "up": up, "down": down}]}


def snap(s, r):
    return {"support": s, "resistance": r}


@pytest.mark.parametrize("s,r,n,way", [
    ("STRONG", "STRONG", 1, "BOTH"), ("WTT", "STRONG", 2, "BUY"), ("STRONG", "WTT", 3, "BUY"),
    ("WTB", "STRONG", 4, "SELL"), ("STRONG", "WTB", 5, "SELL"), ("WTT", "WTT", 6, "BUY"),
    ("WTB", "WTB", 7, "SELL"), ("WTT", "WTB", 8, "NONE"), ("WTB", "WTT", 9, "NONE"),
    ("SHIFT", "STRONG", 1, "BOTH"), ("SHIFT", "WTB", 5, "SELL"),
])
def test_nine_scenarios_without_pressure(s, r, n, way):
    now = snap(side(s), side(r))
    assert scenario(now) == n
    assert decide(now)[0] == way


@pytest.mark.parametrize("s,r,way", [
    (dict(up="rising"), dict(up="rising"), "BUY"),          # both challengers on top and rising
    (dict(down="rising"), dict(down="rising"), "SELL"),     # both at the bottom and rising
    (dict(up="rising"), dict(down="rising"), "NONE"),       # support top rising, resistance bottom rising
    (dict(up="rising"), dict(down="flat"), "BUY"),          # resistance bottom stable
    (dict(up="rising"), dict(down="falling"), "BUY"),       # resistance bottom decreasing
    (dict(up="flat"), dict(down="rising"), "SELL"),         # support top stable
    (dict(up="falling"), dict(down="rising"), "SELL"),      # support top decreasing
    (dict(down="rising"), dict(up="rising"), "NONE"),       # both levels being pushed outward
    (dict(up="flat", down="falling"), dict(up="falling"), "BOTH"),
])
def test_strong_strong_game_of_percentage(s, r, way):
    assert decide(snap(side("STRONG", **s), side("STRONG", **r)))[0] == way


def test_bullish_waits_while_a_strike_below_rises():
    assert decide(snap(side("WTT", down="rising"), side("STRONG")))[0] == "NONE"
    assert decide(snap(side("WTT"), side("STRONG", down="rising")))[0] == "NONE"
    assert decide(snap(side("WTT", up="rising"), side("STRONG", down="falling")))[0] == "BUY"


def test_bearish_waits_while_a_strike_above_rises():
    assert decide(snap(side("STRONG", up="rising"), side("WTB")))[0] == "NONE"
    assert decide(snap(side("WTB"), side("STRONG", up="rising")))[0] == "NONE"
    assert decide(snap(side("WTB", down="rising"), side("WTB")))[0] == "SELL"


def test_confusing_market_never_trades_even_with_pressure():
    assert decide(snap(side("WTT", up="rising"), side("WTB", up="rising")))[0] == "NONE"


def test_missing_side_and_reason_text():
    assert decide({"support": side("STRONG"), "resistance": None})[0] == "NONE"
    way, why = decide(snap(side("STRONG", up="rising"), side("STRONG", up="rising")))
    assert way == "BUY" and why.startswith("1: both sides")


from app.algos.accuracy import Memory


def lv(strike, state, up=None, down=None, origin=None, ch=None, trend=None):
    if ch is None and state in ("WTB", "WTT"):
        ch = strike - 500 if state == "WTB" else strike + 500
    return {"strike": strike, "events": [{"state": state, "origin": origin, "up": up, "down": down, "challenger": ch, "trend": trend}]}


def run(steps):
    m = Memory()
    return [decide(snap(s, r), m) for s, r in steps]


def test_step3_support_shift_down_wtt_is_still_bearish():
    out = run([(lv(25000, "STRONG"), lv(25500, "STRONG")),
               (lv(24500, "WTT", up="falling"), lv(25500, "STRONG"))])   # looks bullish (2), old support falling
    assert out[1][0] == "NONE" and "shifted down from 25000" in out[1][1]


def test_step4_memory_ends_when_old_support_stable_or_rising():
    out = run([(lv(25000, "STRONG"), lv(25500, "STRONG")),
               (lv(24500, "WTT", up="falling"), lv(25500, "STRONG")),
               (lv(24500, "WTT", up="flat"), lv(25500, "STRONG")),
               (lv(24500, "WTT", up="falling"), lv(25500, "STRONG"))])    # memory is over, a later fall is ordinary
    assert [o[0] for o in out[1:]] == ["NONE", "BUY", "BUY"]


def test_step5_strong_shifted_from_top_is_bearish_in_scenario_1():
    out = run([(lv(25000, "STRONG"), lv(25500, "STRONG")),
               (lv(24500, "STRONG", up="falling", origin="TOP"), lv(25500, "STRONG"))])
    assert out[1][0] == "SELL" and "strong shifted from top" in out[1][1]


def test_step6_rising_strike_above_new_support_is_bullish():
    out = run([(lv(25000, "STRONG"), lv(25500, "STRONG")),
               (lv(24500, "STRONG", up="rising"), lv(25500, "STRONG"))])
    assert out[1][0] == "BUY"


def test_support_shift_back_up_clears_memory():
    out = run([(lv(25000, "STRONG"), lv(25500, "STRONG")),
               (lv(24500, "STRONG", up="falling"), lv(25500, "STRONG")),
               (lv(25000, "STRONG"), lv(25500, "STRONG"))])
    assert out[2][0] == "BOTH"


def test_resistance_shift_up_mirror():
    out = run([(lv(24500, "STRONG"), lv(25000, "STRONG")),
               (lv(24500, "STRONG"), lv(25500, "WTB", down="falling"))])  # looks bearish (5), old resistance falling
    assert out[1][0] == "NONE" and "resistance shifted up from 25000" in out[1][1]


def test_without_memory_nothing_changes():
    assert decide(snap(lv(24500, "WTT", up="falling"), lv(25500, "STRONG")))[0] == "BUY"


def test_step7_support_shift_down_then_wtb_stops_buys_all_day():
    out = run([(lv(25000, "STRONG"), lv(25500, "STRONG")),
               (lv(24500, "STRONG", up="flat"), lv(25500, "STRONG")),          # shifted down, memory already over
               (lv(24500, "WTB"), lv(25500, "STRONG")),                        # turns WTB lower: stop
               (lv(24500, "WTT", up="rising"), lv(25500, "STRONG"))])          # later bullish: still no buy
    assert out[1][0] == "BOTH"
    assert out[3][0] == "NONE" and "no buy today: support shifted down (25000 -> 24500) and turned WTB toward 24000" in out[3][1]


def test_step7_both_becomes_sell_only():
    out = run([(lv(25000, "STRONG"), lv(25500, "STRONG")),
               (lv(24500, "WTB", up="flat"), lv(25500, "STRONG")),
               (lv(24500, "STRONG"), lv(25500, "STRONG"))])
    assert out[2][0] == "SELL"


def test_step7_wtb_without_a_shift_does_not_stop():
    out = run([(lv(25000, "WTB"), lv(25500, "STRONG")), (lv(25000, "WTT"), lv(25500, "STRONG"))])
    assert out[1][0] == "BUY"


def test_step7_mirror_resistance_shift_up_then_wtt_stops_sells():
    out = run([(lv(24500, "STRONG"), lv(25000, "STRONG")),
               (lv(24500, "STRONG"), lv(25500, "WTT", down="flat")),
               (lv(24500, "WTB"), lv(25500, "STRONG"))])
    assert out[2][0] == "NONE" and "no sell today" in out[2][1]


def test_step7_both_stops_mean_no_trade():
    out = run([(lv(25000, "STRONG"), lv(25000, "STRONG")),
               (lv(24500, "WTB", up="flat"), lv(25500, "WTT", down="flat")),
               (lv(24500, "STRONG"), lv(25500, "STRONG"))])
    assert out[2][0] == "NONE"


def test_step7_wtb_back_toward_the_old_level_does_not_stop():
    out = run([(lv(25000, "STRONG"), lv(25500, "STRONG")),
               (lv(24500, "STRONG", up="flat"), lv(25500, "STRONG")),
               (lv(25000, "WTB", ch=24500), lv(25500, "STRONG")),      # support back at 25000, WTB only to the new level
               (lv(25000, "STRONG"), lv(25500, "STRONG"))])
    assert out[3][0] == "BOTH"


def stop_day(release, steps):
    m = Memory(release)
    return [decide(snap(s, r), m) for s, r in steps], m


SHIFT_WTB = [(lv(25000, "STRONG"), lv(25500, "STRONG")), (lv(24500, "STRONG", up="flat"), lv(25500, "STRONG")),
             (lv(24500, "WTB"), lv(25500, "STRONG"))]


def test_the_stop_can_end_when_support_is_strong_again():
    later = [(lv(24500, "STRONG"), lv(25500, "STRONG"))]
    out, m = stop_day("day", SHIFT_WTB + later)
    assert "BUY" in m.stop and out[-1][0] == "SELL"
    out, m = stop_day("strong", SHIFT_WTB + later)
    assert "BUY" not in m.stop and out[-1][0] == "BOTH"
    out, m = stop_day("strong", SHIFT_WTB)
    assert "BUY" in m.stop                                                  # still WTB: still stopped


def test_the_stop_can_end_when_the_wtb_percentage_falls():
    falling = [(lv(24500, "WTB", trend="falling"), lv(25500, "STRONG"))]
    assert "BUY" not in stop_day("falls", SHIFT_WTB + falling)[1].stop
    assert "BUY" in stop_day("day", SHIFT_WTB + falling)[1].stop


def test_the_stop_can_wait_for_the_third_time():
    again = [(lv(24500, "STRONG", up="flat"), lv(25500, "STRONG")), (lv(24000, "STRONG", up="flat"), lv(25500, "STRONG")),
             (lv(24000, "WTB"), lv(25500, "STRONG"))]
    _, m = stop_day("third", SHIFT_WTB)
    assert "BUY" not in m.stop
    _, m = stop_day("third", SHIFT_WTB + again)
    assert "BUY" not in m.stop and m.times["BUY"] == 2
    third = [(lv(23500, "STRONG", up="flat"), lv(25500, "STRONG")), (lv(23500, "WTB"), lv(25500, "STRONG"))]
    _, m = stop_day("third", SHIFT_WTB + again + third)
    assert "BUY" in m.stop
