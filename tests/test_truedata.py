"""The TrueData algo page against a pretend TrueData (its CSV answers), never the real one and never Nubra."""
from __future__ import annotations

import asyncio
import math
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from fastapi import HTTPException

from app import truedata as td
from app.algo_test import AlgoTests
from app.orderflow.backfill import Trades
from app.algos import expiry_lines as algo
from app.settings import IST
from app.sr_engine import SRConfig

DAY = date(2026, 12, 15)                     # a Tuesday
EXPIRIES = {date(2026, 12, 8), date(2026, 12, 16), date(2026, 12, 22)}
CLOSE_8 = 25910.0


def minute_path(d: date) -> list[float]:
    """NIFTY falls from 26,000 to 25,940 in the first hour, then climbs to 26,040."""
    return [26000 - m if m < 60 else 25940 + (m - 60) * 100 / 315 for m in range(375)]


class Fake:
    """TrueData's history service, as far as the page uses it."""

    def __init__(self, ticks=True):
        self.ticks, self.asked, self.logins = ticks, [], 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "auth.truedata.in":
            self.logins += 1
            body = dict(x.split("=") for x in request.content.decode().split("&"))
            ok = body == {"username": "me", "password": "secret", "grant_type": "password"}
            return httpx.Response(200 if ok else 400, json={"access_token": "T", "expires_in": 3600} if ok else {"error_description": "bad password"})
        assert request.headers["authorization"] == "Bearer T"
        q = dict(request.url.params)
        self.asked.append((request.url.path, q["symbol"]))
        a = datetime.strptime(q["from"], "%y%m%dT%H:%M:%S").replace(tzinfo=IST)
        d, sym = a.date(), q["symbol"]
        if request.url.path == "/getticks" and sym != "NIFTY 50" and self.ticks:          # an option: price, volume, OI, bid and ask
            e, k = datetime.strptime(sym[5:11], "%y%m%d").date(), float(sym[11:-2])
            if e not in EXPIRIES or e < d:
                return httpx.Response(200, text="No data exists for this symbol")
            rows = [f"{(a + timedelta(seconds=s)).strftime('%Y-%m-%dT%H:%M:%S')},{10 + s / 6000:.2f},{65 * (10 if k in (25900, 26100) else 1)},{(100_000 if (k == 25900 and sym.endswith('PE')) or (k == 26100 and sym.endswith('CE')) else 20_000) + s},{9.95 + s / 6000:.2f},65,{10.05 + s / 6000:.2f},65"
                    for s in range(0, 375 * 60, 30)]
            return httpx.Response(200, text="timestamp,ltp,volume,oi,bid,bidqty,ask,askqty\n" + "\n".join(rows))
        if request.url.path == "/getticks":
            if not self.ticks:
                return httpx.Response(200, text="No data exists for this symbol\n")
            rows = [f"{(a + timedelta(seconds=s)).strftime('%Y-%m-%dT%H:%M:%S')},{minute_path(d)[s // 60]:.2f},0,0" for s in range(0, 375 * 60, 5)]
            return httpx.Response(200, text="timestamp,ltp,volume,oi\n" + "\n".join(rows))
        if q["interval"] == "eod":
            return httpx.Response(200, text=f"timestamp,open,high,low,close,volume,oi\n{d}T00:00:00,1,1,1,{CLOSE_8},0,0")
        if sym == "NIFTY 50":
            rows = [f"{(a + timedelta(minutes=m)).strftime('%Y-%m-%dT%H:%M:%S')},{p},{p + 5},{p - 5},{p},0,0" for m, p in enumerate(minute_path(d))]
            return httpx.Response(200, text="timestamp,open,high,low,close,volume,oi\n" + "\n".join(rows))
        e, k, call = datetime.strptime(sym[5:11], "%y%m%d").date(), float(sym[11:-2]), sym.endswith("CE")
        if e not in EXPIRIES or e < d:
            return httpx.Response(200, text="No data exists for this symbol")
        # puts are heaviest at 25,900, calls at 26,100: support and resistance; OI grows through the day
        oi = lambda m: (100_000 if (k == 25900 and not call) or (k == 26100 and call) else 20_000) + m * 10
        rows = [f"{(a + timedelta(minutes=m)).strftime('%Y-%m-%dT%H:%M:%S')},10,11,9,{10 + m / 100:.2f},{100 if k in (25900, 26100) else 10},{oi(m)}" for m in range(375)]
        return httpx.Response(200, text="timestamp,open,high,low,close,volume,oi\n" + "\n".join(rows))


def client(fake: Fake, user="me", password="secret") -> td.Client:
    return td.Client(user, password, httpx.AsyncClient(transport=httpx.MockTransport(fake)))


def days(fake: Fake, tmp_path) -> td.TDDays:
    return td.TDDays(client(fake), tmp_path, SRConfig())


def test_csv_and_the_symbols():
    got = td.parse("Timestamp,Open,High,Low,Close,Volume,OpenInterest\n2026-12-15T09:15:00,1,2,0.5,1.5,10,300\n")
    assert got == {"t": [int(datetime(2026, 12, 15, 9, 15, tzinfo=IST).timestamp() * 1000)], "open": [1.0], "high": [2.0], "low": [0.5],
                   "close": [1.5], "volume": [10.0], "openinterest": [300.0]}
    assert td.parse("No data exists for this symbol") == {} and td.parse("") == {}
    assert td.option_symbol("NIFTY", date(2026, 12, 16), 25900.0, True) == "NIFTY26121625900CE"
    assert td.option_symbol("MIDCPNIFTY", date(2026, 12, 30), 13012.5, False) == "MIDCPNIFTY26123013012.5PE"


def test_minute_values_count_only_once_the_minute_is_over():
    bars = {"t": [0, 60_000], "oi": [5.0, 7.0], "volume": [2.0, 3.0]}
    at = np.array([0, 59_999, 60_000, 119_999, 120_000, 500_000])
    got = td.at_bar_end(bars, "oi", at)
    assert np.isnan(got[:2]).all() and got[2:].tolist() == [5, 5, 7, 7]
    assert td.at_bar_end(bars, "volume", at, total=True)[2:].tolist() == [2, 2, 5, 5]


def test_a_price_path_through_the_minute_bars():
    p = td.from_bars({"t": [0, 60_000], "open": [100, 103], "high": [104, 103], "low": [99, 90], "close": [103, 91]}, 0, 130)
    assert [p[0], p[15], p[40], p[59], p[75], p[100], p[119], p[129]] == [100, 99, 104, 103, 103, 90, 91, 91]      # up: low first; down: high first
    s = td.per_second([1000, 1500, 4000], [10, 11, 12], 0, 6)
    assert math.isnan(s[0]) and s[1:].tolist() == [11, 11, 11, 12, 12]


def test_a_day_comes_from_truedata_only_and_once(tmp_path):
    fake = Fake()
    src = days(fake, tmp_path)
    seen = []
    d = asyncio.run(src.day(("NIFTY", DAY.isoformat(), "current", "10"), lambda n, of: seen.append((n, of))))
    assert (d.expiry, d.last_expiry, d.lot, d.index, d.complete) == (date(2026, 12, 16), {"expiry": "2026-12-08", "close": CLOSE_8}, 65, True, True)
    assert d.price.size == 375 * 60 and d.price[0] == 26000 and d.price[-1] == pytest.approx(26040, abs=0.5)
    assert (d.strikes[0], d.strikes[-1], len(d.legs)) == (25400, 26550, 2 * 24)                               # 10 strikes past the low and the high
    leg = d.legs.index((25900.0, False))
    assert d.oi[leg, 5] == 0 and d.oi[leg, 6] == 100_000 and d.oi[leg, -1] == 100_000 + 373 * 10                 # known after the minute
    assert d.quotes.at(61)[:, leg].tolist() == [10.0, 10.0] and not getattr(d, "minute_prices")
    asked = len(fake.asked)
    again = asyncio.run(td.TDDays(client(fake), tmp_path, SRConfig()).day(("NIFTY", DAY.isoformat(), "current", "10"), lambda *a: None))
    assert len(fake.asked) == asked and again.oi.tolist() == d.oi.tolist() and again.minute_prices is False                                       # from the disk
    # the expiries were asked once: the next day needs no new search
    later = td.TDDays(client(fake), tmp_path, SRConfig())
    asyncio.run(later.day(("NIFTY", "2026-12-16", "current", "10"), lambda *a: None))
    probes = [s for p, s in fake.asked[asked:] if p == "/getbars" and s.startswith("NIFTY2612") and "25950" in s and s.endswith("CE")]
    assert len(probes) <= 3


def test_without_ticks_the_minute_bars_are_used(tmp_path):
    d = asyncio.run(days(Fake(ticks=False), tmp_path).day(("NIFTY", DAY.isoformat(), "current", "10"), lambda *a: None))
    again = asyncio.run(days(Fake(ticks=False), tmp_path).day(("NIFTY", DAY.isoformat(), "current", "10"), lambda *a: None))
    assert d.minute_prices and again.minute_prices and d.price[0] == 26000 and d.price[15] == 25995                                     # down: high first, then low


def test_the_algo_runs_on_a_truedata_day(tmp_path):
    src = days(Fake(), tmp_path)
    svc = AlgoTests(None, None, src, td.key, max_days=160)

    async def go():
        run = svc.runs[svc.start("nifty", [DAY.isoformat()], algo.ID, {"check": "side", "use_chain": False, "never_today": []})["id"]]
        while run["state"] == "running":
            await asyncio.sleep(0.02)
        return run
    old = td.date
    td.date = SimpleNamespace(today=lambda: date(2026, 12, 20), fromisoformat=date.fromisoformat)               # "today" for the key check
    try:
        run = asyncio.run(go())
    finally:
        td.date = old
    day = run["days"][0]
    assert day["state"] == "done", day.get("error")
    assert day["expiry"] == "2026-12-16" and day["last_expiry"]["close"] == CLOSE_8 and "trades" in day


def test_the_page_says_what_is_wrong():
    with pytest.raises(HTTPException) as e:
        asyncio.run(td.Client("", "").get("getbars", symbol="X"))
    assert e.value.status_code == 503 and "TRUEDATA_USER" in e.value.detail
    with pytest.raises(HTTPException) as e:
        asyncio.run(client(Fake(), password="wrong").get("getbars", symbol="X"))
    assert e.value.status_code == 401 and "bad password" in e.value.detail
    for bad in (("GOLD", "2026-12-15"), ("NIFTY", "2026-12-13"), ("NIFTY", "x"), ("NIFTY", date.today().isoformat()), ("NIFTY", "2025-01-02")):
        with pytest.raises(HTTPException):
            td.key(*bad)
    cal = td.calendar()
    assert cal["days"][0] >= cal["first"] and cal["days"][-1] < date.today().isoformat() and len(cal["days"]) > 100


def test_requests_keep_to_truedata_s_limits():
    fake = Fake()
    c = client(fake)
    old = td.PER_SECOND
    td.PER_SECOND = 4
    try:
        async def many():
            t = asyncio.get_running_loop().time()
            await asyncio.gather(*(c.get("getbars", symbol="NIFTY 50", **{"from": "261215T09:15:00", "to": "261215T09:16:00"}, interval="1min") for _ in range(9)))
            return asyncio.get_running_loop().time() - t
        took = asyncio.run(many())
    finally:
        td.PER_SECOND = old
    assert took >= 2 and fake.logins == 1                                                                       # 9 requests, 4 a second


def test_the_check_never_shows_the_token(tmp_path):
    out = asyncio.run(td.check(client(Fake()), days(Fake(), tmp_path), "NIFTY"))
    assert out[0] == {"name": "Login", "ok": True, "text": "OK"} and all("T" != x["text"] for x in out)


def history(fake: Fake, tmp_path):
    from app.orderflow.config import load_settings
    from app.td_replay import TDReplayService
    core = SimpleNamespace(s=SimpleNamespace(data_dir=tmp_path), sr=SimpleNamespace(cfg=SRConfig()))
    return TDReplayService(core, SimpleNamespace(s=load_settings()), days(fake, tmp_path))


@pytest.mark.parametrize("ticks", [True, False])
def test_the_historical_chain_and_chart_come_from_truedata(tmp_path, ticks):
    svc = history(Fake(ticks=ticks), tmp_path)
    old = td.date
    td.date = SimpleNamespace(today=lambda: date(2026, 12, 20), fromisoformat=date.fromisoformat)
    try:
        key = svc.key("nifty", DAY.isoformat(), "2026-12-30", "5")
        assert key == ("NIFTY", DAY.isoformat(), "current", "5")                                               # only the nearest expiry

        async def go():
            svc.load(key)
            while svc.state[key]["state"] == "running":
                await asyncio.sleep(0.02)
            return svc.state[key]
        assert asyncio.run(go())["state"] == "done", svc.state[key]
    finally:
        td.date = old
    ds = svc.get(key)
    t = ds.start + 2 * 3600_000
    row = next(r for r in svc.chain(ds, t)["rows"] if r["strike"] == 25900)
    assert ds.expiry == date(2026, 12, 16) and row["pe"]["oi"] > 0 and row["pe"]["iv"] > 0 and ("bid" in row["pe"]) == ticks
    assert svc.levels(ds, t)["support"]["strike"] == 25900 and svc.levels(ds, t)["resistance"]["strike"] == 26100
    at = svc.flow_at(ds, "5m", t)
    assert at["stats"]["day"]["buy"] > 0 and svc.flow_base(ds, "5m")["candles"]
    assert svc.futures and asyncio.run(svc.futures(ds, t))["market_open"] is False
    with pytest.raises(HTTPException):
        svc._rt("NIFTY")                                                                                       # Nubra is never asked


def test_the_live_feed_is_read_like_truedata_sends_it():
    from app.td_live import Feed
    f = Feed("me", "secret")
    f._message({"success": True, "message": "TrueData Real Time Data Service", "maxsymbols": 40})
    f._message({"success": True, "message": "symbols added", "symbollist": [
        ["NIFTY26121625900PE", "7", "2026-12-15T10:00:00", "12.5", "65", "12", "1000", "10", "13", "9", "11", "50000", "40000", "0", "12.4", "65", "12.6", "130"]]})
    f._message({"bidask": ["7", "2026-12-15T10:00:01", "12.45", "65", "12.55", "65"]})
    f._message({"trade": ["7", "2026-12-15T10:00:02", "12.55", "130", "12", "1130", "10", "13", "9", "11", "50100", "40000", "0", "", "5"]})
    f._message({"trade": ["99", "2026-12-15T10:00:02", "1", "1", "1", "1", "1", "1", "1", "1", "1", "1", "0", "", "5"]})      # not ours
    trades, quotes = f.take()
    t = int(datetime(2026, 12, 15, 10, 0, 2, tzinfo=IST).timestamp() * 1000)
    assert f.max == 40 and trades == {"NIFTY26121625900PE": [(t, 12.55, 130.0, 12.45, 12.55, 50100.0)]}           # bought at the ask
    assert quotes["NIFTY26121625900PE"]["volume"] == 1130 and f.take()[0] == {}


def test_a_live_session_goes_on_second_by_second(tmp_path):
    svc = history(Fake(), tmp_path)
    old = td.date
    td.date = SimpleNamespace(today=lambda: date(2026, 12, 20), fromisoformat=date.fromisoformat)
    try:
        key = svc.key("NIFTY", DAY.isoformat(), "current", "5")

        async def go():
            svc.load(key)
            while svc.state[key]["state"] == "running":
                await asyncio.sleep(0.02)
        asyncio.run(go())
    finally:
        td.date = old
    ds = svc.get(key)
    o = next(o for o in ds.opts if o.inst.strike == 25900 and o.inst.opt.value == "PE")
    s0 = ds.sec(ds.end) - 600                                                    # as if the session were at s0
    n = o.trades.t.size
    o.trades = Trades(*(getattr(o.trades, f)[o.trades.t < ds.start + s0 * 1000] for f in ("t", "units", "price", "side", "delta", "spot")),
                      o.trades.oi_t, o.trades.oi, ds.start + s0 * 1000)
    now = ds.start + (s0 + 3) * 1000
    got = [(now - 1000, 14.0, 650.0, 13.0, 14.0, 60_000.0), (now - 500, 13.0, 65.0, 13.0, 14.0, 60_100.0)]
    svc._live_leg(o, got, {"ltp": 13.0, "bid": 12.9, "ask": 13.1, "oi": 60_100.0}, s0, s0 + 3, 25960.0, 0.065, now)
    assert o.trades.t.size <= n and list(o.trades.side[-2:]) == [1, -1] and list(o.trades.units[-2:]) == [650, 65]   # at the ask, at the bid
    assert o.grid["oi"][s0 + 3] == 60_100 and o.grid["bid"][s0 + 1] == np.float32(12.9)
    assert o.grid["volume"][s0 + 3] == o.grid["volume"][s0] + 715
    before = len(ds.derived["sr"])
    svc._level_step(ds, (before - 1) * 10)
    assert len(ds.derived["sr"]) == before + 1 and ds.derived["sr"][-1]["support"]["strike"]
