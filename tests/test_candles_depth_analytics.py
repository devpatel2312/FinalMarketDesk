"""Candles (python reference + ClickHouse view DDL), depth change-only + chart maths, standard analytics, totals."""
from app import analytics
from app.candles import TIMEFRAMES, aggregate, bucket_start, merge_tick
from app.chain import totals
from app.depth import ChangeFilter, cumulative, stats, trim
from app.livestate import LiveState
from app.models import Event
from app.storage.schema import ddl

T0 = 1_764_300_000_000 - 1_764_300_000_000 % 60_000      # minute aligned (UTC == IST for minute buckets)


def test_bucket_start_daily_uses_ist_for_india_and_utc_for_crypto():
    ts = 1_764_300_000_000
    d_ist = bucket_start(ts, "1d")
    d_utc = bucket_start(ts, "1d", 0)
    assert (d_ist + 19_800_000) % 86_400_000 == 0 and d_utc % 86_400_000 == 0


def test_aggregate_ohlc_and_cumulative_volume():
    rows = [{"ts": T0 + 1000, "ltp": 10, "volume": 100}, {"ts": T0 + 20_000, "ltp": 12, "volume": 130},
            {"ts": T0 + 50_000, "ltp": 9, "volume": 150}, {"ts": T0 + 61_000, "ltp": 11, "volume": 190, "oi": 5}]
    c = aggregate(rows, "1m")
    assert c[0] == {"t": T0, "o": 10, "h": 12, "l": 9, "c": 9, "v": 50, "oi": None}
    assert c[1]["t"] == T0 + 60_000 and c[1]["v"] == 40 and c[1]["oi"] == 5   # 190 - 150


def test_live_tick_into_candle_merge():
    cs = [{"t": T0, "o": 10, "h": 11, "l": 9, "c": 10, "v": 5}]
    merge_tick(cs, T0 + 30_000, 12, "1m", volume_delta=2)
    assert cs[-1] == {"t": T0, "o": 10, "h": 12, "l": 9, "c": 12, "v": 7}
    merge_tick(cs, T0 + 60_000, 8, "1m", volume_delta=1)
    assert len(cs) == 2 and cs[-1]["o"] == 8 and cs[-1]["v"] == 1
    merge_tick(cs, T0 + 1000, 100, "1m")                   # late tick for an old bucket: ignored
    assert cs[0]["h"] == 12


def test_candle_views_exist_for_every_timeframe():
    stmts = "\n".join(ddl("market", {"ticks": 365, "depth": 30}))
    for tf, secs in TIMEFRAMES.items():
        assert f"market.candles_{tf} " in stmts and f"mv_candles_{tf} TO market.candles_{tf}" in stmts
    assert "AggregatingMergeTree" in stmts and "argMaxState(oi, ts)" in stmts
    assert "INTERVAL 365 DAY" in stmts and "INTERVAL 30 DAY" in stmts
    assert "ReplacingMergeTree(version)" in stmts and "Array(Float32)" in stmts and "Array(UInt16)" in stmts


def test_depth_change_only():
    f = ChangeFilter()
    b, a = [(100.0, 5.0, 1)], [(101.0, 3.0, 2)]
    assert f.changed("X", b, a)
    assert not f.changed("X", b, a)
    assert f.changed("X", b, [(101.0, 4.0, 2)])


class _M:
    def get(self, iid):
        return None


def test_livestate_records_depth_only_when_book_changes():
    ls = LiveState(_M(), None, depth_levels_of=lambda i: 2)
    e = lambda ltp, q: Event("X", "PROD", "nubra", 1, 1, "depth",
                             {"bids": [(99, q, 1), (98, 1, 1), (97, 1, 1)], "asks": [(101, 1, 1)], "ltp": ltp, "volume": 1})
    kinds = lambda rows: [r.kind for r in ls.on_event(rows)]
    assert kinds(e(100, 5)) == ["depth", "tick"]
    assert kinds(e(100, 5)) == []                             # nothing changed
    assert kinds(e(100.5, 5)) == ["tick"]                     # price moved, book same
    assert kinds(e(100.5, 6)) == ["depth"]                    # book changed
    assert len(ls.book["X"]["bids"]) == 2                     # trimmed to configured levels


def test_depth_chart_math():
    bids = trim([(99, 10, 1), (98, 20, 2), (0, 5, 1)], 20)
    asks = trim([(101, 5, 1), (102, 15, 3)], 20)
    s = stats(bids, asks)
    assert s["spread"] == 2 and s["mid"] == 100 and s["imbalance_pct"] == (30 - 20) / 50 * 100
    c = cumulative(bids, asks)
    assert c["bids"] == [(99, 10), (98, 30)] and c["asks"] == [(101, 5), (102, 20)]


ROWS = [{"strike": 100.0, "ce": {"oi": 50, "volume": 5}, "pe": {"oi": 300, "volume": 30}},
        {"strike": 110.0, "ce": {"oi": 200, "volume": 20}, "pe": {"oi": 100, "volume": 10}},
        {"strike": 120.0, "ce": {"oi": 400, "volume": 40}, "pe": {"oi": 10, "volume": 1}}]


def test_max_pain():
    # pain(100) = 200*0 + 400*0 + pe: 100*10 + 10*20 = 1200
    # pain(110) = ce 50*10 + pe 10*10 = 600 ; pain(120) = ce 50*20+200*10 = 3000
    assert analytics.max_pain(ROWS) == 110.0
    assert analytics.max_pain([]) is None


def test_pcr_and_support_resistance():
    assert analytics.pcr(ROWS) == 410 / 650
    assert analytics.pcr(ROWS, "volume") == 41 / 65
    sr = analytics.support_resistance(ROWS, atm=110.0)
    assert sr["resistance"] == 120.0 and sr["support"] == 100.0
    assert analytics.pcr_by_strike(ROWS)[0]["pcr"] == 6.0
    assert analytics.pcr([{"strike": 1, "ce": None, "pe": {"oi": 3}}]) is None


def test_stubs_are_placeholders():
    out = analytics.chain_analytics({"symbol": "NIFTY", "rows": ROWS})
    assert set(out["stubs"]) == {"scenario_banner", "wtt_wtb"}
    assert "formula to supply" in out["scenario"] and out["wtt"] is None


def test_totals_sum_and_average():
    rows = [{"strike": 1, "ce": {"oi": 10, "oi_chg": 2, "volume": 1, "iv": 10}, "pe": {"oi": 30, "oi_chg": 5, "iv": 20}},
            {"strike": 2, "ce": {"oi": 20, "oi_chg": -1, "volume": 2, "iv": 14}, "pe": None}]
    t = totals(rows)
    assert t["ce"]["oi"] == 30 and t["ce"]["iv"] == 12 and t["pe"]["oi"] == 30
    assert t["pe_ce_oi_chg"] == 5 - 1 and t["pcr"] == 1.0


def _lv(ce, pe):
    return [{"strike": 25400.0 + i * 100, "ce": {"oi": c, "volume": c}, "pe": {"oi": p, "volume": p}}
            for i, (c, p) in enumerate(zip(ce, pe))]


Z = [0] * 8


def test_level_range():
    ks = [25400, 25500, 25600, 25700, 25800, 25900]
    assert analytics.level_range(ks, 25700, "ce") == [25600, 25700, 25800, 25900]
    assert analytics.level_range(ks, 25700, "pe") == [25400, 25500, 25600, 25700, 25800]


def test_resistance_types():
    #              25400 25500 25600 25700 25800 25900 26000 26100
    strong = analytics.find_level(_lv([999, 500, 10, 100, 40, 30, 20, 10], Z), "ce", "volume", 25700)
    assert strong["strike"] == 25700 and strong["type"] == "strong" and strong["weak_strike"] is None
    wtt = analytics.find_level(_lv([0, 0, 10, 100, 40, 30, 80, 10], Z), "ce", "volume", 25700)
    assert wtt["type"] == "wtt" and wtt["weak_strike"] == 26000 and wtt["weak_pct"] == 80
    wtb = analytics.find_level(_lv([0, 0, 75, 20, 100, 30, 20, 10], Z), "ce", "oi", 25700)
    assert wtb["strike"] == 25800 and wtb["type"] == "wtb" and wtb["weak_strike"] == 25600
    assert analytics.find_level(_lv([0, 0, 0, 100, 74.9, 0, 0, 0], Z), "ce", "oi", 25700)["type"] == "strong"
    tie = analytics.find_level(_lv([0, 0, 0, 100, 0, 0, 0, 100], Z), "ce", "oi", 25700)
    assert tie["strike"] == 25700 and tie["weak_strike"] == 26100


def test_support_types():
    s = analytics.find_level(_lv(Z, [80, 100, 30, 20, 10, 999, 0, 0]), "pe", "oi", 25700)
    assert s["strike"] == 25500 and s["type"] == "wtb" and s["weak_strike"] == 25400
    s2 = analytics.find_level(_lv(Z, [10, 100, 30, 20, 90, 0, 0, 0]), "pe", "volume", 25700)
    assert s2["type"] == "wtt" and s2["weak_strike"] == 25800
