"""The MarketDataSource interface. Implemented by NubraSource, BinanceSource (Prompt 3) and
ReplaySource (Prompt 6). There is deliberately no mock or simulated source (docs/SPEC.md "NO MOCK DATA").

A source owns its connections and turns venue messages into normalised events. The pipeline
(pricing -> order flow -> recorder -> API) consumes `events()` and never talks to a venue directly,
so live and replay data go through exactly the same code.
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from datetime import date
from typing import AsyncIterator, Union

from ..expiry_selector import ExpiryStats
from ..instruments import InstrumentStore
from ..models import Candle, ChainSnapshot, Instrument, MarketState, OptionQuote, TradeTick, UnderlyingTick, Venue

SourceEvent = Union[OptionQuote, TradeTick, UnderlyingTick, ChainSnapshot]


@dataclass(slots=True)
class SourceStatus:
    venue: Venue
    state: MarketState
    connected: bool
    snapshot_ts_ms: int | None = None      # when state is MARKET_CLOSED: time of the last-session data
    last_msg_ms: int | None = None
    subscriptions: int = 0
    errors: list[str] = field(default_factory=list)


class MarketDataSource(abc.ABC):
    """Async source of normalised market events for one venue."""

    venue: Venue
    market: str            # "india" | "crypto" (selects events and pricing settings)
    store: InstrumentStore

    def bounds(self, underlying: str, now_ms: int) -> tuple[date | None, date | None]:
        """(nearest, current monthly) expiry from the instrument master."""
        return self.store.nearest_expiry(underlying, now_ms), self.store.monthly_expiry(underlying, now_ms)

    @abc.abstractmethod
    async def expiry_stats(self, underlying: str) -> dict[date, ExpiryStats]:
        """Volume / OI / |dOI| per non-expired expiry (last session's when the market is closed)."""

    @abc.abstractmethod
    def market_state(self, underlying: str) -> MarketState:
        """LIVE / MARKET_CLOSED / STALE for the underlying's exchange right now."""

    @abc.abstractmethod
    async def start(self) -> None:
        """Connect / log in and load the instrument master. Must not block the event loop."""

    @abc.abstractmethod
    async def stop(self) -> None:
        """Close every connection; idempotent."""

    @abc.abstractmethod
    async def underlyings(self) -> list[str]:
        """Every underlying with listed options on this venue."""

    @abc.abstractmethod
    async def instruments(self, underlying: str) -> dict[str, Instrument]:
        """Option instruments of an underlying (all expiries), keyed by Instrument.key."""

    @abc.abstractmethod
    async def chain(self, underlying: str, expiry: date) -> ChainSnapshot:
        """One expiry's chain now (REST). Includes LTP/OI/volume; book filled only if the venue has it."""

    @abc.abstractmethod
    async def watch(self, underlying: str, expiries: list[date]) -> None:
        """Make sure live data for these expiries flows into events(); replaces the previous set
        for this underlying (re-centring and expiry changes call this again)."""

    @abc.abstractmethod
    async def unwatch(self, underlying: str) -> None:
        """Stop live data for an underlying (chart closed and not in `always_on`)."""

    @abc.abstractmethod
    async def candles(self, underlying: str, tf: str, start_ms: int, end_ms: int) -> list[Candle]:
        """Historical OHLC of the underlying for the chart background."""

    @abc.abstractmethod
    def events(self) -> AsyncIterator[SourceEvent]:
        """Normalised events in arrival order. Never ends while the source runs."""

    @abc.abstractmethod
    def status(self) -> SourceStatus:
        """Connection + market state (LIVE / MARKET_CLOSED with snapshot time / STALE)."""
