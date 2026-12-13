"""Order-book helpers: change-only filtering, level trimming and depth-chart maths."""
from __future__ import annotations

Level = tuple[float, float, int]        # price, quantity, orders


def trim(levels, n: int) -> list[Level]:
    """The best n levels (n = 0: all of them) as (price, qty, orders)."""
    return [(float(p), float(q), int(o or 0)) for p, q, o in (levels[:n] if n else levels) if p]


class ChangeFilter:
    """Remembers the last stored book per instrument; `changed()` is True only when the
    trimmed book differs (LTP/volume moves alone do not create a new depth row)."""

    def __init__(self):
        self._last: dict[str, int] = {}

    def changed(self, iid: str, bids: list[Level], asks: list[Level]) -> bool:
        h = hash((tuple(bids), tuple(asks)))
        if self._last.get(iid) == h:
            return False
        self._last[iid] = h
        return True

    def reset(self, iid: str | None = None) -> None:
        if iid is None:
            self._last.clear()
        else:
            self._last.pop(iid, None)


def to_arrays(bids: list[Level], asks: list[Level]) -> dict:
    """Columnar form stored in ClickHouse (prices Array(Float32), quantities Array(Float64) - fractional sizes
    are fractional - and order counts Array(UInt16))."""
    return {"bid_px": [b[0] for b in bids], "bid_qty": [float(b[1]) for b in bids],
            "bid_n": [min(int(b[2]), 65535) for b in bids],
            "ask_px": [a[0] for a in asks], "ask_qty": [float(a[1]) for a in asks],
            "ask_n": [min(int(a[2]), 65535) for a in asks]}


def stats(bids: list[Level], asks: list[Level]) -> dict:
    """Spread, mid and imbalance % (bid qty share of total displayed qty, -100..100)."""
    bb = bids[0][0] if bids else None
    ba = asks[0][0] if asks else None
    bq = sum(b[1] for b in bids)
    aq = sum(a[1] for a in asks)
    spread = (ba - bb) if bb is not None and ba is not None else None
    mid = (ba + bb) / 2 if spread is not None else None
    return {"best_bid": bb, "best_ask": ba, "spread": spread, "mid": mid,
            "spread_bps": (spread / mid * 1e4) if mid else None,
            "bid_qty": bq, "ask_qty": aq,
            "imbalance_pct": ((bq - aq) / (bq + aq) * 100) if (bq + aq) else 0.0}


def cumulative(bids: list[Level], asks: list[Level]) -> dict:
    """Cumulative depth curves for the area chart: bids from best down, asks from best up."""
    cb, ca, run = [], [], 0.0
    for p, q, _ in sorted(bids, key=lambda x: -x[0]):
        run += q
        cb.append((p, run))
    run = 0.0
    for p, q, _ in sorted(asks, key=lambda x: x[0]):
        run += q
        ca.append((p, run))
    return {"bids": cb, "asks": ca}
