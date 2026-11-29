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
              "prev_close", "prev_oi")


class LiveState:
    def __init__(self, master, anchors, depth_levels_of=None):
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
            n = self.levels(iid) or 20
            bids, asks = trim(f.get("bids") or [], n), trim(f.get("asks") or [], n)
            if bids:
                st["bid"], st["bq"] = bids[0][0], bids[0][1]
            if asks:
                st["ask"], st["aq"] = asks[0][0], asks[0][1]
            for k in ("ltp", "ltq", "volume"):
                if f.get(k) is not None:
                    st[k] = f[k]
            st["ts"] = ev.ts_exchange
            self.book[iid] = {"ts": ev.ts_exchange, "bids": bids, "asks": asks, "ltp": st.get("ltp")}
            if self.depth_filter.changed(iid, bids, asks):
                self.dirty_depth.add(iid)
                out.append(Event(iid, ev.env, ev.source, ev.ts_exchange, ev.ts_received, "depth",
                                 {**to_arrays(bids, asks), "ltp": st.get("ltp"), "volume": st.get("volume")}))
            if st.get("ltp") != prev_ltp or st.get("volume") != prev_vol:
                out.append(Event(iid, ev.env, ev.source, ev.ts_exchange, ev.ts_received, "tick", dict(st)))
        else:
            for k in MERGE_KEYS:
                v = f.get(k)
                if v is not None:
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
