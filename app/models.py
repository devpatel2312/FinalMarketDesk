"""Normalised event and instrument models shared by every feed, the pipeline and the API."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any, Literal

Kind = Literal["tick", "snapshot", "depth", "greeks"]
Source = Literal["nubra", "binance", "mock"]

# Field names a tick/snapshot/greeks event may carry (all optional).
TICK_FIELDS = ("ltp", "ltq", "volume", "oi", "bid", "ask", "bq", "aq", "iv", "delta", "gamma", "theta",
               "vega", "prev_close", "prev_oi")


@dataclass(slots=True)
class Event:
    """One normalised market event.

    kind:
      tick     - per-trade/quote update (Nubra futures & options, Binance aggTrade)
      snapshot - periodic ~1 s snapshot (Nubra index & stock feeds - NOT exchange tick-by-tick)
      depth    - order book: fields = {bids: [(price, qty, orders)], asks: [...], ltp, volume}
      greeks   - iv/greeks/oi update for an option
    ts_* are epoch milliseconds (UTC).
    """
    instrument_id: str
    env: str
    source: str
    ts_exchange: int
    ts_received: int
    kind: str
    fields: dict[str, Any]

    def approx_bytes(self) -> int:
        n = 160 + len(self.instrument_id)
        f = self.fields
        if self.kind == "depth":
            n += 24 * (len(f.get("bids", ())) + len(f.get("asks", ())))
        else:
            n += 24 * len(f)
        return n

    def to_wire(self) -> list:
        return [self.instrument_id, self.env, self.source, self.ts_exchange, self.ts_received, self.kind, self.fields]

    @classmethod
    def from_wire(cls, w: list) -> "Event":
        return cls(*w)


@dataclass(slots=True)
class Instrument:
    """instrument_id is stable and human readable, e.g.
    NSE:NIFTY (index), NSE:RELIANCE (stock), NSE:NIFTY:FUT:2026-12-29,
    NSE:NIFTY:2026-12-01:24500:CE, BINANCE:SPOT:BTCUSDT, BINANCE:PERP:BTCUSDT,
    BINANCE:OPT:BTC-261225-100000-C"""
    instrument_id: str
    source: str                     # nubra | binance | mock
    exchange: str                   # NSE | BSE | BINANCE
    kind: str                       # index | stock | future | option | spot | perp
    underlying: str                 # NIFTY, RELIANCE, BTC ...
    symbol: str                     # feed symbol (Nubra stock_name / Binance symbol)
    ref_id: int | None = None       # Nubra ref_id (differs between PROD and UAT!)
    expiry: date | None = None
    strike: float | None = None
    option_type: str | None = None  # CE | PE  (Binance C/P are mapped to CE/PE)
    lot_size: int = 1
    tick_size: float = 0.05
    prev_close: float | None = None
    depth_levels: int = 0           # 0 = no depth subscription
    meta: dict = field(default_factory=dict)

    @property
    def update_style(self) -> str:
        """How often the feed updates this instrument - shown in the UI, never called tick-by-tick
        for stocks/indices on Nubra."""
        if self.source == "nubra" and self.kind in ("index", "stock"):
            return "1s snapshot"
        return "tick"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["expiry"] = self.expiry.isoformat() if self.expiry else None
        d["update_style"] = self.update_style
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Instrument":
        d = dict(d)
        d.pop("update_style", None)
        if d.get("expiry"):
            d["expiry"] = date.fromisoformat(d["expiry"])
        return cls(**d)


def option_id(exchange: str, underlying: str, expiry: date, strike: float, opt: str) -> str:
    k = int(strike) if float(strike).is_integer() else strike
    return f"{exchange}:{underlying}:{expiry.isoformat()}:{k}:{opt}"


def future_id(exchange: str, underlying: str, expiry: date) -> str:
    return f"{exchange}:{underlying}:FUT:{expiry.isoformat()}"
