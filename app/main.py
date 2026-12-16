"""FastAPI app: REST + WS /live + the order-flow API + the built web app (web/dist), one process.

Screens: Home (index quotes), Option Chain (NSE/BSE indices + MCX commodities, live S/R), Compare
(index / stock vs its futures, Nubra history on demand) and Order Flow. Live data only: nothing is stored.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import date, datetime

import orjson
from fastapi import Body, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse, Response

from . import settings as settings_mod
from . import tradingcal
from .chain import nearest_future, spot_id
from .compare import COMPARE_TF, LIMITS as COMPARE_LIMITS, CompareService, Unsupported
from .core import LiveCore
from .futures import MISSING_NOT_RETURNED, active_futures, spot_instrument
from .futures import basis as futures_basis, missing_reason as futures_missing_reason, summary as futures_summary_of
from .security import COOKIE, ApiMiddleware, key_ok, supplied_key
from .settings import IST, ROOT

log = logging.getLogger("api")
WEB_DIST = ROOT / "web" / "dist"


class JSON(Response):
    media_type = "application/json"

    def render(self, content) -> bytes:
        return orjson.dumps(content, option=orjson.OPT_NON_STR_KEYS | orjson.OPT_SERIALIZE_NUMPY)


def create_app(s: settings_mod.Settings | None = None) -> FastAPI:
    s = s or settings_mod.load()
    from .orderflow.api import make_router as orderflow_router
    from .orderflow.config import load_settings as orderflow_settings
    from .orderflow.service import OrderFlowService
    of_settings = orderflow_settings()
    core = LiveCore(s, mcx_session=of_settings.sessions.get("MCX", ("09:00", "23:55")))
    # ORDERFLOW_MARKETS="" turns the order-flow chart off (tests); default: NSE / BSE / MCX via Nubra
    of_markets = ("india",) if os.getenv("ORDERFLOW_MARKETS", "india").strip() == "india" else ()
    orderflow = OrderFlowService(of_settings, app_settings=s, rec=core, markets=of_markets)
    compare = CompareService(core)

    @asynccontextmanager
    async def lifespan(app):
        await core.start()
        await orderflow.start()
        yield
        await orderflow.stop()
        await core.stop()

    app = FastAPI(title="Market Desk", lifespan=lifespan, default_response_class=JSON)
    app.state.core = core
    app.add_middleware(ApiMiddleware, api_key=s.api_key, admin_key=s.admin_key,
                       rate=float(s.c("api", "rate_limit_per_sec", default=30)))

    def today() -> date:
        return datetime.now(IST).date()

    def expiry_or_first(symbol: str, expiry: str | None) -> date:
        if expiry:
            try:
                return date.fromisoformat(expiry)
            except ValueError:
                raise HTTPException(400, "expiry must be YYYY-MM-DD")
        exps = core.expiries(symbol)
        if not exps:
            note = f" - {core.master.note}" if core.master.incomplete else ""
            raise HTTPException(503 if core.master.incomplete or not core.nubra_ready else 404,
                                f"no active expiries for {symbol}{note}")
        return date.fromisoformat(exps[0])

    # ------------------------------------------------------------ meta
    @app.get("/api/config")
    async def config():
        return {**s.public(), "indices": s.c("india", "indices", default=[]), "stocks": core.stocks(),
                "commodities": s.c("mcx", "commodities", default=[])}

    @app.get("/api/startup-symbols")
    async def startup_symbols():
        return core.startup_options()

    @app.put("/api/startup-symbols")
    async def update_startup_symbols(body: dict = Body(...)):
        try:
            return core.save_startup_symbols(body.get("nse_symbols"), body.get("mcx_symbols"),
                                             body.get("mode", "custom"))
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.put("/api/session-group")
    async def session_group(body: dict = Body(...)):
        """Home page group: NSE | MCX | NIFTY50 | BANKNIFTY | ALL. Loads its instruments until the next clock switch."""
        if not core.nubra_ready:
            raise HTTPException(503, "waiting for the Nubra login")
        try:
            core.set_group(str(body.get("group", "")))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"group": core.group_override or core.scheduled_group}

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
        st = core.status()
        return {"ok": True, "env": core.env, "login": st["login"], "feeds": {k: v.get("state") for k, v in st["feeds"].items()}}

    @app.get("/api/status")
    async def status():
        return core.status()

    @app.get("/api/market")
    async def market():
        out = {"status": tradingcal.market_status(datetime.now(IST), s.session_open, s.session_close), "indices": []}
        for name in s.c("india", "indices", default=[]):
            if name not in core.loaded_symbols:
                continue
            iid = spot_id(core.master, name)
            st = (core.live.snapshot(iid) if iid else None) or {}
            ltp, pc = st.get("ltp"), st.get("prev_close")
            out["indices"].append({"name": name, "id": iid, "ltp": ltp, "prev_close": pc,
                                   "chg": (ltp - pc) if ltp and pc else None,
                                   "chg_pct": ((ltp - pc) / pc * 100) if ltp and pc else None})
        return out

    @app.get("/api/overview")
    async def overview():
        """Every underlying with live S/R detection (indices, stocks, MCX): price, day change and the current
        support / resistance (strike + state) of its nearest expiry. One row per symbol, for the Home page."""
        indices = set(s.c("india", "indices", default=[]))
        mcx = set(s.c("mcx", "commodities", default=[]))
        basis = core.sr.default_basis
        rows = []
        for sym in core.chain_symbols():
            iid = spot_id(core.master, sym)
            if iid is None:                                  # MCX: the nearest future is the price
                fut = nearest_future(core.master, sym, today())
                iid = fut.instrument_id if fut else None
            st = (core.live.snapshot(iid) if iid else None) or {}
            ltp, pc = st.get("ltp"), st.get("prev_close")
            exps = core.universe.active_expiries.get(sym, []) if core.universe and sym in core.loaded_symbols else []
            e = core.sr.engines.get(core.sr.key(sym, exps[0], basis)) if exps else None
            cur = e.current(int(time.time() * 1000)) if e is not None and e.price is not None else {}
            side = lambda x: {"strike": x.get("strike"), "state": (x.get("state") or {}).get("code")} if x else None
            rows.append({"symbol": sym, "segment": "INDEX" if sym in indices else "MCX" if sym in mcx else "STOCK",
                         "loaded": sym in core.loaded_symbols, "in_group": sym in core.scheduled_symbols,
                         "id": iid, "ltp": ltp, "chg_pct": ((ltp - pc) / pc * 100) if ltp and pc else None,
                         "expiry": exps[0] if exps else None,
                         "resistance": side(cur.get("resistance")), "support": side(cur.get("support"))})
        return {"rows": rows, "group": core.group_override or core.scheduled_group, "market_open": core.india_open(), "ts": int(time.time() * 1000)}

    # ------------------------------------------------------------ instruments
    @app.get("/api/search")
    async def search(q: str = Query(..., min_length=1), limit: int = Query(30, le=100)):
        return [i.to_dict() for i in core.master.search(q, limit)]

    @app.get("/api/expiries")
    async def expiries(symbol: str):
        sym = symbol.upper()
        if not core.nubra_ready:
            return []
        await core.load_symbol(sym)
        return core.expiries(sym)

    @app.get("/api/futures/summary")
    async def futures_summary(symbol: str = Query(..., min_length=1, max_length=40)):
        """Active futures of an index / stock / commodity: price, day change, basis vs the index, days left.
        Called when the user clicks Futures: one REST price per contract, nothing is subscribed."""
        sym = symbol.upper().strip()
        if not core.nubra_ready:
            raise HTTPException(503, "waiting for the Nubra login")
        n, items = int(s.c("india", "futures_expiries", default=3)), list(core.master.items.values())
        futs, spot = active_futures(items, sym, today(), n), spot_instrument(items, sym)
        if spot is None and not futs:
            raise HTTPException(404, f"no index/spot or futures for {sym}")
        live_spot = spot is not None and (core.live.snapshot(spot.instrument_id) or {}).get("ltp") is not None
        got = await core.fetch_prices(sym, futs + ([spot] if spot is not None and not live_spot else []))
        state = lambda iid: got.get(iid) or core.live.snapshot(iid)
        open_ = core.market_open_for_symbol(sym)
        out = futures_summary_of(sym, items, state, lambda iid: (core.live.snapshot(iid) or {}).get("prev_close"),
                                 {i.instrument_id for i in items if i.underlying == sym}, today(), open_, n)
        for f in out["futures"]:
            if f["price"] is None:
                f["missing"] = f["basis_missing"] = MISSING_NOT_RETURNED
        return {**out, "market_open": open_, "server_ts": int(time.time() * 1000)}

    @app.get("/api/arbitrage")
    async def arbitrage():
        """Stock vs nearest active future, for the live arbitrage spread scanner."""
        items = list(core.master.items.values())
        symbols = core.stocks()
        stocks = {}
        futures = {}
        for inst in items:
            if inst.kind == "stock" and inst.underlying in symbols:
                # Prefer NSE if the master contains the same equity on multiple exchanges.
                if inst.underlying not in stocks or inst.exchange == "NSE":
                    stocks[inst.underlying] = inst
            elif inst.kind == "future" and inst.underlying in symbols and inst.expiry and inst.expiry >= today():
                futures.setdefault(inst.underlying, []).append(inst)
        subs = core.universe.ids() if core.universe else set()
        open_ = core.india_open()
        asof = today()
        rows = []
        for sym in symbols:
            spot_inst = stocks.get(sym)
            active = sorted((f for f in futures.get(sym, []) if f.expiry >= asof), key=lambda f: f.expiry)
            future = active[0] if active else None
            spot_state = (core.live.snapshot(spot_inst.instrument_id) or {}) if spot_inst else {}
            future_state = (core.live.snapshot(future.instrument_id) or {}) if future else {}
            stock_price, future_price = spot_state.get("ltp"), future_state.get("ltp")
            points, pct = futures_basis(future_price, stock_price)
            stock_missing = futures_missing_reason(spot_inst.instrument_id in subs, stock_price is not None, open_) if spot_inst else "stock instrument unavailable"
            future_missing = futures_missing_reason(future.instrument_id in subs, future_price is not None, open_) if future else "no active future"
            rows.append({"symbol": sym, "stock_price": stock_price, "stock_id": spot_inst.instrument_id if spot_inst else None,
                         "future_price": future_price, "future_id": future.instrument_id if future else None,
                         "future_label": future.expiry.strftime("%b").upper() + " FUT" if future else None,
                         "expiry": future.expiry.isoformat() if future else None,
                         "difference_points": points, "difference_pct": pct,
                         "missing": None if points is not None else (future_missing or stock_missing or "no index/spot price")})
        return {"rows": rows, "market_open": open_, "server_ts": int(time.time() * 1000)}

    # ------------------------------------------------------------ option chain + support / resistance
    @app.get("/api/chain/live")
    async def chain_live(symbol: str, expiry: str | None = None, basis: str = Query("spot", pattern="^(spot|future)$")):
        sym = symbol.upper()
        await core.load_symbol(sym, expiry)
        if basis == "future":
            await core.load_future_basis(sym)
        return core.chain(sym, expiry_or_first(sym, expiry), basis)

    @app.get("/api/sr/current")
    async def sr_current(symbol: str, expiry: str | None = None, basis: str = Query("spot", pattern="^(spot|future)$")):
        sym = symbol.upper()
        await core.load_symbol(sym, expiry)
        if basis == "future":
            await core.load_future_basis(sym)
        cur = core.sr.current(sym, expiry_or_first(sym, expiry).isoformat(), basis)
        if cur is None or cur.get("price") is None:
            raise HTTPException(503, "support/resistance not available yet (waiting for chain data)")
        return cur

    @app.get("/api/sr/story")
    async def sr_story(symbol: str, expiry: str | None = None):
        sym = symbol.upper()
        return core.sr.story(sym, expiry_or_first(sym, expiry).isoformat())

    @app.get("/api/depth/snapshot")
    async def depth_snapshot(instrument: str):
        if core.master.get(instrument) is None:
            raise HTTPException(404, f"unknown instrument {instrument}")
        b = core.live.depth_snapshot(instrument)
        if b is None:
            raise HTTPException(404, "no depth received yet for this instrument")
        return {**b, "levels": max(len(b["bids"]), len(b["asks"]))}

    # ------------------------------------------------------------ compare (Nubra history on demand, cached briefly)
    @app.get("/api/compare/limits")
    async def compare_limits():
        return {"timeframes": list(COMPARE_TF), "sources": COMPARE_LIMITS, "max_bars": 5000, "status": compare.status()}

    @app.get("/api/compare/candles")
    async def compare_candles(instrument: str = Query(..., max_length=120), tf: str = "5m",
                              frm: int = Query(..., alias="from"), to: int = Query(...)):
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

    # ------------------------------------------------------------ websocket
    @app.websocket("/live")
    async def live(ws: WebSocket):
        if s.api_key and not (key_ok(s.api_key, supplied_key(ws)) or key_ok(s.admin_key, supplied_key(ws))):
            await ws.close(code=4401)
            return
        await ws.accept()
        c = core.hub.add()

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
                    core.hub.handle(c, msg)
        except (WebSocketDisconnect, RuntimeError, orjson.JSONDecodeError):
            pass
        finally:
            task.cancel()
            core.hub.remove(c)

    app.state.orderflow = orderflow
    app.include_router(orderflow_router(orderflow))    # before the SPA catch-all below
    from .replay import ReplayService, make_router as replay_router
    app.include_router(replay_router(ReplayService(core, orderflow)))

    # ------------------------------------------------------------ web app
    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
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
