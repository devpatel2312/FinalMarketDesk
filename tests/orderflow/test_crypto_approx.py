"""Crypto approximate footprint from REAL Binance option 1m klines (captured with the fixture set) and the
chart timeframe calendar."""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np

from app.orderflow.candles import bucket_start, next_bucket, resample
from app.orderflow.footprint import FootprintStore
from app.orderflow.history_approx import aggregate
from app.orderflow.history_approx_crypto import kline_flow
from app.orderflow.models import Candle, OptType
from app.orderflow.normalize import binance as bn

IST = 19_800_000


def _ms(*a) -> int:
    return int(datetime(*a, tzinfo=timezone.utc).timestamp() * 1000)


def test_kline_flow_on_real_klines(binance_fx):
    insts = bn.instruments(binance_fx.load("exchangeInfo"), ["BTC"])
    spot = binance_fx.load("spotklines_BTCUSDT")
    idx_t = np.array([int(r[0]) for r in spot], np.int64)
    idx_p = np.array([float(r[4]) for r in spot])
    n_files = 0
    for name, rows in binance_fx.load_all("klines_BTC-*"):
        sym = name[len("klines_"):].split(".")[0]
        inst = insts[f"binance:{sym}"]
        traded = [r for r in rows if float(r[5]) > 0]
        for r in traded:                                   # taker-buy volume is part of the volume
            assert 0 <= float(r[9]) <= float(r[5]) + 1e-9
        f = kline_flow(inst, rows, idx_t, idx_p, 0.0)
        n_files += 1
        total = sum(float(r[5]) for r in traded) * inst.unit
        assert f.qty.sum() <= total + 1e-6                 # rows without a solvable IV are dropped, never invented
        assert f.qty.sum() > 0.5 * total
        buy = sum(float(r[9]) for r in traded) * inst.unit
        bull = f.qty[f.direction > 0].sum()
        if inst.opt is OptType.CE:                          # CE taker buy -> bullish, PE taker buy -> bearish
            assert bull <= buy + 1e-6
        else:
            assert bull <= total - buy + 1e-6
        assert np.all(f.dq <= f.qty + 1e-9) and np.all(f.dq >= 0)       # |delta| <= 1
        assert np.all((f.t_ms % 60_000) == 30_000)                       # mid-minute
        st = FootprintStore(["1m", "15m"], 3.0)
        aggregate(st, [f], 50.0, idx_t, idx_p)
        lots = inst.lot_size or 1.0
        got = sum(c.volume for c in st.series("1m"))
        assert abs(got - f.dq.sum() / lots) < 1e-6 * max(1.0, got)
        assert all(c.status == "approx" for c in st.series("15m"))
    assert n_files > 0


def test_bucket_start_calendar():
    t = _ms(2026, 12, 12, 15, 47)                          # Saturday
    assert bucket_start(t, "1h") == _ms(2026, 12, 12, 15)
    assert bucket_start(t, "4h") == _ms(2026, 12, 12, 12)
    assert bucket_start(t, "1d") == _ms(2026, 12, 12)
    assert bucket_start(t, "1w") == _ms(2026, 12, 7)        # Monday
    assert bucket_start(t, "1mo") == _ms(2026, 12, 1)
    assert next_bucket(_ms(2026, 12, 1), "1mo") == _ms(2027, 1, 1)
    # India: the day starts 00:00 IST = 18:30 UTC the previous day
    assert bucket_start(_ms(2026, 12, 11, 4, 0), "1d", IST) == _ms(2026, 12, 10, 18, 30)
    assert bucket_start(_ms(2026, 12, 11, 4, 0), "1w", IST) == _ms(2026, 12, 6, 18, 30)


def test_resample_daily_to_week():
    days = [Candle(_ms(2026, 12, d), "1d", 10 + d, 20 + d, 5 + d, 11 + d, 1.0) for d in range(7, 15)]
    w = resample(days, "1w")
    assert [c.ts_ms for c in w] == [_ms(2026, 12, 7), _ms(2026, 12, 14)]
    assert (w[0].open, w[0].high, w[0].low, w[0].close, w[0].volume) == (17, 33, 12, 24, 7.0)
