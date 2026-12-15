"""Active-expiry rule, universe building, 10,000-instrument depth cap, shard plan, overlap gate."""
from datetime import date, datetime

import pytest

from app.feeds.base import GenerationGate
from app.models import Instrument, future_id, option_id
from app.tradingcal import active_expiries
from app.universe import build_india, plan_shards


def at(d, h=10, m=0, ist=None):
    from app.settings import IST
    return datetime.combine(d, datetime.min.time(), IST).replace(hour=h, minute=m)


DEC = [date(2026, 12, d) for d in (1, 8, 15, 22, 29)]
JAN = [date(2027, 1, d) for d in (5, 12, 19, 26)]


def test_active_expiries_mid_month():
    assert active_expiries(DEC + JAN, at(date(2026, 12, 9))) == DEC[2:]


def test_expiry_day_itself_is_active_until_1530():
    assert active_expiries(DEC + JAN, at(date(2026, 12, 8), 15, 29))[0] == date(2026, 12, 8)
    assert active_expiries(DEC + JAN, at(date(2026, 12, 8), 15, 30))[0] == date(2026, 12, 15)


def test_last_expiry_day_adds_next_month():
    assert active_expiries(DEC + JAN, at(date(2026, 12, 29)), "last_expiry_day") == [DEC[-1]] + JAN


def test_after_last_expiry_waits():
    assert active_expiries(DEC + JAN, at(date(2026, 12, 29)), "after_last_expiry") == [DEC[-1]]
    assert active_expiries(DEC + JAN, at(date(2026, 12, 30)), "after_last_expiry") == JAN


def test_month_without_remaining_expiries_uses_next_month():
    assert active_expiries(DEC + JAN, at(date(2026, 11, 28))) == DEC


def test_bad_roll_on():
    with pytest.raises(ValueError):
        active_expiries(DEC, at(date(2026, 12, 1)), "sometime")


def master(n_strikes=40):
    out = [Instrument("NSE:NIFTY", "nubra", "NSE", "index", "NIFTY", "NIFTY"),
           Instrument("NSE:SBIN", "nubra", "NSE", "stock", "SBIN", "SBIN", ref_id=1, prev_close=800)]
    ref = 10
    for e in DEC[:3] + [date(2027, 1, 26)]:
        out.append(Instrument(future_id("NSE", "NIFTY", e), "nubra", "NSE", "future", "NIFTY", "F", ref_id=ref, expiry=e))
        ref += 1
        for k in range(-n_strikes, n_strikes + 1):
            for ot in ("CE", "PE"):
                K = 24000 + 50 * k
                out.append(Instrument(option_id("NSE", "NIFTY", e, K, ot), "nubra", "NSE", "option", "NIFTY", "O",
                                      ref_id=ref, expiry=e, strike=K, option_type=ot))
                ref += 1
    for e in (DEC[-1], date(2027, 1, 26)):
        out.append(Instrument(future_id("NSE", "SBIN", e), "nubra", "NSE", "future", "SBIN", "F", ref_id=ref, expiry=e))
        ref += 1
        for k in range(-20, 21):
            for ot in ("CE", "PE"):
                out.append(Instrument(option_id("NSE", "SBIN", e, 800 + 10 * k, ot), "nubra", "NSE", "option", "SBIN",
                                      "O", ref_id=ref, expiry=e, strike=800 + 10 * k, option_type=ot))
                ref += 1
    return out


CFG = {"indices": ["NIFTY"], "nifty50": ["SBIN", "NOPE"], "banknifty": [], "futures_expiries": 2,
       "stock_option_expiries": 1, "stock_option_strikes": 10}
DEPTH = {"max_levels": 20, "max_instruments": 10000}


def test_universe_building():
    u = build_india(master(), CFG, at(date(2026, 12, 2)), {"NIFTY": 24000, "SBIN": 800}, DEPTH)
    kinds = {}
    for i in u.instruments:
        kinds.setdefault(i.kind, []).append(i)
    assert len(kinds["index"]) == 1 and len(kinds["stock"]) == 1
    assert u.active_expiries["NIFTY"] == ["2026-12-08", "2026-12-15"]           # Dec 1 has passed
    assert all(o.expiry.isoformat() in u.active_expiries["NIFTY"] for o in kinds["option"] if o.underlying == "NIFTY")
    nifty_opts = [o for o in kinds["option"] if o.underlying == "NIFTY"]
    assert len(nifty_opts) == 2 * 81 * 2                                          # ALL strikes, CE+PE
    sbin = [o for o in kinds["option"] if o.underlying == "SBIN"]
    assert len(sbin) == 41 * 2 and {o.expiry for o in sbin} == {DEC[-1]}         # every strike, nearest expiry
    booked = [o for o in sbin if o.depth_levels]
    assert len(booked) == 21 * 2 and all(abs(o.strike - 800) <= 100 for o in booked)   # order book only ATM +/- 10
    assert len([f for f in kinds["future"] if f.underlying == "NIFTY"]) == 2     # current + next
    assert any("NOPE" in w for w in u.warnings)


def test_full_depth_except_index_and_far_stock_strikes():
    u = build_india(master(), CFG, at(date(2026, 12, 2)), {"NIFTY": 24000, "SBIN": 800}, DEPTH)
    lv = {i.instrument_id: i.depth_levels for i in u.instruments}
    assert lv["NSE:NIFTY"] == 0
    assert {i.depth_levels for i in u.instruments if i.kind != "index" and i.instrument_id not in u.no_depth} == {20}
    assert all(i.depth_levels == 0 for i in u.instruments if i.instrument_id in u.no_depth)
    assert u.depth_count == len(u.instruments) - 1 - len(u.no_depth)


def test_depth_limit_drops_far_options_first():
    u = build_india(master(), CFG, at(date(2026, 12, 2)), {"NIFTY": 24000, "SBIN": 800}, {**DEPTH, "max_instruments": 100})
    assert u.depth_count == 100 and any("exceed" in w for w in u.warnings)
    assert all(i.depth_levels for i in u.instruments if i.kind in ("future", "stock"))


def test_shards_split_by_size():
    u = build_india(master(), CFG, at(date(2026, 12, 2)), {"NIFTY": 24000, "SBIN": 800}, DEPTH)
    shards = plan_shards(u, per_shard=100)
    assert ("NIFTY", "NSE") in shards[0].index_symbols and ("NIFTY", "20261208", "NSE") in shards[0].option_chains
    assert all(len(s.orderbook_ref_ids) <= 100 for s in shards[1:])
    assert sum(len(s.orderbook_ref_ids) for s in shards[1:]) == u.depth_count


def test_session_overlap_reconnect_gate():
    g = GenerationGate()
    g.open(1, {"a", "b"})
    assert g.saw(1, "a")                        # first generation is active immediately
    g.open(2, {"a", "b"})                       # new session opened while old keeps flowing
    assert g.saw(1, "a") and not g.saw(2, "a")  # only old passes -> no duplicates
    assert not g.ready(2)
    g.saw(2, "b")
    assert g.ready(2)
    assert g.promote() == 1
    assert g.saw(2, "a") and not g.saw(1, "a")  # switched: old generation dropped


def test_universe_subscription_key_changes_only_with_set():
    m = master()
    u1 = build_india(m, CFG, at(date(2026, 12, 2)), {"NIFTY": 24000, "SBIN": 800}, DEPTH)
    u2 = build_india(m, CFG, at(date(2026, 12, 2), 11), {"NIFTY": 24000, "SBIN": 800}, DEPTH)
    u3 = build_india(m, CFG, at(date(2026, 12, 9)), {"NIFTY": 24000, "SBIN": 800}, DEPTH)
    assert u1.subscription_key() == u2.subscription_key() != u3.subscription_key()


LIMITED = {**CFG, "option_strikes": 10, "current_expiry_only": True, "futures_by_symbol": {}}


def test_current_expiry_and_twenty_strikes():
    u = build_india(master(), LIMITED, at(date(2026, 12, 2)), {"NIFTY": 24010, "SBIN": 800}, DEPTH)
    opts = [i for i in u.instruments if i.kind == "option" and i.underlying == "NIFTY"]
    assert len(opts) == 21 * 2 and {o.expiry for o in opts} == {date(2026, 12, 8)}
    assert min(o.strike for o in opts) == 23500 and max(o.strike for o in opts) == 24500
    assert u.active_expiries["NIFTY"] == ["2026-12-08"] and u.listed_expiries["NIFTY"] == ["2026-12-08", "2026-12-15"]
    assert not u.off_centre("NIFTY", 24100) and u.off_centre("NIFTY", 24111) and not u.off_centre("NIFTY", None)
    more = build_india(master(), {**LIMITED, "extra_expiries": {"NIFTY": {"2026-12-15"}}}, at(date(2026, 12, 2)),
                       {"NIFTY": 24010, "SBIN": 800}, DEPTH)
    assert more.active_expiries["NIFTY"] == ["2026-12-08", "2026-12-15"]
    assert len([i for i in more.instruments if i.kind == "option" and i.underlying == "NIFTY"]) == 2 * 21 * 2


def test_a_price_in_another_unit_is_not_used_as_the_centre():
    u = build_india(master(), LIMITED, at(date(2026, 12, 2)), {"NIFTY": 147.94, "SBIN": 800}, DEPTH)
    ks = sorted({i.strike for i in u.instruments if i.kind == "option" and i.underlying == "NIFTY"})
    assert len(ks) == 21 and ks[10] == 24000 and u.off_centre("NIFTY", 24000)       # re-centres on the first price


def test_core_opens_other_expiries_and_follows_the_price(monkeypatch, tmp_path):
    import asyncio
    import types
    from app import settings
    from app.core import LiveCore
    from app.settings import IST
    from datetime import timedelta
    s = settings.load()
    monkeypatch.setattr(type(s), "data_dir", property(lambda self: tmp_path))
    core = LiveCore(s)
    shift = datetime.now(IST).date() + timedelta(days=3)
    items, exps = {"NSE:NIFTY": Instrument("NSE:NIFTY", "nubra", "NSE", "index", "NIFTY", "NIFTY")}, []
    ref = 1
    for w in range(2):
        e = shift + timedelta(days=w)
        exps.append(e.isoformat())
        for k in range(200):
            for ot in ("CE", "PE"):
                o = Instrument(option_id("NSE", "NIFTY", e, 20000 + 50 * k, ot), "nubra", "NSE", "option", "NIFTY", "O",
                               ref_id=ref, expiry=e, strike=20000 + 50 * k, option_type=ot, meta={"underlying_prev_close": 25000})
                items[o.instrument_id], ref = o, ref + 1
    core.master.items = items

    class Feed:
        async def apply(self, universe, shards):
            return None
    core.feed, core.session, core.nubra_ready = Feed(), types.SimpleNamespace(sdk=object()), True
    core.loaded_symbols = {"NIFTY"}
    strikes = lambda: sorted({i.strike for i in core.universe.instruments if i.kind == "option"})

    async def go():
        await core.rebuild_universe("test")
        assert strikes()[0] == 24500 and strikes()[-1] == 25500 and core.universe.depth_count == 42
        listed = core.expiries("NIFTY")
        assert core.universe.active_expiries["NIFTY"] == listed[:1]
        if len(listed) > 1:                                   # both dates can fall in different months
            await core.load_symbol("NIFTY", listed[1])
            assert core.universe.active_expiries["NIFTY"] == listed and core.universe.depth_count == 84
        low = next(i.instrument_id for i in core.universe.instruments if i.kind == "option" and i.strike == 24500)
        core.live.state[low] = {"oi": 5.0}
        core.live.state["NSE:NIFTY"] = {"ltp": 25400.0}
        await core._recentre()
        assert strikes()[0] == 24900 and strikes()[-1] == 25900
        assert low not in core.live.state and "NSE:NIFTY" in core.live.state
    asyncio.run(go())
