"""FastAPI app: REST + WS /live + the built web app (web/dist), one process."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, time as dtime, timezone
from pathlib import Path

import orjson
from fastapi import Body, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse

from . import settings as settings_mod
from . import tradingcal
from .analytics import chain_analytics
from .candles import MAX_CANDLES, TIMEFRAMES, columnar
from .chain import options_of, spot_id
from .core import Recorder
from .depth import cumulative, stats as depth_stats
from .compare import COMPARE_TF, LIMITS as COMPARE_LIMITS, CompareService, Unsupported
from .futures import active_futures, spot_instrument, summary as futures_summary_of
from .schedules import Schedule
from .security import COOKIE, ApiMiddleware, key_ok, supplied_key
from .settings import IST, ROOT

log = logging.getLogger("api")
WEB_DIST = ROOT / "web" / "dist"


ROUND = {"ltp": 2, "bid": 2, "ask": 2, "iv": 2, "delta": 4, "gamma": 6, "theta": 3, "vega": 3, "volume": 0, "oi": 0}


def columnar_series(points: list) -> dict:
    """[[t, {field: v}], ...] -> {"t": [...], field: [...]} with values rounded for transport."""
    out: dict[str, list] = {"t": [p[0] for p in points]}
    for f, nd in ROUND.items():
        col = [p[1].get(f) for p in points]
        if any(v is not None for v in col):
            out[f] = [None if v is None else (int(v) if nd == 0 else round(v, nd)) for v in col]
    return out


class JSON(Response):
    media_type = "application/json"

    def render(self, content) -> bytes:
        return orjson.dumps(content, option=orjson.OPT_NON_STR_KEYS | orjson.OPT_SERIALIZE_NUMPY)


def immutable(content) -> JSON:
    return JSON(content, headers={"x-immutable": "1"})


def create_app(s: settings_mod.Settings | None = None, store=None) -> FastAPI:
    s = s or settings_mod.load()
    rec = Recorder(s, store=store)

    # Options order-flow chart (docs/SPEC.md): shares the recorder's Nubra session, never logs in again
    from .orderflow.api import make_router as orderflow_router
    from .orderflow.config import load_settings as orderflow_settings
    from .orderflow.service import OrderFlowService
    # markets: ORDERFLOW_MARKETS (default "india,crypto"); none in mock mode (order flow is real data only)
    of_markets = tuple(m for m in os.getenv("ORDERFLOW_MARKETS", "" if s.use_mock else "india,crypto").split(",")
                       if m in ("india", "crypto"))
    orderflow = OrderFlowService(orderflow_settings(), app_settings=s, rec=rec, markets=of_markets)

    @asynccontextmanager
    async def lifespan(app):
        await rec.start()
        await orderflow.start()
        yield
        await orderflow.stop()
        await rec.stop()

    app = FastAPI(title="Market Recorder", lifespan=lifespan, default_response_class=JSON)
    app.state.rec = rec
    app.add_middleware(ApiMiddleware, api_key=s.api_key, admin_key=s.admin_key,
                       rate=float(s.c("api", "rate_limit_per_sec", default=30)))

    def today() -> date:
        return datetime.now(IST).date()

    def parse_date(v: str | None) -> date:
        try:
            return date.fromisoformat(v) if v else today()
        except ValueError:
            raise HTTPException(400, "date must be YYYY-MM-DD")

    def inst_or_404(iid: str):
        i = rec.master.get(iid)
        if i is None:
            raise HTTPException(404, f"unknown instrument {iid}")
        return i

    def completed(to_ms: int) -> bool:
        start_today = datetime.combine(today(), dtime(0), IST).timestamp() * 1000
        return to_ms < start_today

    # ------------------------------------------------------------ meta
    @app.get("/api/config")
    async def config():
        return {**s.public(), "timeframes": list(TIMEFRAMES), "max_candles": MAX_CANDLES,
                "indices": s.c("india", "indices", default=[]),
                "crypto": s.c("crypto", "symbols", default=[]),
                "crypto_option_underlyings": s.c("crypto", "option_underlyings", default=[])}

    @app.post("/api/login")
    async def login(request: Request, body: dict = Body(...)):
        """Accepts the viewer key (API_KEY) or the admin password (ADMIN_KEY); remembered 30 days."""
        if not s.api_key and not s.admin_key:
            return {"ok": True, "admin": True}
        k = str(body.get("key", ""))
        admin = key_ok(s.admin_key, k)
        if not (admin or key_ok(s.api_key, k)):
            raise HTTPException(401, "wrong password")
        r = JSON({"ok": True, "admin": admin})
        secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        r.set_cookie(COOKIE, k, httponly=True, samesite="strict", secure=secure, max_age=30 * 86400)
        return r

    @app.get("/api/health")
    async def health():
        st = rec.status()
        ok = st["pipeline"]["insert_errors"] == 0 or st["pipeline"]["wal_segments"] < 100
        return {"ok": ok, "env": rec.env, "mock": s.use_mock, "login": st["login"],
                "feeds": {k: v.get("state") for k, v in st["feeds"].items()},
                "wal_segments": st["pipeline"]["wal_segments"]}

    @app.get("/api/status")
    async def status():
        return rec.status()

    @app.get("/api/market")
    async def market():
        now = datetime.now(IST)
        ms = tradingcal.market_status(now, s.session_open, s.session_close)
        if s.use_mock:
            ms = {**ms, "open": True, "mock": True}
        out = {"status": ms, "indices": [], "crypto": []}
        for name in s.c("india", "indices", default=[]):
            iid = spot_id(rec.master, name)
            st = rec.live.snapshot(iid) if iid else None
            out["indices"].append(_quote(name, iid, st))
        for sym in s.c("crypto", "symbols", default=[]):
            iid = f"BINANCE:SPOT:{sym}"
            out["crypto"].append(_quote(sym, iid, rec.live.snapshot(iid)))
        return out

    def _quote(name, iid, st):
        st = st or {}
        ltp, pc = st.get("ltp"), st.get("prev_close")
        a = rec.anchors.prev_close.get(iid or "") or {}
        pc = pc or a.get("ltp")
        return {"name": name, "id": iid, "ltp": ltp, "prev_close": pc,
                "chg": (ltp - pc) if ltp and pc else None, "chg_pct": ((ltp - pc) / pc * 100) if ltp and pc else None}

    # ------------------------------------------------------------ futures (docs: app/futures.py)
    def _fut_symbol(symbol: str) -> tuple[str, bool]:
        sym = symbol.upper().strip()
        base = sym.removesuffix("USDT")
        if rec.master.get(f"BINANCE:SPOT:{base}USDT") and not rec.master.get(f"NSE:{sym}") and not rec.master.get(f"BSE:{sym}"):
            return base, True
        return sym, False

    def _fut_ctx(crypto: bool):
        subs = rec.universe.ids() if rec.universe else set()
        today_ = datetime.now(timezone.utc).date() if crypto else today()
        return subs, today_, (True if crypto else rec.india_open())

    def _prev_close(iid: str):
        return (rec.anchors.prev_close.get(iid) or {}).get("ltp")

    @app.get("/api/futures/summary")
    async def futures_summary(symbol: str = Query(..., min_length=1, max_length=40)):
        """Every active future of `symbol` (index, stock or crypto base) with price, day change,
        difference vs the index/spot (basis_points = future - index, basis_pct) and days to expiry."""
        sym, crypto = _fut_symbol(symbol)
        subs, d, open_ = _fut_ctx(crypto)
        n = int(s.c("india", "futures_expiries", default=3))
        out = futures_summary_of(sym, rec.master.items.values(), rec.live.snapshot, _prev_close, subs, d, open_, n)
        if out["spot"] is None and not out["futures"]:
            raise HTTPException(404, f"no index/spot or futures for {sym}")
        return {**out, "crypto": crypto, "market_open": open_, "server_ts": int(time.time() * 1000)}

    @app.get("/api/futures/debug")
    async def futures_debug():
        """Resolved futures instrument keys per symbol with subscription status and last tick time
        (shown on the /debug/futures page)."""
        ind, stocks, crypto = rec.futures_symbols()
        n = int(s.c("india", "futures_expiries", default=3))
        items = list(rec.master.items.values())
        subs = rec.universe.ids() if rec.universe else set()

        def row(i):
            st = rec.live.snapshot(i.instrument_id) or {}
            return {"id": i.instrument_id, "kind": i.kind, "source": i.source, "ref_id": i.ref_id,
                    "expiry": i.expiry.isoformat() if i.expiry else None, "subscribed": i.instrument_id in subs,
                    "depth_levels": i.depth_levels, "ltp": st.get("ltp"), "last_tick_ts": st.get("ts")}

        groups = []
        for grp, syms, is_crypto in (("index", ind, False), ("crypto", crypto, True), ("stock", stocks, False)):
            d = datetime.now(timezone.utc).date() if is_crypto else today()
            for sym in syms:
                sp = spot_instrument(items, sym)
                groups.append({"group": grp, "symbol": sym, "spot": row(sp) if sp else None,
                               "futures": [row(f) for f in active_futures(items, sym, d, n)]})
        return {"server_ts": int(time.time() * 1000), "india_open": rec.india_open(), "mock": s.use_mock, "futures_expiries": n,
                "groups": groups}

    # ------------------------------------------------------------ universe / instruments
    @app.get("/api/universe")
    async def universe():
        u = rec.universe
        if u is None:
            raise HTTPException(503, "universe not built yet")
        counts: dict[str, int] = {}
        for i in u.instruments:
            k = f"{i.source}:{i.kind}"
            counts[k] = counts.get(k, 0) + 1
        return {"counts": counts, "active_expiries": u.active_expiries, "depth_subscriptions": u.depth_count,
                "depth_limit": u.depth_limit, "warnings": u.warnings,
                "indices": [i.to_dict() for i in u.instruments if i.kind == "index"],
                "stocks": sorted(i.underlying for i in u.instruments if i.kind == "stock"),
                "crypto": [i.to_dict() for i in u.instruments if i.kind in ("spot", "perp")]}

    @app.get("/api/search")
    async def search(q: str = Query(..., min_length=1), limit: int = Query(30, le=100)):
        return [i.to_dict() for i in rec.master.search(q, limit)]

    @app.get("/api/instrument")
    async def instrument(id: str):
        return inst_or_404(id).to_dict()

    @app.get("/api/expiries")
    async def expiries(symbol: str, date: str | None = None):
        return rec.expiries(symbol.upper(), parse_date(date))

    @app.get("/api/dates")
    async def dates(symbol: str):
        sid = spot_id(rec.master, symbol.upper()) or f"NSE:{symbol.upper()}"
        prefix = sid.rsplit(":", 1)[0] + ":" + symbol.upper()
        return await rec.store.recorded_dates(rec.env, prefix)

    # ------------------------------------------------------------ chains
    def _expiry(symbol: str, expiry: str | None) -> date:
        if expiry:
            return parse_date(expiry)
        exps = rec.expiries(symbol)
        if not exps:
            raise HTTPException(503 if rec.master.incomplete else 404, f"no active expiries for {symbol}"
                                + (f" - {rec.master.note}" if rec.master.incomplete else ""))
        return date.fromisoformat(exps[0])

    @app.get("/api/chain/live")
    async def chain_live(symbol: str, expiry: str | None = None, basis: str = Query("spot", pattern="^(spot|future)$")):
        sym = symbol.upper()
        return rec.chain(sym, _expiry(sym, expiry), basis)

    @app.get("/api/crypto/chain/live")
    async def crypto_chain(underlying: str, expiry: str | None = None):
        u = underlying.upper()
        if not expiry:
            exps = sorted({i.expiry for i in rec.master.items.values()
                           if i.kind == "option" and i.underlying == u and i.exchange == "BINANCE"})
            if not exps:
                raise HTTPException(404, f"no Binance options for {u}")
            e = exps[0]
        else:
            e = parse_date(expiry)
        ch = rec.chain(u, e, "spot")
        ch["expiries"] = sorted({i.expiry.isoformat() for i in rec.master.items.values()
                                 if i.kind == "option" and i.underlying == u and i.exchange == "BINANCE"})
        return ch

    @app.get("/api/analytics/chain")
    async def analytics(symbol: str, expiry: str | None = None, basis: str = "spot"):
        sym = symbol.upper()
        return chain_analytics(rec.chain(sym, _expiry(sym, expiry), basis))

    # ------------------------------------------------------------ support / resistance (docs/sr-engine-spec.md)
    @app.get("/api/sr/current")
    async def sr_current(symbol: str, expiry: str | None = None, basis: str = Query("spot", pattern="^(spot|future)$")):
        sym = symbol.upper()
        exp = _expiry(sym, expiry).isoformat()
        cur = await rec.sr.current(sym, exp, basis)
        if cur is None or cur.get("price") is None:
            raise HTTPException(503, "support/resistance not available yet (waiting for chain data)")
        return cur

    @app.get("/api/sr/scenario")
    async def sr_scenario():
        """USE_MOCK only: the scripted scenario player (every support and resistance state in turn)."""
        if rec.sr.scenario is None:
            raise HTTPException(404, "the scenario player runs only with USE_MOCK=1")
        return rec.sr.scenario.current()

    @app.get("/api/sr/scenario/story")
    async def sr_scenario_story():
        """USE_MOCK only: the S/R story (events, path, samples) of the scenario player."""
        if rec.sr.scenario is None:
            raise HTTPException(404, "the scenario player runs only with USE_MOCK=1")
        return rec.sr.scenario.story()

    @app.post("/api/sr/scenario/restart")
    async def sr_scenario_restart():
        if rec.sr.scenario is None:
            raise HTTPException(404, "the scenario player runs only with USE_MOCK=1")
        rec.sr.scenario.restart()
        return {"ok": True}

    @app.get("/api/sr/story")
    async def sr_story(symbol: str, expiry: str | None = None, date: str | None = None):
        sym = symbol.upper()
        exp = _expiry(sym, expiry).isoformat()
        d = parse_date(date)
        body = await rec.sr.story(sym, exp, d.isoformat())
        return immutable(body) if d < today() else body

    # ------------------------------------------------------------ candles / depth
    @app.get("/api/candles")
    async def candles(instrument: str, tf: str = "1m", frm: int | None = Query(None, alias="from"),
                      to: int | None = None):
        if tf not in TIMEFRAMES:
            raise HTTPException(400, f"tf must be one of {list(TIMEFRAMES)}")
        inst_or_404(instrument)
        to = to or int(time.time() * 1000)
        frm = frm or to - TIMEFRAMES[tf] * 1000 * MAX_CANDLES
        rows = await rec.store.candles(rec.env, instrument, tf, frm, to, MAX_CANDLES)
        bf = {c["t"] for c in rows if c.get("bf")}
        body = {"instrument": instrument, "tf": tf, **columnar(rows, bf), "more": len(rows) >= MAX_CANDLES}
        return immutable(body) if completed(to) else body

    # ------------------------------------------------------------ compare chart (on demand, never stored)
    compare = CompareService(rec)
    app.state.compare = compare

    @app.get("/api/compare/limits")
    async def compare_limits():
        return {"timeframes": list(COMPARE_TF), "sources": COMPARE_LIMITS, "max_bars": 5000, "status": compare.status()}

    @app.get("/api/compare/candles")
    async def compare_candles(instrument: str = Query(..., max_length=120), tf: str = "5m",
                              frm: int = Query(..., alias="from"), to: int = Query(...)):
        """OHLC for one compare series, fetched from Nubra historical / Binance klines (or the mock) on
        demand, cached in memory for a short time. 422 with a reason when the interval / range is unsupported."""
        try:
            b = await compare.candles(instrument, tf, frm, to)
        except KeyError:
            raise HTTPException(404, f"unknown instrument {instrument}")
        except Unsupported as e:
            raise HTTPException(422, str(e))
        except Exception as e:
            log.warning("compare %s %s: %s", instrument, tf, e)
            raise HTTPException(502, f"could not load {instrument}: {str(e)[:200]}")
        cs = b["candles"]
        return {**{k: v for k, v in b.items() if k != "candles"},
                "t": [c["t"] for c in cs], "o": [c["o"] for c in cs], "h": [c["h"] for c in cs],
                "l": [c["l"] for c in cs], "c": [c["c"] for c in cs], "v": [c.get("v") or 0 for c in cs]}

    @app.get("/api/depth/snapshot")
    async def depth_snapshot(instrument: str):
        inst = inst_or_404(instrument)
        b = rec.live.depth_snapshot(instrument)
        if b is None and rec.mock is not None:
            b = rec.mock.book(instrument, int(time.time() * 1000))
        if b is None:
            raise HTTPException(404, "no depth received yet for this instrument")
        live_n, rec_n, _ = rec.live.policy(instrument)
        return {**b, "levels": max(len(b["bids"]), len(b["asks"])), "max_levels": live_n or None,
                "recorded_levels": rec_n or None,
                "stats": depth_stats(b["bids"], b["asks"]), "cumulative": cumulative(b["bids"], b["asks"])}

    @app.get("/api/depth/history")
    async def depth_history(instrument: str, frm: int = Query(..., alias="from"), to: int = Query(...)):
        inst_or_404(instrument)
        if to - frm > 10 * 60 * 1000 or to <= frm:
            raise HTTPException(400, "depth history window must be > 0 and at most 10 minutes")

        async def chunks():
            t = frm
            while t < to:
                end = min(t + 60_000, to)
                rows = await rec.store.depth_history(rec.env, instrument, t, end)
                yield orjson.dumps(rows) + b"\n"
                t = end
        return StreamingResponse(chunks(), media_type="application/x-ndjson")

    # ------------------------------------------------------------ history
    @app.get("/api/history/chain")
    async def history_chain(symbol: str, expiry: str, date: str, frm: str | None = Query(None, alias="from"),
                            to: str | None = None, res: int = Query(60), strikes: int | None = Query(None, ge=1, le=60)):
        if res not in (1, 60):
            raise HTTPException(400, "res must be 60 or 1")
        sym, d, e = symbol.upper(), parse_date(date), parse_date(expiry)
        t0 = datetime.combine(d, dtime.fromisoformat(frm) if frm else s.session_open, IST)
        t1 = datetime.combine(d, dtime.fromisoformat(to) if to else s.session_close, IST)
        if t1 <= t0:
            raise HTTPException(400, "`to` must be after `from`")
        span = (t1 - t0).total_seconds()
        if res == 1 and span > (1800 if strikes else 600):
            raise HTTPException(400, "1-second windows: max 10 minutes for all strikes, 30 minutes with `strikes`")
        opts = options_of(rec.master, sym, e)
        sid = spot_id(rec.master, sym)
        a_ms, b_ms = int(t0.timestamp() * 1000), int(min(t1, datetime.now(IST)).timestamp() * 1000)
        spot_series = (await rec.store.series(rec.env, [sid], a_ms, b_ms, res)).get(sid, []) if sid else []
        if strikes and opts:
            ref = next((v["ltp"] for _, v in spot_series if v.get("ltp")), None)
            ks = sorted({o.strike for o in opts})
            c = min(range(len(ks)), key=lambda i: abs(ks[i] - ref)) if ref else len(ks) // 2
            keep = set(ks[max(0, c - strikes): c + strikes + 1])
            opts = [o for o in opts if o.strike in keep]
        ids = [o.instrument_id for o in opts]
        data = await rec.store.series(rec.env, ids, a_ms, b_ms, res) if ids else {}
        anchors = await _history_anchors(d, ids, a_ms)
        gaps = [g for g in await rec.store.gaps(rec.env, 500) if g["end"] and g["start"] < b_ms and g["end"] > a_ms]
        body = {"symbol": sym, "expiry": e.isoformat(), "date": d.isoformat(), "res": res, "from": a_ms, "to": b_ms,
                "spot": columnar_series(spot_series), "contracts": [{"id": o.instrument_id, "strike": o.strike, "type": o.option_type,
                                                    "lot": o.lot_size} for o in opts],
                "series": {k: columnar_series(v) for k, v in data.items()}, "anchors": anchors, "gaps": gaps}
        return immutable(body) if d < today() else body

    async def _history_anchors(d: date, ids: list[str], a_ms: int) -> dict:
        rows = await rec.store.anchors_for(rec.env, d.isoformat())
        out: dict[str, dict] = {}
        for r in rows:
            if r["instrument_id"] in ids:
                out.setdefault(r["instrument_id"], {})[r["kind"]] = r
        missing = [i for i in ids if i not in out or len(out[i]) < 2]
        if missing:   # back-dating: derive from stored series (flagged reconstructed)
            o_ms = int(datetime.combine(d, s.session_open, IST).timestamp() * 1000)
            first = await rec.store.series(rec.env, missing, o_ms, o_ms + 120_000, 60)
            prev = tradingcal.prev_trading_day(d)
            pc_ms = int(datetime.combine(prev, s.session_close, IST).timestamp() * 1000)
            last = await rec.store.series(rec.env, missing, pc_ms - 120_000, pc_ms + 1, 60)
            for iid in missing:
                ent = out.setdefault(iid, {})
                if "day_open" not in ent and first.get(iid):
                    ent["day_open"] = {**first[iid][0][1], "ts": first[iid][0][0], "flags": 4}
                if "prev_close" not in ent and last.get(iid):
                    ent["prev_close"] = {**last[iid][-1][1], "ts": last[iid][-1][0], "flags": 4}
        return out

    # ------------------------------------------------------------ recorder
    @app.get("/api/schedules")
    async def schedules():
        return rec.gate.status()

    def _sched(body: dict, sid: int | None) -> Schedule:
        try:
            sc = Schedule(sid, body["group"], body["start_time"], body["end_time"], list(body.get("days", [0, 1, 2, 3, 4])),
                          bool(body.get("enabled", True)), list(body.get("instruments", [])), str(body.get("name", "")))
            rec.schedules.save(sc)
        except (KeyError, ValueError) as ex:
            raise HTTPException(400, f"invalid schedule: {ex}")
        rec.gate.reconcile(datetime.now(IST))     # saving inside the window starts recording now
        return sc

    @app.post("/api/schedules")
    async def create_schedule(body: dict = Body(...)):
        sc = _sched(body, None)
        return {"id": sc.id, "running": sc.id in rec.gate.running}

    @app.put("/api/schedules/{sid}")
    async def update_schedule(sid: int, body: dict = Body(...)):
        if rec.schedules.get(sid) is None:
            raise HTTPException(404, "no such schedule")
        sc = _sched(body, sid)
        return {"id": sc.id, "running": sc.id in rec.gate.running}

    @app.delete("/api/schedules/{sid}")
    async def delete_schedule(sid: int):
        if not rec.schedules.delete(sid):
            raise HTTPException(404, "no such schedule")
        rec.gate.reconcile(datetime.now(IST))
        return {"ok": True}

    @app.get("/api/stats")
    async def stats():
        st = await rec.store.stats(rec.env)
        status = rec.status()
        per_source: dict[str, int] = {}
        now = time.time() * 1000
        for iid, v in rec.live.state.items():
            if now - (v.get("ts") or 0) < 60_000:
                src = "binance" if iid.startswith("BINANCE:") else "nubra"
                per_source[src] = per_source.get(src, 0) + 1
        return {**st, "active_instruments": per_source, "nubra_subscriptions": status["universe"]["depth_subscriptions"],
                "nubra_limit": status["universe"]["depth_limit"], "wal_bytes": status["pipeline"]["wal_bytes"],
                "anchor_coverage": status["anchors"], "pipeline": status["pipeline"]}

    @app.get("/api/gaps")
    async def gaps(limit: int = Query(200, le=2000)):
        return await rec.store.gaps(rec.env, limit)

    @app.get("/api/recording-days")
    async def recording_days(limit: int = Query(60, le=400)):
        return await rec.store.recording_days(rec.env, limit)

    @app.get("/metrics", response_class=PlainTextResponse)
    async def metrics():
        p = rec.pipeline.status()
        lines = [f'md_pipeline_{k} {v}' for k, v in p.items() if isinstance(v, (int, float))]
        lines += [f'md_events_total{{source="{k}"}} {v}' for k, v in rec.live.counts.items()]
        lines += [f'md_ws_clients {len(rec.hub.clients)}',
                  f'md_depth_subscriptions {rec.universe.depth_count if rec.universe else 0}']
        return "\n".join(lines) + "\n"

    # ------------------------------------------------------------ websocket
    @app.websocket("/live")
    async def live(ws: WebSocket):
        if s.api_key and not (key_ok(s.api_key, supplied_key(ws)) or key_ok(s.admin_key, supplied_key(ws))):
            await ws.close(code=4401)
            return
        await ws.accept()
        c = rec.hub.add()

        async def sender():
            while True:
                m = await c.q.get()
                await ws.send_bytes(orjson.dumps(m, option=orjson.OPT_NON_STR_KEYS))

        task = asyncio.create_task(sender())
        try:
            while True:
                msg = orjson.loads(await ws.receive_text())
                if msg.get("op") == "ping":
                    c.push({"pong": msg.get("t")})
                else:
                    rec.hub.handle(c, msg)
        except (WebSocketDisconnect, RuntimeError, orjson.JSONDecodeError):
            pass
        finally:
            task.cancel()
            rec.hub.remove(c)

    app.state.orderflow = orderflow
    app.include_router(orderflow_router(orderflow))    # before the SPA catch-all below

    # ------------------------------------------------------------ web app
    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str, request: Request):
        if path.startswith(("api/", "live")):
            raise HTTPException(404)
        f = (WEB_DIST / path).resolve()
        if path and f.is_file() and WEB_DIST.resolve() in f.parents:
            headers = {"Cache-Control": "public, max-age=31536000, immutable"} if "/assets/" in f"/{path}" else {}
            return FileResponse(f, headers=headers)
        index = WEB_DIST / "index.html"
        if index.exists():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return PlainTextResponse("Web app not built. Run: cd web && npm install && npm run build", status_code=503)

    return app
