"""Vectorised Black-76 / BSM core (numpy + scipy.special.ndtr). Everything works on whole arrays.

One formula, two entry points (docs/SPEC.md "PRICING ENGINE"):
  * Black-76 on the forward F with discount factor df = e^(-rT)
  * BSM on spot S with rate r and carry q  ==  Black-76 with F = S e^((r-q)T), df = e^(-rT)

Delta is the FORWARD delta N(d1) for calls, N(d1) - 1 for puts: CE in (0, 1), PE in (-1, 0), and it is
the sensitivity of the option to the index level the chart shows (the forward moves 1:1 with spot over
the option's life). Solvers are safeguarded Newton: Newton steps inside a shrinking bracket, falling back
to bisection whenever a step leaves the bracket, so they never diverge and converge in a few steps.
"""
from __future__ import annotations

import numpy as np
from scipy.special import ndtr

_INV_SQRT_2PI = 1.0 / np.sqrt(2.0 * np.pi)


def _npdf(x):
    return _INV_SQRT_2PI * np.exp(-0.5 * x * x)


def _d1(F, K, T, sig):
    v = sig * np.sqrt(T)
    return (np.log(F / K) + 0.5 * v * v) / v, v


def black76_price(F, K, T, sig, is_call, df=1.0):
    """Black-76 price of a European option on forward F (df = discount factor to expiry)."""
    F, K, T, sig, is_call, df = np.broadcast_arrays(*(np.asarray(a, dtype=float) for a in (F, K, T, sig, is_call, df)))
    d1, v = _d1(F, K, T, sig)
    d2 = d1 - v
    call = F * ndtr(d1) - K * ndtr(d2)
    put = K * ndtr(-d2) - F * ndtr(-d1)
    return df * np.where(is_call.astype(bool), call, put)


def black76_delta(F, K, T, sig, is_call):
    """Forward delta: N(d1) for calls, N(d1) - 1 for puts."""
    d1, _ = _d1(np.asarray(F, float), np.asarray(K, float), np.asarray(T, float), np.asarray(sig, float))
    n = ndtr(d1)
    return np.where(np.asarray(is_call).astype(bool), n, n - 1.0)


def black76_vega(F, K, T, sig, df=1.0):
    """dPrice/dsigma."""
    F, K, T, sig = (np.asarray(a, float) for a in (F, K, T, sig))
    d1, _ = _d1(F, K, T, sig)
    return df * F * _npdf(d1) * np.sqrt(T)


def bsm_price(S, K, T, r, q, sig, is_call):
    """Black-Scholes-Merton on spot S with rate r and continuous carry/dividend q."""
    T = np.asarray(T, float)
    F = np.asarray(S, float) * np.exp((r - q) * T)
    return black76_price(F, K, T, sig, is_call, np.exp(-r * T))


def bsm_delta(S, K, T, r, q, sig, is_call):
    """Spot delta e^(-qT) N(d1) (calls) / e^(-qT) (N(d1) - 1) (puts)."""
    T = np.asarray(T, float)
    F = np.asarray(S, float) * np.exp((r - q) * T)
    return np.exp(-q * T) * black76_delta(F, K, T, sig, is_call)


def price_bounds(F, K, is_call, df):
    """No-arbitrage (lower, upper) bounds of an option price."""
    is_call = np.asarray(is_call).astype(bool)
    lower = df * np.where(is_call, np.maximum(F - K, 0.0), np.maximum(K - F, 0.0))
    upper = df * np.where(is_call, F, K)
    return lower, upper


def _kernel(F, K, T, sig, c, df):
    """Fused Black-76 on pre-broadcast float arrays (c bool): (price, N(d1), pdf(d1), sqrt(T)).
    Puts come from parity (P = C - df (F - K)), so ndtr runs twice per element, not four times."""
    sq = np.sqrt(T)
    v = sig * sq
    d1 = (np.log(F / K) + 0.5 * v * v) / v
    n1 = ndtr(d1)
    call = df * (F * n1 - K * ndtr(d1 - v))
    return np.where(c, call, call - df * (F - K)), n1, _npdf(d1), sq


def implied_vol(price, F, K, T, is_call, df=1.0, lo=0.01, hi=3.0, tol=1e-7, max_iter=60):
    """Implied volatility, clamped to [lo, hi]. NaN where the price breaks the no-arbitrage bounds
    (at/below intrinsic or above the upper bound) or T <= 0.

    Prices beyond the vol for lo / hi clamp to lo / hi (docs/SPEC.md: clamp IV to [1%, 300%]).
    Safeguarded Newton from the Manaster-Koehler / Brenner-Subrahmanyam start; `tol` is absolute in price.
    """
    p, F, K, T, c, df = np.broadcast_arrays(*(np.asarray(a, float) for a in (price, F, K, T, is_call, df)))
    shape = p.shape
    p, F, K, T, df = (x.ravel() for x in (p, F, K, T, df))
    c = c.ravel().astype(bool)
    out = np.full(p.shape, np.nan)
    lower, upper = price_bounds(F, K, c, df)
    with np.errstate(invalid="ignore"):
        ok = np.isfinite(p) & (p > lower + 1e-12) & (p < upper) & (T > 0) & (F > 0) & (K > 0)
    if not ok.any():
        return out.reshape(shape)
    idx = np.nonzero(ok)[0]
    p, F, K, T, c, df = p[idx], F[idx], K[idx], T[idx], c[idx], df[idx]
    p_lo = _kernel(F, K, T, lo, c, df)[0]
    p_hi = _kernel(F, K, T, hi, c, df)[0]
    res = np.where(p <= p_lo, lo, np.where(p >= p_hi, hi, np.nan))
    j = np.nonzero(np.isnan(res))[0]
    if j.size:
        p, F, K, T, c, df = p[j], F[j], K[j], T[j], c[j], df[j]
        a, b = np.full(j.size, lo), np.full(j.size, hi)
        mk = np.sqrt(2.0 * np.abs(np.log(F / K)) / T)                       # Manaster-Koehler
        bs = np.sqrt(2.0 * np.pi / T) * p / (df * F)                          # Brenner-Subrahmanyam
        x = np.clip(np.maximum(mk, bs), lo * 1.0001, hi * 0.9999)
        live = np.arange(j.size)
        for _ in range(max_iter):
            if live.size == 0:
                break
            xi = x[live]
            pr, _, pdf, sq = _kernel(F[live], K[live], T[live], xi, c[live], df[live])
            f = pr - p[live]
            up = f > 0
            ai = np.where(up, a[live], xi)
            bi = np.where(up, xi, b[live])
            with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                step = xi - f / (df[live] * F[live] * pdf * sq)
            bad = ~np.isfinite(step) | (step <= ai) | (step >= bi)
            xn = np.where(bad, 0.5 * (ai + bi), step)
            conv = (np.abs(f) <= tol) | ((bi - ai) < 1e-10)
            a[live], b[live] = ai, bi
            x[live] = np.where(conv, xi, xn)
            live = live[~conv]
        res[j] = x
    out[idx] = np.clip(res, lo, hi)
    return out.reshape(shape)


def implied_forward(price, K, T, sig, is_call, df, F0, bracket_sd=10.0, tol=0.01, max_iter=60):
    """Forward level F* at which the option (IV `sig` held fixed) is worth `price`.

    The root is bracketed in F0 +/- bracket_sd * F0 * sig * sqrt(T) (lower end kept > 0). Calls are
    increasing in F and puts decreasing, so the root is unique. NaN where no root lies in the bracket
    (e.g. price below intrinsic at every level in range): such quotes are dropped by the caller.
    `tol` is in price points of the underlying.
    """
    p, K, T, s, c, df, F0 = np.broadcast_arrays(*(np.asarray(a, float) for a in (price, K, T, sig, is_call, df, F0)))
    shape = p.shape
    p, K, T, s, df, F0 = (x.ravel() for x in (p, K, T, s, df, F0))
    c = c.ravel().astype(bool)
    out = np.full(p.shape, np.nan)
    with np.errstate(invalid="ignore"):
        ok = np.isfinite(p) & np.isfinite(s) & (p > 0) & (T > 0) & (F0 > 0) & (s > 0)
    if not ok.any():
        return out.reshape(shape)
    idx = np.nonzero(ok)[0]
    p, K, T, s, c, df, F0 = p[idx], K[idx], T[idx], s[idx], c[idx], df[idx], F0[idx]
    sd = F0 * s * np.sqrt(T)
    a = np.maximum(F0 - bracket_sd * sd, F0 * 1e-6)
    b = F0 + bracket_sd * sd
    ga = _kernel(a, K, T, s, c, df)[0] - p
    gb = _kernel(b, K, T, s, c, df)[0] - p
    # calls: g increasing (need ga <= 0 <= gb); puts: decreasing (need ga >= 0 >= gb)
    has_root = np.where(c, (ga <= 0) & (gb >= 0), (ga >= 0) & (gb <= 0))
    x = F0.copy()
    pos = np.nonzero(has_root)[0]                     # elements still iterating (indices into x)
    # local copies of the live elements; iterate on whole arrays and compact only when more than
    # half have converged (fancy-indexing every array on every pass costs more than the math)
    lK, lsq, ls, lc, ldf, lp, la, lb, lx = (K[pos], np.sqrt(T[pos]), s[pos], c[pos], df[pos], p[pos],
                                            a[pos], b[pos], x[pos])
    lv = ls * lsq
    lnK, hv2 = np.log(lK), 0.5 * lv * lv
    done = np.zeros(pos.size, bool)
    for _ in range(max_iter):
        if pos.size == 0:
            break
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            d1 = (np.log(lx) - lnK + hv2) / lv
            n1 = ndtr(d1)
            call = ldf * (lx * n1 - lK * ndtr(d1 - lv))
            g = np.where(lc, call, call - ldf * (lx - lK)) - lp
            right = np.where(lc, g > 0, g < 0)        # root lies left of x
            la = np.where(right, la, lx)
            lb = np.where(right, lx, lb)
            step = lx - g / (ldf * np.where(lc, n1, n1 - 1.0))
        bad = ~np.isfinite(step) | (step <= la) | (step >= lb)
        xn = np.where(bad, 0.5 * (la + lb), step)
        conv = done | (np.abs(xn - lx) <= tol) | ((lb - la) <= tol)
        lx = np.where(done, lx, xn)
        done = conv
        if done.all():
            break
        if done.sum() * 2 > done.size:                # compact
            x[pos[done]] = lx[done]
            keep = ~done
            pos, lK, lsq, ls, lc, ldf, lp, la, lb, lx, lv, lnK, hv2 = (
                pos[keep], lK[keep], lsq[keep], ls[keep], lc[keep], ldf[keep], lp[keep], la[keep], lb[keep],
                lx[keep], lv[keep], lnK[keep], hv2[keep])
            done = np.zeros(pos.size, bool)
    x[pos] = lx
    out[idx] = np.where(has_root, x, np.nan)
    return out.reshape(shape)
