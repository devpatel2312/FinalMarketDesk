"""Futures summary: every active future of a symbol with its difference (basis) vs the index / spot.

Pure functions - everything comes in as arguments, so the rules are unit-tested (tests/test_futures.py).

    basis_points = future - index           (+ premium, - discount)
    basis_pct    = basis_points / index * 100
    change       = ltp - previous close     (India: previous session; crypto: previous UTC day)

India: the first N (default 3: current, next, far) monthly futures with expiry >= today.
Crypto: the perpetual first, then the quarterly futures (current + next quarter).

A future is never dropped silently: when its price is missing the row is still returned with
price = None and `missing` = one of the reasons below, shown as "--" with a tooltip in the UI.
"""
from __future__ import annotations

from datetime import date
from typing import Callable, Iterable

from .models import Instrument

MISSING_NOT_SUBSCRIBED = "not subscribed"
MISSING_MARKET_CLOSED = "market closed"
MISSING_NO_TICK = "no tick yet"
MISSING_NO_SPOT = "no index/spot price"

MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")


def basis(future: float | None, spot: float | None) -> tuple[float | None, float | None]:
    """(points, pct) of future minus spot; None when either price is missing or spot is not positive."""
    if future is None or spot is None or spot <= 0:
        return None, None
    pts = future - spot
    return round(pts, 2), round(pts / spot * 100, 3)


def day_change(ltp: float | None, prev_close: float | None) -> tuple[float | None, float | None]:
    if ltp is None or not prev_close:
        return None, None
    ch = ltp - prev_close
    return round(ch, 2), round(ch / prev_close * 100, 3)


def days_to_expiry(expiry: date | None, today: date) -> int | None:
    """Calendar days left; 0 on the expiry day. Perpetuals have none."""
    return None if expiry is None else max(0, (expiry - today).days)


def label(inst: Instrument) -> str:
    """'DEC FUT' for a monthly / quarterly future, 'PERP' for a perpetual."""
    if inst.kind == "perp" or inst.expiry is None:
        return "PERP"
    return f"{MONTHS[inst.expiry.month - 1]} FUT"


def active_futures(instruments: Iterable[Instrument], symbol: str, today: date, n: int = 3) -> list[Instrument]:
    """Perpetual first (crypto), then dated futures by expiry, at most n dated ones."""
    perps = [i for i in instruments if i.kind == "perp" and i.underlying == symbol]
    dated = sorted((i for i in instruments if i.kind == "future" and i.underlying == symbol
                    and i.expiry is not None and i.expiry >= today), key=lambda i: i.expiry)
    return perps[:1] + dated[:n]


def spot_instrument(instruments: Iterable[Instrument], symbol: str) -> Instrument | None:
    rank = {"index": 0, "spot": 1, "stock": 2}
    c = [i for i in instruments if i.underlying == symbol and i.kind in rank]
    return min(c, key=lambda i: rank[i.kind]) if c else None


def missing_reason(subscribed: bool, has_price: bool, market_open: bool) -> str | None:
    if has_price:
        return None
    if not subscribed:
        return MISSING_NOT_SUBSCRIBED
    if not market_open:
        return MISSING_MARKET_CLOSED
    return MISSING_NO_TICK


def summary(symbol: str, instruments: Iterable[Instrument], state_of: Callable[[str], dict | None],
            prev_close_of: Callable[[str], float | None], subscribed: set[str], today: date,
            market_open: bool, n: int = 3) -> dict:
    items = list(instruments)
    sp = spot_instrument(items, symbol)
    sst = (state_of(sp.instrument_id) if sp else None) or {}
    spot_px = sst.get("ltp")
    spot = None
    if sp:
        s_ch, s_pct = day_change(spot_px, sst.get("prev_close") or prev_close_of(sp.instrument_id))
        spot = {"id": sp.instrument_id, "kind": sp.kind, "price": spot_px, "change": s_ch, "change_pct": s_pct,
                "last_tick_ts": sst.get("ts") if spot_px is not None else None,
                "missing": missing_reason(sp.instrument_id in subscribed, spot_px is not None, market_open)}
    rows = []
    for f in active_futures(items, symbol, today, n):
        st = state_of(f.instrument_id) or {}
        ltp = st.get("ltp")
        ch, ch_pct = day_change(ltp, st.get("prev_close") or prev_close_of(f.instrument_id))
        pts, pct = basis(ltp, spot_px)
        miss = missing_reason(f.instrument_id in subscribed, ltp is not None, market_open)
        rows.append({"id": f.instrument_id, "label": label(f), "kind": f.kind,
                     "expiry": f.expiry.isoformat() if f.expiry else None,
                     "days_to_expiry": days_to_expiry(f.expiry, today), "lot_size": f.lot_size,
                     "price": ltp, "change": ch, "change_pct": ch_pct,
                     "basis_points": pts, "basis_pct": pct,
                     "last_tick_ts": st.get("ts") if ltp is not None else None,
                     "missing": miss,
                     # the difference can be missing because of the index even when the future has a price
                     "basis_missing": None if pts is not None else (miss or (spot or {}).get("missing") or MISSING_NO_SPOT)})
    return {"symbol": symbol, "spot": spot, "futures": rows}


def resolved_keys(instruments: Iterable[Instrument], symbols: Iterable[str], today: date, n: int = 3) -> dict[str, list[Instrument]]:
    """symbol -> its active futures (for the startup log and /debug/futures)."""
    items = list(instruments)
    return {s: active_futures(items, s, today, n) for s in symbols}
