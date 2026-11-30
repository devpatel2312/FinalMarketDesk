"""TASK 2 acceptance - support/resistance states (docs/SR_SPEC.md section 2): every transition."""
import pytest

from app.sr_engine import FLAG_RECONSTRUCTED, SRConfig, SREngine
from app.sr_scenario import STEPS, ScenarioPlayer

STRIKES = [23500 + 50 * i for i in range(21)]        # 23,500 .. 24,500
PRICE = 24010.0                                      # ATM 24,000: puts scanned <= 24,050, calls >= 23,950
DAY = "2026-12-01"
T0 = 1_796_000_000_000


class Run:
    """Drives one engine with a simulated clock. Values are (oi, volume); a bare number = both."""

    def __init__(self, **cfg):
        self.e = SREngine("NIFTY", DAY, "spot", "TEST", SRConfig(**{"min_hold_s": 0, **cfg}))
        self.e.set_step(STRIKES)
        self.t = T0

    @staticmethod
    def _chain(over):
        v = {k: (100.0, 100.0) for k in STRIKES}
        for k, x in (over or {}).items():
            v[k] = x if isinstance(x, tuple) else (float(x), float(x))
        return v

    def step(self, puts=None, calls=None, secs=1):
        self.t += int(secs * 1000)
        return self.e.evaluate(self._chain(calls), self._chain(puts), PRICE, self.t, DAY)

    @property
    def S(self):
        return self.e.sides["S"].state

    @property
    def R(self):
        return self.e.sides["R"].state


# ------------------------------------------------------------------ plain leans
def test_strong_both_sides_and_resistance_strong_is_its_own_state():
    r = Run()
    r.step({23900: 1000}, {24200: 1000})
    assert (r.S, r.R) == ("S_STRONG", "R_STRONG")


def test_wtt_and_wtb_on_both_sides():
    r = Run()
    r.step({23900: 1000, 23950: 800}, {24200: 1000, 24300: 800})          # challengers ABOVE
    assert (r.S, r.R) == ("S_WTT", "R_WTT")
    r2 = Run()
    r2.step({23900: 1000, 23850: 800}, {24200: 1000, 24100: 800})         # challengers BELOW
    assert (r2.S, r2.R) == ("S_WTB", "R_WTB")


def test_threshold_75_is_inclusive():
    r = Run()
    r.step({23900: 1000, 23950: 750})
    assert r.S == "S_WTT"
    r2 = Run()
    r2.step({23900: 1000, 23950: 749})
    assert r2.S == "S_STRONG"


def test_both_sides_challenged_larger_wins():
    r = Run()
    r.step({23900: 1000, 23950: 900, 23850: 800})
    assert r.S == "S_WTT"
    r2 = Run()
    r2.step({23900: 1000, 23950: 800, 23850: 900})
    assert r2.S == "S_WTB"


def test_both_within_5_points_keeps_previous_lean():
    r = Run()
    r.step({23900: 1000, 23850: 800})                                   # WTB
    assert r.S == "S_WTB"
    r.step({23900: 1000, 23850: 800, 23950: 830})                       # up 83 vs down 80: within 5 -> keep WTB
    assert r.S == "S_WTB"
    r.step({23900: 1000, 23850: 800, 23950: 860})                       # 86 vs 80: WTT wins
    assert r.S == "S_WTT"
    r3 = Run()
    r3.step({23900: 1000, 23850: 800, 23950: 820})                      # from STRONG: keep STRONG
    assert r3.S == "S_STRONG"


def test_oi_plus_vol_level_uses_metric_with_higher_challenger():
    r = Run()
    # level 23,900 is top on both OI and volume ("OI+VOL").
    # above: 23,950 has volume 90% (OI 10%); below: 23,850 has OI 80% (volume 10%) -> volume 90% wins -> WTT
    r.step({23900: (1000, 1000), 23950: (100, 900), 23850: (800, 100)})
    assert r.e.sides["S"].metric == "oi+vol" and r.S == "S_WTT"
    assert r.e.sides["S"].lean_info["metric"] == "volume"
    r2 = Run()
    r2.step({23900: (1000, 1000), 23950: (100, 760), 23850: (920, 100)})  # OI 92% below beats vol 76% above
    assert r2.S == "S_WTB" and r2.e.sides["S"].lean_info["metric"] == "oi"


# ------------------------------------------------------------------ shifts
def test_shift_up_waits_60s_then_persists_while_strong():
    r = Run()
    r.step({23900: 1000})
    ev = r.step({23900: 600, 23950: 1100})                              # level moves up (bottom to top)
    assert r.S == "S_SHIFT_UP"
    assert any(e["kind"] == "LEADER_CHANGE" and "bottom to top" in e["reason"] for e in ev)
    r.step({23900: 950, 23950: 1100}, secs=30)                         # WTB challenger, but settling
    assert r.S == "S_SHIFT_UP"
    r.step({23900: 600, 23950: 1100}, secs=31)                         # settled, STRONG -> stays SHIFT_UP
    assert r.S == "S_SHIFT_UP"


def test_shift_up_then_wtt_again_is_g3_then_wtb_is_plain():
    r = Run()
    r.step({23900: 1000})
    r.step({23900: 600, 23950: 1100})
    r.step({23900: 300, 23950: 1100, 24000: 900}, secs=61)             # WTT again -> SHIFT_UP_WTT (G3)
    assert r.S == "S_SHIFT_UP_WTT"
    r.step({23900: 300, 23950: 1100, 24000: 900})                      # still WTT -> stays
    assert r.S == "S_SHIFT_UP_WTT"
    r.step({23900: 900, 23950: 1100, 24000: 300})                      # WTB -> plain WTB (R0)
    assert r.S == "S_WTB"


def test_shift_up_then_wtb_directly_is_plain_wtb():
    r = Run()
    r.step({23900: 1000})
    r.step({23900: 600, 23950: 1100})
    r.step({23900: 900, 23950: 1100}, secs=61)
    assert r.S == "S_WTB"


def test_g3_then_strong_returns_to_strong():
    r = Run()
    r.step({23900: 1000})
    r.step({23900: 600, 23950: 1100})
    r.step({23900: 300, 23950: 1100, 24000: 900}, secs=61)
    r.step({23900: 300, 23950: 1100, 24000: 300})
    assert r.S == "S_STRONG"


def test_shift_down_then_wtb_again_is_r2_and_wtt_is_plain():
    r = Run()
    r.step({23900: 1000})
    ev = r.step({23900: 600, 23850: 1100})                             # top to bottom
    assert r.S == "S_SHIFT_DOWN" and any("top to bottom" in e["reason"] for e in ev)
    r.step({23900: 600, 23850: 1100}, secs=61)                         # STRONG -> stays SHIFT_DOWN
    assert r.S == "S_SHIFT_DOWN"
    r.step({23900: 300, 23850: 1100, 23800: 880})                      # WTB again -> SHIFT_DOWN_WTB (R2)
    assert r.S == "S_SHIFT_DOWN_WTB"
    r.step({23900: 880, 23850: 1100, 23800: 300})                      # WTT -> plain WTT (G1)
    assert r.S == "S_WTT"


def test_shift_down_then_wtt_directly_is_plain_wtt():
    r = Run()
    r.step({23900: 1000})
    r.step({23900: 600, 23850: 1100})
    r.step({23900: 900, 23850: 1100}, secs=61)
    assert r.S == "S_WTT"


def test_another_shift_restarts_the_shift_state():
    r = Run()
    r.step({23900: 1000})
    r.step({23900: 600, 23850: 1100})
    r.step({23900: 300, 23850: 1100, 23800: 880}, secs=61)
    assert r.S == "S_SHIFT_DOWN_WTB"
    r.step({23900: 300, 23850: 600, 23800: 1300})                      # a further shift down
    assert r.S == "S_SHIFT_DOWN"
    r.step({23900: 300, 23850: 300, 23800: 1300, 23900 + 50: 100}, secs=61)
    r.step({23850: 1300, 23800: 600})                                  # shift up again
    assert r.S == "S_SHIFT_UP"


def test_resistance_mirrors_support_states():
    r = Run()
    r.step(calls={24200: 1000})
    assert r.R == "R_STRONG"
    r.step(calls={24200: 600, 24250: 1100})
    assert r.R == "R_SHIFT_UP"
    r.step(calls={24200: 300, 24250: 1100, 24300: 900}, secs=61)
    assert r.R == "R_SHIFT_UP_WTT"
    r.step(calls={24250: 1100, 24200: 900, 24300: 300})
    assert r.R == "R_WTB"
    r.step(calls={24250: 600, 24200: 1300})
    assert r.R == "R_SHIFT_DOWN"
    r.step(calls={24250: 300, 24200: 1300, 24150: 1000}, secs=61)        # 77% below
    assert r.R == "R_SHIFT_DOWN_WTB"


def test_settle_seconds_is_config_and_zero_disables():
    r = Run(settle_s=0)
    r.step({23900: 1000})
    r.step({23900: 300, 23950: 1100, 24000: 900})                      # shift + WTT in the same second
    assert r.S == "S_SHIFT_UP_WTT"
    r2 = Run(settle_s=5)
    r2.step({23900: 1000})
    r2.step({23900: 300, 23950: 1100, 24000: 900})
    assert r2.S == "S_SHIFT_UP"
    r2.step({23900: 300, 23950: 1100, 24000: 900}, secs=5)
    assert r2.S == "S_SHIFT_UP_WTT"


# ------------------------------------------------------------------ no change / flicker guard
def test_no_change_produces_no_events():
    r = Run()
    r.step({23900: 1000, 23850: 800}, {24200: 1000})
    before = (r.S, r.R)
    for _ in range(5):
        assert r.step({23900: 1000, 23850: 800}, {24200: 1000}) == []
    assert (r.S, r.R) == before


def test_flicker_guard_level_does_not_shift_on_small_or_brief_moves():
    r = Run(min_hold_s=10, shift_margin_pct=2)
    r.step({23900: 1000})
    for i in range(20):                                                # challenger flips 101% / 99% every second
        r.step({23900: 1000, 23950: 1010 if i % 2 else 990})
    assert r.e.sides["S"].leader == 23900 and r.S != "S_SHIFT_UP"


def test_flicker_guard_lean_holds_when_both_sides_are_close():
    r = Run()
    r.step({23900: 1000, 23950: 800})
    assert r.S == "S_WTT"
    for i in range(10):                                                # 80 vs 82, 82 vs 80 ... within 5 points
        up, dn = (800, 820) if i % 2 else (820, 800)
        r.step({23900: 1000, 23950: up, 23850: dn})
        assert r.S == "S_WTT"


# ------------------------------------------------------------------ baseline + scenario player
def test_baseline_from_prev_close_starts_plain_states():
    e = SREngine("NIFTY", DAY, "spot", "TEST", SRConfig())
    c = {k: (100.0, 100.0) for k in STRIKES}
    p = dict(c)
    p[23900], p[23850] = (1000.0, 1000.0), (820.0, 820.0)
    c[24200] = (1000.0, 1000.0)
    ev = e.seed_baseline(c, p, PRICE, T0, DAY, reconstructed=True)
    assert e.sides["S"].state == "S_WTB" and e.sides["R"].state == "R_STRONG"
    assert all(x["kind"] == "BASELINE" and x["flags"] & FLAG_RECONSTRUCTED for x in ev)


def test_scenario_player_shows_every_state_in_order():
    p = ScenarioPlayer("MOCK", step_seconds=8)
    t0 = p.started
    seen = {"support": [], "resistance": []}
    for sec in range(8 * len(STEPS)):
        p.tick(t0 + sec + 0.5)
        if sec % 8 == 7:                                               # end of each step
            cur = p.current(t0 + sec + 0.5)
            i = cur["scenario"]["step"] - 1
            for side, col in (("support", 3), ("resistance", 4)):
                assert cur[side]["state"]["code"] == STEPS[i][col], (sec, side, STEPS[i][0])
                seen[side].append(cur[side]["state"]["code"])
    assert set(seen["support"]) == {"S_STRONG", "S_WTT", "S_SHIFT_UP", "S_SHIFT_UP_WTT", "S_WTB", "S_SHIFT_DOWN", "S_SHIFT_DOWN_WTB"}
    assert set(seen["resistance"]) == {"R_STRONG", "R_WTT", "R_SHIFT_UP", "R_SHIFT_UP_WTT", "R_WTB", "R_SHIFT_DOWN", "R_SHIFT_DOWN_WTB"}
