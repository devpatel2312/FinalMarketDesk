"""Candle helpers: resample 1m bars to 3m/5m/15m.

Bars are aligned to epoch multiples of the timeframe; that also aligns India sessions (09:15 IST =
03:45 UTC is a multiple of 3, 5 and 15 minutes).
"""
from __future__ import annotations

from .models import Candle

TF_MINUTES = {"1m": 1, "3m": 3, "5m": 5, "15m": 15}


def bucket_start(ts_ms: int, tf: str) -> int:
    step = TF_MINUTES[tf] * 60_000
    return ts_ms - ts_ms % step


def resample(one_min: list[Candle], tf: str) -> list[Candle]:
    if tf == "1m":
        return list(one_min)
    out: list[Candle] = []
    for c in sorted(one_min, key=lambda c: c.ts_ms):
        b = bucket_start(c.ts_ms, tf)
        if out and out[-1].ts_ms == b:
            o = out[-1]
            o.high, o.low, o.close = max(o.high, c.high), min(o.low, c.low), c.close
            if c.volume is not None:
                o.volume = (o.volume or 0) + c.volume
        else:
            out.append(Candle(b, tf, c.open, c.high, c.low, c.close, c.volume))
    return out
