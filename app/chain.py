"""Live option-chain view: one row per strike with the CE / PE legs exactly as Nubra delivers them
(plus two calculated columns, see with_custom), plus footer totals and PCR / max pain."""
from __future__ import annotations

from datetime import date

from .analytics import chain_analytics
from .models import Instrument


def spot_id(master, symbol: str) -> str | None:
    """Index / stock instrument of `symbol` (MCX commodities have none: their price is the future)."""
    for iid in (f"NSE:{symbol}", f"BSE:{symbol}"):
        if master.get(iid):
            return iid
    return None


def _by_symbol(master) -> dict[str, tuple[list[Instrument], dict[date, list[Instrument]]]]:
    """symbol -> (its futures by expiry, expiry -> its options). Built once per contract list: the list has over
    100,000 entries and these lookups run every second."""
    items = master.items
    hit = getattr(master, "_by_symbol", None)
    if hit is None or hit[0] is not items or hit[1] != len(items):
        out: dict[str, tuple[list, dict]] = {}
        for i in items.values():
            if i.kind == "future":
                out.setdefault(i.underlying, ([], {}))[0].append(i)
            elif i.kind == "option":
                out.setdefault(i.underlying, ([], {}))[1].setdefault(i.expiry, []).append(i)
        for futs, _ in out.values():
            futs.sort(key=lambda i: i.expiry or date.max)
        hit = master._by_symbol = (items, len(items), out)
    return hit[2]


def nearest_future(master, symbol: str, on: date) -> Instrument | None:
    futs = _by_symbol(master).get(symbol, ([], {}))[0]
    return next((i for i in futs if i.expiry is None or i.expiry >= on), None)


def change_of(price: float | None, prev_close: float | None) -> tuple[float | None, float | None]:
    """(points, percent) since the previous close; None when it is missing or clearly in another unit (MCX SILVER)."""
    if not price or not prev_close or not 0.5 < price / prev_close < 2:
        return None, None
    return round(price - prev_close, 2), round((price / prev_close - 1) * 100, 2)


def prev_close_of(inst: Instrument | None, st: dict | None) -> float | None:
    if inst is None:
        return None
    return (st or {}).get("prev_close") or inst.prev_close or (inst.meta or {}).get("underlying_prev_close")


def options_of(master, symbol: str, expiry: date) -> list[Instrument]:
    return _by_symbol(master).get(symbol, ([], {}))[1].get(expiry, [])


def expiries_of(master, symbol: str) -> list[date]:
    return sorted(_by_symbol(master).get(symbol, ([], {}))[1])


def _leg(inst: Instrument, st: dict | None) -> dict | None:
    if st is None:
        return None
    leg = {k: v for k, v in st.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    leg["id"] = inst.instrument_id
    return leg


def with_custom(leg: dict | None, underlying_change: float | None) -> dict | None:
    """The two calculated columns:
    dw_oi        = OI x delta without its sign (put deltas are negative), so never below 0
    custom_delta = option LTP change / underlying change, both since the previous close"""
    if leg is None:
        return None
    oi, delta, ltp, prev = (leg.get(k) for k in ("oi", "delta", "ltp", "prev_close"))
    if oi is not None and delta is not None:
        leg["dw_oi"] = round(oi * abs(delta))
    if ltp is not None and prev and underlying_change:
        leg["custom_delta"] = round((ltp - prev) / underlying_change, 4)
    return leg


def build_chain(master, get_state, symbol: str, expiry: date, basis: str = "spot",
                today: date | None = None, ts: int | None = None) -> dict:
    """get_state(instrument_id) -> merged live state dict or None."""
    opts = options_of(master, symbol, expiry)
    sid = spot_id(master, symbol)
    spot = (get_state(sid) or {}).get("ltp") if sid else None
    fut = nearest_future(master, symbol, today or expiry)
    future = (get_state(fut.instrument_id) or {}).get("ltp") if fut else None
    basis_price = future if (basis == "future" or spot is None) and future else spot
    und = master.get(sid) if sid else fut
    chg, chg_pct = change_of(spot if sid else future, prev_close_of(und, get_state(und.instrument_id) if und else None))
    by_k: dict[float, dict] = {}
    lot = 1
    for o in opts:
        lot = o.lot_size or lot
        r = by_k.setdefault(o.strike, {"strike": o.strike, "ce": None, "pe": None})
        r["ce" if o.option_type == "CE" else "pe"] = with_custom(_leg(o, get_state(o.instrument_id)), chg)
    rows = [by_k[k] for k in sorted(by_k)]
    strikes = [r["strike"] for r in rows]
    atm = min(strikes, key=lambda k: abs(k - basis_price)) if strikes and basis_price else None
    stamps = [(get_state(i) or {}).get("ts") for i in [sid, fut.instrument_id if fut else None] + [o.instrument_id for o in opts] if i]
    return {"symbol": symbol, "expiry": expiry.isoformat(), "spot": spot, "spot_id": sid, "future": future,
            "future_id": fut.instrument_id if fut else None, "basis": basis, "basis_price": basis_price, "chg": chg, "chg_pct": chg_pct,
            "atm": atm, "lot_size": lot, "rows": rows, "ts": ts,
            "data_ts": max((x for x in stamps if x), default=None),
            "totals": totals(rows), "analytics": chain_analytics(rows)}


SUM_KEYS = ("oi", "volume", "bq", "aq", "total_bid_qty", "total_ask_qty")


def totals(rows: list[dict]) -> dict:
    """Footer: sums of the quantity fields per side, and the OI put/call ratio."""
    out = {side: {k: sum((r[side] or {}).get(k) or 0 for r in rows) for k in SUM_KEYS} for side in ("ce", "pe")}
    out["pcr"] = (out["pe"]["oi"] / out["ce"]["oi"]) if out["ce"]["oi"] else None
    return out
