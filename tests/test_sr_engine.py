"""Support/resistance engine v2 - every scenario in docs/sr-engine-spec.md section 15."""
import pytest

from app.sr_engine import FLAG_RECONSTRUCTED, SRConfig, SREngine, confusion_tier, pick_candidate, window

STRIKES = [23500 + 50 * i for i in range(21)]          # 23500 .. 24500, ATM 24000 at price 24010
PRICE = 24010.0
DAY = "2026-12-01"
T0 = 1_796_000_000_000


def chain(puts=None, calls=None, base=(100, 100)):
    p = {k: base for k in STRIKES}
    c = {k: base for k in STRIKES}
    p.update(puts or {})
    c.update(calls or {})
    return c, p


def eng(**cfg):
    e = SREngine("NIFTY", DAY, "spot", "TEST", SRConfig(**{"min_hold_s": 0, **cfg}))
    e.set_step(STRIKES)
    return e


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self, secs=1):
        self.t += int(secs * 1000)
        return self.t


def step(e, clk, puts=None, calls=None, secs=1, price=PRICE):
    c, p = chain(puts, calls)
    return e.evaluate(c, p, price, clk(secs), DAY)


# ------------------------------------------------------------------ windows / leader
def test_window_boundaries():
    assert window(STRIKES, 24000, "R", 10) == STRIKES[9:21]          # 23950 (ATM-1) .. 24500 (ATM+10)
    assert window(STRIKES, 24000, "S", 10)[0] == 23500 and window(STRIKES, 24000, "S", 10)[-1] == 24050   # ATM+1
    assert window(STRIKES, 24000, "S", 3) == [23850, 23900, 23950, 24000, 24050]


def test_strikes_outside_window_are_ignored():
    e, clk = eng(), Clock()
    step(e, clk, puts={24100: (5000, 5000), 23900: (1000, 1000)})     # 24100 put is ATM+2: outside
    assert e.sides["S"].leader == 23900


def test_leader_is_nearer_of_oi_and_volume_leaders():
    c, p = chain(puts={23600: (2000, 100), 23950: (500, 900)})
    win = window(STRIKES, 24000, "S", 10)
    assert pick_candidate(p, win, PRICE) == (23950, "volume")          # volume leader is nearer to price
    _, p2 = chain(puts={23950: (2000, 100), 24050: (500, 900)})        # equal distance (60 vs 40?) -> nearer
    assert pick_candidate(p2, win, PRICE)[0] == 24050
    _, p3 = chain(puts={23950: (900, 100), 24070: (0, 0)})
    vals = {23950: (900, 100), 24070: (500, 900)}                      # tie on distance (60 vs 60) -> higher OI
    assert pick_candidate(vals, [23950, 24070], 24010) == (23950, "oi")


# ------------------------------------------------------------------ scenarios
def test_support_strong_and_resistance_strong():
    e, clk = eng(), Clock()
    step(e, clk, puts={23900: (1000, 1000)}, calls={24200: (1000, 1000)})
    cur = e.current(clk.t)
    assert cur["support"]["state"]["code"] == "S_STRONG" and cur["support"]["state"]["score"] == 1
    assert cur["resistance"]["state"]["code"] == "R_STRONG" and cur["resistance"]["state"]["score"] == -1
    assert cur["overall_bias"]["label"] == "Neutral"


def test_support_wtb_is_bearish_and_wtt_bullish():
    e, clk = eng(), Clock()
    step(e, clk, puts={23900: (1000, 1000), 23800: (820, 820)})
    s = e.current(clk.t)["support"]
    assert s["state"]["code"] == "S_WTB" and s["state"]["score"] == -2 and s["down_strike"] == 23800
    e2, clk2 = eng(), Clock()
    step(e2, clk2, puts={23900: (1000, 1000), 23950: (800, 800)})
    assert e2.current(clk2.t)["support"]["state"]["code"] == "S_WTT"


def test_both_when_challengers_tie():
    e, clk = eng(), Clock()
    step(e, clk, puts={23900: (1000, 1000), 23950: (800, 800), 23850: (820, 820)})
    assert e.sides["S"].lean == "BOTH" and e.sides["S"].state == "S_BOTH"


def test_wtb_then_shift_down_is_blood_bath_with_override():
    e, clk = eng(), Clock()
    step(e, clk, puts={23900: (1000, 1000), 23800: (820, 820)})
    ev = step(e, clk, puts={23900: (1000, 1000), 23800: (1100, 1100)})
    assert any(x["kind"] == "LEADER_CHANGE" and x["strike"] == 23800 for x in ev)
    s = e.sides["S"]
    assert s.state == "S_BLOOD_BATH" and s.level == 1
    b = e.overall_bias(clk.t)
    assert b["override"] == "blood_bath" and b["label"] == "Blood bath (level 1)"


def test_shift_down_then_wtb_again_is_extreme_level_2():
    e, clk = eng(), Clock()
    step(e, clk, puts={23900: (1000, 1000)})
    step(e, clk, puts={23900: (1000, 1000), 23800: (1100, 1100)})                  # shift down
    step(e, clk, puts={23900: (500, 500), 23800: (1100, 1100), 23700: (900, 900)}, secs=61)  # settled, old leader decayed, WTB again
    s = e.sides["S"]
    assert s.state == "S_BLOOD_BATH_X" and s.level == 2
    # a further shift down + WTB -> level 3
    step(e, clk, puts={23900: (500, 500), 23800: (1100, 1100), 23700: (1300, 1300)})
    assert s.state == "S_BLOOD_BATH" and s.level == 2
    step(e, clk, puts={23900: (500, 500), 23800: (300, 300), 23700: (1300, 1300), 23600: (1000, 1000)}, secs=61)
    assert s.state == "S_BLOOD_BATH_X" and s.level == 3


def test_recovery_after_shift_down_same_and_different_strike():
    e, clk = eng(), Clock()
    step(e, clk, puts={23900: (1000, 1000)})
    step(e, clk, puts={23900: (1000, 1000), 23800: (1100, 1100)})
    # same leader strike (23800), the old leader above still >= 75% -> WTT -> recovery
    step(e, clk, puts={23900: (1000, 1000), 23800: (1100, 1100)}, secs=61)
    assert e.sides["S"].state == "S_RECOVERY" and e.sides["S"].level == 0
    e2, clk2 = eng(), Clock()
    step(e2, clk2, puts={23900: (1000, 1000)})
    step(e2, clk2, puts={23900: (1000, 1000), 23800: (1100, 1100)})
    step(e2, clk2, puts={23900: (200, 200), 23800: (1100, 1100), 23850: (950, 950)}, secs=61)   # a different strike leads the lean
    assert e2.sides["S"].state == "S_RECOVERY" and e2.sides["S"].lean_info["up_strike"] == 23850


def test_rally_extreme_rally_and_relapse():
    e, clk = eng(), Clock()
    step(e, clk, puts={23800: (1000, 1000)})
    step(e, clk, puts={23800: (1000, 1000), 23900: (1100, 1100)})                # shift up
    assert e.sides["S"].state == "S_SHIFT_UP" and e.current(clk.t)["support"]["state"]["score"] == 3
    step(e, clk, puts={23800: (300, 300), 23900: (1100, 1100), 23950: (900, 900)}, secs=61)  # settled, WTT again
    assert e.sides["S"].state == "S_RALLY_X" and e.sides["S"].level == 2
    step(e, clk, puts={23800: (900, 900), 23900: (1100, 1100), 23950: (100, 100)})  # WTB
    assert e.sides["S"].state == "S_RELAPSE"


def test_resistance_wtt_bullish_breakout_and_cap_down():
    e, clk = eng(), Clock()
    step(e, clk, calls={24200: (1000, 1000), 24300: (850, 850)})
    assert e.sides["R"].state == "R_WTT" and e.current(clk.t)["resistance"]["state"]["score"] == 2
    step(e, clk, calls={24200: (1000, 1000), 24300: (1200, 1200)})
    assert e.sides["R"].state == "R_SHIFT_UP"
    e2, clk2 = eng(), Clock()
    step(e2, clk2, calls={24200: (1000, 1000)})
    step(e2, clk2, calls={24200: (1000, 1000), 24100: (1200, 1200)})
    assert e2.sides["R"].state == "R_SHIFT_DOWN" and e2.current(clk2.t)["resistance"]["state"]["score"] == -3


# ------------------------------------------------------------------ guards
def test_shift_margin_and_hold():
    e, clk = eng(min_hold_s=10, shift_margin_pct=2), Clock()
    step(e, clk, puts={23900: (1000, 1000)})
    step(e, clk, puts={23900: (1000, 1000), 23800: (1010, 1010)})               # +1%: not enough
    assert e.sides["S"].leader == 23900
    step(e, clk, puts={23900: (1000, 1000), 23800: (1030, 1030)})               # +3%: pending
    assert e.sides["S"].leader == 23900 and e.sides["S"].pending[0] == 23800
    step(e, clk, puts={23900: (1000, 1000), 23800: (1030, 1030)}, secs=5)       # held 5 s
    assert e.sides["S"].leader == 23900
    step(e, clk, puts={23900: (1000, 1000), 23800: (1030, 1030)}, secs=6)       # held 11 s -> shift
    assert e.sides["S"].leader == 23800


def test_pending_cancelled_when_challenger_falls_back():
    e, clk = eng(min_hold_s=10), Clock()
    step(e, clk, puts={23900: (1000, 1000)})
    step(e, clk, puts={23900: (1000, 1000), 23800: (1100, 1100)})
    step(e, clk, puts={23900: (1000, 1000), 23800: (900, 900)}, secs=6)
    step(e, clk, puts={23900: (1000, 1000), 23800: (1100, 1100)}, secs=6)       # restarts the hold
    assert e.sides["S"].leader == 23900


def test_guards_disabled_with_zero():
    e, clk = eng(min_hold_s=0, shift_margin_pct=0, settle_s=0), Clock()
    step(e, clk, puts={23900: (1000, 1000)})
    step(e, clk, puts={23900: (1000, 1000), 23850: (1001, 1001)})
    assert e.sides["S"].leader == 23850


def test_settle_window_keeps_shift_state():
    e, clk = eng(), Clock()                                                      # settle_s default 60
    step(e, clk, puts={23900: (1000, 1000)})
    step(e, clk, puts={23900: (1000, 1000), 23800: (1100, 1100)})
    step(e, clk, puts={23900: (500, 500), 23800: (1100, 1100), 23700: (900, 900)}, secs=30)   # WTB but settling
    assert e.sides["S"].state == "S_BLOOD_BATH" and e.current(clk.t)["support"]["settling"]
    step(e, clk, puts={23900: (500, 500), 23800: (1100, 1100), 23700: (900, 900)}, secs=31)
    assert e.sides["S"].state == "S_BLOOD_BATH_X"


# ------------------------------------------------------------------ challenger dynamics
def test_old_leader_decays_stays_and_retakes():
    e, clk = eng(), Clock()
    step(e, clk, puts={23900: (1000, 1000)})
    ev = step(e, clk, puts={23900: (1000, 1000), 23800: (1001.0 * 1.03, 1001.0 * 1.03)})
    assert e.sides["S"].leader == 23800
    assert 23900 in e.sides["S"].challengers and e.sides["S"].challengers[23900] > 96          # old leader ~97%
    ev = step(e, clk, puts={23900: (700, 700), 23800: (1031, 1031)})                            # decays below 75
    assert any(x["kind"] == "CHALLENGER_EXIT" for x in ev)
    step(e, clk, puts={23900: (900, 900), 23800: (1031, 1031)})                                 # back in 75-99 band
    assert 23900 in e.sides["S"].challengers
    ev = step(e, clk, puts={23900: (1200, 1200), 23800: (1031, 1031)})                          # retakes 100%
    assert any(x["kind"] == "RETAKE" and x["strike"] == 23900 for x in ev)


# ------------------------------------------------------------------ confusion
def test_confusion_tiers_and_end():
    e, clk = eng(), Clock()
    puts, calls = {23900: (1000, 1000)}, {24200: (950, 950)}
    step(e, clk, puts, calls)
    ev = step(e, clk, puts, calls, secs=59 * 60)
    assert not e.confusion_active
    ev = step(e, clk, puts, calls, secs=61)
    assert e.confusion_active and any(x["kind"] == "CONFUSION_START" for x in ev)
    assert e.current(clk.t)["confusion"]["tier"] == "1h"
    step(e, clk, puts, calls, secs=60 * 60)
    assert e.current(clk.t)["confusion"]["tier"] == "2h"
    step(e, clk, puts, calls, secs=60 * 60)
    assert e.current(clk.t)["confusion"]["tier"] == "3h+"
    assert e.overall_bias(clk.t)["label"] == "Confusion"
    ev = step(e, clk, {23900: (1000, 1000), 23800: (900, 900)}, calls)        # a lean -> ends
    assert any(x["kind"] == "CONFUSION_END" for x in ev) and not e.confusion_active
    assert confusion_tier(30) is None


def test_confusion_needs_similar_strength_and_strike_gap_mode():
    e, clk = eng(), Clock()
    step(e, clk, {23900: (1000, 1000)}, {24200: (500, 500)})                  # 50% apart -> never confusion
    step(e, clk, {23900: (1000, 1000)}, {24200: (500, 500)}, secs=3 * 3600)
    assert not e.confusion_active
    g, clk2 = eng(confusion_mode="strike_gap", confusion_gap_strikes=6), Clock()
    step(g, clk2, {23900: (1000, 1000)}, {24200: (300, 300)})                 # gap 300 = 6 strikes, strengths differ
    step(g, clk2, {23900: (1000, 1000)}, {24200: (300, 300)}, secs=3601)
    assert g.confusion_active


# ------------------------------------------------------------------ bias / baseline / restore
def test_bias_bands():
    from app.sr_states import bias
    assert [bias(t)["label"] for t in (7, 4, 2, 0, -1, -4, -8)] == [
        "Extreme bullish", "Bullish", "Slightly bullish", "Neutral", "Slightly bearish", "Bearish", "Extreme bearish"]


def test_baseline_from_prev_close_and_restore():
    e = eng()
    c, p = chain({23900: (1000, 1000), 23800: (820, 820)}, {24200: (1000, 1000)})
    ev = e.seed_baseline(c, p, PRICE, T0, DAY, reconstructed=True)
    assert {x["side"] for x in ev} == {"S", "R"} and all(x["flags"] & FLAG_RECONSTRUCTED for x in ev)
    assert e.sides["S"].state == "S_WTB"
    # live run to blood bath, then a fresh engine restores from the logged events
    clk = Clock()
    log = list(ev)
    log += step(e, clk, {23900: (1000, 1000), 23800: (1100, 1100)}, {24200: (1000, 1000)})
    r = eng()
    r.restore(log)
    assert r.sides["S"].leader == 23800 and r.sides["S"].state == "S_BLOOD_BATH" and r.sides["S"].level == 1
    assert r.sides["R"].leader == 24200


def test_first_live_update_is_baseline_without_anchors():
    e, clk = eng(), Clock()
    ev = step(e, clk, {23900: (1000, 1000)}, {24200: (1000, 1000)})
    assert [x["kind"] for x in ev].count("BASELINE") == 2


def test_throttled_to_once_per_second():
    e, clk = eng(), Clock()
    step(e, clk, {23900: (1000, 1000)})
    assert e.evaluate(*chain({23900: (1000, 1000)}), PRICE, clk.t + 200, DAY) == []


def test_signature_changes_only_on_meaningful_change():
    e, clk = eng(), Clock()
    step(e, clk, {23900: (1000, 1000)}, {24200: (1000, 1000)})
    sig = e.signature()
    step(e, clk, {23900: (1001, 1001)}, {24200: (1000, 1000)})
    assert e.signature() == sig
    step(e, clk, {23900: (1000, 1000), 23800: (820, 820)}, {24200: (1000, 1000)})
    assert e.signature() != sig


def test_samples_every_30s():
    e, clk = eng(), Clock()
    step(e, clk, {23900: (1000, 1000), 23800: (820, 820)}, {24200: (1000, 1000)})
    rows = e.samples(clk.t)
    assert len(rows) == 2 and e.samples(clk.t + 10_000) == []
    s = next(r for r in rows if r["side"] == "S")
    assert s["leader_strike"] == 23900 and s["c1_strike"] == 23800 and round(s["c1_pct"]) == 82
