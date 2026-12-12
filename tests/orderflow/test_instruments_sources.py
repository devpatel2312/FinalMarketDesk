"""Instrument store + source message handling on REAL captured data (no network)."""
from __future__ import annotations

import asyncio
from datetime import date, datetime
from types import SimpleNamespace

from app.orderflow.candles import resample
from app.orderflow.config import load_settings
from app.orderflow.instruments import InstrumentStore, Segment, last_friday
from app.orderflow.models import Aggressor, OptionQuote, TradeTick, UnderlyingTick, Venue
from app.orderflow.normalize import binance as bn
from app.orderflow.normalize import nubra as nb
from app.orderflow.sources.binance import BinanceSource, _Watch
from app.orderflow.sources.nubra import NubraSource

S = load_settings()


def _now(fx) -> int:
    return int(datetime.fromisoformat(fx.manifest["captured_at_ist"]).timestamp() * 1000)


def _nubra_store(fx, *assets) -> InstrumentStore:
    rows = [r for a in assets for r in fx.load(f"instruments_{a}")]
    return InstrumentStore(Venue.NUBRA).load(nb.instruments(rows).values())


def test_nubra_nearest_monthly_lots_steps(nubra_fx):
    st = _nubra_store(nubra_fx, "NIFTY", "BANKNIFTY", "SENSEX", "RELIANCE", "CRUDEOIL")
    now = _now(nubra_fx)
    assert st.info("NIFTY").segment is Segment.INDEX and st.info("RELIANCE").segment is Segment.STOCK
    assert st.info("CRUDEOIL").segment is Segment.COMMODITY and st.info("SENSEX").exchange == "BSE"
    n, m = st.nearest_expiry("NIFTY", now), st.monthly_expiry("NIFTY", now)
    same_month = lambda a, b: (a.year, a.month) == (b.year, b.month)
    assert n < m and same_month(m, n) and not any(e > m and same_month(e, m) for e in st.expiries("NIFTY"))
    assert st.nearest_expiry("BANKNIFTY", now) == st.monthly_expiry("BANKNIFTY", now)
    assert st.info("NIFTY").lot_size == 65 and st.info("BANKNIFTY").lot_size == 30   # from the master
    assert st.strike_step("NIFTY", n, around=25_900) == 50


def test_expired_expiries_are_dropped(nubra_fx):
    st = _nubra_store(nubra_fx, "NIFTY")
    first = st.expiries("NIFTY")[0]
    after = st.options("NIFTY", first)[0].expiry_ts_ms + 1
    assert first not in st.expiries("NIFTY", after)


def test_binance_monthly_is_last_friday(binance_fx):
    st = InstrumentStore(Venue.BINANCE).load(bn.instruments(binance_fx.load("exchangeInfo")).values())
    m = st.monthly_expiry("BTC", _now(binance_fx))
    assert m == last_friday(m.year, m.month) and m.weekday() == 4
    assert last_friday(2026, 12) == date(2026, 12, 25)


def test_binance_handlers_on_real_stream_messages(binance_fx):
    src = BinanceSource(S)
    src.store.load(bn.instruments(binance_fx.load("exchangeInfo")).values())
    for u in ("BTC", "ETH"):
        src.watches[u] = _Watch((), {k for k, i in src.store.by_key.items() if i.underlying == u}, (), None)
    for m in binance_fx.load("ws_optionMarkPrice"):
        src._on_mark(bn.ws_unwrap(m["msg"])[0].split("usdt")[0].upper(), m["msg"])
    for m in binance_fx.load("ws_optionTrade"):
        src._on_trade(m["msg"]["data"]["s"].split("-")[0], m["msg"])
    for m in binance_fx.load("ws_index"):
        src._on_index(m["msg"])
    evs = []
    while not src.q.empty():
        evs.append(src.q.get_nowait())
    tops = [e for e in evs if isinstance(e, OptionQuote)]
    trades = [e for e in evs if isinstance(e, TradeTick)]
    idx = [e for e in evs if isinstance(e, UnderlyingTick)]
    assert tops and all(q.source == "top" for q in tops)
    assert trades and all(t.aggressor in (Aggressor.BUY, Aggressor.SELL) for t in trades)
    assert {t.underlying for t in idx} == {"BTC", "ETH"} and src.prices["BTC"] > 0
    # unchanged top of book is not re-emitted
    n = src.q.qsize()
    src._on_mark("BTC", binance_fx.load("ws_optionMarkPrice")[0]["msg"])
    assert src.q.qsize() == n


def test_nubra_chain_stream_diff_only_emits_changes(nubra_fx):
    src = NubraSource(S)
    body = nubra_fx.load("chain_NIFTY_*")["chain"]
    # the SDK's WS chain object carries the same fields as the REST chain, under long names
    opt = lambda o: SimpleNamespace(ref_id=o["ref_id"], timestamp=o["ts"], last_traded_price=o["ltp"],
                                    volume=o["volume"], open_interest=o["oi"], iv=o["iv"], delta=o["delta"])
    ws = SimpleNamespace(current_price=body["cp"], ce=[opt(o) for o in body["ce"]], pe=[opt(o) for o in body["pe"]])
    first = src._chain_diff("NIFTY", ws)
    assert isinstance(first[0], UnderlyingTick) and first[0].price == body["cp"] / 100
    assert len([e for e in first if isinstance(e, OptionQuote)]) == len(body["ce"]) + len(body["pe"])
    again = src._chain_diff("NIFTY", ws)
    assert [type(e) for e in again] == [UnderlyingTick]


def test_nubra_session_clock():
    src = NubraSource(S)
    ist = nb.IST
    assert not src.in_session("NSE", datetime(2026, 12, 12, 11, 0, tzinfo=ist))          # Saturday
    assert src.in_session("NSE", datetime(2026, 12, 11, 11, 0, tzinfo=ist))
    assert not src.in_session("NSE", datetime(2026, 12, 11, 16, 0, tzinfo=ist))
    assert src.in_session("MCX", datetime(2026, 12, 11, 21, 0, tzinfo=ist))
    assert not src.in_session("NSE", datetime(2026, 12, 25, 11, 0, tzinfo=ist))          # holiday file
    assert src.last_session_date("NSE", datetime(2026, 12, 12, 2, 0, tzinfo=ist)) == date(2026, 12, 11)
    assert src.last_session_date("NSE", datetime(2026, 12, 14, 8, 0, tzinfo=ist)) == date(2026, 12, 11)
    assert src.last_session_date("NSE", datetime(2026, 12, 14, 10, 0, tzinfo=ist)) == date(2026, 12, 14)


def test_resample_real_candles(nubra_fx):
    one = nb.candles(nubra_fx.load("candles_NIFTY_1m"), "NIFTY")
    five = resample(one, "5m")
    assert 0 < len(five) <= len(one) // 4 + 10
    assert all(c.ts_ms % 300_000 == 0 for c in five)
    assert max(c.high for c in five) == max(c.high for c in one) and min(c.low for c in five) == min(c.low for c in one)


def test_ratelimit_sliding_window():
    from app.orderflow.ratelimit import SlidingWindow

    async def go():
        w = SlidingWindow(3, 0.3)
        t0 = asyncio.get_running_loop().time()
        for _ in range(4):
            await w.acquire()
        return asyncio.get_running_loop().time() - t0
    assert asyncio.run(go()) >= 0.29
