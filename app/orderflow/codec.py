"""Compact JSON codec for normalised events (recorder <-> replay). Lossless for everything the
pipeline uses; ChainSnapshot instruments are re-attached from the recorded instrument list."""
from __future__ import annotations

from datetime import date

import orjson

from .models import (Aggressor, BookLevel, ChainSnapshot, Instrument, OptionQuote, OptType, SelectionEvent,
                     TradeTick, UnderlyingTick, Venue)

KIND = {OptionQuote: "q", TradeTick: "t", UnderlyingTick: "u", ChainSnapshot: "c", SelectionEvent: "s"}


def _lv(levels: list[BookLevel]) -> list:
    return [[l.price, l.qty, l.orders] if l.orders is not None else [l.price, l.qty] for l in levels]


def _unlv(rows: list) -> list[BookLevel]:
    return [BookLevel(r[0], r[1], r[2] if len(r) > 2 else None) for r in rows]


def _q(q: OptionQuote) -> dict:
    d = {"k": q.key, "t": q.ts_ms, "s": q.source}
    if q.bids:
        d["b"] = _lv(q.bids)
    if q.asks:
        d["a"] = _lv(q.asks)
    for name, v in (("l", q.ltp), ("lq", q.ltq), ("v", q.volume), ("oi", q.oi), ("iv", q.feed_iv), ("d", q.feed_delta)):
        if v is not None:
            d[name] = v
    return d


def _unq(d: dict) -> OptionQuote:
    return OptionQuote(d["k"], d["t"], _unlv(d.get("b", [])), _unlv(d.get("a", [])), d.get("l"), d.get("lq"),
                       d.get("v"), d.get("oi"), d.get("iv"), d.get("d"), d.get("s", "depth"))


def underlying_of(ev, by_key: dict[str, Instrument]) -> str | None:
    if isinstance(ev, (OptionQuote, TradeTick)):
        i = by_key.get(ev.key)
        return i.underlying if i else None
    return getattr(ev, "underlying", None)


def encode(ev) -> tuple[str, int, bytes]:
    """-> (kind, ts_ms, payload)."""
    if isinstance(ev, OptionQuote):
        return "q", ev.ts_ms, orjson.dumps(_q(ev))
    if isinstance(ev, TradeTick):
        d = {"k": ev.key, "t": ev.ts_ms, "p": ev.price, "q": ev.qty}
        if ev.aggressor is not None:
            d["a"] = ev.aggressor.value
        if ev.trade_id is not None:
            d["id"] = ev.trade_id
        if ev.inferred:
            d["inf"] = 1
        return "t", ev.ts_ms, orjson.dumps(d)
    if isinstance(ev, UnderlyingTick):
        return "u", ev.ts_ms, orjson.dumps({"v": ev.venue.value, "u": ev.underlying, "t": ev.ts_ms, "p": ev.price,
                                            "k": ev.kind})
    if isinstance(ev, ChainSnapshot):
        return "c", ev.ts_ms, orjson.dumps({"v": ev.venue.value, "u": ev.underlying, "x": ev.exchange,
                                            "e": ev.expiry.isoformat(), "t": ev.ts_ms, "up": ev.underlying_price,
                                            "atm": ev.atm, "ae": [e.isoformat() for e in ev.all_expiries],
                                            "q": [_q(q) for q in ev.quotes.values()]})
    if isinstance(ev, SelectionEvent):
        return "s", ev.ts_ms, orjson.dumps({"u": ev.underlying, "t": ev.ts_ms, "e": [e.isoformat() for e in ev.expiries]})
    raise TypeError(type(ev))


def decode(kind: str, payload: bytes, by_key: dict[str, Instrument] | None = None):
    d = orjson.loads(payload)
    if kind == "q":
        return _unq(d)
    if kind == "t":
        return TradeTick(d["k"], d["t"], d["p"], d["q"], Aggressor(d["a"]) if "a" in d else None, d.get("id"),
                         bool(d.get("inf")))
    if kind == "u":
        return UnderlyingTick(Venue(d["v"]), d["u"], d["t"], d["p"], d["k"])
    if kind == "c":
        quotes = {q["k"]: _unq(q) for q in d["q"]}
        insts = {k: by_key[k] for k in quotes if by_key and k in by_key}
        return ChainSnapshot(Venue(d["v"]), d["u"], d["x"], date.fromisoformat(d["e"]), d["t"], d["up"], d["atm"],
                             [date.fromisoformat(e) for e in d["ae"]], insts, quotes)
    if kind == "s":
        return SelectionEvent(d["u"], d["t"], [date.fromisoformat(e) for e in d["e"]])
    raise ValueError(kind)


def encode_instrument(i: Instrument) -> dict:
    return {"key": i.key, "venue": i.venue.value, "exchange": i.exchange, "underlying": i.underlying,
            "symbol": i.symbol, "expiry": i.expiry.isoformat(), "expiry_ts_ms": i.expiry_ts_ms, "strike": i.strike,
            "opt": i.opt.value, "lot_size": i.lot_size, "unit": i.unit, "tick_size": i.tick_size, "ref_id": i.ref_id,
            "native": i.native}


def decode_instrument(d: dict) -> Instrument:
    return Instrument(d["key"], Venue(d["venue"]), d["exchange"], d["underlying"], d["symbol"],
                      date.fromisoformat(d["expiry"]), d["expiry_ts_ms"], d["strike"], OptType(d["opt"]),
                      d["lot_size"], d["unit"], d["tick_size"], d["ref_id"], d.get("native") or {})
