"""Signals of the live chart: history up to the moment it was loaded, then the recorded live prices and levels."""
from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

import numpy as np

from app import algo_live
from app.algo_live import AlgoLive
from app.settings import IST
from tests.test_algo_sr_lines import BEAR, levels as both
from tests.test_sr_history import DAY, EXP, MIN, Limiter, Source, at, ready, rig  # noqa: F401

CFG = {"skip_minutes": 5, "stop_points": 30}


def levels():
    return both(BEAR, BEAR)


def make(monkeypatch, now, hist_until, live):
    """Minute prices: inside, above the resistance (25,110), back inside. `live` = [(minute, price)] recorded after the history."""
    start = at(DAY, 9, 15)
    path = lambda m: 25000.0 if m < 10 else 25110.0 if m < 12 else 25090.0
    t = np.arange(start, start + hist_until * MIN, 1000)
    hist = SimpleNamespace(day=DAY, idx_t=t, idx_p=np.array([path((x - start) // MIN) for x in t]))
    book = SimpleNamespace(day=DAY, start=start, end=start + hist_until * MIN, price=(t, t), snaps=[(start + MIN * (i + 1), levels()) for i in range(hist_until)])
    tt = [start + m * MIN + s * 1000 for m, _ in live for s in range(60)]
    track = {"t": tt, "p": [p for _, p in live for _ in range(60)], "levels": [(x, levels()) for x in tt[::10]]}
    core = SimpleNamespace(sr=SimpleNamespace(track={"k": track} if live else {}, key=lambda *a: "k", default_basis="spot"))
    rt = SimpleNamespace(backfill=SimpleNamespace(hist={"NIFTY": hist}), source=SimpleNamespace(store=SimpleNamespace(info=lambda u: SimpleNamespace(exchange="NSE"))))
    of = SimpleNamespace(runtime_for=lambda u: rt, s=SimpleNamespace(sessions={}))
    sr = SimpleNamespace(books={("NIFTY", "e"): book}, events=lambda s, e: {"history": {"state": "done", "error": None}})
    monkeypatch.setattr(algo_live.time, "time", lambda: (start + now * MIN) / 1000)
    return AlgoLive(core, of, sr)


def test_signal_from_history_then_live_and_it_stays(monkeypatch):
    run = lambda a: asyncio.run(a.signals("NIFTY", "e", "sr_lines", CFG))
    a = run(make(monkeypatch, 12, 12, []))
    assert (a["trades"][0]["result"], a["now"]) == ("OPEN", {"buy": False, "sell": True})
    b = run(make(monkeypatch, 14, 12, [(12, 25090.0), (13, 25050.0)]))
    t, = b["trades"]
    assert (t["action"], t["entry"], t["target"], t["result"], t["points"]) == ("SELL", 25110, 24900, "OPEN", 60)
    c = run(make(monkeypatch, 16, 12, [(12, 25090.0), (13, 25050.0), (14, 24890.0), (15, 25000.0)]))
    assert c["trades"][0]["entry_time"] == t["entry_time"] and c["trades"][0]["result"] == "TARGET"


def test_no_signal_without_the_morning(monkeypatch):
    a = make(monkeypatch, 12, 12, [])
    a.history.books.clear()
    out = asyncio.run(a.signals("NIFTY", "e", "sr_lines", CFG))
    assert out["trades"] == [] and out["until"] is None


def test_rebuilt_levels_start_at_the_open(rig):  # noqa: F811
    h, core, src, clock = rig

    async def go():
        await ready(h)
        snaps = h.books[("NIFTY", EXP.isoformat())].snaps
        assert datetime.fromtimestamp(snaps[0][0] / 1000, IST).strftime("%d %H:%M") == "14 09:16" and len(snaps) >= 60 and snaps[-1][1]["support"]["events"][0]["state"] == "WTB"
        assert snaps[0][1]["support"]["strike"] == 24000 and snaps[-1][1]["support"]["state"]["code"] == "S_WTB"
    asyncio.run(go())
