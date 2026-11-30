"""Compare chart backend (TASK 6): buckets, resampling, native-interval choice, volume differencing,
continuous-future stitching without a jump at the roll, LRU cache, unsupported ranges, API (USE_MOCK)."""
import asyncio
import time
import types
from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.compare import (BINANCE_TF, LRU, NUBRA_TF, CompareService, Unsupported, base_tf, bucket, expiry_close_ms,
                         resample, stitch, volume_from_cumulative)
from app.candles import IST_OFFSET_MS
from app.models import Instrument


def ms(y, mo, d, h=0, mi=0):
    return int(datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp() * 1000)


def test_buckets_ist_and_weeks_start_monday():
    t = ms(2026, 11, 30, 4, 7)                                 # 09:37 IST
    assert bucket(t, "5m", IST_OFFSET_MS) == ms(2026, 11, 30, 4, 5)
    d = bucket(t, "1d", IST_OFFSET_MS)                         # IST midnight = 18:30 UTC the day before
    assert d == ms(2026, 11, 29, 18, 30)
    w = bucket(ms(2026, 12, 3, 10), "1w", 0)                   # Thursday 3 Dec 2026 -> Monday 30 Nov
    assert datetime.fromtimestamp(w / 1000, timezone.utc).weekday() == 0 and w == ms(2026, 11, 30)


def test_resample_2m_from_1m():
    rows = [{"t": ms(2026, 1, 1, 0, m), "o": 10 + m, "h": 20 + m, "l": 5 + m, "c": 11 + m, "v": 1} for m in range(4)]
    out = resample(rows, "2m", 0)
    assert out == [{"t": ms(2026, 1, 1, 0, 0), "o": 10, "h": 21, "l": 5, "c": 12, "v": 2},
                   {"t": ms(2026, 1, 1, 0, 2), "o": 12, "h": 23, "l": 7, "c": 14, "v": 2}]


def test_base_tf_uses_native_or_divisor():
    assert base_tf("2m", NUBRA_TF) == "2m"
    assert base_tf("2m", BINANCE_TF) == "1m"                    # Binance has no 2m klines
    assert base_tf("1w", BINANCE_TF) == "1w"


def test_volume_from_cumulative_resets_each_day():
    assert volume_from_cumulative([100, 150, 150, 400, 30, 90, None]) == [100, 50, 0, 250, 30, 60, 0.0]


def test_stitch_back_adjusts_at_roll_no_spike():
    e1, e2 = ms(2026, 11, 24, 10), ms(2026, 12, 29, 10)
    old = [{"t": ms(2026, 11, 23 + i // 2, 9 + i % 2), "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0} for i in range(4)]
    new = [{"t": r["t"], "o": 130.0, "h": 131.0, "l": 129.0, "c": 130.0} for r in old] + \
          [{"t": ms(2026, 11, 25, 9), "o": 130.0, "h": 132.0, "l": 129.0, "c": 131.0}]
    out, rolls = stitch([("NOV", e1, old), ("DEC", e2, new)])
    assert len(rolls) == 1 and rolls[0]["from"] == "NOV" and rolls[0]["to"] == "DEC" and rolls[0]["offset"] == 30.0
    closes = [r["c"] for r in out]
    assert max(abs(b - a) for a, b in zip(closes, closes[1:])) <= 1.0    # no 30-point jump at the roll
    assert closes[-1] == 131.0                                          # newest contract unadjusted
    assert expiry_close_ms(date(2026, 11, 24)) == ms(2026, 11, 24, 10, 0)


def test_lru_expiry_and_eviction():
    now = [1000.0]
    c = LRU(2, clock=lambda: now[0])
    c.put("a", 1, ttl=10)
    c.put("b", 2, ttl=10)
    assert c.get("a") == 1
    c.put("c", 3, ttl=10)                      # evicts the least recently used ("b")
    assert c.get("b") is None and c.get("a") == 1
    now[0] += 11
    assert c.get("a") is None                  # expired


def test_nubra_refuses_intraday_older_than_three_months():
    inst = Instrument("NSE:NIFTY", "nubra", "NSE", "index", "NIFTY", "NIFTY")
    rec = types.SimpleNamespace(mock=None, master=types.SimpleNamespace(get=lambda i: inst),
                                session=types.SimpleNamespace(sdk=object()), backfill=None)
    svc = CompareService(rec)
    old_to = int(time.time() * 1000) - 120 * 86_400_000
    with pytest.raises(Unsupported, match="3 months"):
        asyncio.run(svc.candles("NSE:NIFTY", "5m", old_to - 86_400_000, old_to))
    with pytest.raises(Unsupported, match="timeframe"):
        asyncio.run(svc.candles("NSE:NIFTY", "7m", old_to - 86_400_000, old_to))


# ------------------------------------------------------------------ API (USE_MOCK)
@pytest.fixture
def client(mock_settings):
    from app.main import create_app
    with TestClient(create_app(mock_settings)) as c:
        yield c


def test_api_future_and_index_aligned_windows(client):
    fut = client.get("/api/futures/summary?symbol=NIFTY").json()["futures"][0]["id"]
    to = int(time.time() * 1000)
    frm = to - 6 * 3600_000
    a = client.get(f"/api/compare/candles?instrument={fut}&tf=5m&from={frm}&to={to}").json()
    b = client.get(f"/api/compare/candles?instrument=NSE:NIFTY&tf=5m&from={frm}&to={to}").json()
    assert len(a["t"]) > 10 and a["t"] == b["t"]                       # same 5-minute grid
    assert all(x > y for x, y in zip(a["c"], b["c"]))                  # future trades at a premium in the mock
    again = client.get(f"/api/compare/candles?instrument={fut}&tf=5m&from={frm}&to={to}").json()
    assert again.get("cached") is True


def test_api_resampled_2m_continuous_and_errors(client):
    to = int(time.time() * 1000)
    r = client.get(f"/api/compare/candles?instrument=BINANCE:SPOT:BTCUSDT&tf=2m&from={to - 3600_000}&to={to}").json()
    assert r["t"] and all((t2 - t1) == 120_000 for t1, t2 in zip(r["t"], r["t"][1:]))
    c = client.get(f"/api/compare/candles?instrument=CONT:NSE:NIFTY:FUT&tf=15m&from={to - 86_400_000}&to={to}").json()
    assert c["source"] == "continuous" and c["t"]
    assert client.get(f"/api/compare/candles?instrument=NSE:NIFTY&tf=7m&from={to - 3600_000}&to={to}").status_code == 422
    assert client.get(f"/api/compare/candles?instrument=NOPE&tf=5m&from={to - 3600_000}&to={to}").status_code == 404
    lim = client.get("/api/compare/limits").json()
    assert lim["sources"]["nubra"]["rate_per_minute"] == 60 and "2m" in lim["timeframes"]
