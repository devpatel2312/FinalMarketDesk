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
from .chain import change_of, prev_close_of
from .compare import COMPARE_TF, LIMITS as COMPARE_LIMITS, CompareService, Unsupported
from .core import ARBITRAGE, GROUPS, LiveCore
from .day_lines import ChainLines
from .futures import MISSING_NOT_RETURNED, active_futures, spot_instrument
from .futures import basis as futures_basis, missing_reason as futures_missing_reason, summary as futures_summary_of
from .security import COOKIE, ApiMiddleware, key_ok, supplied_key
from .settings import IST, ROOT
from .sr_history import SRHistory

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
    sr_history = SRHistory(core, orderflow)
    chain_lines = ChainLines(orderflow)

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

    @app.post("/api/nubra/relogin")
    async def nubra_relogin():
        """Try the failed Nubra login again now (Home page)."""
        return core.relogin()

    @app.get("/api/market")
    async def market():
        return {"status": tradingcal.market_status(datetime.now(IST), s.session_open, s.session_close)}

    @app.get("/api/quotes")
    async def quotes(group: str = Query("NSE", pattern="^(" + "|".join(GROUPS) + ")$")):
        """Home page: price and day change of a list of instruments. Prices stream only while this is being asked for."""
        core.watch_prices(group)
        indices, mcx = set(s.c("india", "indices", default=[])), set(s.c("mcx", "commodities", default=[]))
        rows = []
        for sym in core.group_symbols(group):
            i = core.price_instrument(sym)
            st = (core.live.snapshot(i.instrument_id) if i else None) or {}
            chg, pct = change_of(st.get("ltp"), prev_close_of(i, st))
            rows.append({"symbol": sym, "segment": "INDEX" if sym in indices else "MCX" if sym in mcx else "STOCK",
                         "ltp": st.get("ltp"), "chg": chg, "chg_pct": pct})
        return {"rows": rows, "ready": core.nubra_ready, "ts": int(time.time() * 1000)}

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
        """Stock vs nearest active future, for the live arbitrage spread scanner (streamed only while it is open)."""
        core.watch_prices(ARBITRAGE)
        symbols = core.stocks()
        subs = set(core.price_items)
        open_ = core.india_open()
        rows = []
        for sym in symbols:
            spot_inst, future = core.price_instrument(sym), core.near_future(sym)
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
    async def chain_live(symbol: str, expiry: str | None = None, strikes: str | None = Query(None, pattern="^(all|near)$"), basis: str = Query("spot", pattern="^(spot|future)$")):
        sym = symbol.upper()
        await core.load_symbol(sym, expiry, None if strikes is None else strikes == "all")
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

    @app.get("/api/chain/line")
    async def chain_line(symbol: str, expiry: date, lo: float, hi: float):
        """PE - CE Delta Wtd OI of the day for the strikes lo..hi (asked for when the total is clicked, see app/day_lines.py)."""
        return await chain_lines.line(symbol.upper(), expiry, lo, hi)

    @app.get("/api/sr/events")
    async def sr_events(symbol: str, expiry: str | None = None):
        sym = symbol.upper()
        """Changes of the levels from the previous close until now (history is loaded on the first call, see app/sr_history.py)."""
        return sr_history.events(sym, expiry_or_first(sym, expiry).isoformat())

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
    replay = ReplayService(core, orderflow)
    app.include_router(replay_router(replay))
    from .last_expiry import LastExpiry
    last_expiry = LastExpiry(replay)

    @app.get("/api/last-expiry")
    async def last_expiry_close(symbol: str, day: str | None = Query(None, alias="date")):
        """Closing price on the last expiry day, for the chart's lines around it (date: a past session)."""
        return await last_expiry.get(symbol, day)

    from .algo_test import AlgoTests, make_router as algo_router
    app.include_router(algo_router(AlgoTests(replay, last_expiry)))

    # The TrueData algo page: the same tests, its days only from TrueData (app/truedata.py), never from Nubra.
    from . import truedata
    td = truedata.Client()
    td_days = truedata.TDDays(td, s.data_dir, core.sr.cfg)
    app.include_router(algo_router(AlgoTests(None, None, td_days, truedata.key, max_days=160, at_once=3), "/api/tdalgo"))

    from .td_replay import TDReplayService
    td_replay = TDReplayService(core, orderflow, td_days)
    app.include_router(replay_router(td_replay, "/api/tdreplay"))

    from .delta_boxes import Store as DeltaBoxes
    live_boxes = DeltaBoxes(replay.dir.parent / "delta_boxes.json")             # the same file as the Nubra historical view's

    @app.get("/api/delta-boxes")
    async def delta_boxes_live(symbol: str, expiry: str | None = None):
        """Custom-delta boxes of the live chain now, and yesterday's closing boxes (app/delta_boxes.py)."""
        sym = symbol.upper()
        await core.load_symbol(sym, expiry)
        chain = core.chain(sym, expiry_or_first(sym, expiry), "spot")
        now = datetime.now(IST)
        return {"state": "done", **live_boxes.answer(sym, now.date(), chain, int(now.timestamp() * 1000))}

    @app.get("/api/delta-boxes/days")
    async def delta_box_days_live(symbol: str, n: int = Query(5, ge=1, le=130)):
        """The closing boxes of the n sessions before today that were seen (live or in the historical view)."""
        sym, today = symbol.upper(), datetime.now(IST).date()
        out = [{"date": x.isoformat(), **got} for x in live_boxes.days(sym, today, n) if (got := live_boxes.data.get(sym, {}).get(x.isoformat()))]
        return {"symbol": sym, "days": out}

    @app.get("/api/tdreplay/last-expiry")
    async def td_last_expiry(symbol: str, day: str = Query(..., alias="date")):
        u, d, _, _ = truedata.key(symbol, day)
        d = date.fromisoformat(d)
        index = truedata.SYMBOLS[u][0]
        last = await td_days.expiries.last(u, d, lambda x: td_days._close(u, index, x))
        return {"symbol": u, "expiry": last.isoformat(), "close": await td_days._close(u, index, last)}

    @app.get("/api/tdalgo/info")
    async def td_info():
        return {"configured": td.configured, "symbols": list(truedata.SYMBOLS), **truedata.calendar(), "months": truedata.MONTHS}

    @app.get("/api/tdalgo/check")
    async def td_check(symbol: str = "NIFTY"):
        if symbol.upper() not in truedata.SYMBOLS:
            raise HTTPException(400, "unknown symbol")
        return await truedata.check(td, td_days, symbol)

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
