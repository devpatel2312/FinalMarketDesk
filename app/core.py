"""LiveCore: Nubra login -> instrument master -> subscription universe -> live feed -> LiveState,
plus the S/R engines and the WebSocket hub. Live data only: nothing is recorded or stored."""
from __future__ import annotations

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time as dtime, timedelta

from . import tradingcal
from .alerts import Alerter
from .chain import build_chain, expiries_of
from .hub import Hub
from .instruments import InstrumentMaster, from_nubra_rows
from .livestate import LiveState
from .models import Event
from .ratelimit import RateLimiter
from .settings import IST, Settings
from .sr_manager import SRManager
from .universe import Universe, build_india, plan_shards

log = logging.getLogger("core")

DAILY_LOGIN = dtime(8, 15)
DAILY_UNIVERSE = dtime(8, 30)
CLOSED_REFRESH_S = 300          # REST snapshot interval while the market is closed (the WebSocket is silent)


class LiveCore:
    def __init__(self, s: Settings):
        self.s = s
        self.env = s.env
        self.alerter = Alerter(s)
        self.master = InstrumentMaster(s, self._load_master, self._exchanges)
        self.history_limiter = RateLimiter(60, 60)       # Nubra historical API: shared by Compare + order flow
        self.live = LiveState(self.master, int(s.c("depth", "max_levels", default=20)))
        self.sr = SRManager(self)
        self.hub = Hub(self.live, self.chain, sr_payload=self.sr.ws_payload)
        self.universe: Universe | None = None
        self.session = None
        self.feed = None
        self.nubra_ready = False
        self.started_at = int(time.time() * 1000)
        self.errors: dict[str, str] = {}
        self._tasks: list[asyncio.Task] = []
        self._refdata_prev: tuple[str, str, list] | None = None       # (fetched on, list date, rows)

    # ------------------------------------------------------------ instruments
    def chain_symbols(self) -> list[str]:
        """Underlyings with an option chain and S/R: NSE/BSE indices, Nifty 50 / Bank Nifty stocks, MCX commodities."""
        return list(dict.fromkeys(list(self.s.c("india", "indices", default=[])) + self.stocks()
                                  + list(self.s.c("mcx", "commodities", default=[]))))

    def stocks(self) -> list[str]:
        return sorted(set(self.s.c("india", "nifty50", default=[])) | set(self.s.c("india", "banknifty", default=[])))

    def _exchanges(self) -> list[str]:
        idx = self.s.c("india", "index_exchange", default={"NIFTY": "NSE"})
        return sorted(set(idx.values()) | {"NSE"} | ({"MCX"} if self.s.c("mcx", "commodities", default=[]) else set()))

    def _load_master(self):
        """Nubra's contract list. The SDK downloads refdata/<today> once at login; just after midnight or on
        a holiday that list can be empty. Then download today's again, and if Nubra has not published it yet,
        use the most recent earlier list (ref ids do not change between days; expired contracts are filtered
        by expiry everywhere) and mark the master provisional so it keeps checking for today's."""
        from nubra_python_sdk.refdata.instruments import InstrumentData
        idx = self.s.c("india", "index_exchange", default={"NIFTY": "NSE"})
        sdk = self.session.sdk

        def from_sdk() -> list[dict]:
            return [r for ex in self._exchanges()
                    for r in self.session.call(InstrumentData(sdk).get_instruments_dataframe, exchange=ex).to_dict("records")]

        has_opt = lambda rows: any(str(r.get("derivative_type") or "").upper() == "OPT" for r in rows)
        rows = from_sdk()
        if not has_opt(rows):
            log.info("Nubra contract list in the SDK has no options - downloading today's list again")
            try:
                self.session.call(sdk._get_instruments)
                rows = from_sdk()
            except Exception as e:
                log.warning("Nubra refdata download failed: %s", str(e)[:200])
        if not has_opt(rows):
            day, older = self._refdata_previous(sdk)
            if older:
                rows = older
                self.master.provisional = (f"Nubra has not published today's contract list yet; using the list of {day}. "
                                           "Checking every 10 minutes.")
        return from_nubra_rows(rows, idx)

    def _refdata_previous(self, sdk) -> tuple[str, list[dict]]:
        """The most recent non-empty Nubra refdata list of the last 7 days (fetched once a day)."""
        import requests
        today = date.today()
        if self._refdata_prev and self._refdata_prev[0] == today.isoformat():
            return self._refdata_prev[1], self._refdata_prev[2]
        headers = dict(getattr(sdk, "HEADERS", None) or type(sdk).HEADERS)
        for k in range(1, 8):
            d = (today - timedelta(days=k)).isoformat()
            rows: list[dict] = []
            for ex in self._exchanges():
                url = f"{sdk.API_BASE_URL}/refdata/refdata/{d}" + ("" if ex == "NSE" else f"?exchange={ex}")
                try:
                    r = self.session.call(requests.get, url, headers=headers, timeout=120)
                except Exception as e:
                    log.warning("Nubra refdata %s (%s) failed: %s", d, ex, str(e)[:150])
                    continue
                data = r.json().get("refdata") if r.status_code == 200 else None
                rows += data if isinstance(data, list) else ([data] if data else [])
            if any(str(x.get("derivative_type") or "").upper() == "OPT" for x in rows):
                log.warning("Nubra contract list for today is empty - using the list of %s (%d rows)", d, len(rows))
                self._refdata_prev = (today.isoformat(), d, rows)
                return d, rows
        return "", []

    # ------------------------------------------------------------ live data
    def on_event(self, ev: Event) -> None:
        self.live.on_event(ev)

    def chain(self, symbol: str, expiry: date, basis: str = "spot") -> dict:
        return build_chain(self.master, self.live.snapshot, symbol, expiry, basis,
                           today=datetime.now(IST).date(), ts=int(time.time() * 1000))

    def expiries(self, symbol: str) -> list[str]:
        if self.universe and symbol in self.universe.active_expiries:
            return self.universe.active_expiries[symbol]
        when = datetime.now(IST).replace(hour=9, minute=15)
        return [e.isoformat() for e in tradingcal.active_expiries(expiries_of(self.master, symbol), when,
                                                                  self.s.c("india", "roll_on", default="last_expiry_day"))]

    def india_open(self) -> bool:
        return tradingcal.market_status(datetime.now(IST), self.s.session_open, self.s.session_close)["open"]

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        from .auth import NubraSession
        self.session = NubraSession(self.s, self.alerter)
        self.hub.start()
        self._tasks += [asyncio.create_task(self._boot(), name="nubra-boot"),
                        asyncio.create_task(self._jobs(), name="jobs"),
                        asyncio.create_task(self._closed_market_loop(), name="rest-snapshot")]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        if self.feed is not None:
            await self.feed.stop()

    async def _boot(self) -> None:
        """Log in, load the instrument master and start the feed - retrying with backoff, without blocking
        the web server (Nubra's API can be slow)."""
        delay = 60
        while True:
            try:
                await asyncio.wait_for(asyncio.to_thread(self.session.login, "startup"), timeout=180)
                self.errors.pop("login", None)
                await asyncio.wait_for(asyncio.to_thread(self.master.load), timeout=300)
                await self.rebuild_universe("startup")
                self.nubra_ready = True
                log.info("Nubra ready")
                return
            except Exception as e:
                self.errors["login"] = f"Nubra not ready (retrying in {delay}s): {str(e)[:250]}"
                log.warning("Nubra boot failed, retrying in %ss: %s", delay, str(e)[:200])
                await asyncio.sleep(delay)
                delay = min(delay * 2, 600)

    async def rebuild_universe(self, reason: str) -> None:
        spot = {i.underlying: (self.live.snapshot(i.instrument_id) or {}).get("ltp") or i.prev_close
                for i in self.master.items.values() if i.kind in ("index", "stock", "future")}
        self.universe = build_india(list(self.master.items.values()),
                                    {**self.s.c("india", default={}), "commodities": self.s.c("mcx", "commodities", default=[]),
                                     "mcx_option_expiries": self.s.c("mcx", "option_expiries", default=2)},
                                    datetime.now(IST), {k: v for k, v in spot.items() if v}, self.s.c("depth", default={}))
        for w in self.universe.warnings:
            log.warning("universe: %s", w)
        log.info("universe (%s): %d instruments, %d depth subscriptions", reason,
                 len(self.universe.instruments), self.universe.depth_count)
        if self.session is None or self.session.sdk is None:
            return
        from .feeds.nubra import NubraFeed
        if self.feed is None:
            self.feed = NubraFeed(self.session, self.env, self.on_event, self.alerter, market_open=self.india_open)
        try:
            await self.feed.apply(self.universe, plan_shards(self.universe))
            self.errors.pop("nubra_feed", None)
        except Exception as e:
            self.errors["nubra_feed"] = f"{type(e).__name__}: {e}"[:300]
            self.alerter.alert("nubra-feed", f"Nubra feed failed to start: {e}")

    # ------------------------------------------------------------ market closed: REST snapshot
    def _rest_snapshot(self) -> list[Event]:
        """Last prices + option chains from Nubra REST, so the screens show real numbers while the
        WebSocket is silent. Indices, futures and chains first; stops early if Nubra keeps failing."""
        from nubra_python_sdk.marketdata.market_data import MarketData
        from .feeds.nubra import PRICE_DIVISOR
        from .fields import map_payload
        md = MarketData(self.session.sdk)
        now = int(time.time() * 1000)
        px = lambda v: None if v is None else v / PRICE_DIVISOR
        chain_syms = set(self.chain_symbols())
        index_ex = {**self.s.c("india", "index_exchange", default={}),
                    **{c: "MCX" for c in self.s.c("mcx", "commodities", default=[])}}

        def price(i):
            r = self.session.call(md.current_price, i.symbol, exchange=i.exchange)
            return [Event(i.instrument_id, self.env, "nubra", now, now, "snapshot",
                          {"ltp": px(r.price), "prev_close": px(r.prev_close)})]

        def chain(und, e):
            ch = self.session.call(md.option_chain, und, expiry=e.replace("-", ""), exchange=index_ex.get(und, "NSE")).chain
            evs = []
            for o in list(ch.ce or []) + list(ch.pe or []):
                inst = self.master.by_ref.get(o.ref_id)
                if inst is not None:
                    f = map_payload("nubra.option", o)
                    f.pop("ts", None)
                    evs.append(Event(inst.instrument_id, self.env, "nubra", now, now, "greeks", f))
            return evs

        jobs = []   # (priority, fn, args)
        for i in self.universe.instruments:
            if i.kind == "index" or (i.kind == "future" and i.underlying in chain_syms):
                jobs.append((0, price, (i,)))
            elif i.kind in ("stock", "future"):
                jobs.append((2, price, (i,)))
        jobs += [(1, chain, (und, e)) for und, exps in self.universe.active_expiries.items() if und in chain_syms for e in exps]
        jobs.sort(key=lambda j: j[0])
        out: list[Event] = []
        fails = ok = 0
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="nubra-rest") as pool:
            futs = [pool.submit(fn, *args) for _, fn, args in jobs]
            for f in as_completed(futs):
                try:
                    out += f.result()
                    ok += 1
                except Exception as e:
                    fails += 1
                    if fails >= 8 and fails > ok:
                        log.warning("REST snapshot stopped early: Nubra API failing (%s)", str(e)[:120])
                        for g in futs:
                            g.cancel()
                        break
        return out

    async def _closed_market_loop(self) -> None:
        last = 0.0
        while True:
            ready = self.nubra_ready and self.session is not None and self.session.sdk is not None
            if ready and (last == 0.0 or (time.time() - last >= CLOSED_REFRESH_S and not self.india_open())):
                t0 = time.time()
                try:
                    events = await asyncio.to_thread(self._rest_snapshot)
                    for ev in events:
                        self.live.on_event(ev)
                    log.info("REST snapshot: %d instruments refreshed in %.1fs", len(events), time.time() - t0)
                    last = time.time() if events else 0.0
                except Exception as e:
                    log.warning("REST snapshot failed: %s", e)
                    last = time.time() - CLOSED_REFRESH_S + 60
            await asyncio.sleep(5)

    # ------------------------------------------------------------ every second: S/R + daily jobs
    async def _jobs(self) -> None:
        done: set[tuple[str, date]] = set()
        boot = datetime.now(IST)
        for name, t in (("login", DAILY_LOGIN), ("universe", DAILY_UNIVERSE)):
            if boot.time() > t:
                done.add((name, boot.date()))           # no catch-up right after boot
        retry_master = time.time()
        while True:
            await asyncio.sleep(1)
            now = datetime.now(IST)
            try:
                self.sr.tick()
                trading = tradingcal.is_trading_day(now.date())
                if trading and now.time() >= DAILY_LOGIN and ("login", now.date()) not in done and self.session:
                    done.add(("login", now.date()))
                    await asyncio.to_thread(self.session.login, "daily", True)
                if trading and now.time() >= DAILY_UNIVERSE and ("universe", now.date()) not in done and self.nubra_ready:
                    done.add(("universe", now.date()))
                    await asyncio.to_thread(self.master.load, True)
                    await self.rebuild_universe("daily")
                if self.master.incomplete and self.nubra_ready and time.time() - retry_master > 600:
                    retry_master = time.time()
                    await asyncio.wait_for(asyncio.to_thread(self.master.load, True), timeout=300)
                    if not self.master.incomplete:
                        await self.rebuild_universe("instrument list complete")
            except Exception as e:
                log.exception("jobs loop error")
                self.errors["jobs"] = f"{type(e).__name__}: {e}"[:300]

    # ------------------------------------------------------------ status
    def status(self) -> dict:
        feeds = {"nubra": self.feed.refresh_status()} if self.feed is not None and hasattr(self.feed, "refresh_status") else {}
        for k, v in self.errors.items():
            feeds.setdefault(k, {"state": "error"})["error"] = v
        if self.master.incomplete:
            feeds.setdefault("instruments", {"state": "error"})["error"] = self.master.note
        u = self.universe
        return {"env": self.env, "started_at": self.started_at,
                "login": self.session.status() if self.session else {"logged_in": False},
                "feeds": feeds, "market_open": self.india_open(),
                "universe": {"instruments": len(u.instruments) if u else 0, "depth_subscriptions": u.depth_count if u else 0,
                             "warnings": u.warnings if u else [], "active_expiries": u.active_expiries if u else {}},
                "alerts": list(self.alerter.recent)[:20]}
