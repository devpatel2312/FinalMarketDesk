"""Historical view on REAL captured Nubra 1-second history (20 minutes of 11 Dec 2026, two NIFTY options)."""
from __future__ import annotations

import asyncio
import types
from datetime import date, datetime

import numpy as np
import pytest

from app import settings
from app.core import LiveCore
from app.orderflow.backfill import Backfill
from app.orderflow.config import load_settings
from app.orderflow.instruments import InstrumentStore
from app.orderflow.models import Venue
from app.orderflow.normalize import nubra as nb
from app.replay import ReplayService
from app.settings import IST
from tests.orderflow.test_backfill import SYMS, Source

S = load_settings()


@pytest.fixture
def svc(nubra_fx, tmp_path, monkeypatch):
    s = settings.load()
    monkeypatch.setattr(type(s), "data_dir", property(lambda self: tmp_path))
    core = LiveCore(s)
    master = nb.instruments(nubra_fx.load("instruments_NIFTY"))
    store = InstrumentStore(Venue.NUBRA).load(i for i in master.values() if i.symbol in SYMS)
    src = Source(nubra_fx, store)
    rt = types.SimpleNamespace(source=src, backfill=Backfill(S, src))
    r = ReplayService(core, types.SimpleNamespace(s=S, runtime_for=lambda u: rt))

    async def contracts(rt_, u, info, day):
        return [i for e in store.expiries(u) for i in store.options(u, e)], []
    monkeypatch.setattr(r, "_contracts", contracts)
    return r, src


async def loaded(r, key):
    while (st := r.status(key))["state"] == "running":
        await asyncio.sleep(0.02)
    assert st["state"] == "done", st
    return st


def test_load_step_and_reopen_from_disk(svc):
    r, src = svc

    async def go():
        key = r.key("nifty", "2026-12-11", "current", "10")
        info = await loaded(r, key)
        assert info["expiry"] == "2026-12-15" and info["complete"] and info["options"] == 2
        ds = r.get(key)
        t0, t1 = int(ds.idx_t[0]), int(ds.idx_t[-1])
        mid = t0 + 10 * 60_000 + 17_000
        ch = r.chain(ds, mid)
        ce = ch["rows"][0]["ce"]
        sec = (mid - t0) // 1000
        raw = src.bodies[SYMS[0]]["result"][0]["values"][0][SYMS[0]]
        want = [p["v"] for p in raw["cumulative_volume"] if p["ts"] // 1_000_000 <= mid][-1]
        assert ce["volume"] == want                                         # same running volume as Nubra's own series
        assert ce["ltp"] == pytest.approx([p["v"] for p in raw["close"] if p["ts"] // 1_000_000 <= mid][-1] / 100, abs=0.01)
        d = [p["v"] for p in raw["delta"] if p["ts"] // 1_000_000 <= mid][-1]
        assert ce["delta"] == pytest.approx(d, abs=0.03) and 5 < ce["iv"] < 40 and ce["gamma"] > 0 > ce["theta"]
        assert ch["spot"] == pytest.approx(float(ds.idx_p[sec])) and r.levels(ds, mid) is not None
        # events start at the previous session's close: closing OI and volume are asked for once, then saved with the day
        ds.context, ds.prev_close = [types.SimpleNamespace(ts_ms=0, close=25_900.0)], 25_900.0
        n, real = len(src.asked), src.history_json
        close = int(datetime(2026, 12, 10, 15, 30, tzinfo=IST).timestamp() * 1000)

        def closing(query):
            q = query["query"][0]
            src.asked.append(q["values"])
            assert q["interval"] == "1m" and q["endDate"] == "2026-12-10T10:00:00.000Z"
            pts = lambda v: [{"ts": (close - 120_000) * 1_000_000, "v": 1}, {"ts": (close - 60_000) * 1_000_000, "v": v}]
            return {"result": [{"values": [{s: {"cumulative_oi": pts(5_000), "cumulative_volume": pts(9_000), "close": pts(8_000)}} for s in q["values"]]}]}
        src.history_json = closing
        assert r.events(key, ds, mid)["history"]["state"] == "running"
        await ds.derived["before_task"]
        src.history_json = real
        out = r.events(key, ds, mid)
        assert out["history"] == {"state": "done", "error": None} and len(src.asked) == n + 1
        ch2 = r.chain(ds, mid)                                              # closing price 80.00: the calculated columns
        leg, move = ch2["rows"][0]["ce"], ch2["spot"] - ds.prev_close
        assert leg["prev_close"] == 80 and leg["custom_delta"] == pytest.approx((leg["ltp"] - 80) / move, abs=1e-3)
        first = out["events"][0]
        assert first["ts"] == close and first["previous_close"] and first["strike"] == 25_900 and first["state"] == "STRONG"
        assert all(e["ts"] <= mid for e in out["events"]) and [e["ts"] for e in out["events"]] == sorted(e["ts"] for e in out["events"])
        # the clock moves to the next second in which something happened
        c = r.clock(ds, mid)
        assert c["prev_tick"] < mid < c["next_tick"] <= mid + 5000
        # closed on disk: opening it again asks Nubra for nothing
        n = len(src.asked)
        r.sets.clear()
        await loaded(r, key)
        assert len(src.asked) == n and r.chain(r.get(key), mid)["rows"][0]["ce"]["custom_delta"] == leg["custom_delta"]
        assert r.events(key, r.get(key), mid) == out                        # the previous close was saved too
    asyncio.run(go())


@pytest.mark.parametrize("tf", ["1m", "5m"])
def test_order_flow_grows_to_the_full_candle(svc, tf):
    r, _ = svc

    async def go():
        key = r.key("NIFTY", "2026-12-11", "current", "10")
        await loaded(r, key)
        ds = r.get(key)
        base = r.flow_base(ds, tf)
        step = {"1m": 60_000, "5m": 300_000}[tf]
        full = [c for c in base["candles"] if c.get("cells")][1]
        half, end = r.flow_at(ds, tf, full["t"] + step // 2), r.flow_at(ds, tf, full["t"] + step - 1000)
        assert 0 < half["candle"]["volume"] < full["volume"]
        for k in ("volume", "delta", "o", "h", "l", "c", "poc"):
            assert end["candle"][k] == pytest.approx(full[k], abs=0.01)
        prof = next(p for p in base["profiles"] if p["t"] == full["t"])
        assert end["profile"]["verdict"]["label"] == prof["verdict"]["label"]
        # day totals = everything up to that second
        last = r.flow_at(ds, tf, ds.end)["stats"]["day"]
        assert last["buy"] + last["sell"] == pytest.approx(sum(c.volume for c in ds.derived["flow"].fp.series(tf)), abs=0.5)
        assert half["stats"]["day"]["buy"] < last["buy"]
    asyncio.run(go())


def test_bad_choices_are_refused(svc):
    from fastapi import HTTPException
    r, _ = svc
    for args in (("NIFTY", "2026-12-12", "current", "10"), ("NIFTY", "2026-12-14", "current", "10"),
                 ("NIFTY", "2026-01-05", "current", "10"), ("NIFTY", "x", "current", "10"), ("NIFTY", None, "current", "many")):
        with pytest.raises(HTTPException):
            r.key(*args)
    assert r.key("NIFTY", None, "current", "all")[1] == "2026-12-11"


def test_price_change():
    from app.chain import change_of
    assert change_of(25666.7, 25900.6) == (-233.9, -0.9)
    assert change_of(147_000.0, 147.94) == (None, None) and change_of(None, 1.0) == (None, None)
    assert np.isclose(change_of(101.0, 100.0)[1], 1.0) and date(2026, 12, 11).weekday() == 4


def test_done_always_comes_with_the_session_details(svc):
    r, _ = svc

    async def go():
        key = r.key("NIFTY", "2026-12-11", "current", "10")
        await loaded(r, key)
        r.jobs[key] = asyncio.current_task()                                 # the finished job has not been removed yet
        assert r.status(key)["expiry"] == "2026-12-15"
        r.jobs.clear()
    asyncio.run(go())


def test_saving_a_day_does_not_disturb_pages_that_show_it(svc, monkeypatch):
    import app.replay as mod
    r, _ = svc

    async def go():
        key = r.key("NIFTY", "2026-12-11", "current", "10")
        await loaded(r, key)
        ds, real, seen = r.get(key), mod.pickle.dump, []
        monkeypatch.setattr(mod.pickle, "dump", lambda obj, f, **kw: (seen.append((r.clock(ds, ds.start + 1000)["t"], obj[1].derived)), real(obj, f, **kw)))
        r._write(key, ds)
        assert seen == [(ds.start + 1000, {})] and ds.derived
    asyncio.run(go())
