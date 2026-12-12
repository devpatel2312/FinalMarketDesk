"""FastAPI routes for the order-flow chart (docs/WS_PROTOCOL.md). Mounted under /api/orderflow."""
from __future__ import annotations
from .candles import CHART_TIMEFRAMES

TF_PATTERN = "^(" + "|".join(CHART_TIMEFRAMES) + ")$"
# history span a chart may request per timeframe (intraday from 1-minute data, daily and longer from daily bars)
MAX_RANGE_DAYS = {"1m": 31, "3m": 31, "5m": 31, "15m": 31, "30m": 31, "1h": 31, "2h": 62, "3h": 62, "4h": 62,
                  "1d": 730, "3d": 1460, "1w": 2920, "1mo": 3650}

import asyncio
import time
from datetime import date

import orjson
from fastapi import APIRouter, Body, HTTPException, Query, WebSocket, WebSocketDisconnect

from .instruments import Segment
from .service import Client, OrderFlowService


def _d(v: str) -> date:
    try:
        return date.fromisoformat(v)
    except (TypeError, ValueError):
        raise HTTPException(400, f"bad date {v!r} (YYYY-MM-DD)")


def make_router(svc: OrderFlowService) -> APIRouter:
    r = APIRouter(prefix="/api/orderflow")

    def rt_or_404(symbol: str, mode: str = "live"):
        try:
            return svc.runtime_for(symbol, mode)
        except KeyError as e:
            raise HTTPException(404, str(e))

    @r.get("/config")
    async def config():
        s = svc.s
        return {"ui": s.ui.model_dump(), "timeframes": s.orderflow.timeframes, "chart_timeframes": CHART_TIMEFRAMES, "buckets": s.orderflow.buckets,
                "mapping_mode": s.orderflow.mapping_mode, "footprint_price_source": s.orderflow.footprint_price_source,
                "imbalance_ratio": s.orderflow.imbalance_ratio, "favourites": s.underlyings.favourites,
                "max_expiries": s.expiry_selection.max_expiries, "historical_approx": s.historical_approx.model_dump()}

    @r.get("/indices")
    async def indices():
        """Every underlying per market, grouped by segment, plus market state."""
        out = {"favourites": svc.s.underlyings.favourites, "markets": {}}
        for m, rt in svc.runtimes.items():
            entry = {"mode": rt.mode, "state": rt.state, "error": rt.error, "segments": {}}
            if rt.state == "ready":
                store = rt.source.store
                for seg in Segment:
                    us = store.underlyings(seg)
                    if us:
                        entry["segments"][seg.value] = us
            out["markets"][m] = entry
        return out

    @r.get("/status")
    async def status():
        res = {}
        for m, rt in svc.runtimes.items():
            st = rt.source.status() if rt.source is not None and rt.state == "ready" else None
            res[m] = {"mode": rt.mode, "state": rt.state, "error": rt.error,
                      "source": None if st is None else {"state": st.state.value, "connected": st.connected,
                                                         "subscriptions": st.subscriptions, "snapshot_ts": st.snapshot_ts_ms,
                                                         "errors": st.errors[-3:]},
                      "charts": sorted(rt.router.flows) if rt.router else [],
                      "clients": {u: len(c) for u, c in rt.clients.items() if c},
                      "msg_rate": round(rt.msg_rate, 1), "latency_ms": rt.latency_ms,
                      "recorder": rt.recorder.status() if rt.recorder else None,
                      "replay": rt.source.replay_info() if rt.mode == "replay" else None}
        return res

    # ------------------------------------------------------------------------------- expiries
    @r.get("/expiries/{symbol}")
    async def expiries(symbol: str, mode: str = "live"):
        rt = rt_or_404(symbol, mode)
        u = symbol.upper()
        if rt.mode == "replay":
            return {"underlying": u, "selected": [e.isoformat() for e in rt.selections.get(u, [])], "scores": []}
        await svc.open_chart(rt, u)
        return rt.selector.last[u].to_dict()

    async def _pin(symbol: str, body: dict, op: str):
        rt = rt_or_404(symbol)
        u = symbol.upper()
        if op == "reset":
            rt.selector.reset(u)
        else:
            e = _d(body.get("expiry"))
            (rt.selector.pin if op == "pin" else rt.selector.unpin)(u, e)
        await svc.open_chart(rt, u)
        sel = await rt.expiry_svc.refresh(u, force_notify=True)
        return sel.to_dict()

    @r.post("/expiries/{symbol}/pin")
    async def pin(symbol: str, body: dict = Body(...)):
        return await _pin(symbol, body, "pin")

    @r.post("/expiries/{symbol}/unpin")
    async def unpin(symbol: str, body: dict = Body(...)):
        return await _pin(symbol, body, "unpin")

    @r.post("/expiries/{symbol}/reset")
    async def reset(symbol: str):
        return await _pin(symbol, {}, "reset")

    # -------------------------------------------------------------------------------- candles
    @r.get("/candles/{symbol}")
    async def candles(symbol: str, tf: str = Query("1m", pattern=TF_PATTERN),
                      frm: int | None = Query(None, alias="from"), to: int | None = None, cells: bool = False,
                      approx: bool = False, mode: str = "live", expiries: str | None = None):
        rt = rt_or_404(symbol, mode)
        await svc.open_chart(rt, symbol)
        now = rt.now_ms()
        to = to or now + 60_000
        frm = frm or to - 3 * 86_400_000
        if to - frm > MAX_RANGE_DAYS[tf] * 86_400_000:
            raise HTTPException(400, f"range too large for {tf} (max {MAX_RANGE_DAYS[tf]} days)")
        exps = [_d(x) for x in expiries.split(",")] if expiries else None
        return await svc.candles(rt, symbol, tf, frm, to, cells, approx, exps)

    @r.get("/profile/{symbol}")
    async def profile(symbol: str, tf: str = Query("1m", pattern=TF_PATTERN),
                      frm: int | None = Query(None, alias="from"), to: int | None = None,
                      expiries: str | None = None, mode: str = "live"):
        """Candle profiles (docs/SPEC.md "CANDLE PROFILE") of the candles in range, oldest first."""
        rt = rt_or_404(symbol, mode)
        f = await svc.open_chart(rt, symbol)
        exps = [_d(x) for x in expiries.split(",")] if expiries else None
        return {"symbol": symbol.upper(), "tf": tf, "unit": svc.s.orderflow.quantity_unit,
                "profiles": f.profile_series(tf, frm or 0, to, exps) if tf in svc.s.orderflow.timeframes else []}

    @r.get("/breakdown/{symbol}")
    async def breakdown(symbol: str, price: float, expiries: str | None = None, mode: str = "live", limit: int = 50):
        rt = rt_or_404(symbol, mode)
        f = rt.router.flows.get(symbol.upper())
        if f is None or f.ladder is None:
            raise HTTPException(404, "chart not open")
        exps = [_d(x) for x in expiries.split(",")] if expiries else None
        return {"price": price, "rows": f.ladder.breakdown(price, exps, limit)}

    @r.post("/mapping/{symbol}")
    async def mapping(symbol: str, body: dict = Body(...), mode: str = "live"):
        rt = rt_or_404(symbol, mode)
        f = rt.router.flows.get(symbol.upper())
        if f is None:
            raise HTTPException(404, "chart not open")
        try:
            f.set_mapping_mode(body.get("mode", ""))
        except ValueError:
            raise HTTPException(400, "mode must be implied or strike")
        f.recompute(rt.now_ms(), force=True)
        for c in rt.clients.get(f.u, ()):
            c.need_snapshot = True
        return {"symbol": f.u, "mapping_mode": f.mapping_mode}

    # ---------------------------------------------------------------------------- approx history
    @r.post("/approx/{symbol}")
    async def approx_start(symbol: str, day: str = Query(..., alias="date")):
        rt = rt_or_404(symbol)
        if rt.approx is None:
            raise HTTPException(400, "approximate footprint is India-only and must be enabled in settings")
        j = rt.approx.enqueue(symbol, _d(day))
        return j.__dict__ | {"day": j.day.isoformat()}

    @r.get("/approx/{symbol}")
    async def approx_status(symbol: str, day: str = Query(..., alias="date")):
        rt = rt_or_404(symbol)
        j = rt.approx.jobs.get((symbol.upper(), _d(day))) if rt.approx else None
        if j is None:
            return {"state": "none"}
        return j.__dict__ | {"day": j.day.isoformat()}

    # ---------------------------------------------------------------------------------- replay
    @r.get("/replay/dates")
    async def replay_dates():
        return svc.replay_dates()

    @r.post("/replay/start")
    async def replay_start(body: dict = Body(...)):
        market = body.get("market", "india")
        if market not in ("india", "crypto"):
            raise HTTPException(400, "market must be india or crypto")
        try:
            rt = await svc.start_replay(market, _d(body.get("date")), float(body.get("speed", 1)))
        except FileNotFoundError as e:
            raise HTTPException(404, str(e))
        return {"underlyings": rt.source.store.underlyings(), **rt.source.replay_info()}

    @r.post("/replay/control")
    async def replay_control(body: dict = Body(...)):
        rt = svc.runtimes.get("replay")
        if rt is None:
            raise HTTPException(404, "no replay running")
        op = body.get("op")
        src = rt.source
        if op == "pause":
            src.pause()
        elif op == "resume":
            src.resume()
        elif op == "speed":
            src.set_speed(float(body.get("speed", 1)))
        elif op == "seek":
            src.seek(int(body["to_ms"]))
        else:
            raise HTTPException(400, "op must be pause | resume | speed | seek")
        return src.replay_info()

    @r.post("/replay/stop")
    async def replay_stop():
        await svc.stop_replay()
        return {"stopped": True}

    # ------------------------------------------------------------------------------- websocket
    @r.websocket("/stream/{symbol}")
    async def stream(ws: WebSocket, symbol: str, mode: str = "live", tf: str = "1m"):
        await ws.accept()
        try:
            rt = svc.runtime_for(symbol, mode)
        except KeyError as e:
            await ws.send_bytes(orjson.dumps({"type": "error", "error": str(e)}))
            await ws.close(code=4404)
            return
        u = symbol.upper()
        await svc.open_chart(rt, u)
        c = Client(u, tf if tf in CHART_TIMEFRAMES else "1m")
        rt.clients.setdefault(u, set()).add(c)

        async def sender():
            while True:
                m = await c.q.get()
                await ws.send_bytes(orjson.dumps(m, option=orjson.OPT_NON_STR_KEYS | orjson.OPT_SERIALIZE_NUMPY))

        task = asyncio.create_task(sender())
        try:
            while True:
                msg = orjson.loads(await ws.receive_text())
                op = msg.get("op")
                if op == "ping":
                    c.push({"type": "pong", "t": msg.get("t"), "server_t": int(time.time() * 1000)})
                elif op == "tf" and msg.get("tf") in CHART_TIMEFRAMES:
                    c.tf, c.need_snapshot = msg["tf"], True
                elif op == "expiries":
                    lst = msg.get("list")
                    c.expiries = [date.fromisoformat(x) for x in lst] if lst else None
                    c.need_snapshot = True
                elif op == "mapping" and msg.get("mode") in ("implied", "strike"):
                    f = rt.router.flows.get(u)
                    if f is not None:
                        f.set_mapping_mode(msg["mode"])
                        f.recompute(rt.now_ms(), force=True)
                        for other in rt.clients.get(u, ()):
                            other.need_snapshot = True
                elif op == "snapshot":
                    c.need_snapshot = True
        except (WebSocketDisconnect, RuntimeError, orjson.JSONDecodeError, ValueError):
            pass
        finally:
            task.cancel()
            rt.clients.get(u, set()).discard(c)
            svc.close_chart_later(rt, u)

    return r
