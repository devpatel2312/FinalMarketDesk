"""Prompt 8 verification gaps, on REAL captured data: BTC implied-price geometry (BSM), the Binance REST
fallback, per-venue source switching to replay, and the shared Nubra history limiter."""
from __future__ import annotations

import asyncio
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from app.orderflow.config import load_settings
from app.orderflow.instruments import InstrumentStore
from app.orderflow.models import OptionQuote, TradeTick, Venue
from app.orderflow.normalize import binance as bn
from app.orderflow.pricing import ExpiryInput, PricingEngine
from app.orderflow.pricing.engine import IV_MID
from app.orderflow.sources.binance import BinanceSource, _Conn, _Watch

S = load_settings()
REC = Path(__file__).resolve().parents[1] / "fixtures" / "recordings"


def _btc(binance_fx):
    insts = bn.instruments(binance_fx.load("exchangeInfo"), ["BTC"])
    books = {}
    for name, body in binance_fx.load_all("depth_BTC-*"):
        sym = name[len("depth_"):].split(".")[0]
        books[f"binance:{sym}"] = bn.depth(sym, body)
    tick = {f"binance:{t['symbol']}": float(t["lastPrice"] or 0) for t in binance_fx.load("ticker_BTCUSDT")}
    spot = float(binance_fx.load("index_BTCUSDT")["indexPrice"])
    return insts, books, tick, spot


def test_btc_implied_price_geometry_bsm(binance_fx):
    """CE ask & PE bid above the BTC index, CE bid & PE ask below - BSM on the index with r = 0."""
    insts, books, tick, spot = _btc(binance_fx)
    exp = Counter(insts[k].expiry for k in books).most_common(1)[0][0]
    ei = [i for i in insts.values() if i.expiry == exp]
    quotes = {}
    for i in ei:
        b = books.get(i.key)
        ltp = tick.get(i.key) or None
        if b is not None:
            quotes[i.key] = OptionQuote(i.key, b.ts_ms, b.bids, b.asks, ltp or (b.mid if b.mid else None), source="depth")
        elif ltp:
            quotes[i.key] = OptionQuote(i.key, 0, ltp=ltp, source="chain")
    inp = ExpiryInput("BTC", "crypto", "BINANCE", exp, ei[0].expiry_ts_ms, ei, quotes, spot)
    now = max(b.ts_ms for b in books.values())
    out = PricingEngine(S).price_expiry(inp, now, "implied")
    assert out.model == "bsm" and out.df == 1.0                       # crypto: BSM, r = 0
    two = out.lv_valid & np.isfinite(out.mid[out.lv_opt])
    assert two.sum() > 20, out.diagnostics
    assert np.all(out.lv_implied[two & out.lv_resistance] > spot - 1e-6)
    assert np.all(out.lv_implied[two & ~out.lv_resistance] < spot + 1e-6)
    m = two & (out.iv_src[out.lv_opt] == IV_MID)                     # the pure spec formula on mid-IV options
    assert m.sum() > 0 and np.all(out.lv_implied[m & out.lv_resistance] > spot - 1e-6)
    d = out.delta[np.isfinite(out.delta)]
    assert np.all(np.abs(d) <= 1)


def test_binance_rest_fallback_on_real_responses(binance_fx, monkeypatch):
    """Public WS unreachable -> depth + trades are polled over REST (real recorded responses)."""
    insts, books, _, spot = _btc(binance_fx)
    sym = next(k.split(":", 1)[1] for k in books if books[k].bids and books[k].asks)
    trades = sorted(binance_fx.load(f"trades_{sym}"), key=lambda r: int(r["tradeId"]))
    if len(trades) < 2:
        pytest.skip("need at least two real trades on the chosen symbol")
    depth_body = next(b for n, b in binance_fx.load_all(f"depth_{sym}"))
    index_body = binance_fx.load("index_BTCUSDT")
    calls = Counter()
    rounds = {"n": 0}

    async def fake_get(self, path, base=None, **params):       # serves REAL recorded REST responses
        calls[path] += 1
        if path == "/eapi/v1/depth":
            return depth_body
        if path == "/eapi/v1/trades":
            rounds["n"] += 1
            return trades[:-1] if rounds["n"] == 1 else trades    # the newest trade "arrives" on the 2nd poll
        if path == "/eapi/v1/index":
            return index_body
        raise AssertionError(path)

    monkeypatch.setattr(BinanceSource, "_get", fake_get)
    lim = S.limits.model_copy(update={"binance": S.limits.binance.model_copy(update={"live_trades": True})})
    s_trades = S.model_copy(update={"limits": lim})                # trade polling is opt-in (limits.binance.live_trades)

    async def go():
        src = BinanceSource(s_trades)
        src.store = InstrumentStore(Venue.BINANCE).load(insts.values())
        old = time.time() - 120
        dead = lambda n: _Conn(n, "wss://x", created=old, errors=["HTTP 404"])
        w = _Watch((), {f"binance:{sym}"}, (sym,), spot, trade=dead("trade"), depth=[dead("depth")])
        src.watches["BTC"] = w
        assert src._public_dead(w)
        real_sleep = asyncio.sleep
        monkeypatch.setattr(asyncio, "sleep", lambda s: real_sleep(0))
        task = asyncio.create_task(src._rest_fallback("BTC"))
        for _ in range(50):
            await real_sleep(0)
            if rounds["n"] >= 3:
                break
        task.cancel()
        evs = []
        while not src.q.empty():
            evs.append(src.q.get_nowait())
        return evs, w

    evs, w = asyncio.run(go())
    depth = [e for e in evs if isinstance(e, OptionQuote)]
    tr = [e for e in evs if isinstance(e, TradeTick)]
    assert depth and depth[0].bids and depth[0].asks
    assert [t.trade_id for t in tr] == [int(trades[-1]["tradeId"])]       # baseline first, then only the new trade
    assert tr[0].aggressor is not None
    assert calls["/eapi/v1/depth"] >= 2 and calls["/eapi/v1/index"] >= 1


def test_configured_replay_source_serves_live_requests(monkeypatch):
    from app.orderflow.service import OrderFlowService
    monkeypatch.setenv("ORDERFLOW_SOURCE_CRYPTO", "replay")
    monkeypatch.setenv("ORDERFLOW_REPLAY_DATE", "2026-12-11")

    async def go():
        svc = OrderFlowService(S, data_dir=REC, markets=("crypto",))
        assert svc.source_for("crypto") == "replay" and svc.source_for("india") == "nubra"
        await svc.start()
        try:
            rt = svc.runtime_for("BTC", "live")
            assert rt.mode == "replay" and rt.market == "crypto" and "crypto" not in svc.runtimes
        finally:
            await svc.stop()
    asyncio.run(go())


def test_nubra_source_uses_the_shared_history_limiter():
    from app.orderflow.sources.nubra import NubraSource

    class AppLimiter:                                     # stands in for app.backfill.RateLimiter (same interface)
        async def acquire(self):
            return None
    lim = AppLimiter()
    assert NubraSource(S, history_limiter=lim)._hist is lim
    assert NubraSource(S)._hist is not lim


def test_live_market_retries_after_a_start_failure(monkeypatch):
    """A venue outage at startup is retried with backoff instead of leaving the market down."""
    from app.orderflow.service import OrderFlowService, Runtime
    from app.orderflow.sources import binance as bmod
    calls = {"n": 0}

    async def flaky_start(self):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("api timed out")
        raise asyncio.CancelledError                # second attempt reached: stop the test here

    monkeypatch.setattr(bmod.BinanceSource, "start", flaky_start)
    real_sleep = asyncio.sleep
    waits = []

    async def fast_sleep(s):
        waits.append(s)
        await real_sleep(0)
    monkeypatch.setattr(asyncio, "sleep", fast_sleep)

    async def go():
        svc = OrderFlowService(S, data_dir=REC, markets=("crypto",))
        rt = Runtime("crypto", "live")
        try:
            await svc._start_live(rt)
        except asyncio.CancelledError:
            pass
        return rt
    rt = asyncio.run(go())
    assert calls["n"] == 2 and 60 in waits and rt.attempts == 1 and "retrying in 60s" in (rt.error or "")
