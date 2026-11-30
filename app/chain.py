"""Builds option-chain views (live, or historical from stored series) with anchor changes."""
from __future__ import annotations

from datetime import date

from . import analytics
from .anchors import AnchorBook, changes, oi_weighted_totals
from .models import Instrument

LEG_KEYS = ("ltp", "volume", "oi", "bid", "ask", "bq", "aq", "iv", "delta", "gamma", "theta", "vega")
# leg keys built below (anchor records, derived values) - a raw state field must not overwrite them
LEG_RESERVED = {"prev_close", "day_open", "chg_from_open", "chg_from_prev", "chg", "chg_pct", "oi_chg", "oi_chg_pct",
                "intrinsic", "time_value", "prev_close_px", "id"}


def spot_id(master, symbol: str) -> str | None:
    for iid in (f"NSE:{symbol}", f"BSE:{symbol}", f"BINANCE:SPOT:{symbol}USDT"):
        if master.get(iid):
            return iid
    return None


def nearest_future(master, symbol: str, on: date) -> Instrument | None:
    futs = [i for i in master.items.values()
            if i.kind in ("future", "perp") and i.underlying == symbol and (i.expiry is None or i.expiry >= on)]
    # crypto chains keep using the perpetual even now that quarterly futures are loaded too
    futs.sort(key=lambda i: (i.kind != "perp", i.expiry or date.max))
    return futs[0] if futs else None


def options_of(master, symbol: str, expiry: date) -> list[Instrument]:
    return [i for i in master.items.values() if i.kind == "option" and i.underlying == symbol and i.expiry == expiry]


def expiries_of(master, symbol: str) -> list[date]:
    return sorted({i.expiry for i in master.items.values() if i.kind == "option" and i.underlying == symbol})


def _leg(inst: Instrument, st: dict | None, anchors: AnchorBook | None, basis_price: float | None,
         base_override: dict | None = None) -> dict | None:
    if st is None:
        return None
    leg = {k: st.get(k) for k in LEG_KEYS}
    # every other numeric field the feeds delivered (fields.json: open/high/low, mark, bid/ask IV, depth
    # totals, trades, ...; unknown new fields as nubra_* / binance_*) - the Columns panel offers them all
    for k, v in st.items():
        if k not in leg and k not in LEG_RESERVED and isinstance(v, (int, float)) and not isinstance(v, bool):
            leg[k] = v
    leg["id"] = inst.instrument_id
    pc = (anchors.prev_close.get(inst.instrument_id) if anchors else None) or base_override
    po = anchors.day_open.get(inst.instrument_id) if anchors else None
    prev_oi = (pc or {}).get("oi") or st.get("prev_oi")
    prev_ltp = (pc or {}).get("ltp") or st.get("prev_close")
    leg["oi_chg"] = (leg["oi"] - prev_oi) if leg["oi"] is not None and prev_oi else None
    leg["oi_chg_pct"] = (leg["oi_chg"] / prev_oi * 100) if leg["oi_chg"] is not None and prev_oi else None
    leg["prev_close_px"] = prev_ltp
    leg["chg"] = (leg["ltp"] - prev_ltp) if leg["ltp"] is not None and prev_ltp else None
    leg["chg_pct"] = (leg["chg"] / prev_ltp * 100) if leg["chg"] is not None and prev_ltp else None
    if basis_price is not None and inst.strike is not None and leg["ltp"] is not None:
        intr = max(0.0, basis_price - inst.strike) if inst.option_type == "CE" else max(0.0, inst.strike - basis_price)
        leg["intrinsic"], leg["time_value"] = intr, leg["ltp"] - intr
    leg["chg_from_open"] = changes(leg, po)
    leg["chg_from_prev"] = changes(leg, pc)
    leg["prev_close"] = {k: pc.get(k) for k in ("ltp", "oi", "iv", "delta", "gamma", "theta", "vega")} if pc else None
    leg["day_open"] = {k: po.get(k) for k in ("ltp", "oi", "iv", "delta", "gamma", "theta", "vega")} if po else None
    return leg


def build_chain(master, get_state, anchors: AnchorBook | None, symbol: str, expiry: date,
                basis: str = "spot", today: date | None = None, ts: int | None = None) -> dict:
    """get_state(instrument_id) -> merged state dict or None (live state or a historical frame)."""
    opts = options_of(master, symbol, expiry)
    sid = spot_id(master, symbol)
    spot = (get_state(sid) or {}).get("ltp") if sid else None
    fut = nearest_future(master, symbol, today or expiry)
    future = (get_state(fut.instrument_id) or {}).get("ltp") if fut else None
    basis_price = future if basis == "future" and future else spot
    by_k: dict[float, dict] = {}
    lot = 1
    for o in opts:
        lot = o.lot_size or lot
        r = by_k.setdefault(o.strike, {"strike": o.strike, "ce": None, "pe": None})
        r["ce" if o.option_type == "CE" else "pe"] = _leg(o, get_state(o.instrument_id), anchors, basis_price)
    rows = [by_k[k] for k in sorted(by_k)]
    strikes = [r["strike"] for r in rows]
    atm = min(strikes, key=lambda k: abs(k - basis_price)) if strikes and basis_price else None
    chain = {"symbol": symbol, "expiry": expiry.isoformat(), "spot": spot, "spot_id": sid, "future": future,
             "future_id": fut.instrument_id if fut else None, "basis": basis, "basis_price": basis_price,
             "atm": atm, "lot_size": lot, "rows": rows, "ts": ts}
    stamps = [(get_state(i) or {}).get("ts") for i in [sid, fut.instrument_id if fut else None] + [o.instrument_id for o in opts] if i]
    chain["data_ts"] = max((x for x in stamps if x), default=None)
    chain["totals"] = totals(rows)
    chain["oi_weighted"] = {"open": oi_weighted_totals(rows, "chg_from_open"),
                            "prev": oi_weighted_totals(rows, "chg_from_prev")}
    chain["analytics"] = analytics.chain_analytics(chain)
    return chain


SUM_KEYS = ("oi", "oi_chg", "volume", "bq", "aq")
AVG_KEYS = ("iv", "delta", "gamma", "theta", "vega", "chg_pct", "oi_chg_pct")


def totals(rows: list[dict]) -> dict:
    """Footer: sums for quantities, averages (labelled) for IV / % / greeks."""
    out = {}
    for side in ("ce", "pe"):
        legs = [r[side] for r in rows if r.get(side)]
        s = {k: sum(l.get(k) or 0 for l in legs) for k in SUM_KEYS}
        for k in AVG_KEYS:
            vals = [l[k] for l in legs if l.get(k) is not None]
            s[k] = sum(vals) / len(vals) if vals else None
        out[side] = s
    out["pe_ce_oi_chg"] = (out["pe"]["oi_chg"] or 0) - (out["ce"]["oi_chg"] or 0)
    out["pcr"] = (out["pe"]["oi"] / out["ce"]["oi"]) if out["ce"]["oi"] else None
    return out
