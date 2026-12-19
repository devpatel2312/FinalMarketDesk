"""Support / resistance events (app/sr_events.py): the two examples the rules were written from, and the noise guards."""
import pytest

from app.sr_engine import SRConfig, SREngine, _lean_one, join_both
from app.sr_events import EventSide

CFG = SRConfig()
MIN = 60_000


class Feed:
    """Support (or resistance) percentages, one step a minute: feed(level, {strike: %}) -> rows for the chosen rise."""

    def __init__(self, side="S", rise=5, hold=0):
        self.ev = EventSide(side, 75.0, hold, lambda *a: _lean_one(*a[:3], CFG, a[3]),
                            lambda a, b, side: join_both(a, b, side, CFG))
        self.rise, self.t = rise, 0

    def __call__(self, level, pcts, after=MIN, metric="oi"):
        self.t += after
        rows = self.ev.step(self.t, level, metric, {k: (v, v) if isinstance(v, (int, float)) else v for k, v in pcts.items()})
        return [(r["state"], r["origin"], r["strike"], r["challenger"], r["pct"]) for r in rows if r["rises"] is None or self.rise in r["rises"]]


def shifted_up():
    f = Feed()
    assert f(25000, {25000: 100, 25100: 60, 24900: 50}) == [("STRONG", None, 25000, 25100, 60)]
    assert f(25000, {25000: 100, 25100: 75, 24900: 50}) == [("WTT", None, 25000, 25100, 75)]
    assert f(25100, {25000: 99, 25100: 100, 24900: 50}) == [("SHIFT", "BOTTOM", 25100, 25000, 99)]
    assert f(25100, {25000: 98, 25100: 100, 24900: 50}) == []        # 25000 looks like WTB but is only fading
    assert f(25100, {25000: 90, 25100: 100, 24900: 50}) == []
    return f


def shifted_down():
    f = Feed()
    f(25000, {25000: 100, 24900: 60, 25100: 50})
    assert f(25000, {25000: 100, 24900: 75, 25100: 50}) == [("WTB", None, 25000, 24900, 75)]
    assert f(24900, {25000: 99, 24900: 100, 25100: 50}) == [("SHIFT", "TOP", 24900, 25000, 99)]
    assert f(24900, {25000: 98, 24900: 100, 25100: 50}) == []        # 25000 looks like WTT but is only fading
    assert f(24900, {25000: 88, 24900: 100, 25100: 50}) == []
    return f


@pytest.mark.parametrize("start, level, origin, other, state", [
    (shifted_up, 25100, "BOTTOM", 25050, "WTB"), (shifted_up, 25100, "BOTTOM", 24950, "WTB"), (shifted_up, 25100, "BOTTOM", 25200, "WTT"),
    (shifted_down, 24900, "TOP", 24950, "WTT"), (shifted_down, 24900, "TOP", 25050, "WTT"), (shifted_down, 24900, "TOP", 24800, "WTB")])
def test_after_a_shift_another_strike_counts_at_75(start, level, origin, other, state):
    assert start()(level, {25000: 88, level: 100, other: 76}) == [(state, origin, level, other, 76)]


@pytest.mark.parametrize("start, level, origin, state, low", [(shifted_up, 25100, "BOTTOM", "WTB", 90), (shifted_down, 24900, "TOP", "WTT", 88)])
def test_the_previous_strike_counts_once_it_has_risen_enough(start, level, origin, state, low):
    f = start()
    assert f(level, {25000: low + 4, level: 100}) == []
    assert f(level, {25000: low + 5, level: 100}) == [(state, origin, level, 25000, low + 5)]
    assert f(level, {25000: low + 3, level: 100}) == []              # said once, until it has faded
    assert f(level, {25000: 60, level: 100}) == [("STRONG", origin, level, None, None)]
    assert f(level, {25000: 76, level: 100}) == [(state, origin, level, 25000, 76)]


def test_the_rise_is_a_setting():
    for rise, want in ((5, 1), (6, 0), (10, 0), (1, 0)):             # with 1 it was already listed at 91
        f = shifted_up()
        f.rise = rise
        f(25100, {25000: 91, 25100: 100})
        assert len(f(25100, {25000: 95, 25100: 100})) == want


@pytest.mark.parametrize("start, level, origin", [(shifted_up, 25100, "BOTTOM"), (shifted_down, 24900, "TOP")])
def test_now_strong_when_the_previous_strike_has_faded(start, level, origin):
    f = start()
    assert f(level, {25000: 75, level: 100}) == []
    assert f(level, {25000: 74, level: 100}) == [("STRONG", origin, level, None, None)]


def test_the_level_moves_back():
    f = shifted_up()
    assert f(25000, {25000: 100, 25100: 99}) == [("SHIFT", "TOP", 25000, 25100, 99)]


def test_a_percentage_around_75_and_two_equal_strikes_do_not_fill_the_list():
    f = Feed()
    f(100, {100: 100, 110: 50})
    assert len(f(100, {100: 100, 110: 75.2})) == 1
    assert [f(100, {100: 100, 110: v}) for v in (74.8, 75.1, 73.5, 76)] == [[]] * 4
    assert f(100, {100: 100, 110: 80, 120: 81}) == []
    assert f(100, {100: 100, 110: 80, 120: 82}) == [("WTT", None, 100, 120, 82)]
    assert f(100, {100: 100, 110: 72, 120: 72}) == [("STRONG", None, 100, 110, 72)]


def test_changes_must_last():
    f = Feed(hold=10_000)
    f(100, {100: 100, 110: 50})
    assert f(100, {100: 100, 110: 80}) == [] and f(100, {100: 100, 110: 50}, 5_000) == []     # 5 s: nothing
    assert f(100, {100: 100, 110: 80}) == [] and len(f(100, {100: 100, 110: 80}, 10_000)) == 1
    assert f(110, {100: 97, 110: 100}) == [] and f(100, {100: 100, 110: 97}, 20_000) == []    # the level came back: no shift
    assert f(110, {100: 97, 110: 100}) == []
    began = f.t
    f.t += 30_000
    rows = f.ev.step(f.t, 110, "oi", {100: (90, 90), 110: (100, 100)})
    assert [(r["state"], r["ts"], r["pct"]) for r in rows] == [("SHIFT", began, 97)]          # listed at the time it moved


def test_a_rise_is_measured_on_one_metric():
    """The level turns from an OI level into a volume level: the previous strike's volume % is higher, but has not risen."""
    f = Feed()
    f(100, {100: (100, 100), 110: (80, 80)})
    assert f(110, {100: (80, 95), 110: (100, 100)})[0][0] == "SHIFT"
    assert f(110, {100: (79, 94), 110: (100, 100)}, metric="volume") == []
    assert f(110, {100: (79, 93), 110: (100, 100)}, metric="oi+vol") == []


def test_the_live_engine_continues_the_rebuilt_history():
    old, live = SREngine("N", "E", "spot", "T"), SREngine("N", "E", "spot", "T")
    calls = {100: (1, 1), 110: (100, 100)}
    puts = lambda a, b: {90: (a, a), 100: (b, b), 110: (1, 1)}
    t = 0
    for a, b in ((100, 80), (100, 80), (97, 100), (97, 100), (97, 100), (95, 100)):
        t += 31_000
        old.evaluate(calls, puts(a, b), 101, t, "d")
    assert [(r["state"], r["origin"]) for r in old.changes() if r["side"] == "S"] == [("WTT", None), ("SHIFT", "BOTTOM")]
    live.evaluate(calls, puts(94, 100), 101, t, "d")                                            # opened just now: knows nothing
    live.changes()
    for s, side in live.event_sides.items():
        side.take_over(old.event_sides[s])
    for a in (93, 92, 99, 99):
        t += 31_000
        live.evaluate(calls, puts(a, 100), 101, t, "d")
    assert [(r["state"], r["origin"], r["challenger"]) for r in live.changes() if r["side"] == "S"] == [("WTB", "BOTTOM", 90)]


def test_the_card_says_what_the_list_says():
    f = shifted_up()
    now = lambda p, rise=5, level=25100: next(e for e in f.ev.now(level, "oi", {k: (v, v) for k, v in p.items()}) if e["rises"] is None or rise in e["rises"])
    p = {25000: 89, 25100: 100, 24900: 50}
    f(25100, p)
    assert (now(p)["state"], now(p)["origin"], now(p)["challenger"], now(p)["pct"]) == ("SHIFT", "BOTTOM", 24900, 50)    # not the fading 25000
    p = {25000: 95, 25100: 100, 24900: 50}
    assert f(25100, p)[0][0] == "WTB"
    assert [(now(p, r)["state"], now(p, r)["challenger"]) for r in (5, 10)] == [("WTB", 25000), ("SHIFT", 24900)]
    assert now({**p, 25000: 93})["pct"] == 93                                                                 # the % of this moment
    moved = now({25100: 98, 25200: 100}, level=25200)
    assert (moved["state"], moved["origin"], moved["prev"], moved["moving"]) == ("SHIFT", "BOTTOM", 25100, True)


BOTH = {"metric": "oi+vol"}


def states(side, *steps):
    f = Feed(side)
    return [[r[0] for r in f(100, {100: (100, 100), 90: (50, 50), 110: (50, 50), **x}, **BOTH)] for x in steps]


def test_support_of_oi_and_volume_is_wtb_only_when_both_are_weak_below():
    assert states("S", {}, {90: (80, 50)}, {90: (50, 80)}, {90: (80, 76)}) == [["STRONG"], [], [], ["WTB"]]
    assert states("S", {}, {90: (80, 50), 80: (50, 76)}) == [["STRONG"], ["WTB"]]                       # each at its own strike
    assert states("S", {}, {110: (50, 80)}) == [["STRONG"], ["WTT"]]                                    # to the top one is enough
    assert states("S", {}, {110: (76, 50), 90: (95, 50)}) == [["STRONG"], ["WTT"]]                      # 95% below does not count


def test_resistance_of_oi_and_volume_is_wtt_only_when_both_are_weak_above():
    assert states("R", {}, {110: (80, 50)}, {110: (80, 76)}) == [["STRONG"], [], ["WTT"]]
    assert states("R", {}, {90: (50, 80)}) == [["STRONG"], ["WTB"]]
    assert states("R", {}, {90: (76, 50), 110: (95, 50)}) == [["STRONG"], ["WTB"]]


def test_both_weak_ends_when_one_of_them_recovers():
    assert states("S", {}, {90: (80, 80)}, {90: (80, 74)}, {90: (80, 72)}) == [["STRONG"], ["WTB"], [], ["STRONG"]]


def test_a_level_of_one_column_ignores_the_other_column():
    f = Feed("S")
    assert [r[0] for r in f(100, {100: (100, 60), 90: (50, 90)}, metric="oi")] == ["STRONG"]
    f = Feed("S")
    assert [r[0] for r in f(100, {100: (60, 100), 90: (95, 50)}, metric="volume")] == ["STRONG"]


def test_oi_is_never_compared_with_volume():
    """Strikes on both sides in both columns. OI alone says WTT (90 above, 80 below), volume alone WTB (78 above, 99 below): 99 % of
    volume is not "more" than 90 % of OI. For a support one column is enough for WTT, for a resistance for WTB."""
    both = {110: (90, 78), 90: (80, 99)}
    assert states("S", {}, both) == [["STRONG"], ["WTT"]] and states("R", {}, both) == [["STRONG"], ["WTB"]]
    assert states("S", {}, {110: (80, 78), 90: (90, 99)}) == [["STRONG"], ["WTB"]]                      # both columns say WTB
    assert states("R", {}, {110: (90, 99), 90: (80, 78)}) == [["STRONG"], ["WTT"]]


def test_the_strike_shown_is_kept_while_it_leads_its_own_column():
    f = Feed("S")
    step = lambda **x: [(r[0], r[3]) for r in f(100, {100: (100, 100), 110: (50, 50), 120: (50, 50), **{int(k[1:]): v for k, v in x.items()}}, **BOTH)]
    step()
    assert step(_110=(80, 50)) == [("WTT", 110)]
    assert step(_110=(80, 50), _120=(50, 95)) == []                  # 95 % of volume does not beat 80 % of OI
    assert step(_110=(80, 50), _120=(85, 95)) == [("WTT", 120)]      # 85 % of OI does
