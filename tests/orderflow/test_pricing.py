"""Pricing engine tests: textbook values, parity, IV round-trip, delta bounds, BSM == Black-76, and the
implied-price GEOMETRY rule on REAL Nubra books (CE ask / PE bid above the index, CE bid / PE ask below)."""
from __future__ import annotations

import math
from datetime import datetime

import numpy as np
import pytest

from app.orderflow.config import load_settings
from app.orderflow.normalize import nubra as nb
from app.orderflow.pricing import (ExpiryInput, PricingEngine, black76_delta, black76_price, bsm_delta, bsm_price,
                                   implied_forward, implied_vol, time_to_expiry)
from app.orderflow.pricing.engine import IV_MID

S = load_settings()


# ------------------------------------------------------------------------------- textbook values
def test_black76_hull_futures_option():
    """Hull, Options Futures & Other Derivatives: F=20, K=20, r=9%, T=4 months, sigma=25% -> put 1.12."""
    df = math.exp(-0.09 * 4 / 12)
    put = black76_price(20, 20, 4 / 12, 0.25, False, df)
    call = black76_price(20, 20, 4 / 12, 0.25, True, df)
    assert float(put) == pytest.approx(1.12, abs=0.005)
    assert float(call) == pytest.approx(float(put), abs=1e-12)          # ATM forward: C == P


def test_bsm_hull_stock_option():
    """Hull: S=42, K=40, r=10%, sigma=20%, T=0.5 -> call 4.76, put 0.81."""
    assert float(bsm_price(42, 40, 0.5, 0.10, 0.0, 0.2, True)) == pytest.approx(4.76, abs=0.005)
    assert float(bsm_price(42, 40, 0.5, 0.10, 0.0, 0.2, False)) == pytest.approx(0.81, abs=0.005)


def test_bsm_equals_black76_on_the_forward():
    S0, K, T, r, q, sig = 46500.0, np.array([40000, 46500, 52000.0]), 0.07, 0.05, 0.02, 0.48
    F, df = S0 * math.exp((r - q) * T), math.exp(-r * T)
    for c in (True, False):
        np.testing.assert_allclose(bsm_price(S0, K, T, r, q, sig, c), black76_price(F, K, T, sig, c, df), rtol=1e-12)
        np.testing.assert_allclose(bsm_delta(S0, K, T, r, q, sig, c), math.exp(-q * T) * black76_delta(F, K, T, sig, c))


def test_put_call_parity():
    F, T, df = 25900.0, 10 / 365, math.exp(-0.065 * 10 / 365)
    K = np.arange(24000, 28000, 50.0)
    for sig in (0.08, 0.15, 0.6):
        c = black76_price(F, K, T, sig, True, df)
        p = black76_price(F, K, T, sig, False, df)
        np.testing.assert_allclose(c - p, df * (F - K), atol=1e-8)


def test_delta_bounds():
    F, K, T = 25900.0, np.arange(20000, 32000, 100.0), 30 / 365
    for sig in (0.01, 0.2, 3.0):
        dc, dp = black76_delta(F, K, T, sig, True), black76_delta(F, K, T, sig, False)
        assert np.all((dc >= 0) & (dc <= 1)) and np.all((dp >= -1) & (dp <= 0))
        np.testing.assert_allclose(dc - dp, 1.0)
    mid = black76_delta(F, np.array([24000.0, 25900, 28000]), T, 0.15, True)
    assert 0 < mid[0] < 1 and mid[0] > mid[1] > mid[2]


# ------------------------------------------------------------------------------------ solvers
def test_iv_round_trip_grid():
    F, T, df = 25900.0, np.array([2 / 365, 30 / 365, 1.0]), 0.99
    K = np.array([23000.0, 25900, 29000])
    for sig in (0.02, 0.12, 0.45, 2.5):
        for c in (True, False):
            p = black76_price(F, K[:, None], T[None, :], sig, c, df).ravel()
            kk, tt = np.meshgrid(K, T, indexing="ij")
            iv = implied_vol(p, F, kk.ravel(), tt.ravel(), c, df)
            back = black76_price(F, kk.ravel(), tt.ravel(), iv, c, df)
            ok = np.isfinite(iv)
            np.testing.assert_allclose(back[ok], p[ok], rtol=1e-6, atol=1e-6)
            # where the time value is meaningful the vol itself comes back
            tv = p - df * np.maximum((F - kk.ravel()) if c else (kk.ravel() - F), 0)
            sel = ok & (tv > 1e-3)
            np.testing.assert_allclose(iv[sel], sig, rtol=1e-4)


def test_iv_clamp_and_invalid():
    F, K, T, df = 100.0, 100.0, 0.1, 1.0
    assert np.isnan(implied_vol(0.0, F, K, T, True, df))                 # no time value
    assert np.isnan(implied_vol(150.0, F, K, T, True, df))               # above the upper bound
    tiny = float(black76_price(F, K, T, 0.001, True, df))
    assert float(implied_vol(tiny, F, K, T, True, df, lo=0.01)) == pytest.approx(0.01)   # clamped up to 1 %


def test_iv_round_trip_real_chain(nubra_fx):
    snap = nb.chain(nubra_fx.load("chain_NIFTY_*"))
    T = 3 / 365
    F = snap.underlying_price
    insts = [i for k, i in snap.instruments.items() if snap.quotes[k].ltp]
    K = np.array([i.strike for i in insts])
    c = np.array([i.opt.value == "CE" for i in insts])
    p = np.array([snap.quotes[i.key].ltp for i in insts])
    iv = implied_vol(p, F, K, T, c, 1.0)
    ok = np.isfinite(iv) & (iv > 0.011) & (iv < 2.99)
    assert ok.sum() > 50
    np.testing.assert_allclose(black76_price(F, K[ok], T, iv[ok], c[ok], 1.0), p[ok], rtol=1e-6, atol=1e-6)


def test_implied_forward_round_trip_and_no_root():
    K, T, sig, df, F0 = np.array([25000.0, 26000, 27000]), 7 / 365, 0.14, 0.999, 25900.0
    for c in (True, False):
        for Ft in (25700.0, 25900.0, 26150.0):
            p = black76_price(Ft, K, T, sig, c, df)
            np.testing.assert_allclose(implied_forward(p, K, T, sig, c, df, F0), Ft, atol=0.02)
    # deep ITM call quoted below intrinsic everywhere in the bracket -> dropped (NaN)
    assert np.isnan(implied_forward(10.0, 20000.0, T, sig, True, df, F0))[()]


def test_time_to_expiry():
    now = int(datetime(2026, 12, 11, 15, 30, tzinfo=nb.IST).timestamp() * 1000)
    exp = int(datetime(2026, 12, 15, 15, 30, tzinfo=nb.IST).timestamp() * 1000)
    assert time_to_expiry(now, exp, "calendar") == pytest.approx(4 / 365)
    from app.tradingcal import is_trading_day
    t = time_to_expiry(now, exp, "trading", session=("09:15", "15:30"), is_trading_day=is_trading_day, days_per_year=252)
    assert t == pytest.approx(2 / 252)          # Mon + Tue full sessions (weekend skipped)


# ------------------------------------------------------------------------- engine on real books
def _real_input(fx, asset: str):
    master = nb.instruments(fx.load(f"instruments_{asset}"))
    books = {}
    for _, b in fx.load_all(f"depth_{asset}_*"):
        q = nb.orderbook(b)
        books[q.key] = q
    exp = sorted({master[k].expiry for k in books if k in master})[0]
    body = next(b for n, b in fx.load_all(f"chain_{asset}_{exp:%Y%m%d}"))
    snap = nb.chain(body, master)
    now_ms = max(q.ts_ms for q in books.values())
    return ExpiryInput.from_chain(snap, books, "india"), now_ms


@pytest.mark.parametrize("asset", ["NIFTY", "BANKNIFTY", "SENSEX", "RELIANCE", "CRUDEOIL"])
def test_engine_geometry_on_real_books(nubra_fx, asset):
    """CE ask & PE bid map ABOVE the index, CE bid & PE ask map BELOW (IV solved from the mid)."""
    inp, now_ms = _real_input(nubra_fx, asset)
    out = PricingEngine(S).price_expiry(inp, now_ms, "implied")
    assert out.forward.method == "parity" and abs(out.forward.basis) < 0.02 * inp.spot
    mid_iv = out.iv_src[out.lv_opt] == IV_MID
    v = out.lv_valid & mid_iv
    assert v.sum() > 20, out.diagnostics
    above = v & out.lv_resistance            # CE ask, PE bid
    below = v & ~out.lv_resistance           # CE bid, PE ask
    assert np.all(out.lv_implied[above] > inp.spot), "resistance level mapped below the index"
    assert np.all(out.lv_implied[below] < inp.spot), "support level mapped above the index"
    # with mid anchoring the rule holds for EVERY two-sided book, whatever the IV source
    two = out.lv_valid & np.isfinite(out.mid[out.lv_opt])
    assert np.all(out.lv_implied[two & out.lv_resistance] > inp.spot - 1e-6)
    assert np.all(out.lv_implied[two & ~out.lv_resistance] < inp.spot + 1e-6)
    # the tag table itself
    c, a = out.is_call[out.lv_opt], out.lv_ask
    assert np.all(out.lv_resistance == ((c & a) | (~c & ~a)))
    # delta-weighted qty = units x |delta| (no lot multiplier) and deltas in range
    lots = out.lv_qty / out.lot[out.lv_opt]                  # quantity_unit = lots (each option's own lot size)
    np.testing.assert_allclose(out.lv_lots, lots)
    np.testing.assert_allclose(out.lv_dq[v], lots[v] * np.abs(out.delta[out.lv_opt][v]))
    d = out.delta[np.isfinite(out.delta)]
    assert np.all(d[out.is_call[np.isfinite(out.delta)]] > 0) and np.all(d[~out.is_call[np.isfinite(out.delta)]] < 0)


def test_engine_strike_mode_and_iv_sources(nubra_fx):
    inp, now_ms = _real_input(nubra_fx, "NIFTY")
    eng = PricingEngine(S)
    imp = eng.price_expiry(inp, now_ms, "implied")
    stk = eng.price_expiry(inp, now_ms, "strike")
    np.testing.assert_array_equal(stk.lv_px[stk.lv_valid], stk.strike[stk.lv_opt][stk.lv_valid])
    assert stk.lv_valid.sum() >= imp.lv_valid.sum()
    d = imp.diagnostics
    assert d["iv_mid"] > 0 and d["iv_mid"] + d["iv_ltp"] + d["iv_smile"] + d["no_iv"] == d["options"]
    assert np.all((imp.iv[np.isfinite(imp.iv)] >= 0.01) & (imp.iv[np.isfinite(imp.iv)] <= 3.0))
    # our IV from mids should be close to Nubra's own feed IV near ATM (sanity, not identity)
    near = np.argsort(np.abs(imp.strike - inp.spot))[:6]
    feed = np.array([inp.quotes[k].feed_iv or np.nan for k in imp.keys[near]])
    ours = imp.iv[near]
    ok = np.isfinite(feed) & np.isfinite(ours) & (imp.iv_src[near] == IV_MID)
    assert ok.any() and np.all(np.abs(ours[ok] - feed[ok]) < 0.05)


def test_benchmark_full_recompute_under_100ms():
    """3 indices x 3 expiries x all LTP>0 strikes, real books from the market-closed snapshot cache."""
    import statistics
    import sys
    import time
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    if not list((root / "data").glob("*/orderflow/snapshots/NIFTY_*.json.gz")):
        pytest.skip("no snapshot cache yet - run: python -m app.orderflow --source nubra --underlying NIFTY BANKNIFTY SENSEX")
    sys.path.insert(0, str(root / "scripts"))
    import bench_pricing
    inputs, now_ms = bench_pricing.load_inputs()
    eng = PricingEngine(S)
    eng.price_many(inputs, now_ms)
    times = []
    for _ in range(10):
        t0 = time.perf_counter()
        outs = eng.price_many(inputs, now_ms)
        times.append((time.perf_counter() - t0) * 1000)
    levels = sum(o.diagnostics["levels"] for o in outs)
    print(f"\nfull recompute: {len(inputs)} expiries, {levels} levels, median {statistics.median(times):.1f} ms")
    assert len(inputs) == 9 and statistics.median(times) < 100
