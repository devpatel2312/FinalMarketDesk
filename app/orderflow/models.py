"""Normalised, venue-independent data models for the order-flow pipeline.

Conventions (every source adapter converts to these):
  * prices, strikes: float, in the underlying's quote currency (INR rupees / USDT), never paise
  * quantities: float, in UNITS of the underlying (shares / contracts x unit). Nubra already sends
    units; Binance qty is multiplied by exchangeInfo `unit`. Never multiply by lot_size again.
  * timestamps: int epoch milliseconds, UTC
  * Instrument.key is globally unique: "<venue>:<native id>" (Nubra ref_id, Binance symbol)

Plain slotted dataclasses (not pydantic) because they are created per tick on the hot path.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

import numpy as np


class Venue(StrEnum):
    NUBRA = "nubra"
    BINANCE = "binance"


class OptType(StrEnum):
    CE = "CE"
    PE = "PE"


class Aggressor(StrEnum):
    BUY = "BUY"
    SELL = "SELL"
    UNKNOWN = "UNKNOWN"


class MarketState(StrEnum):
    LIVE = "LIVE"
    MARKET_CLOSED = "MARKET_CLOSED"
    STALE = "STALE"
    REPLAY = "REPLAY"


@dataclass(frozen=True, slots=True)
class Instrument:
    """One option contract."""
    key: str                  # "nubra:1885099" | "binance:BTC-261225-85000-C"
    venue: Venue
    exchange: str             # NSE | BSE | MCX | BINANCE
    underlying: str           # NIFTY | RELIANCE | CRUDEOIL | BTC
    symbol: str               # exchange trading symbol (Nubra stock_name / Binance symbol)
    expiry: date
    expiry_ts_ms: int         # expiry moment (close on expiry day), epoch ms UTC
    strike: float
    opt: OptType
    lot_size: float           # units per lot (display only - quantities are already units)
    unit: float = 1.0         # multiplier from feed qty to units (Nubra 1, Binance exchangeInfo.unit)
    tick_size: float = 0.0
    ref_id: int | None = None  # Nubra ref_id
    native: dict = field(default_factory=dict, compare=False, hash=False, repr=False)


@dataclass(slots=True)
class BookLevel:
    price: float
    qty: float                # units
    orders: int | None = None  # Nubra gives order count per level; Binance does not


@dataclass(slots=True)
class OptionQuote:
    """Book + last-trade state of one option at one moment."""
    key: str
    ts_ms: int
    bids: list[BookLevel] = field(default_factory=list)   # best first (descending price)
    asks: list[BookLevel] = field(default_factory=list)   # best first (ascending price)
    ltp: float | None = None
    ltq: float | None = None
    volume: float | None = None   # CUMULATIVE day volume in units (Nubra); None when the feed has none
    oi: float | None = None
    feed_iv: float | None = None      # venue's own IV/delta - for sanity checks only
    feed_delta: float | None = None
    source: str = "depth"         # depth | top (top of book only) | chain (no book)
    _arr: tuple | None = field(default=None, repr=False, compare=False)

    def arrays(self) -> tuple:
        """(prices, qtys, orders) float arrays: all bids then all asks, plus (n_bids, n_asks).
        Memoised: a quote is not mutated after creation, so each book is converted once, not on
        every recompute (order counts NaN when the venue has none)."""
        if self._arr is None:
            lv = self.bids + self.asks
            n = len(lv)
            self._arr = (np.fromiter((l.price for l in lv), float, n), np.fromiter((l.qty for l in lv), float, n),
                         np.fromiter((np.nan if l.orders is None else l.orders for l in lv), float, n),
                         len(self.bids), len(self.asks))
        return self._arr

    @property
    def best_bid(self) -> BookLevel | None:
        return self.bids[0] if self.bids else None

    @property
    def best_ask(self) -> BookLevel | None:
        return self.asks[0] if self.asks else None

    @property
    def mid(self) -> float | None:
        b, a = self.best_bid, self.best_ask
        if b is None or a is None or b.price <= 0 or a.price <= 0 or a.price < b.price:
            return None
        return (b.price + a.price) / 2


@dataclass(slots=True)
class TradeTick:
    """An executed trade (Binance) or an inferred execution from a cumulative-volume rise (Nubra)."""
    key: str
    ts_ms: int
    price: float
    qty: float                         # units
    aggressor: Aggressor | None = None  # set when the exchange reports it (Binance); else classified later
    trade_id: int | None = None
    inferred: bool = False             # True = from volume delta, may merge several trades


@dataclass(slots=True)
class UnderlyingTick:
    venue: Venue
    underlying: str
    ts_ms: int
    price: float
    kind: str = "index"                # index | spot | future | chain_cp


@dataclass(slots=True)
class ChainSnapshot:
    """All options of one underlying + expiry at one moment."""
    venue: Venue
    underlying: str
    exchange: str
    expiry: date
    ts_ms: int
    underlying_price: float | None
    atm: float | None
    all_expiries: list[date]
    instruments: dict[str, Instrument] = field(default_factory=dict)
    quotes: dict[str, OptionQuote] = field(default_factory=dict)

    def with_ltp(self) -> list[Instrument]:
        """Options in the strike universe: LTP available and > 0."""
        return [i for k, i in self.instruments.items() if (q := self.quotes.get(k)) and q.ltp and q.ltp > 0]


@dataclass(slots=True)
class Candle:
    ts_ms: int                 # bar open time, epoch ms UTC
    tf: str                    # 1m | 3m | 5m | 15m
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None


@dataclass(slots=True)
class SelectionEvent:
    """Expiry selection change (recorded so a replay uses the same expiries as the live session)."""
    underlying: str
    ts_ms: int
    expiries: list[date]
