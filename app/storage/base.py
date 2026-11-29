"""Storage interface + event->row conversion shared by the ClickHouse and memory stores."""
from __future__ import annotations

from typing import Protocol

from ..models import Event

TICK_COLS = ("instrument_id", "env", "source", "kind", "ts", "ts_received", "ltp", "ltq", "volume", "oi",
             "bid", "ask", "bq", "aq", "iv", "delta", "gamma", "theta", "vega")
DEPTH_COLS = ("instrument_id", "env", "ts", "bid_px", "bid_qty", "bid_n", "ask_px", "ask_qty", "ask_n",
              "ltp", "volume")
ANCHOR_COLS = ("trade_date", "env", "instrument_id", "kind", "ts", "ltp", "oi", "volume", "bid", "ask",
               "iv", "delta", "gamma", "theta", "vega", "flags")
GAP_COLS = ("env", "source", "shard", "start", "end", "reason", "backfilled")
SR_EVENT_COLS = ("trade_date", "env", "symbol", "expiry", "side", "ts", "kind", "strike", "metric_used", "oi", "volume",
                 "pct_oi", "pct_vol", "state_code", "score", "lean", "up_strike", "up_pct", "down_strike", "down_pct",
                 "level", "price", "reason", "flags")
SR_SAMPLE_COLS = ("trade_date", "env", "symbol", "expiry", "side", "ts", "leader_strike", "leader_pct", "c1_strike",
                  "c1_pct", "c2_strike", "c2_pct", "c3_strike", "c3_pct", "price")
KIND_CODE = {"tick": 1, "snapshot": 2, "greeks": 3}
NUM = ("ltp", "ltq", "volume", "oi", "bid", "ask", "bq", "aq", "iv", "delta", "gamma", "theta", "vega")


def f0(v) -> float:
    return float(v) if v is not None and v == v else 0.0


def tick_row(e: Event) -> tuple:
    f = e.fields
    return (e.instrument_id, e.env, e.source, e.kind, e.ts_exchange, e.ts_received,
            *(f0(f.get(k)) for k in NUM))


def depth_row(e: Event) -> tuple:
    f = e.fields
    return (e.instrument_id, e.env, e.ts_exchange, f["bid_px"], f["bid_qty"], f["bid_n"], f["ask_px"],
            f["ask_qty"], f["ask_n"], f0(f.get("ltp")), f0(f.get("volume")))


def split(events: list[Event]) -> tuple[list[tuple], list[tuple]]:
    ticks, depth = [], []
    for e in events:
        (depth if e.kind == "depth" else ticks).append(depth_row(e) if e.kind == "depth" else tick_row(e))
    return ticks, depth


class Store(Protocol):
    name: str
    database: str

    async def init(self) -> None: ...
    async def insert_events(self, events: list[Event]) -> int: ...
    async def insert_anchors(self, rows: list[dict]) -> None: ...
    async def insert_gaps(self, rows: list[dict]) -> None: ...
    async def insert_backfill(self, rows: list[dict]) -> None: ...
    async def candles(self, env: str, iid: str, tf: str, frm: int, to: int, limit: int) -> list[dict]: ...
    async def series(self, env: str, ids: list[str], frm: int, to: int, res_s: int) -> dict: ...
    async def last_rows_before(self, env: str, before_ms: int, after_ms: int) -> dict[str, dict]: ...
    async def depth_history(self, env: str, iid: str, frm: int, to: int) -> list[dict]: ...
    async def anchors_for(self, env: str, trade_date: str) -> list[dict]: ...
    async def gaps(self, env: str, limit: int) -> list[dict]: ...
    async def recorded_dates(self, env: str, prefix: str) -> list[str]: ...
    async def count_day(self, env: str, day: str, source: str) -> int: ...
    async def mark_day(self, env: str, day: str, group: str, rows: int, complete: bool) -> None: ...
    async def recording_days(self, env: str, limit: int) -> list[dict]: ...
    async def stats(self, env: str) -> dict: ...
    async def insert_sr_events(self, rows: list[dict]) -> None: ...
    async def insert_sr_samples(self, rows: list[dict]) -> None: ...
    async def sr_events(self, env: str, symbol: str, expiry: str, trade_date: str) -> list[dict]: ...
    async def sr_samples(self, env: str, symbol: str, expiry: str, trade_date: str) -> list[dict]: ...
    async def close(self) -> None: ...
