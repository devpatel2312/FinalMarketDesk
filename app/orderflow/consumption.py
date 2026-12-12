"""Consumed vs cancelled liquidity between two consecutive books of one option (docs/SPEC.md).

A level that shrinks is CONSUMED only up to the quantity that actually traded on that side in between
(executed volume - never depth shrinkage alone); the rest is CANCELLED. A BUY aggressor consumes the ask
side from the best price outward, a SELL aggressor the bid side; every reduction on the other side, and
every reduction when nothing traded, is a cancel. Order counts (Nubra) that drop on consumed levels
become "consumed orders" in proportion to the consumed share of that level's reduction.

Levels that merely fall out of the visible window (the book has `max_levels` levels and a better price
arrived) are not reductions: only prices inside the new book's range are compared.
"""
from __future__ import annotations

from dataclasses import dataclass

from .models import Aggressor, BookLevel, OptionQuote


@dataclass(slots=True)
class LevelChange:
    price: float
    is_ask: bool
    reduced: float            # units
    consumed: float           # units attributed to trades
    cancelled: float          # units removed without a trade
    orders_consumed: float    # NaN-free count (0 when the venue has no order counts)


def _side_changes(prev: list[BookLevel], new: list[BookLevel], is_ask: bool, executed: float,
                  max_levels: int) -> list[LevelChange]:
    if not prev:
        return []
    new_map = {l.price: l for l in new}
    full = len(new) >= max_levels
    worst = new[-1].price if new else None
    out: list[LevelChange] = []
    left = max(0.0, executed)
    for l in prev:                                      # best price first
        if full and worst is not None and ((l.price > worst) if is_ask else (l.price < worst)):
            continue                                    # pushed out of the window, not removed
        n = new_map.get(l.price)
        nq = n.qty if n else 0.0
        red = l.qty - nq
        if red <= 0:
            continue
        cons = min(red, left)
        left -= cons
        od = 0.0
        if l.orders is not None:
            no = n.orders if (n is not None and n.orders is not None) else 0
            od = max(0, l.orders - no) * (cons / red)
        out.append(LevelChange(l.price, is_ask, red, cons, red - cons, od))
    return out


def book_changes(prev: OptionQuote | None, new: OptionQuote, executed: dict[Aggressor, float],
                 max_levels: int = 20) -> list[LevelChange]:
    """Changes between two books of one option.

    `executed` = traded units since `prev` by aggressor side (BUY eats asks, SELL eats bids; UNKNOWN
    is split evenly between both sides)."""
    if prev is None:
        return []
    unk = executed.get(Aggressor.UNKNOWN, 0.0) / 2
    buy = executed.get(Aggressor.BUY, 0.0) + unk
    sell = executed.get(Aggressor.SELL, 0.0) + unk
    return (_side_changes(prev.asks, new.asks, True, buy, max_levels)
            + _side_changes(prev.bids, new.bids, False, sell, max_levels))
