"""TASK 1 acceptance - support/resistance selection: one level, one metric (docs/SR_SPEC.md section 1)."""
from app.sr_engine import SRConfig, SREngine, pick_candidate, window

STRIKES = [24500 + 50 * i for i in range(41)]       # 24500 .. 26500
PRICE = 25510.0                                      # ATM = 25500
T0 = 1_796_000_000_000
DAY = "2026-12-01"


def flat(over=None):
    v = {k: (100.0, 100.0) for k in STRIKES}
    v.update(over or {})
    return v


# 1. OI leader nearer than volume leader -> OI
def test_oi_leader_nearer_gives_oi():
    calls = flat({25600: (5000, 200), 26000: (300, 9000)})      # OI leader 25600 (90 away), VOL leader 26000 (490 away)
    win = window(STRIKES, 25500, "R")
    assert pick_candidate(calls, win, PRICE) == (25600, "oi")


# 2. Volume leader nearer -> VOL
def test_volume_leader_nearer_gives_vol():
    calls = flat({26000: (5000, 200), 25650: (300, 9000)})      # VOL leader 25650 is nearer
    win = window(STRIKES, 25500, "R")
    assert pick_candidate(calls, win, PRICE) == (25650, "volume")
    puts = flat({25000: (5000, 200), 25400: (300, 9000)})       # same on the put side
    assert pick_candidate(puts, window(STRIKES, 25500, "S"), PRICE) == (25400, "volume")


# 3. Same strike -> OI+VOL
def test_same_strike_gives_oi_plus_vol():
    puts = flat({25300: (5000, 9000)})
    assert pick_candidate(puts, window(STRIKES, 25500, "S"), PRICE) == (25300, "oi+vol")


def test_equidistant_prefers_oi():
    # price 25500 exactly: OI leader 25400 and VOL leader 25600 are both 100 away -> OI wins
    vals = flat({25400: (5000, 10), 25600: (10, 9000)})
    assert pick_candidate(vals, [25400, 25450, 25500, 25550, 25600], 25500.0) == (25400, "oi")
    # even when the volume leader's own number is larger
    vals2 = flat({25400: (500, 10), 25600: (10, 99999)})
    assert pick_candidate(vals2, [25400, 25600], 25500.0)[1] == "oi"


# 4. Window boundaries, both sides: from ATM-1 / ATM+1 to ALL strikes in that direction
def test_window_boundaries_both_sides():
    r = window(STRIKES, 25500, "R")
    assert r[0] == 25450 and r[-1] == STRIKES[-1] == 26500 and len(r) == 22     # ATM-1 .. highest strike
    s = window(STRIKES, 25500, "S")
    assert s[-1] == 25550 and s[0] == STRIKES[0] == 24500 and len(s) == 22      # lowest strike .. ATM+1


def test_far_strikes_count_and_only_atm_plus_minus_2_excluded():
    calls = flat({25400: (99999, 99999),          # ATM-2: below the resistance window -> ignored
                  26450: (5000, 5000),            # far OTM call: inside (no +10 limit)
                  25800: (800, 800)})
    assert pick_candidate(calls, window(STRIKES, 25500, "R"), PRICE) == (26450, "oi+vol")
    puts = flat({25600: (99999, 99999),           # ATM+2: above the support window -> ignored
                 24550: (5000, 5000),             # far OTM put: inside (no -10 limit)
                 25200: (800, 800)})
    assert pick_candidate(puts, window(STRIKES, 25500, "S"), PRICE) == (24550, "oi+vol")


def test_optional_depth_limit_still_works():
    r = window(STRIKES, 25500, "R", 10)
    s = window(STRIKES, 25500, "S", 10)
    assert (r[0], r[-1], s[0], s[-1]) == (25450, 26000, 25000, 25550)


# Noise guard: beat by 2% and hold 10 s (0 disables)
def _engine(**cfg):
    e = SREngine("NIFTY", DAY, "spot", "TEST", SRConfig(**cfg))
    e.set_step(STRIKES)
    return e


def test_noise_guard_margin_and_hold():
    e, t = _engine(shift_margin_pct=2, min_hold_s=10), T0
    e.evaluate(flat({25800: (1000, 1000)}), flat({25200: (1000, 1000)}), PRICE, t, DAY)
    assert e.sides["R"].leader == 25800
    # nearer challenger at +1.5%: not enough
    t += 1000
    e.evaluate(flat({25800: (1000, 1000), 25700: (1015, 1015)}), flat({25200: (1000, 1000)}), PRICE, t, DAY)
    assert e.sides["R"].leader == 25800
    # +3% but only held 5 s
    for _ in range(5):
        t += 1000
        e.evaluate(flat({25800: (1000, 1000), 25700: (1030, 1030)}), flat({25200: (1000, 1000)}), PRICE, t, DAY)
    assert e.sides["R"].leader == 25800
    # held past 10 s -> replaces
    for _ in range(6):
        t += 1000
        e.evaluate(flat({25800: (1000, 1000), 25700: (1030, 1030)}), flat({25200: (1000, 1000)}), PRICE, t, DAY)
    assert e.sides["R"].leader == 25700


def test_noise_guard_disabled_with_zero():
    e, t = _engine(shift_margin_pct=0, min_hold_s=0), T0
    e.evaluate(flat({25800: (1000, 1000)}), flat({25200: (1000, 1000)}), PRICE, t, DAY)
    e.evaluate(flat({25800: (1000, 1000), 25700: (1001, 1001)}), flat({25200: (1000, 1000)}), PRICE, t + 1000, DAY)
    assert e.sides["R"].leader == 25700


# 5 (data side). The level carries exactly one label and one value; the other metric only as tooltip data
def test_snapshot_has_one_label_and_one_value():
    e = _engine(min_hold_s=0)
    e.evaluate(flat({25800: (5000, 200), 26000: (300, 9000)}),              # resistance by OI
               flat({25000: (5000, 200), 25400: (300, 9000)}), PRICE, T0, DAY)   # support by VOL
    cur = e.current(T0)
    r, s = cur["resistance"], cur["support"]
    assert (r["label"], r["value"]) == ("OI", 5000) and r["other"] == {"label": "VOL", "value": 200}
    assert (s["label"], s["value"]) == ("VOL", 9000) and s["other"] == {"label": "OI", "value": 300}
    e2 = _engine(min_hold_s=0)
    e2.evaluate(flat({25800: (5000, 9000)}), flat({25300: (4000, 7000)}), PRICE, T0, DAY)
    r2 = e2.current(T0)["resistance"]
    assert r2["label"] == "OI+VOL" and r2["value"] == 5000                 # OI+VOL is valued by OI
