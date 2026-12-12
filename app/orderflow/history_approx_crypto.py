"""Approximate historical footprint for crypto from Binance option 1-minute klines.

Binance keeps no historical order book or historical trades for options (`/eapi/v1/historicalTrades` is 404,
data.binance.vision has no option trades), but `/eapi/v1/klines` rows carry the TAKER-BUY volume:
  [openTime, open, high, low, close, volume, closeTime, quoteVolume, trades, takerBuyVolume, takerBuyQuote, -]
So per contract per minute the exchange itself tells buy-aggressor volume (takerBuy) and sell-aggressor
volume (volume - takerBuy) - no quote / tick rule guessing, unlike the Nubra 1-second approximation.

  * delta: Black-76 on the underlying (r = settings pricing.r.crypto), IV solved from the minute's close
  * footprint price: the underlying at that minute (spot kline close), or S* of the option close (implied)
  * one row per minute -> all of a minute's volume lands in one price bucket per contract (coarser than live)
Same cache format, API and "approx" status as the India builder. Only contracts still listed can be fetched
(Binance exchangeInfo lists unexpired options), so a past day covers the expiries that are still open.
"""
from __future__ import annotations

import gzip
import logging
import time
from datetime import date, datetime, timezone

import numpy as np

from .footprint import FootprintStore
from .history_approx import HistoryApprox, Job, OptionFlow, YEAR_MS, aggregate, to_json
from .models import Instrument, OptType
from .pricing import black76_delta, implied_forward
from .pricing.core import implied_vol
from .ratelimit import SlidingWindow

log = logging.getLogger("orderflow.approx.crypto")
DAY_MS = 86_400_000
TODAY_REBUILD_S = 600          # today's partial day may be rebuilt after this long


def kline_flow(inst: Instrument, rows: list[list], idx_t: np.ndarray, idx_p: np.ndarray, r: float,
               price_source: str = "index_at_trade") -> OptionFlow:
    """Option 1m klines -> buy / sell executions (exchange taker side), delta-weighted, in index space."""
    k = np.array([[float(x[0]), float(x[4]), float(x[5]), float(x[9])] for x in rows if float(x[5]) > 0], float)
    if k.size == 0:
        return OptionFlow(np.zeros(0, np.int64), np.zeros(0), np.zeros(0, int), np.zeros(0), np.zeros(0), inst)
    t0, p, vol, buy = k[:, 0].astype(np.int64), k[:, 1], k[:, 2], np.clip(k[:, 3], 0, None)
    sell = np.clip(vol - buy, 0, None)
    t = t0 + 30_000                                       # mid-minute: stays inside the minute bucket
    i = np.clip(np.searchsorted(idx_t, t0, side="right") - 1, 0, max(0, idx_t.size - 1))
    S = idx_p[i] if idx_p.size else np.full(t.size, np.nan)
    T = np.maximum((inst.expiry_ts_ms - t) / YEAR_MS, 60_000 / YEAR_MS)
    F = S * np.exp(r * T)
    c = inst.opt is OptType.CE
    iv = fill_iv(implied_vol(p, F, inst.strike, T, c, np.exp(-r * T)), p, F, inst.strike, c)
    delta = black76_delta(F, inst.strike, T, iv, c)
    if price_source == "implied":
        px = implied_forward(p, inst.strike, T, iv, c, np.exp(-r * T), F) - (F - S)
    else:
        px = S
    side = 1 if c else -1                                  # CE taker buy = bullish, PE taker buy = bearish
    qty = np.concatenate([buy, sell]) * (inst.unit or 1.0)  # contracts -> units (live trades use the same scale)
    tt = np.concatenate([t, t])
    dirn = np.concatenate([np.full(t.size, side), np.full(t.size, -side)])
    dq = qty * np.abs(np.concatenate([delta, delta]))
    pxx = np.concatenate([px, px])
    ok = (qty > 0) & np.isfinite(dq) & np.isfinite(pxx)
    return OptionFlow(tt[ok], qty[ok], dirn[ok].astype(int), dq[ok], pxx[ok], inst)


def fill_iv(iv: np.ndarray, p: np.ndarray, F: np.ndarray, K: float, is_call: bool) -> np.ndarray:
    """Minutes whose close gives no IV (thin options often print at / below intrinsic): take the contract's
    nearest solvable minute; with none at all, a close at or below intrinsic means deep in the money (tiny
    vol -> |delta| ~ 1), anything else a neutral 60 %."""
    ok = np.isfinite(iv) & (iv > 0)
    if ok.all():
        return iv
    if ok.any():
        idx = np.arange(iv.size)
        good = idx[ok]
        j = np.clip(np.searchsorted(good, idx), 0, good.size - 1)
        jl = np.clip(j - 1, 0, good.size - 1)
        near = np.where(np.abs(good[jl] - idx) <= np.abs(good[j] - idx), good[jl], good[j])
        return np.where(ok, iv, iv[near])
    intrinsic = np.maximum(F - K, 0) if is_call else np.maximum(K - F, 0)
    return np.where(p <= intrinsic * 1.0005, 0.01, 0.6)


class CryptoHistoryApprox(HistoryApprox):
    """Background builder + disk cache of approximate crypto footprints per (underlying, UTC day)."""

    def __init__(self, settings, source, base_dir):
        super().__init__(settings, source, base_dir)
        self.limiter = SlidingWindow(settings.historical_approx.crypto_requests_per_min)

    def enqueue(self, u: str, d: date) -> Job:
        u = u.upper()
        job = self.jobs.get((u, d))
        today = datetime.now(timezone.utc).date()
        if d == today and job is not None and job.state == "done" and time.time() - job.started > TODAY_REBUILD_S:
            self.cache.pop((u, d), None)                  # today is still trading: refresh the partial day
            self._path(u, d).unlink(missing_ok=True)
            del self.jobs[(u, d)]
        return super().enqueue(u, d)

    async def _klines(self, path: str, base: str | None, a: int, b: int, **params) -> list[list]:
        out: list[list] = []
        t = a
        while t < b:
            await self.limiter.acquire()
            kw = {"base": base} if base else {}
            rows = await self.src._get(path, startTime=t, endTime=b - 1, limit=1000, interval="1m", **params, **kw)
            if not rows:
                break
            out += rows
            t = int(rows[-1][0]) + 60_000
            if len(rows) < 1000:
                break
        return out

    async def _build(self, job: Job) -> None:
        u, d = job.underlying, job.day
        if u not in self.src.store:
            job.state, job.error = "unsupported", f"{u} has no Binance options"
            return
        job.state = "running"
        a = int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)
        b = min(a + DAY_MS, int(time.time() * 1000))
        idx = await self.src.candles(u, "1m", a, b)                    # underlying 1m (spot) closes
        idx_t = np.array([c.ts_ms for c in idx], np.int64)
        idx_p = np.array([c.close for c in idx], float)
        if idx_t.size == 0:
            raise RuntimeError(f"no {u} 1m data on {d}")
        insts = self.plan(u, d, float(idx_p[0]))
        job.total, job.done = len(insts) + 1, 1
        r = self.s.pricing.r["crypto"]
        src = self.s.orderflow.footprint_price_source
        flows = []
        for inst in insts:
            try:
                rows = await self._klines("/eapi/v1/klines", None, a, b, symbol=inst.symbol)
                f = kline_flow(inst, rows, idx_t, idx_p, r, src)
                if f.t_ms.size:
                    flows.append(f)
            except Exception as e:
                log.info("approx %s %s %s: %s", u, d, inst.symbol, str(e)[:120])
            job.done += 1
        o_ = self.s.orderflow
        st = FootprintStore(o_.timeframes, o_.imbalance_ratio, o_.imbalance_min_dq)
        aggregate(st, flows, o_.bucket_for(u, float(idx_p[0])), idx_t, idx_p)
        self._path(u, d).write_bytes(gzip.compress(to_json(st)))
        self.cache[(u, d)] = st
        job.state = "done"
        log.info("approx %s %s: %d of %d contracts traded, %d candles (1m)", u, d, len(flows), len(insts),
                 len(st.candles[o_.timeframes[0]]))

    def plan(self, u: str, d: date, atm: float) -> list[Instrument]:
        """Listed expiries on or after the day (the nearest few), ATM +/- N strikes, CE + PE."""
        return super().plan(u, d, atm)


__all__ = ["CryptoHistoryApprox", "kline_flow"]
