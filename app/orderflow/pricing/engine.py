"""Pricing engine: one expiry's options + books -> IV, delta, and for every bid/ask level the
index-equivalent price S*, side tag and delta-weighted quantity (docs/SPEC.md "PRICING ENGINE",
"SIDE / COLOUR LOGIC"). Numpy-vectorised over the whole expiry; one call per expiry per recompute.

Side tags (resting book, as seen by the index):
    CE ask, PE bid -> RESISTANCE (red)       CE bid, PE ask -> SUPPORT (green)
Delta-weighted quantity = qty (units) x |delta|   (quantities are already units - NUBRA_API_NOTES §2)
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from ..config import Settings
from ..models import Instrument, OptionQuote, OptType
from .core import black76_delta, implied_forward, implied_vol
from .forward import ForwardResult, choose_forward, parity_forward, time_to_expiry

IV_MID, IV_LTP, IV_SMILE, IV_NONE = 0, 1, 2, -1


@dataclass
class ExpiryInput:
    underlying: str
    market: str                      # india | crypto
    exchange: str                    # NSE | BSE | MCX | BINANCE (sessions for trading-time T)
    expiry: date
    expiry_ts_ms: int
    instruments: list[Instrument]
    quotes: dict[str, OptionQuote]
    spot: float
    futures: float | None = None

    @classmethod
    def from_chain(cls, chain, books: dict[str, OptionQuote], market: str, spot: float | None = None,
                   futures: float | None = None) -> "ExpiryInput":
        """Chain snapshot (LTP/OI per option) + depth/top books -> engine input. A book replaces the
        chain quote's (empty) book; LTP/volume/OI come from whichever has them."""
        quotes: dict[str, OptionQuote] = {}
        for k, q in chain.quotes.items():
            b = books.get(k)
            if b is None:
                quotes[k] = q
                continue
            quotes[k] = OptionQuote(k, max(q.ts_ms, b.ts_ms), b.bids, b.asks, b.ltp or q.ltp, b.ltq,
                                    b.volume if b.volume is not None else q.volume, q.oi, q.feed_iv, q.feed_delta,
                                    b.source)
        insts = list(chain.instruments.values())
        exp_ts = insts[0].expiry_ts_ms if insts else 0
        return cls(chain.underlying, market, chain.exchange, chain.expiry, exp_ts, insts, quotes,
                   spot or chain.underlying_price, futures)


@dataclass
class ExpiryPricing:
    underlying: str
    expiry: date
    model: str
    T: float
    r: float
    df: float
    spot: float
    forward: ForwardResult
    # per option (n)
    keys: np.ndarray
    strike: np.ndarray
    is_call: np.ndarray
    mid: np.ndarray
    iv: np.ndarray
    iv_src: np.ndarray
    delta: np.ndarray
    # per book level (m)
    lv_opt: np.ndarray               # index into the per-option arrays
    lv_ask: np.ndarray               # True = ask level, False = bid level
    lv_price: np.ndarray             # option price of the level
    lv_qty: np.ndarray               # units
    lv_orders: np.ndarray            # order count (NaN when the venue has none)
    lv_implied: np.ndarray           # S* in index space (NaN = no root)
    lv_resistance: np.ndarray        # True = RESISTANCE (red), False = SUPPORT (green)
    lv_dq: np.ndarray                # qty x |delta|
    lv_px: np.ndarray                # price on the chart for the active mapping mode
    lv_valid: np.ndarray             # usable (has delta, and a root in implied mode)
    mapping_mode: str
    diagnostics: dict = field(default_factory=dict)
    lot: np.ndarray | None = None            # per option lot size
    lv_lots: np.ndarray | None = None        # per level quantity in lots

    def levels(self, valid_only: bool = True):
        """Rows (key, strike, CE/PE, ask/bid, price, qty, orders, S*, side, dq, px) - for tooltips/tests."""
        m = self.lv_valid if valid_only else np.ones(self.lv_opt.size, bool)
        for j in np.nonzero(m)[0]:
            i = self.lv_opt[j]
            yield (self.keys[i], self.strike[i], "CE" if self.is_call[i] else "PE", "ask" if self.lv_ask[j] else "bid",
                   self.lv_price[j], self.lv_qty[j], self.lv_orders[j], self.lv_implied[j],
                   "RESISTANCE" if self.lv_resistance[j] else "SUPPORT", self.lv_dq[j], self.lv_px[j])


def _smile_fill(strike, iv, is_call, F):
    """Fill missing IVs by interpolating the same expiry's smile (OTM options preferred)."""
    have = np.isfinite(iv)
    if have.sum() < 2:
        return iv, np.zeros(iv.size, bool)
    otm = have & ((is_call & (strike >= F)) | (~is_call & (strike < F)))
    use = otm if otm.sum() >= 2 else have
    order = np.argsort(strike[use])
    ks, vs = strike[use][order], iv[use][order]
    ks, first = np.unique(ks, return_index=True)
    vs = vs[first]
    miss = ~have
    out = iv.copy()
    out[miss] = np.interp(strike[miss], ks, vs)          # flat beyond the wings
    return out, miss


@dataclass
class _Prep:
    """Per-expiry arrays before the batched solves."""
    inp: ExpiryInput
    T: float
    r: float
    df: float
    model: str
    keys: np.ndarray
    K: np.ndarray
    is_call: np.ndarray
    mid: np.ndarray
    ltp: np.ndarray
    lv_opt: np.ndarray
    lv_ask: np.ndarray
    lv_price: np.ndarray
    lv_qty: np.ndarray
    lv_orders: np.ndarray
    fwd: ForwardResult | None = None
    lot: np.ndarray | None = None


class PricingEngine:
    def __init__(self, settings: Settings):
        self.s = settings

    def price_expiry(self, inp: ExpiryInput, now_ms: int | None = None, mapping_mode: str | None = None) -> ExpiryPricing:
        return self.price_many([inp], now_ms, mapping_mode)[0]

    # ----------------------------------------------------------------------- per-expiry preparation
    def _prepare(self, inp: ExpiryInput, now_ms: int) -> _Prep:
        s = self.s
        model = s.pricing.model[inp.market]
        r = s.pricing.r[inp.market]
        session = is_td = None
        if inp.market == "india" and s.pricing.time_basis == "trading":
            from app.tradingcal import is_trading_day
            session, is_td = tuple(s.sessions.get(inp.exchange, ("09:15", "15:30"))), is_trading_day
        T = time_to_expiry(now_ms, inp.expiry_ts_ms, s.pricing.time_basis, session=session, is_trading_day=is_td,
                           days_per_year=s.pricing.trading_days_per_year)
        df = math.exp(-r * T)
        # strike universe: LTP > 0
        insts = [i for i in inp.instruments if (q := inp.quotes.get(i.key)) is not None and q.ltp and q.ltp > 0]
        qs = [inp.quotes[i.key] for i in insts]
        n = len(insts)
        keys = np.array([i.key for i in insts], dtype=object)
        K = np.fromiter((i.strike for i in insts), float, n)
        is_call = np.fromiter((i.opt is OptType.CE for i in insts), bool, n)
        lot = np.fromiter((i.lot_size or 1.0 for i in insts), float, n)
        ltp = np.fromiter((q.ltp for q in qs), float, n)
        bid = np.fromiter((q.bids[0].price if q.bids else np.nan for q in qs), float, n)
        ask = np.fromiter((q.asks[0].price if q.asks else np.nan for q in qs), float, n)
        arrs = [q.arrays() for q in qs]
        nb_ = np.fromiter((a[3] for a in arrs), np.int64, n)
        na_ = np.fromiter((a[4] for a in arrs), np.int64, n)
        if n:
            lv_price = np.concatenate([a[0] for a in arrs])
            lv_qty = np.concatenate([a[1] for a in arrs])
            lv_orders = np.concatenate([a[2] for a in arrs])
        else:
            lv_price = lv_qty = lv_orders = np.empty(0)
        counts = np.empty(2 * n, np.int64)
        counts[0::2], counts[1::2] = nb_, na_
        lv_opt = np.repeat(np.repeat(np.arange(n, dtype=np.int32), 2), counts)
        lv_ask = np.repeat(np.tile(np.array([False, True]), n), counts)
        with np.errstate(invalid="ignore"):
            two = np.isfinite(bid) & np.isfinite(ask) & (ask >= bid) & (bid > 0)
        mid = np.where(two, 0.5 * (bid + ask), np.nan)
        spread = np.where(two, ask - bid, np.nan)
        # forward: parity at strikes nearest ATM (call and put mids at the same strike)
        fcfg = s.pricing.forward
        calls = {K[i]: i for i in np.nonzero(is_call)[0]}
        puts = {K[i]: i for i in np.nonzero(~is_call)[0]}
        both = sorted(set(calls) & set(puts))
        par = parity_forward(both, [mid[calls[k]] for k in both], [mid[puts[k]] for k in both],
                             [spread[calls[k]] for k in both], [spread[puts[k]] for k in both],
                             T, r, inp.spot, fcfg.parity_strikes, fcfg.weight) if both else (None, 0)
        fut = inp.futures if "futures" in fcfg.fallback else None
        if model == "bsm" and par[0] is None and not fut:     # BSM with q = 0
            Fc = inp.spot * math.exp(r * T)
            fwd = ForwardResult(Fc, "spot_carry", 0, Fc - inp.spot)
        else:
            fwd = choose_forward(par, fut, inp.spot)
        return _Prep(inp, T, r, df, model, keys, K, is_call, mid, ltp, lv_opt, lv_ask, lv_price, lv_qty, lv_orders, fwd, lot)

    # ---------------------------------------------------------------------------- batched pricing
    def price_many(self, inputs: list[ExpiryInput], now_ms: int | None = None,
                   mapping_mode: str | None = None) -> list[ExpiryPricing]:
        """Price several expiries (any underlyings) with ONE batched IV / delta / S* solve."""
        t0 = time.perf_counter()
        s = self.s
        now_ms = now_ms or int(time.time() * 1000)
        mode = mapping_mode or s.orderflow.mapping_mode
        preps = [self._prepare(i, now_ms) for i in inputs]
        if not preps:
            return []
        on = np.cumsum([0] + [p.K.size for p in preps])          # option offsets per expiry
        ln = np.cumsum([0] + [p.lv_price.size for p in preps])   # level offsets per expiry
        cat = lambda f: np.concatenate([f(p) for p in preps])
        K, c, mid, ltp = cat(lambda p: p.K), cat(lambda p: p.is_call), cat(lambda p: p.mid), cat(lambda p: p.ltp)
        Fo = cat(lambda p: np.full(p.K.size, p.fwd.F))
        To = cat(lambda p: np.full(p.K.size, p.T))
        dfo = cat(lambda p: np.full(p.K.size, p.df))

        # IV: mid -> LTP -> smile (smile per expiry), clamped
        ivc = s.pricing.iv
        iters = ivc.newton_max_iter + ivc.bisect_max_iter
        iv = np.full(K.size, np.nan)
        src = np.full(K.size, IV_NONE, np.int8)
        if "mid" in ivc.sources:
            v = implied_vol(mid, Fo, K, To, c, dfo, ivc.min, ivc.max, ivc.tol, iters)
            ok = np.isfinite(v)
            iv[ok], src[ok] = v[ok], IV_MID
        if "ltp" in ivc.sources:
            need = np.nonzero(~np.isfinite(iv))[0]
            if need.size:
                v = implied_vol(ltp[need], Fo[need], K[need], To[need], c[need], dfo[need], ivc.min, ivc.max, ivc.tol, iters)
                got = np.isfinite(v)
                iv[need[got]], src[need[got]] = v[got], IV_LTP
        if "smile" in ivc.sources:
            for e, p in enumerate(preps):
                sl = slice(on[e], on[e + 1])
                filled_iv, filled = _smile_fill(K[sl], iv[sl], c[sl], p.fwd.F)
                iv[sl] = filled_iv
                src[sl][filled & np.isfinite(filled_iv)] = IV_SMILE
        has_iv = np.isfinite(iv)
        iv = np.where(has_iv, np.clip(iv, ivc.min, ivc.max), np.nan)
        delta = np.where(has_iv, black76_delta(Fo, K, To, np.where(has_iv, iv, 1.0), c), np.nan)

        # every level: S*, side, delta-weighted qty
        lv_opt = np.concatenate([p.lv_opt + on[e] for e, p in enumerate(preps)])
        lv_ask, lv_price = cat(lambda p: p.lv_ask), cat(lambda p: p.lv_price)
        lv_qty, lv_orders = cat(lambda p: p.lv_qty), cat(lambda p: p.lv_orders)
        lc, lk = c[lv_opt], K[lv_opt]
        ip = s.pricing.implied_price
        Fstar = implied_forward(lv_price, lk, To[lv_opt], iv[lv_opt], lc, dfo[lv_opt], Fo[lv_opt],
                                ip.bracket_sd, ip.tol_points, ip.max_iter)
        basis = cat(lambda p: np.full(p.lv_price.size, p.fwd.basis))
        implied = Fstar - basis
        if ip.anchor_mid:
            # options whose IV did not come from their own mid: re-anchor so the mid maps to the index
            fix = np.nonzero(np.isfinite(mid) & np.isfinite(iv) & (src != IV_MID))[0]
            if fix.size:
                Fmid = implied_forward(mid[fix], K[fix], To[fix], iv[fix], c[fix], dfo[fix], Fo[fix],
                                       ip.bracket_sd, ip.tol_points, ip.max_iter)
                off = np.zeros(K.size)
                ok = np.isfinite(Fmid)
                off[fix[ok]] = Fo[fix[ok]] - Fmid[ok]
                implied = implied + off[lv_opt]
        resistance = lc == lv_ask                               # CE ask / PE bid -> resistance
        ldelta = delta[lv_opt]
        lots_all = cat(lambda p: p.lot)
        lv_lots = lv_qty / lots_all[lv_opt]
        # delta-weighted quantity in the configured unit: lots x |delta| (default) or units x |delta|
        dq = (lv_lots if s.orderflow.quantity_unit == "lots" else lv_qty) * np.abs(ldelta)
        has_delta = np.isfinite(ldelta)
        if mode == "strike":
            px, valid = lk.copy(), has_delta
        else:
            px, valid = implied, has_delta & np.isfinite(implied)
        ms = round((time.perf_counter() - t0) * 1000, 2)

        out = []
        for e, p in enumerate(preps):
            o, L = slice(on[e], on[e + 1]), slice(ln[e], ln[e + 1])
            sv, sd, simp, sval = src[o], has_delta[L], implied[L], valid[L]
            diag = {"options": int(p.K.size), "levels": int(ln[e + 1] - ln[e]), "valid_levels": int(sval.sum()),
                    "no_root": int((sd & ~np.isfinite(simp)).sum()), "no_iv": int((sv == IV_NONE).sum()),
                    "iv_mid": int((sv == IV_MID).sum()), "iv_ltp": int((sv == IV_LTP).sum()),
                    "iv_smile": int((sv == IV_SMILE).sum()), "forward": p.fwd.method,
                    "forward_strikes": p.fwd.n_strikes, "batch_ms": ms}
            out.append(ExpiryPricing(p.inp.underlying, p.inp.expiry, p.model, p.T, p.r, p.df, p.inp.spot, p.fwd,
                                     p.keys, p.K, p.is_call, mid[o], iv[o], sv, delta[o], lv_opt[L] - on[e], lv_ask[L],
                                     lv_price[L], lv_qty[L], lv_orders[L], simp, resistance[L], dq[L], px[L], sval,
                                     mode, diag, lots_all[o], lv_lots[L]))
        return out
