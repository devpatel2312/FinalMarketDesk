"""Full local order book for Binance (spot and USD-M futures), kept in sync from a REST snapshot plus the
diff-depth stream (<sym>@depth@100ms), following Binance's documented procedure:

  spot    GET /api/v3/depth?limit=5000   drop events with u <= lastUpdateId; the first applied event has
          U <= lastUpdateId + 1 <= u; after that every event's U == previous u + 1.
  futures GET /fapi/v1/depth?limit=1000  drop events with u < lastUpdateId; the first applied event has
          U <= lastUpdateId <= u; after that every event's pu == previous u.

Any gap means the book is out of sync -> `apply` returns "resync" and the caller fetches a new snapshot.
Events arriving before the snapshot are buffered. A quantity of 0 removes the price level. The book
holds every level Binance sends (the snapshot range plus every level the stream touches).
"""
from __future__ import annotations

BUFFER_MAX = 5000


class LocalBook:
    def __init__(self, futures: bool):
        self.futures = futures
        self.bids: dict[float, float] = {}
        self.asks: dict[float, float] = {}
        self.last_u: int | None = None        # update id of the last applied event (None = not synced)
        self.snapshot_id: int | None = None
        self.buffer: list[dict] = []
        self.synced = False
        self.resyncs = 0

    # ------------------------------------------------------------ sync
    def reset(self) -> None:
        self.bids.clear()
        self.asks.clear()
        self.last_u = self.snapshot_id = None
        self.synced = False
        self.resyncs += 1

    def set_snapshot(self, last_update_id: int, bids, asks) -> str:
        """Install a REST snapshot, then replay the buffered events. Returns "ok" or "resync"."""
        self.bids = {float(p): float(q) for p, q in bids if float(q) > 0}
        self.asks = {float(p): float(q) for p, q in asks if float(q) > 0}
        self.snapshot_id, self.last_u, self.synced = int(last_update_id), None, True
        pending, self.buffer = self.buffer, []
        for ev in pending:
            if self._apply(ev) == "resync":
                return "resync"
        return "ok"

    def apply(self, ev: dict) -> str:
        """One diff event. "buffered" (no snapshot yet), "skip" (older than the snapshot), "ok", or
        "resync" (a gap: the caller must reset and fetch a new snapshot)."""
        if not self.synced:
            if len(self.buffer) >= BUFFER_MAX:
                self.buffer = self.buffer[-BUFFER_MAX // 2:]
            self.buffer.append(ev)
            return "buffered"
        return self._apply(ev)

    def _apply(self, ev: dict) -> str:
        U, u = int(ev["U"]), int(ev["u"])
        sid = self.snapshot_id
        if self.last_u is None:                                  # first event after the snapshot
            if (u < sid) if self.futures else (u <= sid):
                return "skip"
            ok = (U <= sid <= u) if self.futures else (U <= sid + 1 <= u)
            if not ok:
                return "resync"
        else:
            if self.futures:
                if int(ev.get("pu", -1)) != self.last_u:
                    return "resync"
            elif U != self.last_u + 1:
                if u <= self.last_u:
                    return "skip"                                # duplicate / already applied
                return "resync"
        for side, levels in ((self.bids, ev.get("b") or []), (self.asks, ev.get("a") or [])):
            for p, q in levels:
                p, q = float(p), float(q)
                if q == 0:
                    side.pop(p, None)
                else:
                    side[p] = q
        self.last_u = u
        return "ok"

    # ------------------------------------------------------------ read
    def top(self, n: int = 0) -> tuple[list[tuple[float, float, int]], list[tuple[float, float, int]]]:
        """(bids best-first, asks best-first) as (price, qty, orders=0); n = 0 -> every level."""
        b = sorted(self.bids.items(), key=lambda x: -x[0])
        a = sorted(self.asks.items(), key=lambda x: x[0])
        if n:
            b, a = b[:n], a[:n]
        return [(p, q, 0) for p, q in b], [(p, q, 0) for p, q in a]

    def crossed(self) -> bool:
        return bool(self.bids and self.asks and max(self.bids) >= min(self.asks))
