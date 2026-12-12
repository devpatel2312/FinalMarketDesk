"""Instrument store: underlyings by segment, expiries, strike steps, lot sizes, nearest/monthly expiry.

Everything comes from the venue's instrument master (Nubra refdata / Binance exchangeInfo); nothing
about lots, strikes or expiry dates is hardcoded.
"""
from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Iterable

from .models import Instrument, OptType, Venue


class Segment(StrEnum):
    INDEX = "INDEX"
    STOCK = "STOCK"
    COMMODITY = "COMMODITY"
    CRYPTO = "CRYPTO"
    METAL = "METAL"


_NUBRA_SEGMENT = {"INDEX_FO": Segment.INDEX, "STOCK_FO": Segment.STOCK,
                  "COM_FO": Segment.COMMODITY, "COM_INDEX_FO": Segment.COMMODITY}
_METALS = {"XAU", "XAG"}


def segment_of(inst: Instrument) -> Segment:
    if inst.venue is Venue.BINANCE:
        return Segment.METAL if inst.underlying in _METALS else Segment.CRYPTO
    return _NUBRA_SEGMENT.get(str(inst.native.get("asset_type", "")).upper(), Segment.STOCK)


def last_friday(year: int, month: int) -> date:
    last = calendar.monthrange(year, month)[1]
    d = date(year, month, last)
    return d.fromordinal(d.toordinal() - (d.weekday() - 4) % 7)


@dataclass
class UnderlyingInfo:
    name: str
    venue: Venue
    exchange: str
    segment: Segment
    lot_size: float
    expiries: list[date] = field(default_factory=list)


class InstrumentStore:
    """All option instruments of one venue, indexed for the order-flow pipeline."""

    def __init__(self, venue: Venue, preferred_exchange: str = "NSE"):
        self.venue = venue
        self.preferred_exchange = preferred_exchange
        self.by_key: dict[str, Instrument] = {}
        self._by_und: dict[str, dict[date, list[Instrument]]] = defaultdict(lambda: defaultdict(list))
        self._info: dict[str, UnderlyingInfo] = {}

    # ------------------------------------------------------------------------------------- loading
    def load(self, instruments: Iterable[Instrument]) -> "InstrumentStore":
        """Replace the contents. Names listed on several exchanges (stock options on NSE and BSE)
        keep only `preferred_exchange`."""
        insts = list(instruments)
        exchanges: dict[str, set[str]] = defaultdict(set)
        for i in insts:
            exchanges[i.underlying].add(i.exchange)
        self.by_key.clear()
        self._by_und.clear()
        self._info.clear()
        for i in insts:
            exs = exchanges[i.underlying]
            if len(exs) > 1 and i.exchange != (self.preferred_exchange if self.preferred_exchange in exs else min(exs)):
                continue
            self.by_key[i.key] = i
            self._by_und[i.underlying][i.expiry].append(i)
        for und, by_exp in self._by_und.items():
            first = next(iter(next(iter(by_exp.values()))))
            for lst in by_exp.values():
                lst.sort(key=lambda x: (x.strike, x.opt))
            self._info[und] = UnderlyingInfo(und, self.venue, first.exchange, segment_of(first), first.lot_size,
                                             sorted(by_exp))
        return self

    # ------------------------------------------------------------------------------------- queries
    def underlyings(self, segment: Segment | None = None) -> list[str]:
        return sorted(u for u, i in self._info.items() if segment is None or i.segment is segment)

    def info(self, underlying: str) -> UnderlyingInfo:
        return self._info[underlying.upper()]

    def __contains__(self, underlying: str) -> bool:
        return underlying.upper() in self._info

    def expiries(self, underlying: str, now_ms: int | None = None) -> list[date]:
        """Expiries not yet expired at `now_ms` (all when now_ms is None), ascending."""
        by = self._by_und.get(underlying.upper(), {})
        if now_ms is None:
            return sorted(by)
        return sorted(e for e, lst in by.items() if lst[0].expiry_ts_ms > now_ms)

    def options(self, underlying: str, expiry: date) -> list[Instrument]:
        return list(self._by_und.get(underlying.upper(), {}).get(expiry, []))

    def find(self, underlying: str, expiry: date, strike: float, opt: OptType) -> Instrument | None:
        for i in self._by_und.get(underlying.upper(), {}).get(expiry, []):
            if abs(i.strike - strike) < 1e-9 and i.opt is opt:
                return i
        return None

    def strikes(self, underlying: str, expiry: date) -> list[float]:
        return sorted({i.strike for i in self.options(underlying, expiry)})

    def strike_step(self, underlying: str, expiry: date, around: float | None = None) -> float | None:
        """Smallest strike gap; with `around`, the gap at the strikes nearest that price
        (steps widen far from ATM, so the local step is what re-centring needs)."""
        ks = self.strikes(underlying, expiry)
        if len(ks) < 2:
            return None
        gaps = [b - a for a, b in zip(ks, ks[1:]) if b > a]
        if around is None:
            return min(gaps)
        i = min(range(len(ks)), key=lambda j: abs(ks[j] - around))
        near = [g for j, g in enumerate(gaps) if abs(j - i) <= 2]
        return min(near or gaps)

    def nearest_expiry(self, underlying: str, now_ms: int) -> date | None:
        ex = self.expiries(underlying, now_ms)
        return ex[0] if ex else None

    def monthly_expiry(self, underlying: str, now_ms: int) -> date | None:
        """Current monthly expiry: India = the first remaining expiry that is the last listed expiry of
        its calendar month; Binance = the first remaining expiry falling on its month's last Friday."""
        ex = self.expiries(underlying, now_ms)
        if not ex:
            return None
        if self.venue is Venue.BINANCE:
            for e in ex:
                if e == last_friday(e.year, e.month):
                    return e
            return None
        allx = self.expiries(underlying)
        for e in ex:
            if not any(o > e and (o.year, o.month) == (e.year, e.month) for o in allx):
                return e
        return None
