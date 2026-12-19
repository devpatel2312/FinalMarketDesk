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
    win = window(STRIKES, PRICE, "R")
    assert pick_candidate(calls, win, PRICE) == (25600, "oi")


# 2. Volume leader nearer -> VOL
def test_volume_leader_nearer_gives_vol():
    calls = flat({26000: (5000, 200), 25650: (300, 9000)})      # VOL leader 25650 is nearer
    win = window(STRIKES, PRICE, "R")
    assert pick_candidate(calls, win, PRICE) == (25650, "volume")
    puts = flat({25000: (5000, 200), 25400: (300, 9000)})       # same on the put side
    assert pick_candidate(puts, window(STRIKES, PRICE, "S"), PRICE) == (25400, "volume")


# 3. Same strike -> OI+VOL
def test_same_strike_gives_oi_plus_vol():
    puts = flat({25300: (5000, 9000)})
    assert pick_candidate(puts, window(STRIKES, PRICE, "S"), PRICE) == (25300, "oi+vol")


def test_equidistant_prefers_oi():
    # price 25500 exactly: OI leader 25400 and VOL leader 25600 are both 100 away -> OI wins
    vals = flat({25400: (5000, 10), 25600: (10, 9000)})
    assert pick_candidate(vals, [25400, 25450, 25500, 25550, 25600], 25500.0) == (25400, "oi")
    # even when the volume leader's own number is larger
    vals2 = flat({25400: (500, 10), 25600: (10, 99999)})
    assert pick_candidate(vals2, [25400, 25600], 25500.0)[1] == "oi"


# 4. Window boundaries, both sides: from one below / above the price to ALL strikes in that direction
def test_window_boundaries_both_sides():
    r = window(STRIKES, PRICE, "R")
    assert r[0] == 25500 and r[-1] == STRIKES[-1] == 26500 and len(r) == 21     # one below the price .. highest strike
    s = window(STRIKES, PRICE, "S")
    assert s[-1] == 25550 and s[0] == STRIKES[0] == 24500 and len(s) == 22      # lowest strike .. one above the price
    # price just under a strike: that strike is the one above, although it is also the ATM
    assert window(STRIKES, 25694.25, "S")[-1] == 25700 and window(STRIKES, 25694.25, "R")[0] == 25650
    assert window(STRIKES, 25700, "S")[-1] == 25750 and window(STRIKES, 25700, "R")[0] == 25650      # exactly on a strike


def test_far_strikes_count_and_only_two_beyond_the_price_excluded():
    calls = flat({25450: (99999, 99999),          # two below the price: below the resistance window -> ignored
                  26450: (5000, 5000),            # far OTM call: inside (no +10 limit)
                  25800: (800, 800)})
    assert pick_candidate(calls, window(STRIKES, PRICE, "R"), PRICE) == (26450, "oi+vol")
    puts = flat({25600: (99999, 99999),           # two above the price: above the support window -> ignored
                 24550: (5000, 5000),             # far OTM put: inside (no -10 limit)
                 25200: (800, 800)})
    assert pick_candidate(puts, window(STRIKES, PRICE, "S"), PRICE) == (24550, "oi+vol")


def test_optional_depth_limit_still_works():
    r = window(STRIKES, PRICE, "R", 10)
    s = window(STRIKES, PRICE, "S", 10)
    assert (r[0], r[-1], s[0], s[-1]) == (25500, 26000, 25000, 25550)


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


def test_a_new_session_takes_its_level_and_weakness_at_once():
    """18 Dec 2026, 09:15:00: yesterday's support 25,500 had the highest OI and volume; today's first volume is highest at 25,700."""
    e = _engine()
    calls = flat({26000: (5000, 5000)})
    e.evaluate(calls, flat({25500: (9000, 9000)}), 25700.0, T0, "2026-12-17")
    assert (e.sides["S"].leader, e.sides["S"].metric) == (25500, "oi+vol")
    e.changes()
    puts = flat({25500: (8437455, 58305), 25600: (6282120, 67990), 25650: (2796105, 72540), 25700: (4860180, 85800), 25750: (1194310, 25025)})
    e.evaluate(calls, puts, 25694.25, T0 + 60_000, DAY)
    now = e.current(0)["support"]["events"][0]
    assert (e.sides["S"].leader, e.sides["S"].metric) == (25700, "volume")
    assert (now["state"], now["origin"], now["challenger"], now["pct"], now["moving"]) == ("WTB", "BOTTOM", 25650, 84.5, False)
    assert [(r["state"], r["strike"]) for r in e.changes() if r["side"] == "S"] == [("SHIFT", 25700), ("WTB", 25700)]


def test_a_level_that_is_being_replaced_is_judged_by_its_own_column():
    e = _engine()
    calls = flat({26000: (5000, 5000)})
    e.evaluate(calls, flat({25300: (9000, 9000)}), PRICE, T0, DAY)
    e.evaluate(calls, flat({25300: (9000, 5000), 25400: (3000, 8000), 25350: (3000, 7000)}), PRICE, T0 + 1000, DAY)
    side = e.sides["S"]
    assert (side.leader, side.metric, side.pending[0]) == (25300, "oi", 25400)                 # still the OI level for 10 s
    assert e.current(0)["support"]["up_pct"] < 75   # volume is not looked at


def test_a_new_session_does_not_keep_yesterdays_weak_strike():
    """18 Dec 2026, 09:15:00: the resistance stays 25,700, but the highest volume above it is now at 26,000 and not at 25,800."""
    e = _engine()
    puts = flat({25000: (5000, 5000)})
    e.evaluate(flat({25700: (9000, 9000), 25800: (3000, 8000)}), puts, 25690.0, T0, "2026-12-17")
    assert e.current(0)["resistance"]["events"][0]["challenger"] == 25800
    e.changes()
    e.evaluate(flat({25700: (7303075, 78260), 25800: (11492065, 64090), 26000: (13174005, 72280)}), puts, 25694.25, T0 + 60_000, DAY)
    now = e.current(0)["resistance"]["events"][0]
    assert (e.sides["R"].leader, e.sides["R"].metric, now["state"], now["challenger"]) == (25700, "volume", "WTT", 26000)
    assert [(r["state"], r["challenger"]) for r in e.changes() if r["side"] == "R"] == [("WTT", 26000)]


def test_the_algo_can_look_further_past_the_price():
    for n in (1, 2, 3):
        assert window(STRIKES, PRICE, "S", across=n)[-1] == 25500 + 50 * n and window(STRIKES, PRICE, "R", across=n)[0] == 25550 - 50 * n
    assert window(STRIKES, STRIKES[0], "R", across=5)[0] == STRIKES[0] and window(STRIKES, STRIKES[-1], "S", across=5)[-1] == STRIKES[-1]
    puts = flat({25600: (9000, 9000), 25400: (5000, 5000)})           # the highest PE strike is two above the price
    assert pick_candidate(puts, window(STRIKES, PRICE, "S"), PRICE)[0] == 25400
    assert pick_candidate(puts, window(STRIKES, PRICE, "S", across=2), PRICE)[0] == 25600
