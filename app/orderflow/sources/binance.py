"""BinanceSource: live Binance European options (docs/BINANCE_API_NOTES.md).

WebSocket-first, because REST is only 400 weight/min per IP (shared with the recorder):
  * market  `!index@arr`                    one shared connection -> UnderlyingTick per underlying
  * market  `<pair>@optionMarkPrice`        per watched underlying -> top of book (bo/bq/ao/aq) for every symbol
  * public  `<pair>@optionTrade`            per watched underlying -> trades with the exchange's taker side
  * public  `<symbol>@depth20@100ms`        N strikes nearest ATM per selected expiry (CE+PE), sharded;
                                            re-centred by opening new shards before closing old ones
REST only for exchangeInfo, chain/expiry stats (ticker + open interest, cached) and spot candles.
Crypto trades 24/7: never MARKET_CLOSED, only STALE when streams go silent.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import AsyncIterator, Callable

import httpx
import orjson

from ..candles import resample
from ..config import Settings
from ..expiry_selector import ExpiryStats
from ..instruments import InstrumentStore, segment_of
from ..models import Candle, ChainSnapshot, MarketState, OptionQuote, UnderlyingTick, Venue
from ..normalize import binance as bn
from ..ratelimit import Backoff
from .base import MarketDataSource, SourceEvent, SourceStatus

log = logging.getLogger("orderflow.binance")

REST = "https://eapi.binance.com"
SPOT = "https://api.binance.com"
FAPI = "https://fapi.binance.com"
WS_PUBLIC = "wss://fstream.binance.com/public/stream?streams="
WS_MARKET = "wss://fstream.binance.com/market/stream?streams="


class RateLimited(RuntimeError):
    pass


@dataclass
class _Conn:
    name: str
    url: str
    task: asyncio.Task | None = None
    ws: object | None = None
    connected: bool = False
    closed: bool = False
    opened_at: float = 0.0
    created: float = field(default_factory=time.time)
    last_msg: float = 0.0
    first_msg: asyncio.Event = field(default_factory=asyncio.Event)
    errors: list[str] = field(default_factory=list)


@dataclass
class _Watch:
    expiries: tuple[date, ...]
    keys: set[str]
    depth_syms: tuple[str, ...]
    atm: float | None
    mark: _Conn | None = None
    trade: _Conn | None = None
    depth: list[_Conn] = field(default_factory=list)
    fallback: asyncio.Task | None = None       # REST polling while the public WS path is unreachable
    oi: _Conn | None = None                    # <pair>@optionOpenInterest@<YYMMDD> for the selected expiries


class BinanceSource(MarketDataSource):
    venue = Venue.BINANCE
    market = "crypto"

    def __init__(self, settings: Settings, queue_max: int = 200_000, http: httpx.AsyncClient | None = None):
        self.s = settings
        self.store = InstrumentStore(Venue.BINANCE)
        self.q: asyncio.Queue = asyncio.Queue(maxsize=queue_max)
        self.dropped = 0
        self.http = http
        self.used_weight = 0
        self._weight_minute = 0
        self._weight_lock = asyncio.Lock()
        self.watches: dict[str, _Watch] = {}
        self.prices: dict[str, float] = {}
        self.tops: dict[str, OptionQuote] = {}
        self._top_sig: dict[str, tuple] = {}
        self._ticker: tuple[float, list[dict]] = (0.0, [])
        self._oi: dict[tuple[str, date], tuple[float, float]] = {}
        self._oi_base: dict[tuple[str, date], tuple[date, float]] = {}
        self.index_conn: _Conn | None = None
        self._tasks: list[asyncio.Task] = []
        self._locks: dict[str, asyncio.Lock] = {}
        self.errors: list[str] = []

    # ------------------------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self.http = self.http or httpx.AsyncClient(timeout=20)
        info = await self._get("/eapi/v1/exchangeInfo")
        segs = set(self.s.underlyings.include_segments.get("crypto", []))
        self.store.load(i for i in bn.instruments(info).values() if segment_of(i) in segs)
        self.index_conn = self._open("index", WS_MARKET + "!index@arr", self._on_index)
        self._tasks.append(asyncio.create_task(self._watchdog(), name="binance-watchdog"))
        log.info("Binance source ready: %s", ", ".join(self.store.underlyings()))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        self._tasks.clear()
        for u in list(self.watches):
            await self.unwatch(u)
        if self.index_conn:
            await self._close(self.index_conn)
        if self.http:
            await self.http.aclose()

    # ------------------------------------------------------------------------------------ REST
    async def _get(self, path: str, base: str = REST, **params):
        """GET with the 400/min weight budget: pause above the soft cap until the next minute."""
        lim = self.s.limits.binance
        for attempt in range(5):
            if base == REST:
                async with self._weight_lock:
                    minute = int(time.time() // 60)
                    if minute == self._weight_minute and self.used_weight >= lim.rest_weight_soft_cap:
                        wait = 60 - time.time() % 60 + 1
                        log.warning("Binance weight %d/%d - pausing %.0fs", self.used_weight, lim.rest_weight_per_min, wait)
                        await asyncio.sleep(wait)
            r = await self.http.get(base + path, params=params or None)
            if base == REST:
                self.used_weight = int(r.headers.get("x-mbx-used-weight-1m") or self.used_weight)
                self._weight_minute = int(time.time() // 60)
            if r.status_code == 418:
                raise RateLimited(f"Binance IP ban (418) on {path}: {r.text[:200]}")
            if r.status_code == 429:
                wait = float(r.headers.get("retry-after") or 2 ** attempt * 5)
                log.warning("Binance 429 on %s - waiting %.0fs", path, wait)
                await asyncio.sleep(wait)
                continue
            r.raise_for_status()
            return r.json()
        raise RateLimited(f"{path}: still rate limited")

    async def _tickers(self) -> list[dict]:
        ts, rows = self._ticker
        if time.time() - ts > self.s.limits.binance.ticker_cache_s:
            rows = await self._get("/eapi/v1/ticker")
            self._ticker = (time.time(), rows)
        return rows

    async def _open_interest(self, u: str, e: date, max_age_s: float = 60) -> float:
        hit = self._oi.get((u, e))
        if hit and time.time() - hit[0] < max_age_s:
            return hit[1]
        rows = await self._get("/eapi/v1/openInterest", underlyingAsset=u, expiration=f"{e:%y%m%d}")
        oi = sum(float(r.get("sumOpenInterest") or 0) for r in rows)
        self._oi[(u, e)] = (time.time(), oi)
        return oi

    async def _price(self, u: str) -> float | None:
        if u in self.prices:
            return self.prices[u]
        try:
            body = await self._get("/eapi/v1/index", underlying=f"{u}USDT")
            t = bn.index_rest(f"{u}USDT", body)
        except Exception as e:                       # options index unavailable: spot price of the pair
            log.warning("index %s unavailable (%s) - using spot", u, e)
            body = await self._get("/api/v3/ticker/price", base=SPOT, symbol=f"{u}USDT")
            t = UnderlyingTick(Venue.BINANCE, u, int(time.time() * 1000), float(body["price"]), "spot")
        self.prices[u] = t.price
        return t.price

    # ------------------------------------------------------------------------------ interface
    async def underlyings(self) -> list[str]:
        return self.store.underlyings()

    async def instruments(self, underlying: str):
        u = underlying.upper()
        return {i.key: i for e in self.store.expiries(u) for i in self.store.options(u, e)}

    async def chain(self, underlying: str, expiry: date) -> ChainSnapshot:
        u = underlying.upper()
        insts = {i.key: i for i in self.store.options(u, expiry)}
        tick = {f"binance:{t['symbol']}": t for t in await self._tickers()}
        quotes = {}
        for k, i in insts.items():
            t = tick.get(k, {})
            top = self.tops.get(k)
            ltp = float(t.get("lastPrice") or 0) or None
            quotes[k] = OptionQuote(k, int(t.get("closeTime") or time.time() * 1000),
                                    bids=list(top.bids) if top else [], asks=list(top.asks) if top else [],
                                    ltp=ltp, ltq=float(t.get("lastQty") or 0) * i.unit or None,
                                    source="top" if top else "chain")
        price = await self._price(u)
        now_ms = int(time.time() * 1000)
        return ChainSnapshot(Venue.BINANCE, u, "BINANCE", expiry, now_ms, price, None,
                             self.store.expiries(u, now_ms), insts, quotes)

    async def expiry_stats(self, underlying: str) -> dict[date, ExpiryStats]:
        """24h volume per expiry (ticker) + OI per expiry; |dOI| against the first OI seen this UTC day."""
        u = underlying.upper()
        now_ms = int(time.time() * 1000)
        today = datetime.now(timezone.utc).date()
        vol: dict[date, float] = {}
        for t in await self._tickers():
            i = self.store.by_key.get(f"binance:{t['symbol']}")
            if i is not None and i.underlying == u:
                vol[i.expiry] = vol.get(i.expiry, 0.0) + float(t.get("volume") or 0) * i.unit
        out = {}
        for e in self.store.expiries(u, now_ms):
            try:
                oi = await self._open_interest(u, e, max_age_s=300)
            except Exception as ex:
                log.warning("OI %s %s: %s", u, e, ex)
                oi = 0.0
            base = self._oi_base.get((u, e))
            if base is None or base[0] != today:
                self._oi_base[(u, e)] = base = (today, oi)
            out[e] = ExpiryStats(e, vol.get(e, 0.0), oi, abs(oi - base[1]))
        return out

    def market_state(self, underlying: str) -> MarketState:
        stale = self.s.limits.stale_after_s["crypto"]
        w = self.watches.get(underlying.upper())
        conns = [c for c in (self.index_conn, w.mark if w else None) if c is not None]
        for c in conns:
            if time.time() - (c.last_msg or c.opened_at) > stale:
                return MarketState.STALE
        return MarketState.LIVE

    def status(self) -> SourceStatus:
        conns = [self.index_conn] + [c for w in self.watches.values() for c in [w.mark, w.trade, *w.depth]]
        conns = [c for c in conns if c is not None]
        states = {self.market_state(u) for u in self.watches} or {self.market_state("")}
        return SourceStatus(Venue.BINANCE, MarketState.STALE if MarketState.STALE in states else MarketState.LIVE,
                            all(c.connected for c in conns), None,
                            int(max((c.last_msg for c in conns), default=0) * 1000) or None,
                            sum(len(w.depth_syms) for w in self.watches.values()),
                            (self.errors + [e for c in conns for e in c.errors])[-10:])

    async def events(self) -> AsyncIterator[SourceEvent]:
        while True:
            yield await self.q.get()

    # ---------------------------------------------------------------------------------- watch
    def _depth_symbols(self, u: str, expiries: tuple[date, ...], price: float | None) -> tuple[str, ...]:
        n = self.s.limits.binance.depth_strikes
        out = []
        for e in expiries:
            ks = sorted(self.store.strikes(u, e), key=lambda k: abs(k - (price or k)))[:n]
            out += [i.symbol for i in self.store.options(u, e) if i.strike in ks]
        return tuple(sorted(out))

    async def watch(self, underlying: str, expiries: list[date], force: bool = False) -> None:
        u = underlying.upper()
        async with self._locks.setdefault(u, asyncio.Lock()):
            exps = tuple(sorted(expiries))
            price = await self._price(u)
            keys = {i.key for e in exps for i in self.store.options(u, e)}
            depth_syms = self._depth_symbols(u, exps, price)
            w = self.watches.get(u)
            if w is None:
                pair = f"{u}USDT".lower()
                w = _Watch(exps, keys, (), price)
                self.watches[u] = w
                w.mark = self._open(f"{u}-mark", f"{WS_MARKET}{pair}@optionMarkPrice", lambda m, u=u: self._on_mark(u, m))
                if self.s.limits.binance.live_trades:     # executions are optional (CPU): off -> no live footprint
                    w.trade = self._open(f"{u}-trade", f"{WS_PUBLIC}{pair}@optionTrade", lambda m, u=u: self._on_trade(u, m))
            if w.oi is None or w.expiries != exps:  # open interest per selected expiry (60 s pushes)
                old_oi = w.oi
                pair = f"{u}USDT".lower()
                w.oi = self._open(f"{u}-oi", WS_MARKET + "/".join(f"{pair}@optionOpenInterest@{e:%y%m%d}" for e in exps),
                                  lambda m, u=u: self._on_oi(u, m))
                if old_oi:
                    await self._close(old_oi)
            w.expiries, w.keys, w.atm = exps, keys, price
            for e in exps:
                try:
                    self._emit(await self.chain(u, e))
                except Exception as ex:
                    log.warning("initial chain %s %s: %s", u, e, ex)
            if force or depth_syms != w.depth_syms:
                await self._switch_depth(u, w, depth_syms)

    async def _switch_depth(self, u: str, w: _Watch, syms: tuple[str, ...]) -> None:
        per = self.s.limits.binance.max_streams_per_connection
        streams = [f"{s.lower()}@depth20@100ms" for s in syms]
        new = [self._open(f"{u}-depth{i // per}", WS_PUBLIC + "/".join(streams[i:i + per]), lambda m, u=u: self._on_depth(u, m))
               for i in range(0, len(streams), per)]
        if new and w.depth:   # overlap: keep the old shards until a new one delivers (max 5 s)
            waiters = [asyncio.create_task(c.first_msg.wait()) for c in new]
            await asyncio.wait(waiters, timeout=5, return_when=asyncio.FIRST_COMPLETED)
            for t in waiters:
                t.cancel()
        old, w.depth, w.depth_syms = w.depth, new, syms
        for c in old:
            await self._close(c)
        log.info("%s: depth on %d symbols in %d connection(s), expiries %s", u, len(syms), len(new),
                 [e.isoformat() for e in w.expiries])

    async def unwatch(self, underlying: str) -> None:
        w = self.watches.pop(underlying.upper(), None)
        if w and w.fallback:
            w.fallback.cancel()
        if w:
            for c in [w.mark, w.trade, w.oi, *w.depth]:
                if c:
                    await self._close(c)

    # ------------------------------------------------------------------------- WS connections
    def _open(self, name: str, url: str, handler: Callable[[dict], None]) -> _Conn:
        c = _Conn(name, url)
        c.task = asyncio.create_task(self._run(c, handler), name=f"binance-{name}")
        return c

    async def _close(self, c: _Conn) -> None:
        c.closed = True
        if c.task:
            c.task.cancel()
            try:
                await c.task
            except (asyncio.CancelledError, Exception):
                pass

    async def _run(self, c: _Conn, handler: Callable[[dict], None]) -> None:
        import websockets
        lim = self.s.limits
        bo = Backoff(lim.reconnect.initial_s, lim.reconnect.max_s)
        while not c.closed:
            c.opened_at = time.time()
            try:
                async with websockets.connect(c.url, open_timeout=10, max_size=2 ** 24) as ws:
                    c.ws, c.connected = ws, True
                    async for raw in ws:
                        c.last_msg = time.time()
                        c.first_msg.set()
                        bo.reset()
                        try:
                            handler(orjson.loads(raw))
                        except Exception as e:
                            c.errors.append(f"handler: {e}")
                            log.debug("%s handler error: %s", c.name, e)
                        if time.time() - c.opened_at > lim.binance.reconnect_before_hours * 3600:
                            log.info("%s: planned reconnect before the 24 h limit", c.name)
                            break
            except asyncio.CancelledError:
                raise
            except Exception as e:
                c.errors.append(f"{type(e).__name__}: {str(e)[:150]}")
                log.warning("%s: %s", c.name, str(e)[:150])
            c.connected, c.ws = False, None
            if not c.closed:
                await asyncio.sleep(bo.next())

    # ----------------------------------------------------------------------------- handlers
    def _emit(self, ev: SourceEvent) -> None:
        if self.q.full():
            self.q.get_nowait()
            self.dropped += 1
        self.q.put_nowait(ev)

    def _unit(self, key: str) -> float:
        i = self.store.by_key.get(key)
        return i.unit if i else 1.0

    def _on_index(self, msg: dict) -> None:
        for t in bn.index_ws(bn.ws_unwrap(msg)[1]):
            if t.underlying in self.store:
                self.prices[t.underlying] = t.price
                if t.underlying in self.watches:
                    self._emit(t)

    def _on_mark(self, u: str, msg: dict) -> None:
        w = self.watches.get(u)
        if w is None:
            return
        for d in bn.ws_unwrap(msg)[1]:
            key = f"binance:{d['s']}"
            if key not in w.keys:
                continue
            sig = (d.get("bo"), d.get("bq"), d.get("ao"), d.get("aq"))
            if self._top_sig.get(key) == sig:
                continue
            self._top_sig[key] = sig
            q = bn.mark_top(d, self._unit(key))
            self.tops[key] = q
            self._emit(q)

    def _on_trade(self, u: str, msg: dict) -> None:
        w = self.watches.get(u)
        d = bn.ws_unwrap(msg)[1]
        key = f"binance:{d.get('s')}"
        if w is not None and key in w.keys:
            self._emit(bn.trade_ws(d, self._unit(key)))

    def _on_oi(self, u: str, msg: dict) -> None:
        """Open interest per symbol (contracts x unit) as a chain quote; the flow allocates its changes."""
        w = self.watches.get(u)
        data = bn.ws_unwrap(msg)[1]
        for d in data if isinstance(data, list) else [data]:
            key = f"binance:{d.get('s')}"
            if w is not None and key in w.keys and d.get("o") is not None:
                self._emit(OptionQuote(key, int(d.get("E") or time.time() * 1000), oi=float(d["o"]) * self._unit(key),
                                       source="chain"))

    def _on_depth(self, u: str, msg: dict) -> None:
        d = bn.ws_unwrap(msg)[1]
        key = f"binance:{d['s']}"
        self._emit(bn.depth(d["s"], d, self._unit(key)))

    # ------------------------------------------------------------------- REST fallback (no public WS)
    def _public_dead(self, w: _Watch, after_s: float = 30) -> bool:
        conns = [c for c in [w.trade, *w.depth] if c is not None]
        return bool(conns) and all(c.last_msg == 0 and c.errors for c in conns) \
            and time.time() - min(c.created for c in conns) > after_s

    async def _rest_fallback(self, u: str) -> None:
        """Poll depth + trades of the nearest-ATM symbols round-robin (~10 weight / 3 s = 200/min, under
        the soft cap) and the index, until the public WebSocket path delivers again."""
        log.warning("%s: public WebSocket unreachable - polling REST depth/trades (fallback)", u)
        last_trade: dict[str, int] = {}
        i = 0
        while True:
            w = self.watches.get(u)
            if w is None or any(c.last_msg for c in [w.trade, *w.depth] if c):
                log.info("%s: public WebSocket back - REST fallback stopped", u)
                if w:
                    w.fallback = None
                return
            syms = list(w.depth_syms)
            try:
                if self.index_conn is None or not self.index_conn.last_msg:
                    t = bn.index_rest(f"{u}USDT", await self._get("/eapi/v1/index", underlying=f"{u}USDT"))
                    self.prices[u] = t.price
                    self._emit(t)
                if syms:
                    sym = syms[i % len(syms)]
                    i += 1
                    unit = self._unit(f"binance:{sym}")
                    self._emit(bn.depth(sym, await self._get("/eapi/v1/depth", symbol=sym, limit=20), unit))
                    rows = await self._get("/eapi/v1/trades", symbol=sym, limit=50) if self.s.limits.binance.live_trades else []
                    seen = last_trade.get(sym)
                    for t in sorted(rows, key=lambda r: int(r["tradeId"])):
                        if seen is not None and int(t["tradeId"]) > seen:
                            self._emit(bn.trade_rest(t, unit))   # first poll per symbol = baseline only
                    if rows:
                        last_trade[sym] = max(int(r["tradeId"]) for r in rows)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.errors.append(f"fallback {u}: {e}")
            await asyncio.sleep(3)

    # ------------------------------------------------------------------------------ watchdog
    async def _watchdog(self) -> None:
        last_recentre = time.time()
        stale = self.s.limits.stale_after_s["crypto"]
        while True:
            await asyncio.sleep(5)
            for c in [self.index_conn] + [w.mark for w in self.watches.values()]:
                if c and c.ws is not None and time.time() - (c.last_msg or c.opened_at) > stale:
                    log.warning("%s silent > %.0fs - forcing reconnect", c.name, stale)
                    try:
                        await c.ws.close()
                    except Exception:
                        pass
            for u, w in list(self.watches.items()):
                if w.fallback is None and self._public_dead(w):
                    w.fallback = asyncio.create_task(self._rest_fallback(u), name=f"binance-fallback-{u}")
            if time.time() - last_recentre >= self.s.limits.binance.recentre_every_s:
                last_recentre = time.time()
                for u, w in list(self.watches.items()):
                    syms = self._depth_symbols(u, w.expiries, self.prices.get(u))
                    if syms != w.depth_syms:
                        log.info("%s: re-centring depth (%s -> %s)", u, w.atm, self.prices.get(u))
                        w.atm = self.prices.get(u)
                        try:
                            await self._switch_depth(u, w, syms)
                        except Exception as e:
                            self.errors.append(f"recentre {u}: {e}")

    # ------------------------------------------------------------------------------- candles
    async def candles(self, underlying: str, tf: str, start_ms: int, end_ms: int) -> list[Candle]:
        """Spot klines of <U>USDT (XAU/XAG have no spot pair: USD-M futures klines instead)."""
        u = underlying.upper()
        # Binance kline intervals; 3h does not exist -> 1h bars merged. Days/weeks/months are UTC like ours.
        interval = {"3h": "1h", "1mo": "1M"}.get(tf, tf)
        for base, path in ((SPOT, "/api/v3/klines"), (FAPI, "/fapi/v1/klines")):
            out: list[Candle] = []
            t = start_ms
            try:
                while t < end_ms:
                    rows = await self._get(path, base=base, symbol=f"{u}USDT", interval=interval, startTime=t,
                                           endTime=end_ms, limit=1000)
                    if not rows:
                        break
                    out += bn.spot_klines(rows, tf)
                    t = int(rows[-1][6]) + 1                         # after the last bar's close time
                    if len(rows) < 1000:
                        break
                return resample(out, tf) if interval != tf else out
            except httpx.HTTPStatusError as e:
                log.info("candles %s via %s unavailable (%s); trying next", u, base, e.response.status_code)
        return []
