"""Forward per expiry from put-call parity, and time to expiry (docs/SPEC.md "PRICING ENGINE").

    F_k = K + e^(rT) (C_mid - P_mid)    at the 3-5 strikes nearest ATM with two-sided CE and PE books,
    F   = sum(w_k F_k) / sum(w_k),      w_k = 1 / (call spread + put spread)   ("inverse_spread")
Fallbacks: futures price, then spot. basis = F - spot (subtracted from implied levels so they line up
with the index chart).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

YEAR_S = 365.0 * 86400.0
MIN_T = 60.0 / YEAR_S                     # one minute: keeps formulas finite in the last seconds
OUTLIER = 0.05                            # a parity forward > 5 % from spot is bad data, not a forward


@dataclass(frozen=True, slots=True)
class ForwardResult:
    F: float
    method: str            # parity | futures | spot
    n_strikes: int
    basis: float           # F - spot


def parity_forward(K, call_mid, put_mid, call_spread, put_spread, T: float, r: float, ref: float, n: int = 5,
                   weight: str = "inverse_spread") -> tuple[float | None, int]:
    """Spread-weighted parity forward from the `n` strikes nearest `ref` with both mids valid."""
    K, cm, pm, cs, ps = (np.asarray(a, float) for a in (K, call_mid, put_mid, call_spread, put_spread))
    ok = np.isfinite(cm) & np.isfinite(pm) & (cm > 0) & (pm > 0) & np.isfinite(cs) & np.isfinite(ps)
    if not ok.any():
        return None, 0
    K, cm, pm, cs, ps = K[ok], cm[ok], pm[ok], cs[ok], ps[ok]
    near = np.argsort(np.abs(K - ref))[:n]
    Fk = K[near] + math.exp(r * T) * (cm[near] - pm[near])
    keep = np.abs(Fk - ref) <= OUTLIER * ref
    if not keep.any():
        return None, 0
    w = (1.0 / np.maximum(cs[near] + ps[near], 1e-9)) if weight == "inverse_spread" else np.ones(near.size)
    w = w[keep]
    return float(np.sum(w * Fk[keep]) / np.sum(w)), int(keep.sum())


def choose_forward(parity: tuple[float | None, int], futures: float | None, spot: float) -> ForwardResult:
    F, n = parity
    if F is not None:
        return ForwardResult(F, "parity", n, F - spot)
    if futures and futures > 0:
        return ForwardResult(futures, "futures", 0, futures - spot)
    return ForwardResult(spot, "spot", 0, 0.0)


def time_to_expiry(now_ms: int, expiry_ts_ms: int, basis: str = "calendar", *, session: tuple[str, str] | None = None,
                   tz: str = "Asia/Kolkata", is_trading_day=None, days_per_year: int = 252) -> float:
    """Years to the expiry moment (close on expiry day).

    calendar: wall-clock seconds / 365 days.
    trading:  remaining session minutes on trading days (today's remainder + full sessions + expiry
              day up to the close) / (days_per_year sessions). 24/7 venues pass session=None and get
              calendar time.
    """
    if expiry_ts_ms <= now_ms:
        return MIN_T
    if basis == "calendar" or session is None:
        return max(MIN_T, (expiry_ts_ms - now_ms) / 1000.0 / YEAR_S)
    zone = ZoneInfo(tz)
    o = dtime(*map(int, session[0].split(":")))
    c = dtime(*map(int, session[1].split(":")))
    now = datetime.fromtimestamp(now_ms / 1000, timezone.utc).astimezone(zone)
    exp = datetime.fromtimestamp(expiry_ts_ms / 1000, timezone.utc).astimezone(zone)
    sess_len = (datetime.combine(date.today(), c) - datetime.combine(date.today(), o)).total_seconds()
    total = 0.0
    d = now.date()
    while d <= exp.date():
        if is_trading_day is None or is_trading_day(d):
            start = max(datetime.combine(d, o, zone), now)
            end = min(datetime.combine(d, c, zone), exp)
            total += max(0.0, (end - start).total_seconds())
        d += timedelta(days=1)
    return max(MIN_T, total / sess_len / days_per_year)
