"""Candle timeframes and Python aggregation (live updates, memory store, tests).

ClickHouse computes the same candles with materialized views (storage/schema.py); this module
is the reference implementation the tests compare against.

Volume: feeds carry cumulative day volume; a candle's volume is the increase of cumulative
volume over the bucket (last cum. volume - last cum. volume of the previous bucket).
1d candles start at 00:00 IST for India and 00:00 UTC for crypto.
"""
from __future__ import annotations

TIMEFRAMES: dict[str, int] = {"1s": 1, "5s": 5, "15s": 15, "30s": 30, "1m": 60, "3m": 180, "5m": 300,
                              "15m": 900, "30m": 1800, "1h": 3600, "1d": 86400}
IST_OFFSET_MS = 19_800_000
MAX_CANDLES = 5000


def tz_offset_ms(source: str) -> int:
    return 0 if source == "binance" else IST_OFFSET_MS


def bucket_start(ts_ms: int, tf: str, offset_ms: int = IST_OFFSET_MS) -> int:
    step = TIMEFRAMES[tf] * 1000
    if TIMEFRAMES[tf] < 86400:
        return ts_ms - ts_ms % step
    return (ts_ms + offset_ms) - (ts_ms + offset_ms) % step - offset_ms


class CandleBuilder:
    """Incrementally builds candles for one instrument/timeframe from merged ticks."""
    __slots__ = ("tf", "offset", "cur", "prev_vol_close", "done")

    def __init__(self, tf: str, offset_ms: int = IST_OFFSET_MS):
        self.tf, self.offset = tf, offset_ms
        self.cur: dict | None = None
        self.prev_vol_close: float | None = None
        self.done: list[dict] = []

    def update(self, ts: int, ltp: float | None, volume: float | None = None, oi: float | None = None) -> dict | None:
        if not ltp:
            return self.cur
        b = bucket_start(ts, self.tf, self.offset)
        c = self.cur
        if c is None or b > c["t"]:
            if c is not None:
                self.prev_vol_close = c["_vc"]
                self.done.append(c)
                if len(self.done) > MAX_CANDLES:
                    del self.done[: len(self.done) - MAX_CANDLES]
            base = self.prev_vol_close if self.prev_vol_close is not None else (volume or 0)
            c = self.cur = {"t": b, "o": ltp, "h": ltp, "l": ltp, "c": ltp, "v": 0.0, "oi": oi,
                            "_vc": volume if volume is not None else base, "_vb": base}
        elif b < c["t"]:
            return c  # late tick for a closed bucket: ignored live, the DB view gets it
        c["h"] = max(c["h"], ltp)
        c["l"] = min(c["l"], ltp)
        c["c"] = ltp
        if volume is not None:
            c["_vc"] = max(c["_vc"], volume)
            c["v"] = max(0.0, c["_vc"] - c["_vb"])
        if oi is not None:
            c["oi"] = oi
        return c


def public(c: dict) -> dict:
    return {k: v for k, v in c.items() if not k.startswith("_")}


def aggregate(rows: list[dict], tf: str, offset_ms: int = IST_OFFSET_MS) -> list[dict]:
    """rows: dicts with ts, ltp, volume, oi sorted by ts."""
    b = CandleBuilder(tf, offset_ms)
    for r in rows:
        b.update(r["ts"], r.get("ltp"), r.get("volume"), r.get("oi"))
    out = b.done + ([b.cur] if b.cur else [])
    return [public(c) for c in out]


def columnar(candles: list[dict], backfilled: set[int] | None = None) -> dict:
    keys = ("t", "o", "h", "l", "c", "v", "oi")
    out = {k: [c.get(k) for c in candles] for k in keys}
    out["bf"] = [1 if backfilled and c["t"] in backfilled else 0 for c in candles]
    return out


def merge_tick(candles: list[dict], ts: int, ltp: float, tf: str, offset_ms: int = IST_OFFSET_MS,
               volume_delta: float = 0.0) -> list[dict]:
    """Merge one live tick into a candle list (same rule as the frontend chart)."""
    b = bucket_start(ts, tf, offset_ms)
    if candles and candles[-1]["t"] == b:
        c = candles[-1]
        c["h"], c["l"], c["c"] = max(c["h"], ltp), min(c["l"], ltp), ltp
        c["v"] = (c.get("v") or 0) + volume_delta
    elif not candles or b > candles[-1]["t"]:
        candles.append({"t": b, "o": ltp, "h": ltp, "l": ltp, "c": ltp, "v": volume_delta})
    return candles
