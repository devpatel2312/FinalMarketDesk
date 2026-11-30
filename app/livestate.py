"""Latest merged state per instrument, fed by every feed event.

on_event() merges partial updates (depth, greeks, snapshots) into one row per instrument and
returns the rows to record:
  * a tick/snapshot/greeks row carrying the merged state (so the last stored row of a day is
    always complete - anchors rely on this), and
  * a depth row only when the trimmed book actually changed.
"""
from __future__ import annotations

from .candles import CandleBuilder, public, tz_offset_ms
from .depth import ChangeFilter, to_arrays, trim
from .models import Event

MERGE_KEYS = ("ltp", "ltq", "volume", "oi", "bid", "ask", "bq", "aq", "iv", "delta", "gamma", "theta", "vega",
              "prev_close", "prev_oi")    # the core fields; every other numeric field a feed sends is merged too


def _is_num(v) -> bool:
    t = type(v)          # hot path (every feed event): exact type check, bool excluded
    return t is float or t is int or (t is not bool and isinstance(v, (int, float)))


class LiveState:
    def __init__(self, master, anchors, depth_levels_of=None, depth_policy=None):
        """depth_policy(iid) -> (live_levels, record_levels, record_every_ms); 0 levels = every level.
        Binance books are kept whole for the live view, recorded as the top N at most every X ms."""
        self.master = master
        self.anchors = anchors
        self.state: dict[str, dict] = {}
        self.book: dict[str, dict] = {}
        self.depth_filter = ChangeFilter()
        self.dirty_tick: set[str] = set()
        self.dirty_depth: set[str] = set()
        self.builders: dict[tuple[str, str], CandleBuilder] = {}
        self.dirty_candle: set[tuple[str, str]] = set()
        self.last_event_ms: dict[str, int] = {}     # per source
        self.counts: dict[str, int] = {}
        self._levels_of = depth_levels_of
        self._policy = depth_policy
        self._last_rec: dict[str, int] = {}

    def policy(self, iid: str) -> tuple[int, int, int]:
        if self._policy is not None:
            return self._policy(iid)
        n = self.levels(iid) or 20
        return n, n, 0

    def levels(self, iid: str) -> int:
        inst = self.master.get(iid)
        if inst is not None and inst.depth_levels:
            return inst.depth_levels
        return self._levels_of(iid) if self._levels_of else 20

    def on_event(self, ev: Event) -> list[Event]:
        iid, f = ev.instrument_id, ev.fields
        self.last_event_ms[ev.source] = ev.ts_received
        self.counts[ev.source] = self.counts.get(ev.source, 0) + 1
        st = self.state.get(iid)
        if st is None:
            st = self.state[iid] = {"ts": ev.ts_exchange}
        out: list[Event] = []
        prev_ltp, prev_vol = st.get("ltp"), st.get("volume")

        if ev.kind == "depth":
            live_n, rec_n, rec_every = self.policy(iid)
            bids, asks = trim(f.get("bids") or [], live_n), trim(f.get("asks") or [], live_n)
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
            for k, v in f.items():          # ltp / ltq / volume and any other numeric field of the book message
                if k not in ("bids", "asks", "ts") and _is_num(v):
                    st[k] = v
            st["ts"] = ev.ts_exchange
            self.book[iid] = {"ts": ev.ts_exchange, "bids": bids, "asks": asks, "ltp": st.get("ltp")}
            self.dirty_depth.add(iid)
            rb, ra = (bids[:rec_n], asks[:rec_n]) if rec_n else (bids, asks)
            due = not rec_every or ev.ts_exchange - self._last_rec.get(iid, 0) >= rec_every
            if due and self.depth_filter.changed(iid, rb, ra):
                self._last_rec[iid] = ev.ts_exchange
                out.append(Event(iid, ev.env, ev.source, ev.ts_exchange, ev.ts_received, "depth",
                                 {**to_arrays(rb, ra), "ltp": st.get("ltp"), "volume": st.get("volume")}))
            if st.get("ltp") != prev_ltp or st.get("volume") != prev_vol:
                out.append(Event(iid, ev.env, ev.source, ev.ts_exchange, ev.ts_received, "tick", dict(st)))
        else:
            for k, v in f.items():
                if k != "ts" and _is_num(v):
                    st[k] = v
            st["ts"] = ev.ts_exchange
            out.append(Event(iid, ev.env, ev.source, ev.ts_exchange, ev.ts_received, ev.kind, dict(st)))

        self.dirty_tick.add(iid)
        if self.anchors is not None:
            self.anchors.on_update(iid, ev.ts_exchange, st, ev.source)
        if st.get("ltp") and ev.kind != "greeks":
            for (bid, tf), b in self.builders.items():
                if bid == iid:
                    b.update(ev.ts_exchange, st["ltp"], st.get("volume"), st.get("oi"))
                    self.dirty_candle.add((bid, tf))
        return out

    # ------------------------------------------------------------ candle subscriptions
    def watch_candles(self, iid: str, tf: str) -> None:
        key = (iid, tf)
        if key not in self.builders:
            src = "binance" if iid.startswith("BINANCE:") else "nubra"
            self.builders[key] = CandleBuilder(tf, tz_offset_ms(src))

    def unwatch_candles(self, keys: set[tuple[str, str]]) -> None:
        for k in list(self.builders):
            if k not in keys:
                self.builders.pop(k, None)

    def candle(self, iid: str, tf: str) -> dict | None:
        b = self.builders.get((iid, tf))
        return public(b.cur) if b and b.cur else None

    def snapshot(self, iid: str) -> dict | None:
        return self.state.get(iid)

    def depth_snapshot(self, iid: str) -> dict | None:
        return self.book.get(iid)
