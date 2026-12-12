"""Binance European options payloads -> normalised models (docs/BINANCE_API_NOTES.md).

Prices are USDT per 1 unit of the underlying; qty is contracts and is multiplied by exchangeInfo
`unit` to get units. Timestamps are already epoch ms. Binance depth has no order counts.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

from ..models import Aggressor, BookLevel, Candle, Instrument, OptionQuote, OptType, TradeTick, UnderlyingTick, Venue

_SIDE = {"CALL": OptType.CE, "PUT": OptType.PE, "C": OptType.CE, "P": OptType.PE}


def base_of(underlying: str) -> str:
    """'BTCUSDT' -> 'BTC' (the order-flow app names crypto underlyings by base asset)."""
    return underlying[:-4] if underlying.upper().endswith("USDT") else underlying


def instrument(s: dict) -> Instrument:
    """One exchangeInfo.optionSymbols row -> Instrument."""
    exp_ms = int(s["expiryDate"])
    tick = next((float(f["tickSize"]) for f in s.get("filters", []) if f.get("filterType") == "PRICE_FILTER"), 0.0)
    unit = float(s.get("unit") or 1)
    return Instrument(
        key=f"binance:{s['symbol']}", venue=Venue.BINANCE, exchange="BINANCE", underlying=base_of(s["underlying"]),
        symbol=s["symbol"], expiry=datetime.fromtimestamp(exp_ms / 1000, timezone.utc).date(), expiry_ts_ms=exp_ms,
        strike=float(s["strikePrice"]), opt=_SIDE[s["side"]], lot_size=unit, unit=unit, tick_size=tick,
        native={"underlying_pair": s["underlying"], "minQty": s.get("minQty"), "status": s.get("status"),
                "initialMargin": float(s["initialMargin"]) if s.get("initialMargin") else None})


def instruments(exchange_info: dict, bases: Iterable[str] | None = None) -> dict[str, Instrument]:
    want = {b.upper() for b in bases} if bases else None
    out = {}
    for s in exchange_info.get("optionSymbols", []):
        if s.get("status", "TRADING") != "TRADING":
            continue
        i = instrument(s)
        if want is None or i.underlying in want:
            out[i.key] = i
    return out


def _levels(raw, unit: float, desc: bool) -> list[BookLevel]:
    lv = [BookLevel(float(p), float(q) * unit) for p, q, *_ in raw or [] if float(q) > 0]
    lv.sort(key=lambda b: b.price, reverse=desc)
    return lv


def depth(symbol: str, body: dict, unit: float = 1.0) -> OptionQuote:
    """REST /eapi/v1/depth body or WS depthUpdate `data` (partial book) -> OptionQuote."""
    sym = body.get("s", symbol)
    return OptionQuote(key=f"binance:{sym.upper()}", ts_ms=int(body.get("T") or body.get("E") or 0),
                       bids=_levels(body.get("bids", body.get("b")), unit, True),
                       asks=_levels(body.get("asks", body.get("a")), unit, False), source="depth")


def mark_top(d: dict, unit: float = 1.0) -> OptionQuote:
    """One element of the WS `@optionMarkPrice` array -> top-of-book quote (bo/bq/ao/aq)."""
    bids = [BookLevel(float(d["bo"]), float(d["bq"]) * unit)] if float(d.get("bo") or 0) > 0 and float(d.get("bq") or 0) > 0 else []
    asks = [BookLevel(float(d["ao"]), float(d["aq"]) * unit)] if float(d.get("ao") or 0) > 0 and float(d.get("aq") or 0) > 0 else []
    return OptionQuote(key=f"binance:{d['s']}", ts_ms=int(d["E"]), bids=bids, asks=asks,
                       feed_iv=float(d["vo"]) if d.get("vo") else None,
                       feed_delta=float(d["d"]) if d.get("d") else None, source="top")


def trade_ws(d: dict, unit: float = 1.0) -> TradeTick:
    """WS `@optionTrade` data: S = taker side (BUY/SELL)."""
    return TradeTick(key=f"binance:{d['s']}", ts_ms=int(d["T"]), price=float(d["p"]), qty=float(d["q"]) * unit,
                     aggressor=Aggressor(d["S"]) if d.get("S") in ("BUY", "SELL") else None, trade_id=int(d["t"]))


def trade_rest(t: dict, unit: float = 1.0) -> TradeTick:
    """REST /eapi/v1/trades row: side 1 = taker buy, -1 = taker sell."""
    agg = {1: Aggressor.BUY, -1: Aggressor.SELL}.get(int(t.get("side", 0)))
    return TradeTick(key=f"binance:{t['symbol']}", ts_ms=int(t["time"]), price=float(t["price"]),
                     qty=float(t["qty"]) * unit, aggressor=agg, trade_id=int(t["tradeId"]))


def index_rest(underlying: str, body: dict) -> UnderlyingTick:
    return UnderlyingTick(Venue.BINANCE, base_of(underlying), int(body["time"]), float(body["indexPrice"]), "index")


def index_ws(items: list[dict]) -> list[UnderlyingTick]:
    """WS `!index@arr` data array -> one tick per underlying."""
    return [UnderlyingTick(Venue.BINANCE, base_of(d["s"]), int(d["E"]), float(d["p"]), "index") for d in items]


def spot_klines(rows: list[list], tf: str = "1m") -> list[Candle]:
    """api/v3/klines rows [openTime, o, h, l, c, volume, ...] -> candles (chart background)."""
    return [Candle(int(r[0]), tf, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])) for r in rows]


def ws_unwrap(msg: dict) -> tuple[str, Any]:
    """Combined-stream envelope {"stream": ..., "data": ...} -> (stream, data)."""
    return msg.get("stream", ""), msg.get("data", msg)
