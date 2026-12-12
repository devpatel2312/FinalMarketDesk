"""Nubra payloads -> normalised models (docs/NUBRA_API_NOTES.md for every field and unit).

Accepts both the raw REST JSON (as saved in tests/fixtures and returned by the SDK's HTTP client)
and the SDK's decoded WebSocket structs (msgspec objects with long attribute names).
Prices/strikes arrive in paise -> divided by 100. Timestamps arrive in epoch ns -> ms.
Quantities and volume are already in units -> unchanged (Instrument.unit = 1).
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from ..models import BookLevel, Candle, ChainSnapshot, Instrument, OptionQuote, OptType, UnderlyingTick, Venue

IST = ZoneInfo("Asia/Kolkata")
PAISE = 100.0
DEFAULT_CLOSE = {"NSE": "15:30", "BSE": "15:30", "MCX": "23:30"}


def px(v) -> float | None:
    """Paise int -> rupees float; 0/None/negative -> None (Nubra uses 0 and -1 for 'no value')."""
    if v is None:
        return None
    v = float(v)
    return v / PAISE if v > 0 else None


def ns_to_ms(v) -> int:
    v = int(v or 0)
    return v // 1_000_000 if v > 10**17 else v


def ymd(v) -> date:
    s = str(int(v))
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def expiry_ts_ms(d: date, exchange: str, closes: dict[str, str] | None = None) -> int:
    hh, mm = (closes or DEFAULT_CLOSE).get(exchange, "15:30").split(":")
    return int(datetime.combine(d, time(int(hh), int(mm)), IST).timestamp() * 1000)


def _g(o: Any, *names, default=None):
    """Read the first present field from a dict (wire aliases) or an object (SDK attribute names)."""
    for n in names:
        v = o.get(n) if isinstance(o, dict) else getattr(o, n, None)
        if v is not None:
            return v
    return default


# ------------------------------------------------------------------------------------- instruments
def instrument(row: dict, closes: dict[str, str] | None = None) -> Instrument | None:
    """One instrument-master row (sdk.DF_REF_DATA record) -> Instrument, or None if not an option."""
    if str(row.get("derivative_type", "")).upper() != "OPT" or row.get("option_type") not in ("CE", "PE"):
        return None
    if not row.get("expiry") or not row.get("strike_price") or row["strike_price"] <= 0:
        return None
    ex = str(row["exchange"]).upper()
    exp = ymd(row["expiry"])
    return Instrument(
        key=f"nubra:{int(row['ref_id'])}", venue=Venue.NUBRA, exchange=ex, underlying=str(row["asset"]).upper(),
        symbol=str(row["stock_name"]), expiry=exp, expiry_ts_ms=expiry_ts_ms(exp, ex, closes),
        strike=row["strike_price"] / PAISE, opt=OptType(row["option_type"]), lot_size=float(row["lot_size"]),
        unit=1.0, tick_size=(row.get("tick_size") or 0) / PAISE, ref_id=int(row["ref_id"]),
        native={"nubra_name": row.get("nubra_name"), "asset_type": row.get("asset_type")})


def instruments(rows: Iterable[dict], closes: dict[str, str] | None = None) -> dict[str, Instrument]:
    out = {}
    for r in rows:
        i = instrument(r, closes)
        if i is not None:
            out[i.key] = i
    return out


# --------------------------------------------------------------------------------------- order book
def _levels(raw, best_first_desc: bool) -> list[BookLevel]:
    out = []
    for l in raw or []:
        p = px(_g(l, "p", "price"))
        q = _g(l, "q", "quantity", default=0)
        if p is None or not q:
            continue
        out.append(BookLevel(p, float(q), _g(l, "o", "num_orders", "orders")))
    out.sort(key=lambda b: b.price, reverse=best_first_desc)
    return out


def orderbook(obj: Any) -> OptionQuote:
    """REST `{"orderBook": {...}}` / its inner dict, or the WS OrderBookWrapper -> OptionQuote."""
    ob = obj.get("orderBook", obj) if isinstance(obj, dict) else obj
    return OptionQuote(
        key=f"nubra:{int(_g(ob, 'ref_id'))}", ts_ms=ns_to_ms(_g(ob, "ts", "timestamp")),
        bids=_levels(_g(ob, "bid", "bids"), True), asks=_levels(_g(ob, "ask", "asks"), False),
        ltp=px(_g(ob, "ltp", "last_traded_price")), ltq=_g(ob, "ltq", "last_traded_quantity"),
        volume=_g(ob, "volume"), source="depth")


# ---------------------------------------------------------------------------------------- the chain
def chain_option(o: Any) -> OptionQuote:
    """One chain entry (REST dict or WS OptionData). No bid/ask in the chain feed (source='chain')."""
    iv = _g(o, "iv")
    return OptionQuote(
        key=f"nubra:{int(_g(o, 'ref_id'))}", ts_ms=ns_to_ms(_g(o, "ts", "timestamp")),
        ltp=px(_g(o, "ltp", "last_traded_price")), volume=_g(o, "volume"),
        oi=_g(o, "oi", "open_interest"), feed_iv=iv if iv else None, feed_delta=_g(o, "delta"), source="chain")


def chain(body: Any, known: dict[str, Instrument] | None = None, closes: dict[str, str] | None = None) -> ChainSnapshot:
    """REST optionchains body (`{"chain": {...}}`) or WS OptionChainWrapper -> ChainSnapshot.

    `known` (instrument master) supplies lot/tick/symbol; options missing from it are built from the
    chain entry itself so a chain is usable on its own (e.g. in tests).
    """
    c = body.get("chain", body) if isinstance(body, dict) else body
    ex = str(_g(c, "exchange", default=(body.get("exchange") if isinstance(body, dict) else None)) or "NSE").upper()
    asset = str(_g(c, "asset")).upper()
    exp = ymd(_g(c, "expiry"))
    insts, quotes, ts = {}, {}, 0
    for side, opt in (("ce", OptType.CE), ("pe", OptType.PE)):
        for o in _g(c, side, default=[]) or []:
            q = chain_option(o)
            ts = max(ts, q.ts_ms)
            inst = (known or {}).get(q.key)
            if inst is None:
                sp = _g(o, "sp", "strike_price")
                if not sp:
                    continue
                inst = Instrument(key=q.key, venue=Venue.NUBRA, exchange=ex, underlying=asset,
                                  symbol=str(_g(o, "symbol", default="")), expiry=exp,
                                  expiry_ts_ms=expiry_ts_ms(exp, ex, closes), strike=sp / PAISE, opt=opt,
                                  lot_size=float(_g(o, "ls", "lot_size", default=1)), ref_id=int(_g(o, "ref_id")))
            insts[q.key], quotes[q.key] = inst, q
    return ChainSnapshot(venue=Venue.NUBRA, underlying=asset, exchange=ex, expiry=exp, ts_ms=ts,
                         underlying_price=px(_g(c, "cp", "current_price")), atm=px(_g(c, "atm", "at_the_money_strike")),
                         all_expiries=[ymd(e) for e in (_g(c, "all_expiries", default=[]) or [])],
                         instruments=insts, quotes=quotes)


def price(body: dict, asset: str, ts_ms: int) -> UnderlyingTick | None:
    """GET optionchains/{X}/price -> UnderlyingTick (body has no timestamp; caller passes one)."""
    p = px(body.get("price"))
    return UnderlyingTick(Venue.NUBRA, asset.upper(), ts_ms, p, "index") if p else None


def index_ws(d: Any) -> UnderlyingTick | None:
    """WS IndexDataWrapper -> UnderlyingTick."""
    p = px(_g(d, "index_value"))
    return UnderlyingTick(Venue.NUBRA, str(_g(d, "indexname")).upper(), ns_to_ms(_g(d, "timestamp")), p, "index") if p else None


# ------------------------------------------------------------------------------------------ candles
def candles(body: dict, symbol: str, tf: str = "1m") -> list[Candle]:
    """POST charts/timeseries body (fields open/high/low/close[/cumulative_volume]) -> candles.

    Volume per bar = rise of cumulative_volume within the same IST day (None for indices, which have none).
    """
    series = body["result"][0]["values"][0][symbol]
    cols = {k: {p["ts"]: p["v"] for p in (series.get(k) or [])} for k in ("open", "high", "low", "close", "cumulative_volume")}
    out: list[Candle] = []
    prev_cum, prev_day = None, None
    for ts in sorted(cols["close"]):
        o, h, l, c = (cols[k].get(ts) for k in ("open", "high", "low", "close"))
        if None in (o, h, l, c):
            continue
        ms = ns_to_ms(ts)
        day = datetime.fromtimestamp(ms / 1000, timezone.utc).astimezone(IST).date()
        cum = cols["cumulative_volume"].get(ts)
        vol = None
        if cum:
            vol = float(cum - prev_cum) if prev_cum is not None and day == prev_day and cum >= prev_cum else None
            prev_cum, prev_day = cum, day
        out.append(Candle(ms, tf, o / PAISE, h / PAISE, l / PAISE, c / PAISE, vol))
    return out
