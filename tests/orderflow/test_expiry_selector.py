"""Smart expiry selection on REAL captured chains (stats = last session's volume / OI / dOI)."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from app.orderflow.config import Event, Weights, load_settings
from app.orderflow.expiry_selector import ExpirySelector, score_expiries, select
from app.orderflow.instruments import InstrumentStore
from app.orderflow.models import Venue
from app.orderflow.normalize import nubra as nb
from app.orderflow.sources.nubra import stats_from_chain

W = load_settings().expiry_selection.weights


def _setup(fx, asset: str):
    store = InstrumentStore(Venue.NUBRA).load(nb.instruments(fx.load(f"instruments_{asset}")).values())
    now_ms = int(datetime.fromisoformat(fx.manifest["captured_at_ist"]).timestamp() * 1000)
    stats = {}
    for _, body in fx.load_all(f"chain_{asset}_*"):
        st = stats_from_chain(body)
        stats[st.expiry] = st
    stats = {e: s for e, s in stats.items() if e in store.expiries(asset, now_ms)}
    return store, stats, now_ms, store.nearest_expiry(asset, now_ms), store.monthly_expiry(asset, now_ms)


def _today(now_ms: int) -> date:
    return datetime.fromtimestamp(now_ms / 1000).date()


def test_budget_event_lifts_the_covering_expiry(nubra_fx):
    store, stats, now_ms, nearest, monthly = _setup(nubra_fx, "NIFTY")
    budget = Event(date=date(2027, 2, 1), name="Union Budget", market="india", bonus=1.0, verify=False)
    covering = min(e for e in stats if e >= budget.date)
    base = score_expiries(stats, [], "india", "NIFTY", W, _today(now_ms))
    with_ev = score_expiries(stats, [budget], "india", "NIFTY", W, _today(now_ms))
    assert with_ev[covering].score == pytest.approx(base[covering].score + W.evt * 1.0)
    assert with_ev[covering].events and "Union Budget" in with_ev[covering].events[0]
    for e in stats:                                   # only the FIRST expiry on/after the event gets it
        if e != covering:
            assert with_ev[e].score == pytest.approx(base[e].score)

    def rank(sc):
        return sorted(sc, key=lambda e: -sc[e].score).index(covering)
    assert rank(with_ev) < rank(base) or rank(base) == 0
    # with a strong event weight the covering expiry wins a free slot
    strong = Weights(vol=W.vol, oi=W.oi, doi=W.doi, evt=1.0)
    sc = score_expiries(stats, [budget], "india", "NIFTY", strong, _today(now_ms))
    assert covering in select(sc, nearest, monthly, 3)


def test_event_for_other_market_or_past_is_ignored(nubra_fx):
    _, stats, now_ms, *_ = _setup(nubra_fx, "NIFTY")
    evs = [Event(date=date(2027, 1, 27), name="FOMC", market="crypto", verify=False),
           Event(date=date(2020, 1, 1), name="old", market="india", verify=False),
           Event(date=date(2027, 1, 20), name="TCS results", market="india", underlyings=["TCS"], verify=False)]
    sc = score_expiries(stats, evs, "india", "NIFTY", W, _today(now_ms))
    assert all(s.event_bonus == 0 for s in sc.values())


def test_nearest_and_monthly_always_included(nubra_fx):
    _, stats, now_ms, nearest, monthly = _setup(nubra_fx, "NIFTY")
    assert nearest != monthly                       # NIFTY has weeklies
    far = sorted(stats)[-3:]                        # pile events on the three farthest expiries
    evs = [Event(date=e, name=f"ev{e}", market="india", bonus=1.0, verify=False) for e in far]
    only_events = Weights(vol=0, oi=0, doi=0, evt=1.0)
    sc = score_expiries(stats, evs, "india", "NIFTY", only_events, _today(now_ms))
    chosen = select(sc, nearest, monthly, 3)
    assert nearest in chosen and monthly in chosen and len(chosen) == 3
    assert "nearest" in sc[nearest].reasons and "monthly" in sc[monthly].reasons


def test_no_duplicates_when_nearest_is_monthly(nubra_fx):
    _, stats, now_ms, nearest, monthly = _setup(nubra_fx, "BANKNIFTY")
    assert nearest == monthly                       # BANKNIFTY lists monthly expiries only
    sel = ExpirySelector(W, 3, []).compute("BANKNIFTY", "india", stats, nearest, monthly, now_ms)
    assert len(sel.selected) == len(set(sel.selected)) == min(3, len(stats))
    s = next(x for x in sel.scores if x.expiry == nearest)
    assert {"nearest", "monthly"} <= set(s.reasons)


def test_pin_and_unpin(nubra_fx):
    _, stats, now_ms, nearest, monthly = _setup(nubra_fx, "NIFTY")
    sel = ExpirySelector(W, 3, [])
    far = max(stats)
    sel.pin("NIFTY", far)
    r = sel.compute("NIFTY", "india", stats, nearest, monthly, now_ms)
    assert far in r.selected and nearest in r.selected and monthly in r.selected and len(r.selected) == 3
    sel.unpin("NIFTY", nearest)                     # explicit unpin beats the mandatory rule
    r = sel.compute("NIFTY", "india", stats, nearest, monthly, now_ms)
    assert nearest not in r.selected and far in r.selected
    sel.unpin("NIFTY", far)                         # unpinning a pin just removes the pin
    sel.reset("NIFTY")
    r = sel.compute("NIFTY", "india", stats, nearest, monthly, now_ms)
    assert nearest in r.selected and r.to_dict()["selected"]


def test_event_skips_expiries_without_open_interest(nubra_fx):
    """SENSEX lists far expiries with no OI; the Budget bonus must go to the first one that holds OI."""
    _, stats, now_ms, *_ = _setup(nubra_fx, "SENSEX")
    budget = Event(date=date(2027, 2, 1), name="Union Budget", market="india", segments=["INDEX", "STOCK"], verify=False)
    tot = sum(s.oi for s in stats.values())
    first_any = min(e for e in stats if e >= budget.date)
    first_oi = min((e for e in stats if e >= budget.date and stats[e].oi / tot >= 0.01), default=None)
    sc = score_expiries(stats, [budget], "india", "SENSEX", W, _today(now_ms), "INDEX", min_oi_share=0.01)
    if first_oi is None:
        assert all(s.event_bonus == 0 for s in sc.values())
    else:
        assert sc[first_oi].event_bonus == 1.0
        if first_any != first_oi:
            assert sc[first_any].event_bonus == 0          # untraded expiry no longer wins on the event


def test_event_segments_filter(nubra_fx):
    _, stats, now_ms, *_ = _setup(nubra_fx, "CRUDEOIL")
    budget = Event(date=date(2027, 2, 1), name="Union Budget", market="india", segments=["INDEX", "STOCK"], verify=False)
    sc = score_expiries(stats, [budget], "india", "CRUDEOIL", W, _today(now_ms), "COMMODITY")
    assert all(s.event_bonus == 0 for s in sc.values())    # Budget/RBI do not apply to commodities
    sc = score_expiries(stats, [budget], "india", "CRUDEOIL", W, _today(now_ms), "STOCK")
    assert any(s.event_bonus > 0 for s in sc.values())


def test_scores_are_shares(nubra_fx):
    _, stats, now_ms, *_ = _setup(nubra_fx, "SENSEX")
    sc = score_expiries(stats, [], "india", "SENSEX", W, _today(now_ms))
    for f in ("vol_share", "oi_share"):
        assert sum(getattr(s, f) for s in sc.values()) == pytest.approx(1.0)
