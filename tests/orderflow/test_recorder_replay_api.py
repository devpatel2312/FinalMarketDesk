"""Recorder, replay, API/WebSocket and the approximate historical footprint - all on REAL data:
tests/fixtures/recordings = 25 s of a live Binance BTC/ETH session recorded by OrderFlowRecorder;
tests/fixtures/nubra/*/hist1s_* = Nubra 1-second option + index history of the last session."""
from __future__ import annotations

import asyncio
import time
from datetime import date
from pathlib import Path

import numpy as np
import orjson
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.orderflow import codec
from app.orderflow.config import load_settings
from app.orderflow.flow import FlowRouter
from app.orderflow.footprint import APPROX, FootprintStore
from app.orderflow.history_approx import aggregate, from_json, option_flow, series, to_json
from app.orderflow.models import ChainSnapshot, SelectionEvent, TradeTick, Venue
from app.orderflow.normalize import binance as bn
from app.orderflow.normalize import nubra as nb
from app.orderflow.recorder import OrderFlowRecorder, iter_rows, open_day
from app.orderflow.sources.replay import ReplayEnd, ReplayReset, ReplaySource

S = load_settings()
REC = Path(__file__).resolve().parents[1] / "fixtures" / "recordings"
DAY = date(2026, 12, 11)


# ------------------------------------------------------------------------------------- codec
def test_codec_round_trip_real_events(nubra_fx, binance_fx):
    master = nb.instruments(nubra_fx.load("instruments_NIFTY"))
    evs = [nb.orderbook(b) for _, b in list(nubra_fx.load_all("depth_NIFTY_*"))[:5]]
    evs.append(nb.chain(nubra_fx.load("chain_NIFTY_*"), master))
    evs += [bn.trade_ws(m["msg"]["data"]) for m in binance_fx.load("ws_optionTrade")[:3]]
    evs += bn.index_ws(binance_fx.load("ws_index")[0]["msg"]["data"])
    evs.append(SelectionEvent("NIFTY", 1, [DAY]))
    for ev in evs:
        kind, ts, payload = codec.encode(ev)
        back = codec.decode(kind, payload, master)
        if isinstance(ev, ChainSnapshot):
            assert back.quotes == ev.quotes and back.instruments.keys() == ev.instruments.keys()
            assert (back.expiry, back.underlying_price, back.all_expiries) == (ev.expiry, ev.underlying_price, ev.all_expiries)
        else:
            assert back == ev


# ----------------------------------------------------------------------------------- recorder
def test_recorder_writes_and_rotates(tmp_path, binance_fx):
    rec = OrderFlowRecorder(tmp_path, "crypto", "UTC", flush_s=0.05)
    rec.start()
    evs = [bn.trade_ws(m["msg"]["data"]) for m in binance_fx.load("ws_optionTrade")]
    insts = list(bn.instruments(binance_fx.load("exchangeInfo"), ["BTC"]).values())[:10]
    rec.record_instruments("BTC", insts)
    rec.record_instruments("BTC", insts)                       # once per day file
    for e in evs:
        rec.record_event(e, "BTC")
    rec.record_snapshot("BTC", 1, {"ladder": [[1.0, 2.0]]})
    rec.stop()
    assert rec.dropped == 0 and rec.written == len(evs) + 2
    d = rec.dates()
    assert len(d) == 1
    conn = open_day(tmp_path, "crypto", date.fromisoformat(d[0]))
    rows = list(iter_rows(conn))
    assert [r[3] for r in rows].count("i") == 1
    back = [codec.decode(r[3], r[5]) for r in rows if r[3] == "t"]
    assert back == evs


# ------------------------------------------------------------------------------------- replay
def _drain(src: ReplaySource, n: int | None = None, seek_at: int | None = None, seek_to: int | None = None):
    async def go():
        await src.start()
        out = []
        async for ev in src.events():
            if isinstance(ev, ReplayEnd):
                break
            out.append(ev)
            if seek_at is not None and len(out) == seek_at:
                src.seek(seek_to)
            if n and len(out) >= n:
                break
        await src.stop()
        return out
    return asyncio.run(go())


def _footprint_after(events, store) -> dict:
    """Run events through a router; recompute at the last event time (not the wall clock), so two
    runs over the same events are comparable bit for bit."""
    router = FlowRouter(S, "crypto", store)
    last_ts = max(getattr(e, "ts_ms", 0) for e in events)
    for ev in events:
        if isinstance(ev, ReplayReset):
            router = FlowRouter(S, "crypto", store)
        elif isinstance(ev, SelectionEvent):
            router.flow(ev.underlying).set_expiries(ev.expiries)
        else:
            router.on_event(ev)
    out = {}
    for u, f in router.flows.items():
        f.recompute(last_ts, force=True)
        out[u] = ({ts: (round(c.volume, 9), round(c.delta, 9)) for ts, c in f.fp.candles["1m"].items()},
                  {px: round(r.res_dq + r.sup_dq, 6) for px, r in f.ladder_view().items()})
    return out


def test_replay_max_speed_streams_the_whole_day():
    src = ReplaySource(S, "crypto", DAY, REC, speed=0)
    evs = _drain(src)
    assert src.store.underlyings() == ["BTC", "ETH"]
    n = sum(1 for r in iter_rows(open_day(REC, "crypto", DAY)) if r[3] in "qtucs")
    assert len(evs) == n and src.done
    assert any(isinstance(e, TradeTick) for e in evs) and any(isinstance(e, SelectionEvent) for e in evs)
    fp = _footprint_after(evs, src.store)
    assert fp["BTC"][1], "the replayed BTC ladder must not be empty"


def test_replay_speed_paces_by_recorded_time():
    conn = open_day(REC, "crypto", DAY)
    rows = [r for r in iter_rows(conn) if r[3] in "qtucs"][:400]
    span = (rows[-1][1] - rows[0][1]) / 1000
    src = ReplaySource(S, "crypto", DAY, REC, speed=20)
    t0 = time.monotonic()
    _drain(src, n=400)
    took = time.monotonic() - t0
    assert span / 20 * 0.7 <= took <= span / 20 + 2.0, (span, took)


def test_replay_seek_rebuilds_identical_state():
    full_src = ReplaySource(S, "crypto", DAY, REC, speed=0)
    full = _drain(full_src)
    conn = open_day(REC, "crypto", DAY)
    t_mid = [r[1] for r in iter_rows(conn)][len(full) // 2]
    src = ReplaySource(S, "crypto", DAY, REC, speed=0)
    seeked = _drain(src, seek_at=len(full) // 3, seek_to=t_mid)
    assert any(isinstance(e, ReplayReset) for e in seeked)
    after = seeked[next(i for i, e in enumerate(seeked) if isinstance(e, ReplayReset)):]
    assert _footprint_after(after, src.store) == _footprint_after(full, full_src.store)


# ------------------------------------------------------------------------------- API / WebSocket
@pytest.fixture()
def client():
    from app.orderflow.api import make_router
    from app.orderflow.service import OrderFlowService
    svc = OrderFlowService(S, data_dir=REC, markets=())
    app = FastAPI()
    app.include_router(make_router(svc))
    with TestClient(app) as c:
        yield c, svc


def test_api_replay_end_to_end(client):
    c, svc = client
    assert c.get("/api/orderflow/replay/dates").json()["crypto"] == ["2026-12-11"]
    r = c.post("/api/orderflow/replay/start", json={"market": "crypto", "date": "2026-12-11", "speed": 0})
    assert r.status_code == 200 and r.json()["underlyings"] == ["BTC", "ETH"]
    cfg = c.get("/api/orderflow/config").json()
    assert cfg["timeframes"] == ["1m", "3m", "5m", "15m"] and "colors" in cfg["ui"]
    ind = c.get("/api/orderflow/indices").json()
    assert ind["markets"]["replay"]["segments"]["CRYPTO"] == ["BTC", "ETH"]
    with c.websocket_connect("/api/orderflow/stream/BTC?mode=replay&tf=1m") as ws:
        types, snap = [], None
        deadline = time.time() + 20
        while time.time() < deadline and (snap is None or "status" not in types):
            m = orjson.loads(ws.receive_bytes())
            types.append(m["type"])
            if m["type"] == "snapshot":
                snap = m
        assert snap["mode"] == "replay" and snap["state"] == "REPLAY" and snap["bucket"] == 50.0
        assert snap["ladder"] and len(snap["ladder"][0]) == 7
        ws.send_text(orjson.dumps({"op": "tf", "tf": "5m"}).decode())
        for _ in range(50):
            m = orjson.loads(ws.receive_bytes())
            if m["type"] == "snapshot":
                assert m["tf"] == "5m"
                break
        else:
            pytest.fail("no snapshot after the timeframe change")
    exp = c.get("/api/orderflow/expiries/BTC?mode=replay").json()
    assert len(exp["selected"]) == 3
    cd = c.get("/api/orderflow/candles/BTC?mode=replay&tf=1m&cells=true").json()
    statuses = {x["status"] for x in cd["candles"]}
    assert cd["candles"] and statuses <= {"captured", "no_orderflow"}
    ctl = c.post("/api/orderflow/replay/control", json={"op": "pause"}).json()
    assert ctl["paused"] is True
    assert c.post("/api/orderflow/replay/control", json={"op": "bogus"}).status_code == 400
    assert c.get("/api/orderflow/expiries/NOPE?mode=replay").status_code == 404
    assert c.post("/api/orderflow/replay/stop").json() == {"stopped": True}


# -------------------------------------------------------------------- approximate footprint
def test_approx_footprint_from_real_1s_history(nubra_fx):
    master = nb.instruments(nubra_fx.load("instruments_NIFTY"))
    idx = series(nubra_fx.load("hist1s_NIFTY_index"))
    it, ip = idx["close"][0], idx["close"][1] / 100
    flows = []
    for sym in ("NIFTY26D1525900CE", "NIFTY26D1525900PE"):
        inst = next(i for i in master.values() if i.symbol == sym)
        ser = series(nubra_fx.load(f"hist1s_{sym}"))
        f = option_flow(inst, ser, it, ip, 0.065)
        tv = ser["tick_volume"][1][1:]
        assert f.qty.sum() <= tv.sum() and f.qty.sum() > 0.9 * tv.sum()   # first point dropped, rest kept
        assert ser["tick_volume"][1][0] not in f.qty or ser["tick_volume"][1][0] < 1e6
        known = (f.direction != 0).mean()
        assert known > 0.8, f"too many unknown aggressors ({known:.0%})"
        assert np.all(np.abs(f.dq) <= f.qty)                               # |delta| <= 1
        flows.append(f)
    st = FootprintStore(S.orderflow.timeframes, 3.0)
    aggregate(st, flows, 5.0, it, ip)
    c1 = st.series("1m")
    assert 15 <= len(c1) <= 25 and all(c.status == APPROX for c in c1)    # a 20-minute window
    vol = sum(c.volume for c in c1)                                           # lots x |delta|
    assert vol == pytest.approx(sum(f.dq.sum() / f.inst.lot_size for f in flows))
    cell = next(x for c in c1 for x in c.cells.values() if x.trades)
    assert cell.contrib and (cell.ce_bull + cell.ce_bear > 0 or cell.pe_bull + cell.pe_bear > 0)
    one = flows[0].inst.expiry.isoformat()                                      # expiry filter keeps that option only
    assert all(v.volume == pytest.approx(c.volume) for c in c1 for v in [c.view([one])])
    with_px = [c for c in c1 if c.close is not None]
    assert len(with_px) >= len(c1) - 1                                       # at most the window-edge bar lacks index ticks
    for c in with_px:
        assert c.low <= c.close <= c.high
        traded = [px for px, x in c.cells.items() if x.total > 0]
        assert all(c.low - 5 <= px <= c.high for px in traded)             # index_at_trade: inside the bar
    back = from_json(to_json(st), S.orderflow.timeframes, 3.0, 0)
    a, b = back.series("5m"), st.series("5m")                               # cache stores cells rounded to 1e-3
    assert [c.ts_ms for c in a] == [c.ts_ms for c in b]
    for x, y in zip(a, b):
        assert x.delta == pytest.approx(y.delta, abs=1e-3 * max(1, len(y.cells)))
        assert x.status == APPROX
