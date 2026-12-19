"""LiveCore: Nubra login -> instrument master -> subscription universe -> live feed -> LiveState,
plus the S/R engines and the WebSocket hub. Live data only: nothing is recorded or stored."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from datetime import date, datetime, time as dtime, timedelta

from . import tradingcal
from .alerts import Alerter
from .chain import build_chain, change_of, expiries_of, prev_close_of, spot_id
from .hub import Hub
from .instruments import InstrumentMaster, from_nubra_rows
from .livestate import LiveState
from .models import Event
from .ratelimit import RateLimiter, iso_utc
from .settings import IST, Settings
from .sr_manager import SRManager
from .universe import Universe, build_india, plan_shards

log = logging.getLogger("core")

DAILY_LOGIN = dtime(8, 15)
DAILY_UNIVERSE = dtime(8, 30)
RECENTRE_CHECK_S, RECENTRE_MIN_S = 5, 60    # option strikes follow the price: look every 5 s, move at most once a minute
GROUPS = ("NSE", "MCX", "NIFTY50", "BANKNIFTY", "ALL")      # lists of the Home page
ARBITRAGE = "ARBITRAGE"         # price list of the Arbitrage page: every stock and its nearest future
PRICE_IDLE_S = 20               # prices stream only while a page keeps asking for them
CHAIN_IDLE_S = 60               # an option chain is dropped this long after the last page using it was left
CLOSED_REFRESH_S = 1800         # REST snapshot interval while the market is closed (the WebSocket is silent)


class LiveCore:
    def __init__(self, s: Settings, mcx_session: tuple[str, str] = ("09:00", "23:55")):
        self.s = s
        self.env = s.env
        self.alerter = Alerter(s)
        self.master = InstrumentMaster(s, self._load_master, self._exchanges)
        self.history_limiter = RateLimiter(60, 60)       # Nubra historical API: shared by Compare + order flow
        self.live = LiveState(self.master, int(s.c("depth", "max_levels", default=20)))
        self.sr = SRManager(self)
        self.hub = Hub(self.live, self.chain, sr_payload=self.sr.ws_payload)
        self.universe: Universe | None = None
        self.loaded_symbols: set[str] = set()            # option chains in use (opened by a page)
        self.all_strikes: set[str] = set()               # chains shown with every strike instead of ATM +/- N
        self.loaded_at: dict[str, float] = {}            # symbol -> since when its chain (or a further expiry) streams
        self.touched: dict[str, float] = {}              # symbol -> last time a page asked for its chain
        self.price_watch: dict[str, float] = {}          # price list -> watched until
        self.price_feed = None
        self.price_items: dict[str, object] = {}         # instruments of the running price feed
        self._price_rest: dict[str, float] = {}          # instrument -> next REST price when its market is closed
        self._prev_rest: dict[tuple, float] = {}         # (MCX future, day) -> next try for its previous close
        self._near_futures: tuple | None = None
        self._priced: tuple | None = None
        self.future_basis_symbols: set[str] = set()      # chains opened with ATM basis = future
        self.extra_expiries: dict[str, set[str]] = {}    # expiries opened besides the current one
        self._recentre_checked = self._recentred = 0.0
        self._rest_due = False                           # new contracts: refresh the closed-market snapshot now
        self._prev_close: dict[str, tuple[float, float | None]] = {}
        self._future_prices: dict[str, tuple[float, dict]] = {}
        self._future_locks: dict[str, asyncio.Lock] = {}
        self.mcx_session = mcx_session
        self._universe_lock = asyncio.Lock()
        self.session = None
        self.feed = None
        self.nubra_ready = False
        self.boot = {"state": "running", "retry_at": None}             # running | waiting (for the next try) | ready
        self._retry_now = asyncio.Event()
        self._login_job: asyncio.Future | None = None
        self.started_at = int(time.time() * 1000)
        self.errors: dict[str, str] = {}
        self._tasks: list[asyncio.Task] = []
        self._refdata_prev: tuple[str, str, list] | None = None       # (fetched on, list date, rows)

    # ------------------------------------------------------------ instruments
    def chain_symbols(self) -> list[str]:
        """Underlyings with an option chain and S/R: NSE/BSE indices, Nifty 50 / Bank Nifty stocks, MCX commodities."""
        return list(dict.fromkeys(list(self.s.c("india", "indices", default=[])) + self.stocks()
                                  + list(self.s.c("mcx", "commodities", default=[]))))

    def _universe_config(self) -> dict:
        """Restrict the option chain feed to the symbols a page is using."""
        cfg = dict(self.s.c("india", default={}))
        cfg["indices"] = sorted(self.loaded_symbols & set(cfg.get("indices", [])))
        cfg["nifty50"] = sorted(self.loaded_symbols & set(cfg.get("nifty50", [])))
        cfg["banknifty"] = sorted(self.loaded_symbols & set(cfg.get("banknifty", [])))
        cfg["commodities"] = sorted(self.loaded_symbols & set(self.s.c("mcx", "commodities", default=[])))
        # Futures are fetched on click (fetch_prices), not streamed. Only the nearest one is subscribed, and only
        # where it is the price itself: MCX and ATM basis = future.
        stream = set(cfg["commodities"]) | (self.future_basis_symbols & self.loaded_symbols)
        cfg["futures_by_symbol"] = {u: 1 for u in stream}
        cfg["option_strikes"] = int(self.s.c("chain", "strikes", default=10))
        cfg["current_expiry_only"] = bool(self.s.c("chain", "current_expiry_only", default=True))
        cfg["extra_expiries"] = self.extra_expiries
        cfg["all_strikes"] = self.all_strikes
        cfg["mcx_option_expiries"] = self.s.c("mcx", "option_expiries", default=2)
        return cfg

    async def load_symbol(self, symbol: str, expiry: str | None = None, all_strikes: bool | None = None) -> bool:
        """Subscribe one configured underlying (and an expiry other than the current one) when its chain is opened.
        all_strikes: every strike or only ATM +/- N; None = leave it as the page last chose."""
        sym = symbol.upper().strip()
        if sym not in self.chain_symbols() or not self.nubra_ready:
            return False
        self.touched[sym] = time.time()
        async with self._universe_lock:
            if all_strikes is not None and all_strikes != (sym in self.all_strikes):
                (self.all_strikes.add if all_strikes else self.all_strikes.discard)(sym)
                if sym in self.loaded_symbols:
                    await self.rebuild_universe(f"{sym} {'all' if all_strikes else 'near'} strikes")
            if sym not in self.loaded_symbols:
                self.loaded_symbols.add(sym)
                self.loaded_at[sym] = time.time()
                await self.rebuild_universe(f"open {sym}")
            u = self.universe
            if expiry and u and expiry in u.listed_expiries.get(sym, []) and expiry not in u.active_expiries.get(sym, []):
                self.extra_expiries.setdefault(sym, set()).add(expiry)
                self.loaded_at[sym] = time.time()
                await self.rebuild_universe(f"open {sym} {expiry}")
        return True

    async def _drop_idle_chains(self) -> None:
        """Unsubscribe option chains no page uses any more."""
        t = time.time()
        shown = {k.split("|")[0] for c in self.hub.clients for ch in ("chain", "sr") for k in c.subs[ch]}
        idle = {u for u in self.loaded_symbols if u not in shown and t - self.touched.get(u, 0) > CHAIN_IDLE_S}
        if idle:
            async with self._universe_lock:
                self.loaded_symbols -= idle
                self.future_basis_symbols -= idle
                self.all_strikes -= idle
                for u in idle:
                    self.touched.pop(u, None)
                    self.extra_expiries.pop(u, None)
                await self.rebuild_universe(f"left {', '.join(sorted(idle))}")

    # ------------------------------------------------------------ prices only (Home, Arbitrage)
    def group_symbols(self, group: str) -> list[str]:
        """Instruments of a price list, in config order."""
        if group == "NSE":
            return list(self.s.c("india", "indices", default=[]))
        if group == "MCX":
            return list(self.s.c("mcx", "commodities", default=[]))
        if group in ("NIFTY50", "BANKNIFTY"):
            return sorted(self.s.c("india", group.lower(), default=[]))
        return self.stocks() if group == ARBITRAGE else self.chain_symbols()

    def watch_prices(self, group: str) -> None:
        """A page shows this list: stream its prices until PRICE_IDLE_S after the last call."""
        self.price_watch[group] = time.time() + PRICE_IDLE_S

    def near_future(self, symbol: str):
        """Nearest future of a symbol (the NSE one when it is listed twice); the contract list is walked once a day."""
        today = datetime.now(IST).date()
        if self._near_futures is None or self._near_futures[0] is not self.master.items or self._near_futures[1] != today:
            best: dict = {}
            for i in self.master.items.values():
                if i.kind == "future" and i.expiry and i.expiry >= today:
                    k = (i.exchange not in ("NSE", "MCX"), i.expiry)
                    if i.underlying not in best or k < best[i.underlying][0]:
                        best[i.underlying] = (k, i)
            self._near_futures = (self.master.items, today, {u: v[1] for u, v in best.items()})
        return self._near_futures[2].get(symbol)

    def price_instrument(self, symbol: str):
        sid = spot_id(self.master, symbol)
        return self.master.get(sid) if sid else self.near_future(symbol)

    async def _price_loop(self) -> None:
        while True:
            await asyncio.sleep(0.5)
            if not self.nubra_ready:
                continue
            try:
                await self._sync_prices()
                await self._rest_prices()
            except Exception as e:
                log.exception("price loop error")
                self.errors["prices"] = f"{type(e).__name__}: {e}"[:300]
                await asyncio.sleep(5)

    async def _sync_prices(self) -> None:
        t = time.time()
        groups = [g for g, until in list(self.price_watch.items()) if until > t or self.price_watch.pop(g, None) is None]
        want: dict = {}
        for g in groups:
            for u in self.group_symbols(g):
                for i in (self.price_instrument(u), self.near_future(u) if g == ARBITRAGE else None):
                    if i is not None:
                        want[i.instrument_id] = i
        if want.keys() == self.price_items.keys():
            return
        self.price_items = want
        if not want:
            if self.price_feed is not None:
                await self.price_feed.stop()
                self.price_feed = None
            log.info("prices: no page shows them, feed stopped")
            return
        from .feeds.nubra import NubraFeed
        if self.price_feed is None:
            self.price_feed = NubraFeed(self.session, self.env, self.on_event, self.alerter, market_open=lambda: any(
                self.market_open_for_symbol(i.underlying) for i in self.price_items.values()))
        # copies: the depth level of the option chain feed's instruments must not change
        u = Universe([replace(i, depth_levels=5 if i.kind == "future" else 0) for i in want.values()], {})
        try:
            await self.price_feed.apply(u, plan_shards(u))
        except Exception:
            self.price_items = {}                        # try again
            raise
        self.errors.pop("prices", None)
        log.info("prices: %d instruments for %s", len(want), ", ".join(groups))

    async def _rest_prices(self) -> None:
        """Closed markets are silent: ask once per CLOSED_REFRESH_S. MCX futures also need their previous close."""
        t, now = time.time(), datetime.now(IST)
        due = [i for i in self.price_items.values() if self._price_rest.get(i.instrument_id, 0) <= t
               and not self.market_open_for_symbol(i.underlying, now)]
        if due:
            part = due[:6]
            got = await self.fetch_prices("list:" + part[0].instrument_id, part, 0)
            for i in part:
                g = got.get(i.instrument_id)
                self._price_rest[i.instrument_id] = t + (CLOSED_REFRESH_S if g else 120)
                if g:
                    ts = g.pop("ts")
                    self.on_event(Event(i.instrument_id, self.env, "nubra", ts, ts, "snapshot", {k: v for k, v in g.items() if v}))
        mcx = set(self.s.c("mcx", "commodities", default=[]))
        futures = [i for i in self.price_items.values() if i.exchange == "MCX"] + [self.near_future(u) for u in self.loaded_symbols & mcx]
        for i in futures:
            if i is None or (self.live.snapshot(i.instrument_id) or {}).get("prev_close"):
                continue
            day = now.date() if tradingcal.is_trading_day(now.date()) and now.time() >= dtime.fromisoformat(self.mcx_session[0]) \
                else tradingcal.prev_trading_day(now.date())
            if self._prev_rest.get((i.instrument_id, day), 0) > t:
                continue
            self._prev_rest[(i.instrument_id, day)] = t + 600
            pc = await self._daily_close_before(i, day)
            if pc:
                ms = int(t * 1000)
                self.on_event(Event(i.instrument_id, self.env, "nubra", ms, ms, "snapshot", {"prev_close": pc}))

    async def _daily_close_before(self, i, day: date) -> float | None:
        """Last daily close before `day` from Nubra's history."""
        from nubra_python_sdk.marketdata.market_data import MarketData
        from .feeds.nubra import PRICE_DIVISOR
        end = int(datetime.combine(day, dtime(0), IST).timestamp() * 1000)
        req = {"exchange": i.exchange, "type": "FUT", "values": [i.symbol], "fields": ["close"], "startDate": iso_utc(end - 10 * 86_400_000),
               "endDate": iso_utc(end), "interval": "1d", "intraDay": False, "realTime": False}
        try:
            await self.history_limiter.acquire()
            res = await asyncio.to_thread(self.session.call, MarketData(self.session.sdk).historical_data, req)
            pts = [(p.timestamp, p.value) for r in res.result or [] for d in r.values or [] for s in d.values() for p in s.close or [] if p.value]
            pts = [x for x in pts if x[0] // 1_000_000 < end]
            return max(pts)[1] / PRICE_DIVISOR if pts else None
        except Exception as e:
            log.info("previous close of %s: %s", i.symbol, str(e)[:120])
            return None

    def underlying_prices(self) -> dict[str, float]:
        """Underlying -> live price (or previous close): the index / stock, else the nearest future (MCX)."""
        out: dict[str, float] = {}
        today = datetime.now(IST).date()
        key = (id(self.master.items), len(self.master.items), today)
        if self._priced is None or self._priced[0] != key:
            items = [i for i in self.master.items.values() if i.kind in ("index", "stock")
                     or (i.kind == "future" and i.expiry and i.expiry >= today)]
            items.sort(key=lambda i: (i.kind == "future", i.expiry or date.min, i.exchange != "NSE"))
            self._priced = (key, items)
        items = self._priced[1]
        for closing in (False, True):
            for i in items:
                px = i.prev_close if closing else (self.live.snapshot(i.instrument_id) or {}).get("ltp")
                if px:
                    out.setdefault(i.underlying, px)
        return out

    def day_change(self, symbol: str, price: float | None) -> tuple[float | None, float | None]:
        """Change of `price` since the previous close of the symbol (index / stock, or the nearest MCX future)."""
        hit = self._prev_close.get(symbol)
        if hit is None or time.time() - hit[0] > 10:
            sid = spot_id(self.master, symbol)
            inst = self.master.get(sid) if sid else self.near_future(symbol)
            hit = self._prev_close[symbol] = (time.time(), prev_close_of(inst, self.live.snapshot(inst.instrument_id) if inst else None))
        return change_of(price, hit[1])

    async def _recentre(self) -> None:
        """Keep the subscribed strikes around the price."""
        t = time.time()
        if t - self._recentre_checked < RECENTRE_CHECK_S or t - self._recentred < RECENTRE_MIN_S or not self.universe:
            return
        self._recentre_checked = t
        px = self.underlying_prices()
        moved = [u for u in self.universe.windows if self.universe.off_centre(u, px.get(u))]
        if moved:
            async with self._universe_lock:
                self._recentred = time.time()
                await self.rebuild_universe(f"re-centre {', '.join(moved)}")

    async def load_future_basis(self, symbol: str) -> None:
        """Stream the nearest future of a chain whose ATM is picked from the future price."""
        sym = symbol.upper().strip()
        if not await self.load_symbol(sym) or sym in set(self.s.c("mcx", "commodities", default=[])):
            return
        async with self._universe_lock:
            if sym not in self.future_basis_symbols:
                self.future_basis_symbols.add(sym)
                await self.rebuild_universe(f"future basis {sym}")

    async def fetch_prices(self, key: str, instruments: list, max_age_s: float = 3) -> dict[str, dict]:
        """One REST price request per instrument, only when asked (nothing is subscribed).
        instrument_id -> {ltp, prev_close, ts}; instruments Nubra gives no price for are left out."""
        from nubra_python_sdk.marketdata.market_data import MarketData
        from .feeds.nubra import PRICE_DIVISOR
        px = lambda v: None if v is None else v / PRICE_DIVISOR

        def one(i):
            md = MarketData(self.session.sdk)
            try:
                r = self.session.call(md.current_price, i.symbol, exchange=i.exchange)
                if r is not None and r.price:
                    return {"ltp": px(r.price), "prev_close": px(r.prev_close)}
            except Exception as e:
                log.info("price %s: %s", i.instrument_id, str(e)[:120])
            if i.ref_id is None:
                return None
            try:                                         # e.g. MCX: the price endpoint does not know the contract
                b = self.session.call(md.quote, i.ref_id, 1)
                ltp = b.orderBook.last_traded_price if b is not None else None
                return {"ltp": px(ltp)} if ltp else None
            except Exception as e:
                log.warning("quote %s: %s", i.instrument_id, str(e)[:120])
                return None

        async with self._future_locks.setdefault(key, asyncio.Lock()):      # a double click is one request
            hit = self._future_prices.get(key)
            if hit and time.time() - hit[0] < max_age_s:
                return hit[1]
            got = await asyncio.gather(*(asyncio.to_thread(one, i) for i in instruments))
            now = int(time.time() * 1000)
            out = {i.instrument_id: {**g, "ts": now} for i, g in zip(instruments, got) if g}
            self._future_prices[key] = (time.time(), out)
            return out

    def stocks(self) -> list[str]:
        return sorted(set(self.s.c("india", "nifty50", default=[])) | set(self.s.c("india", "banknifty", default=[])))

    def _exchanges(self) -> list[str]:
        idx = self.s.c("india", "index_exchange", default={"NIFTY": "NSE"})
        return sorted(set(idx.values()) | {"NSE"} | ({"MCX"} if self.s.c("mcx", "commodities", default=[]) else set()))

    def _load_master(self):
        """Nubra's contract list, asked for when today's is not saved yet (not at every login, app/refdata.py). Just after
        midnight or on a holiday it can be empty: Nubra has not published it yet. Then use the most recent earlier list (ref ids do not change between days; expired contracts are filtered
        by expiry everywhere) and mark the master provisional so it keeps checking for today's."""
        from nubra_python_sdk.refdata.instruments import InstrumentData
        idx = self.s.c("india", "index_exchange", default={"NIFTY": "NSE"})
        sdk = self.session.sdk

        def from_sdk() -> list[dict]:
            return [r for ex in self._exchanges()
                    for r in self.session.call(InstrumentData(sdk).get_instruments_dataframe, exchange=ex).to_dict("records")]

        has_opt = lambda rows: any(str(r.get("derivative_type") or "").upper() == "OPT" for r in rows)
        try:
            self.session.call(sdk._get_instruments)
            rows = from_sdk()
        except Exception as e:
            log.warning("Nubra refdata download failed: %s", str(e)[:200])
            rows = []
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
        if self.universe and symbol in self.universe.listed_expiries:
            return self.universe.listed_expiries[symbol]
        when = datetime.now(IST).replace(hour=9, minute=15)
        return [e.isoformat() for e in tradingcal.active_expiries(expiries_of(self.master, symbol), when,
                                                                  self.s.c("india", "roll_on", default="last_expiry_day"))]

    def india_open(self) -> bool:
        return tradingcal.market_status(datetime.now(IST), self.s.session_open, self.s.session_close)["open"]

    def market_open_for_symbol(self, symbol: str, now: datetime | None = None) -> bool:
        now = now or datetime.now(IST)
        exchange = "MCX" if symbol.upper() in set(self.s.c("mcx", "commodities", default=[])) else \
            self.s.c("india", "index_exchange", default={}).get(symbol.upper(), "NSE")
        if not tradingcal.is_trading_day(now.date()):
            return False
        if exchange == "MCX":
            opened, closed = (dtime.fromisoformat(v) for v in self.mcx_session)
            return opened <= now.time() <= closed
        return tradingcal.market_status(now, self.s.session_open, self.s.session_close)["open"]

    def opened_at(self, symbol: str) -> int | None:
        """When today's session of this symbol began (ms); None before it and on a day without one."""
        now = datetime.now(IST)
        mcx = symbol.upper() in set(self.s.c("mcx", "commodities", default=[]))
        start = datetime.combine(now.date(), dtime.fromisoformat(self.mcx_session[0]) if mcx else self.s.session_open, IST)
        return int(start.timestamp() * 1000) if now >= start and tradingcal.is_trading_day(now.date()) else None

    def live_market_open(self) -> bool:
        return any(self.market_open_for_symbol(sym) for sym in self.loaded_symbols)

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        from .auth import NubraSession
        self.session = NubraSession(self.s, self.alerter)
        self.hub.start()
        self._tasks += [asyncio.create_task(self._boot(), name="nubra-boot"),
                        asyncio.create_task(self._jobs(), name="jobs"),
                        asyncio.create_task(self._price_loop(), name="prices"),
                        asyncio.create_task(self._closed_market_loop(), name="rest-snapshot")]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for f in (self.feed, self.price_feed):
            if f is not None:
                await f.stop()

    async def _boot(self) -> None:
        """Log in, load the instrument master (nothing is subscribed until a page needs it) - retrying with backoff, without blocking
        the web server (Nubra's API can be slow)."""
        delay = 60
        while True:
            self._retry_now.clear()
            self.boot = {"state": "running", "retry_at": None}
            try:
                await self._login()
                self.errors.pop("login", None)
                if not self.nubra_ready:                                   # else: a new login asked for on the Home page
                    await asyncio.wait_for(asyncio.to_thread(self.master.load), timeout=300)
                    self.nubra_ready = True
                self.boot = {"state": "ready", "retry_at": None}
                log.info("Nubra ready")
                return
            except Exception as e:
                self.errors["login"] = f"Nubra not ready (retrying in {delay}s): {str(e)[:250]}"
                log.warning("Nubra boot failed, retrying in %ss: %s", delay, str(e)[:200])
                self.boot = {"state": "waiting", "retry_at": int((time.time() + delay) * 1000)}
                try:
                    await asyncio.wait_for(self._retry_now.wait(), delay)
                    delay = 60                                             # asked for on the Home page
                except TimeoutError:
                    delay = min(delay * 2, 600)

    async def _login(self) -> None:
        """One login at a time: a try that did not answer within 3 minutes still runs, so it is waited for and not started twice."""
        if self._login_job is None or self._login_job.done():
            self._login_job = asyncio.ensure_future(asyncio.to_thread(self.session.login, "startup"))
            self._login_job.add_done_callback(lambda f: f.cancelled() or f.exception())      # seen, also when nobody waits any more
        await asyncio.wait_for(asyncio.shield(self._login_job), timeout=180)

    def relogin(self) -> dict:
        """Home page button: log in now. After a failed login without the waiting time; when logged in, the saved login is
        checked and renewed if Nubra no longer takes it."""
        if self.boot["state"] == "ready":
            self.boot = {"state": "running", "retry_at": None}
            self._tasks = [t for t in self._tasks if not t.done()] + [asyncio.create_task(self._boot(), name="nubra-relogin")]
        elif self.boot["state"] == "waiting":
            self.boot = {"state": "running", "retry_at": None}
            self._retry_now.set()
        return self.boot

    async def rebuild_universe(self, reason: str) -> None:
        self.universe = build_india(list(self.master.items.values()), self._universe_config(),
                                    datetime.now(IST), self.underlying_prices(), self.s.c("depth", default={}))
        self._rest_due = True
        for w in self.universe.warnings:
            log.warning("universe: %s", w)
        log.info("universe (%s): %d instruments, %d depth subscriptions", reason,
                 len(self.universe.instruments), self.universe.depth_count)
        if self.session is None or self.session.sdk is None:
            return
        if not self.universe.instruments:                  # no chain is open
            if self.feed is not None:
                await self.feed.stop()
                self.feed = None
            return
        from .feeds.nubra import NubraFeed
        if self.feed is None:
            self.feed = NubraFeed(self.session, self.env, self.on_event, self.alerter,
                                  market_open=self.live_market_open)
        try:
            await self.feed.apply(self.universe, plan_shards(self.universe))
            self.errors.pop("nubra_feed", None)
            # options no longer subscribed: drop their last values, or the chain and S/R would keep using them
            keep = self.universe.ids()
            for iid in [x for x in self.live.state if x not in keep]:
                inst = self.master.get(iid)
                if inst is not None and inst.kind == "option":
                    self.live.state.pop(iid, None)
                    self.live.book.pop(iid, None)
        except Exception as e:
            self.errors["nubra_feed"] = f"{type(e).__name__}: {e}"[:300]
            self.alerter.alert("nubra-feed", f"Nubra feed failed to start: {e}")

    # ------------------------------------------------------------ market closed: REST snapshot
    def _rest_snapshot(self, closed: set[str]) -> list[Event]:
        """Last prices + option chains from Nubra REST, so the screens show real numbers while the
        WebSocket is silent. Indices, futures and chains first; stops early if Nubra keeps failing."""
        from nubra_python_sdk.marketdata.market_data import MarketData
        from .feeds.nubra import PRICE_DIVISOR
        from .fields import map_payload
        md = MarketData(self.session.sdk)
        now = int(time.time() * 1000)
        px = lambda v: None if v is None else v / PRICE_DIVISOR
        chain_syms, followed = set(self.chain_symbols()), self.universe.ids()
        index_ex = {**self.s.c("india", "index_exchange", default={}),
                    **{c: "MCX" for c in self.s.c("mcx", "commodities", default=[])}}

        def price(i):
            if i.exchange == "MCX" and i.ref_id is not None:     # the price endpoint does not know MCX contracts
                ltp = self.session.call(md.quote, i.ref_id, 1).orderBook.last_traded_price
                return [Event(i.instrument_id, self.env, "nubra", now, now, "snapshot", {"ltp": px(ltp)})] if ltp else []
            r = self.session.call(md.current_price, i.symbol, exchange=i.exchange)
            return [Event(i.instrument_id, self.env, "nubra", now, now, "snapshot",
                          {"ltp": px(r.price), "prev_close": px(r.prev_close)})]

        def chain(und, e):
            ch = self.session.call(md.option_chain, und, expiry=e.replace("-", ""), exchange=index_ex.get(und, "NSE")).chain
            evs = []
            for o in list(ch.ce or []) + list(ch.pe or []):
                inst = self.master.by_ref.get(o.ref_id)
                if inst is not None and inst.instrument_id in followed:
                    f = map_payload("nubra.option", o)
                    f.pop("ts", None)
                    evs.append(Event(inst.instrument_id, self.env, "nubra", now, now, "greeks", f))
            return evs

        jobs = []   # (priority, fn, args)
        for i in self.universe.instruments:
            if i.underlying not in closed:
                continue
            if i.kind == "index" or (i.kind == "future" and i.underlying in chain_syms):
                jobs.append((0, price, (i,)))
            elif i.kind in ("stock", "future"):
                jobs.append((2, price, (i,)))
        jobs += [(1, chain, (und, e)) for und, exps in self.universe.active_expiries.items() if und in chain_syms & closed for e in exps]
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
            # per symbol: in the evening MCX streams while NSE names need the snapshot
            now = datetime.now(IST)
            closed = {u for u in self.loaded_symbols if not self.market_open_for_symbol(u, now)} if ready else set()
            if closed and (last == 0.0 or self._rest_due or time.time() - last >= CLOSED_REFRESH_S):
                t0 = time.time()
                self._rest_due = False
                try:
                    events = await asyncio.to_thread(self._rest_snapshot, closed)
                    for ev in events:
                        self.live.on_event(ev)
                    log.info("REST snapshot: %d instruments refreshed in %.1fs", len(events), time.time() - t0)
                    last = time.time() if events else 0.0
                except Exception as e:
                    log.warning("REST snapshot failed: %s", e)
                    last = time.time() - CLOSED_REFRESH_S + 60
            await asyncio.sleep(1)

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
                if self.nubra_ready:
                    await self._drop_idle_chains()
                    await self._recentre()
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
        feeds = {name: f.refresh_status() if hasattr(f, "refresh_status") else dict(f.status)
                 for name, f in (("prices", self.price_feed), ("option chain", self.feed)) if f is not None}
        for k, v in self.errors.items():
            feeds.setdefault(k, {"state": "error"})["error"] = v
        if self.master.incomplete:
            feeds.setdefault("instruments", {"state": "error"})["error"] = self.master.note
        u = self.universe
        return {"env": self.env, "started_at": self.started_at, "ready": self.nubra_ready,
                "login": self.session.status() if self.session else {"logged_in": False}, "boot": self.boot,
                "feeds": feeds, "market_open": self.india_open(),
                "universe": {"instruments": len(u.instruments) if u else 0, "depth_subscriptions": u.depth_count if u else 0,
                             "warnings": u.warnings if u else [], "active_expiries": u.active_expiries if u else {}},
                "alerts": list(self.alerter.recent)[:20]}
