"""Latest merged state per instrument, fed by every feed event (live view only; nothing is stored).

on_event() merges partial updates (depth, greeks, snapshots) into one dict per instrument. Depth events
also keep the order book for the depth ladder and set top-of-book fields (bid/ask, quantities, orders).
"""
from __future__ import annotations

from .models import Event

DEPTH_LEVELS = 20


def _is_num(v) -> bool:
    t = type(v)          # hot path (every feed event): exact type check, bool excluded
    return t is float or t is int or (t is not bool and isinstance(v, (int, float)))


def trim(levels: list, n: int) -> list:
    """Best n levels (0 = all)."""
    return list(levels) if not n else list(levels[:n])


class LiveState:
    def __init__(self, master, depth_levels: int = DEPTH_LEVELS):
        self.master = master
        self.depth_levels = depth_levels
        self.state: dict[str, dict] = {}
        self.book: dict[str, dict] = {}
        self.dirty_depth: set[str] = set()
        self.counts: dict[str, int] = {}

    def levels(self, iid: str) -> int:
        inst = self.master.get(iid)
        return (inst.depth_levels if inst is not None and inst.depth_levels else 0) or self.depth_levels

    def on_event(self, ev: Event) -> None:
        iid, f = ev.instrument_id, ev.fields
        self.counts[ev.source] = self.counts.get(ev.source, 0) + 1
        st = self.state.setdefault(iid, {"ts": ev.ts_exchange})
        if ev.kind == "depth":
            n = self.levels(iid)
            bids, asks = trim(f.get("bids") or [], n), trim(f.get("asks") or [], n)
            if bids:
                st["bid"], st["bq"] = bids[0][0], bids[0][1]
                if len(bids[0]) > 2 and bids[0][2]:
                    st["bid_orders"] = bids[0][2]
                st["total_bid_qty"] = sum(b[1] or 0 for b in bids)
            if asks:
                st["ask"], st["aq"] = asks[0][0], asks[0][1]
                if len(asks[0]) > 2 and asks[0][2]:
                    st["ask_orders"] = asks[0][2]
                st["total_ask_qty"] = sum(a[1] or 0 for a in asks)
            self.book[iid] = {"ts": ev.ts_exchange, "bids": bids, "asks": asks}
            self.dirty_depth.add(iid)
        for k, v in f.items():          # ltp / volume / oi / greeks and any other numeric field
            if k not in ("bids", "asks", "ts") and _is_num(v):
                st[k] = v
        if ev.kind == "greeks" and f.get("ltp") and _is_num(f.get("chg_feed")) and f["chg_feed"] > -100:
            # an option's change comes in % together with its LTP: that pair gives the previous close exactly
            st["prev_close"] = round(f["ltp"] / (1 + f["chg_feed"] / 100), 2)
        st["ts"] = ev.ts_exchange
        if iid in self.book:
            self.book[iid]["ltp"] = st.get("ltp")

    def snapshot(self, iid: str) -> dict | None:
        return self.state.get(iid)

    def depth_snapshot(self, iid: str) -> dict | None:
        return self.book.get(iid)
