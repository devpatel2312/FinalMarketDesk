"""Candle helpers: chart timeframes and resampling.

Intraday bars (1m .. 4h) are aligned to epoch multiples of the timeframe; that also aligns India sessions
(09:15 IST = 03:45 UTC is a multiple of 3, 5 and 15 minutes). Daily and longer bars follow the market's
calendar: day start in local time (IST for India, UTC for crypto), weeks start on Monday, months on the 1st.

The footprint engine runs only on the FOOTPRINT timeframes (settings orderflow.timeframes, 1m..15m);
longer chart timeframes are summed from 15m footprint candles (service.candles).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .models import Candle

# minutes per bar; "1mo" is calendar-based (the value is only a nominal length)
TF_MINUTES = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "2h": 120, "3h": 180, "4h": 240,
              "1d": 1440, "3d": 4320, "1w": 10080, "1mo": 43200}
CHART_TIMEFRAMES = list(TF_MINUTES)
DAILY = ("1d", "3d", "1w", "1mo")
_MONDAY_1970_01_05 = 4 * 86_400_000          # epoch day 0 was a Thursday


def is_daily(tf: str) -> bool:
    return tf in DAILY


def bucket_start(ts_ms: int, tf: str, offset_ms: int = 0) -> int:
    """Bar start for ts. offset_ms = local - UTC (IST 19_800_000), used for daily and longer bars."""
    if not is_daily(tf):
        step = TF_MINUTES[tf] * 60_000
        return ts_ms - ts_ms % step
    loc = ts_ms + offset_ms
    day = 86_400_000
    if tf == "1d":
        return loc - loc % day - offset_ms
    if tf == "3d":
        return loc - loc % (3 * day) - offset_ms
    if tf == "1w":
        return loc - (loc - _MONDAY_1970_01_05) % (7 * day) - offset_ms
    d = datetime.fromtimestamp(loc / 1000, timezone.utc)          # 1mo
    first = datetime(d.year, d.month, 1, tzinfo=timezone.utc)
    return int(first.timestamp() * 1000) - offset_ms


def next_bucket(start_ms: int, tf: str, offset_ms: int = 0) -> int:
    """Start of the bar after the one starting at start_ms."""
    if tf != "1mo":
        return start_ms + TF_MINUTES[tf] * 60_000
    d = datetime.fromtimestamp((start_ms + offset_ms) / 1000, timezone.utc) + timedelta(days=32)
    return int(datetime(d.year, d.month, 1, tzinfo=timezone.utc).timestamp() * 1000) - offset_ms


def resample(bars: list[Candle], tf: str, offset_ms: int = 0) -> list[Candle]:
    """Merge finer bars (any timeframe that divides tf) into tf bars."""
    if tf == "1m":
        return list(bars)
    out: list[Candle] = []
    for c in sorted(bars, key=lambda c: c.ts_ms):
        b = bucket_start(c.ts_ms, tf, offset_ms)
        if out and out[-1].ts_ms == b:
            o = out[-1]
            o.high, o.low, o.close = max(o.high, c.high), min(o.low, c.low), c.close
            if c.volume is not None:
                o.volume = (o.volume or 0) + c.volume
        else:
            out.append(Candle(b, tf, c.open, c.high, c.low, c.close, c.volume))
    return out
