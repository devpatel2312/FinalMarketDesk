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
