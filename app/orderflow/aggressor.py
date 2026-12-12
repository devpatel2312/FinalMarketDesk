"""Aggressor classification and the CE/PE x buy/sell -> index direction table (docs/SPEC.md, Prompt 9 §2).

Order, using the option's OWN previous book (index direction is only a tie-breaker):
    price >= previous best ask                 -> BUY   resolution "ask"    (ASK TRADED)
    price <= previous best bid                 -> SELL  resolution "bid"    (BID TRADED)
    strictly inside the spread, off the mid    -> nearer side, resolution "near"
    exactly at the mid / no usable book        -> tick rule on the option's LTP, resolution "tick"
    still unknown (zero tick / no history)     -> index direction, resolution "index":
                                                  index up -> BUY for CE / SELL for PE; index down -> opposite
    still unknown                              -> UNKNOWN, resolution "split" (split 50/50, flagged)

Index direction (as seen by the index):
    CE bought (ASK traded) -> BULLISH   PE sold   (BID traded) -> BULLISH   (consumed resistance)
    CE sold   (BID traded) -> BEARISH   PE bought (ASK traded) -> BEARISH   (consumed support)
"""
from __future__ import annotations

from enum import IntEnum

from .models import Aggressor, OptType

RESOLUTIONS = ("ask", "bid", "near", "tick", "index", "split")


class Direction(IntEnum):
    BEARISH = -1
    UNKNOWN = 0
    BULLISH = 1


def classify(price: float, prev_bid: float | None, prev_ask: float | None, last_price: float | None = None,
             index_move: float | None = None, opt: OptType | None = None) -> tuple[Aggressor, str]:
    """Return (aggressor, resolution) - resolution is one of RESOLUTIONS."""
    if prev_ask is not None and prev_ask > 0 and price >= prev_ask:
        return Aggressor.BUY, "ask"
    if prev_bid is not None and prev_bid > 0 and price <= prev_bid:
        return Aggressor.SELL, "bid"
    if prev_bid and prev_ask and prev_ask > prev_bid:
        mid = 0.5 * (prev_bid + prev_ask)
        if price > mid:
            return Aggressor.BUY, "near"
        if price < mid:
            return Aggressor.SELL, "near"
    if last_price is not None and price != last_price:
        return (Aggressor.BUY if price > last_price else Aggressor.SELL), "tick"
    if index_move and opt is not None:
        up = index_move > 0
        buy = up if opt is OptType.CE else not up             # index up: CE bought / PE sold
        return (Aggressor.BUY if buy else Aggressor.SELL), "index"
    return Aggressor.UNKNOWN, "split"


def index_direction(opt: OptType, aggressor: Aggressor) -> Direction:
    """CE BUY / PE SELL -> BULLISH; CE SELL / PE BUY -> BEARISH."""
    if aggressor is Aggressor.UNKNOWN:
        return Direction.UNKNOWN
    bullish = (opt is OptType.CE) == (aggressor is Aggressor.BUY)
    return Direction.BULLISH if bullish else Direction.BEARISH


def agrees_with_index(direction: Direction, index_move: float | None) -> bool | None:
    """Confirmation: did a bullish trade come with an index up-move (bearish with a down-move)?
    None when the index did not move between the two ticks or the direction is unknown."""
    if not index_move or direction is Direction.UNKNOWN:
        return None
    return (index_move > 0) == (direction is Direction.BULLISH)
