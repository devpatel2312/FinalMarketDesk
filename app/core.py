"""LiveCore: Nubra login -> instrument master -> subscription universe -> live feed -> LiveState,
plus the S/R engines and the WebSocket hub. Live data only: nothing is recorded or stored."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time as dtime, timedelta

from . import tradingcal
from .alerts import Alerter
from .chain import build_chain, change_of, expiries_of, nearest_future, prev_close_of, spot_id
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
RECENTRE_CHECK_S, RECENTRE_MIN_S = 5, 60    # option strikes follow the price: look every 5 s, move at most once a minute
GROUPS = ("NSE", "MCX", "NIFTY50", "BANKNIFTY", "ALL")      # what the Home page can load
CLOSED_REFRESH_S = 1800         # REST snapshot interval while the market is closed (the WebSocket is silent)
SESSION_SWITCH = dtime(16, 0)    # 00:00-16:00 the NSE group is loaded, 16:00-24:00 the MCX group


class LiveCore:
    def __init__(self, s: Settings, mcx_session: tuple[str, str] = ("09:00", "23:55")):
        self.s = s
        self.env = s.env
        self.alerter = Alerter(s)
        self.master = InstrumentMaster(s, self._load_master, self._exchanges)
        self.startup_mode = "auto"                       # auto = every index / commodity | custom = the saved lists
        self.startup_nse_symbols, self.startup_mcx_symbols = self._read_startup_symbols()
        self.history_limiter = RateLimiter(60, 60)       # Nubra historical API: shared by Compare + order flow
        self.live = LiveState(self.master, int(s.c("depth", "max_levels", default=20)))
        self.sr = SRManager(self)
        self.hub = Hub(self.live, self.chain, sr_payload=self.sr.ws_payload)
        self.universe: Universe | None = None
        self.loaded_symbols: set[str] = set()
        self.on_demand_symbols: set[str] = set()
        self.future_basis_symbols: set[str] = set()      # chains opened with ATM basis = future
        self.extra_expiries: dict[str, set[str]] = {}    # expiries opened besides the current one
        self._recentre_checked = self._recentred = 0.0
        self._rest_due = False                           # new contracts: refresh the closed-market snapshot now
        self._prev_close: dict[str, tuple[float, float | None]] = {}
        self._future_prices: dict[str, tuple[float, dict]] = {}
        self._future_locks: dict[str, asyncio.Lock] = {}
        self.group_override: str | None = None           # group picked on Home; None = follow the clock
        self.scheduled_group = "OFF"                     # OFF until the first login
        self.scheduled_symbols: set[str] = set()         # the active group; what the order-flow chart offers
        self.mcx_session = mcx_session
        self._universe_lock = asyncio.Lock()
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

    def _universe_config(self) -> dict:
        """Restrict market subscriptions to the symbols the user has opened this session."""
        cfg = dict(self.s.c("india", default={}))
        cfg["indices"] = sorted(self.loaded_symbols & set(cfg.get("indices", [])))
        cfg["nifty50"] = sorted(self.loaded_symbols & set(cfg.get("nifty50", [])))
        cfg["banknifty"] = sorted(self.loaded_symbols & set(cfg.get("banknifty", [])))
        cfg["commodities"] = sorted(self.loaded_symbols & set(self.s.c("mcx", "commodities", default=[])))
        # Futures are fetched on click (fetch_prices), not streamed. Only the nearest one is subscribed, and only
        # where it is the price itself: MCX, ATM basis = future, and scheduled stocks (Arbitrage page).
        stream = set(cfg["commodities"]) | (self.future_basis_symbols & self.loaded_symbols) | (self.startup_nse_symbols & self.loaded_symbols & set(self.stocks()) if self.startup_mode == "custom" else set())
        cfg["futures_by_symbol"] = {u: 1 for u in stream}
        cfg["option_strikes"] = int(self.s.c("chain", "strikes", default=10))
        cfg["current_expiry_only"] = bool(self.s.c("chain", "current_expiry_only", default=True))
        cfg["extra_expiries"] = self.extra_expiries
        cfg["mcx_option_expiries"] = self.s.c("mcx", "option_expiries", default=2)
        return cfg

    @property
    def startup_symbols_path(self):
        return self.s.data_dir / "startup_symbols.json"

    def _read_startup_symbols(self) -> tuple[set[str], set[str]]:
        path = self.s.data_dir / "startup_symbols.json"
        if not path.exists():
            return self._auto_symbols()
        try:
            data = json.loads(path.read_text("utf-8"))
            allowed_nse = set(self.s.c("india", "indices", default=[])) | set(self.stocks())
            allowed_mcx = set(self.s.c("mcx", "commodities", default=[]))
            # Migrate the first version of the startup preference file.
            if "symbols" in data:
                old = {str(v).upper() for v in data.get("symbols", [])}
                return old & allowed_nse, (old & allowed_mcx) or allowed_mcx
            nse = {str(v).upper() for v in data.get("nse_symbols", [])}
            mcx = {str(v).upper() for v in data.get("mcx_symbols", [])}
            self.startup_mode = "custom" if data.get("mode") == "custom" else "auto"
            return nse & allowed_nse, mcx & allowed_mcx
        except (OSError, ValueError, TypeError, AttributeError):
            log.warning("Could not read session instrument preferences; using the defaults")
            return self._auto_symbols()

    def _auto_symbols(self) -> tuple[set[str], set[str]]:
        return set(self.s.c("india", "indices", default=[])), set(self.s.c("mcx", "commodities", default=[]))

    def session_symbols(self) -> list[str]:
        """Symbols of the active session group, in config order (indices, stocks, commodities)."""
        return [x for x in self.chain_symbols() if x in self.scheduled_symbols]

    def group_symbols(self, group: str) -> set[str]:
        """Instruments of a Home page group. NSE and MCX follow the session schedule (Automatic or Custom)."""
        if group in ("NSE", "MCX"):
            k = 0 if group == "NSE" else 1
            own = (self.startup_nse_symbols, self.startup_mcx_symbols)[k] if self.startup_mode == "custom" else None
            return set(own or self._auto_symbols()[k])
        if group in ("NIFTY50", "BANKNIFTY"):
            return set(self.s.c("india", group.lower(), default=[]))
        return set(self.chain_symbols())

    def set_group(self, group: str) -> None:
        """Load another group until the next clock switch; picking the clock's own group follows the clock again."""
        if group not in GROUPS:
            raise ValueError(f"group must be one of {', '.join(GROUPS)}")
        new = None if group == self._scheduled_symbols(datetime.now(IST))[0] else group
        if new != self.group_override:
            self.group_override = new
            self._clear_opened()                         # the jobs loop subscribes the new group within a second

    def _clear_opened(self) -> None:
        self.on_demand_symbols.clear()
        self.future_basis_symbols.clear()
        self.extra_expiries.clear()

    def startup_options(self) -> dict:
        return {"indices": list(self.s.c("india", "indices", default=[])), "stocks": self.stocks(),
                "commodities": list(self.s.c("mcx", "commodities", default=[])),
                "nse_selected": sorted(self.startup_nse_symbols), "mcx_selected": sorted(self.startup_mcx_symbols),
                "mode": self.startup_mode, "switch_at": SESSION_SWITCH.strftime("%H:%M"),
                "group": self.group_override or self.scheduled_group,
                "active_session": self.scheduled_group, "session_symbols": self.session_symbols(), "loaded": sorted(self.loaded_symbols)}

    def save_startup_symbols(self, nse_symbols, mcx_symbols, mode: str = "custom") -> dict:
        if mode not in ("auto", "custom"):
            raise ValueError("mode must be auto or custom")
        if any(not isinstance(values, list) or any(not isinstance(x, str) for x in values)
               for values in (nse_symbols, mcx_symbols)):
            raise ValueError("nse_symbols and mcx_symbols must be lists of instrument names")
        allowed_nse = set(self.s.c("india", "indices", default=[])) | set(self.stocks())
        allowed_mcx = set(self.s.c("mcx", "commodities", default=[]))
        nse = {x.strip().upper() for x in nse_symbols}
        mcx = {x.strip().upper() for x in mcx_symbols}
        unknown = sorted((nse - allowed_nse) | (mcx - allowed_mcx))
        if unknown:
            raise ValueError(f"unknown instruments: {', '.join(unknown)}")
        path = self.startup_symbols_path
        temp = path.with_suffix(".tmp")
        saved = {"mode": mode, "nse_symbols": sorted(nse), "mcx_symbols": sorted(mcx)}
        temp.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
        temp.replace(path)
        self.startup_mode, self.startup_nse_symbols, self.startup_mcx_symbols = mode, nse, mcx
        return saved

    def _scheduled_symbols(self, now: datetime) -> tuple[str, set[str]]:
        """By the clock (IST), every day: the NSE group from midnight to 16:00, the MCX group after that."""
        nse, mcx = self._auto_symbols() if self.startup_mode == "auto" else (self.startup_nse_symbols, self.startup_mcx_symbols)
        return ("NSE", set(nse)) if now.time() < SESSION_SWITCH else ("MCX", set(mcx))

    async def _sync_scheduled_symbols(self, now: datetime) -> None:
        async with self._universe_lock:
            group, scheduled = self._scheduled_symbols(now)
            if group != self.scheduled_group:
                self.scheduled_group = group
                self.group_override = None
                self._clear_opened()
            if self.group_override:
                scheduled = self.group_symbols(self.group_override)
            self.scheduled_symbols = scheduled
            target = scheduled | self.on_demand_symbols
            if target != self.loaded_symbols:
                self.loaded_symbols = target
                await self.rebuild_universe(f"{self.group_override or group} group")

    async def load_symbol(self, symbol: str, expiry: str | None = None) -> bool:
        """Subscribe one configured underlying (and an expiry other than the current one) when its chain is opened."""
        sym = symbol.upper().strip()
        if sym not in self.chain_symbols() or not self.nubra_ready:
            return False
        async with self._universe_lock:
            if sym not in self.loaded_symbols:
                self.loaded_symbols.add(sym)
                self.on_demand_symbols.add(sym)
                await self.rebuild_universe(f"open {sym}")
            u = self.universe
            if expiry and u and expiry in u.listed_expiries.get(sym, []) and expiry not in u.active_expiries.get(sym, []):
                self.extra_expiries.setdefault(sym, set()).add(expiry)
                await self.rebuild_universe(f"open {sym} {expiry}")
        return True

    def underlying_prices(self) -> dict[str, float]:
        """Underlying -> live price (or previous close): the index / stock, else the nearest future (MCX)."""
        out: dict[str, float] = {}
        today = datetime.now(IST).date()
        items = [i for i in self.master.items.values() if i.kind in ("index", "stock")
                 or (i.kind == "future" and i.expiry and i.expiry >= today)]
        items.sort(key=lambda i: (i.kind == "future", i.expiry or date.min, i.exchange != "NSE"))
        for closing in (False, True):
            for i in items:
                px = i.prev_close if closing else (self.live.snapshot(i.instrument_id) or {}).get("ltp")
                if px:
                    out.setdefault(i.underlying, px)
        return out

    def day_change(self, symbol: str, price: float | None) -> tuple[float | None, float | None]:
        """Change of `price` since the previous close of the symbol (index / stock, or the nearest MCX future)."""
        hit = self._prev_close.get(symbol)
        if hit is None or time.time() - hit[0] > 30:              # finding the future walks the whole contract list
            sid = spot_id(self.master, symbol)
            inst = self.master.get(sid) if sid else nearest_future(self.master, symbol, datetime.now(IST).date())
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

    def live_market_open(self) -> bool:
        return any(self.market_open_for_symbol(sym) for sym in self.loaded_symbols)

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
                self.scheduled_group, self.loaded_symbols = self._scheduled_symbols(datetime.now(IST))
                self.scheduled_symbols = set(self.loaded_symbols)
                self.on_demand_symbols.clear()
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
        self.universe = build_india(list(self.master.items.values()), self._universe_config(),
                                    datetime.now(IST), self.underlying_prices(), self.s.c("depth", default={}))
        self._rest_due = True
        for w in self.universe.warnings:
            log.warning("universe: %s", w)
        log.info("universe (%s): %d instruments, %d depth subscriptions", reason,
                 len(self.universe.instruments), self.universe.depth_count)
        if self.session is None or self.session.sdk is None:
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
            # per symbol: in the evening MCX streams while the NSE names of a group need the snapshot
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
                if self.nubra_ready:
                    await self._sync_scheduled_symbols(now)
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
