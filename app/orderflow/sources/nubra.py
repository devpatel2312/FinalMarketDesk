"""NubraSource: live India data (NSE / BSE / MCX options) through nubra-sdk 0.5.5.

Uses only what docs/NUBRA_API_NOTES.md documents:
  * login through the app's NubraSession (shared; never a second login flow)
  * instrument master from sdk.DF_REF_DATA (lots, strikes, expiries - nothing hardcoded)
  * REST optionchains (LTP/OI/volume/greeks per expiry; used for the strike universe and expiry stats)
  * WS per watched underlying, one NubraDataSocket "generation":
      - orderbook (20 levels) for every LTP>0 option of the selected expiries, nearest-ATM first,
        within the depth budget (option chain feed has NO bid/ask - gap G1)
      - option chain stream (LTP/OI/volume changes) and the index stream for the underlying price
  * subscriptions are fixed per socket, so any change (expiries, re-centring, reconnect) opens a new
    generation and closes the old one after the new one delivers data (overlap switch)
  * market closed: the WS is silent, so the last-session book comes from REST quote() for ATM +/- N
    strikes, throttled, and cached on disk per (underlying, session date) - gap G2
"""
from __future__ import annotations

import asyncio
import gzip
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import AsyncIterator, Callable

from ..candles import is_daily, resample

IST_OFFSET_MS = 19_800_000
from ..config import Settings
from ..expiry_selector import ExpiryStats
from ..instruments import InstrumentStore, Segment
from ..models import Candle, ChainSnapshot, MarketState, UnderlyingTick, Venue
from ..normalize import nubra as nb
from ..ratelimit import Backoff, SlidingWindow, TokenBucket
from .base import MarketDataSource, SourceEvent, SourceStatus

log = logging.getLogger("orderflow.nubra")
IST = nb.IST


def _hm(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


@dataclass
class _Plan:
    expiries: tuple[date, ...]
    keys: tuple[str, ...]          # orderbook subscriptions (instrument keys)
    atm: float | None              # underlying price the depth set was centred on
    limited: bool                  # True when the budget could not cover every LTP>0 strike
    window: int | None = None      # strikes above and below ATM (None = all)


@dataclass
class _Gen:
    """One socket generation for one underlying."""
    gen_id: int
    underlying: str
    plan: _Plan
    created: float = field(default_factory=time.time)
    last_msg: float = 0.0
    first_msg: threading.Event = field(default_factory=threading.Event)
    sock: object | None = None
    connected: bool = False
    errors: list[str] = field(default_factory=list)


def strike_window(strikes, price: float, n: int) -> set[float]:
    """The strike nearest `price` plus n strikes above and n below."""
    ks = sorted(set(strikes))
    if not ks:
        return set()
    i = min(range(len(ks)), key=lambda j: abs(ks[j] - price))
    return set(ks[max(0, i - n): i + n + 1])


class NubraSource(MarketDataSource):
    venue = Venue.NUBRA
    market = "india"

    def __init__(self, settings: Settings, session=None, data_dir: Path | None = None, queue_max: int = 200_000,
                 history_limiter=None):
        self.s = settings
        self._session = session
        self._data_dir = data_dir
        self.store = InstrumentStore(Venue.NUBRA, settings.underlyings.stock_exchange)
        self.futures: dict[str, list[tuple[date, str, int]]] = {}
        self.q: asyncio.Queue = asyncio.Queue(maxsize=queue_max)
        self.dropped = 0
        self.loop: asyncio.AbstractEventLoop | None = None
        self.sdk = None
        self._md = None
        lim = settings.limits.nubra
        self._rest = TokenBucket(lim.rest_requests_per_sec, burst=2)
        # Nubra history is 60 req/min per account: share the app's backfill limiter when running inside the app
        self._hist = history_limiter or SlidingWindow(lim.history_requests_per_min)
        self._chains: dict[tuple[str, date], tuple[float, dict]] = {}
        self.gens: dict[str, _Gen] = {}
        self._gen_seq = 0
        self._chain_seen: dict[str, tuple] = {}
        self.prices: dict[str, float] = {}
        self.snapshot_ts_ms: dict[str, int] = {}
        self._closed_tasks: dict[str, asyncio.Task] = {}
        self._backoff: dict[str, Backoff] = {}
        self._tasks: list[asyncio.Task] = []
        self._locks: dict[str, asyncio.Lock] = {}
        self.errors: list[str] = []
        self.window_fn: Callable[[str], int | None] = lambda u: None          # strikes each side of ATM (None = all)
        self.on_keys: Callable[[str, frozenset[str] | None], None] | None = None   # told which options are followed

    # ------------------------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        if self._session is None:
            from app.auth import NubraSession
            from app.settings import load
            app_settings = load()
            self._session = NubraSession(app_settings)
            self._data_dir = self._data_dir or app_settings.data_dir
        self.sdk = self._session.sdk or await asyncio.to_thread(self._session.login, "orderflow")
        from nubra_python_sdk.marketdata.market_data import MarketData
        self._md = MarketData(self.sdk)
        await asyncio.to_thread(self._load_master)
        self._tasks.append(asyncio.create_task(self._watchdog(), name="nubra-watchdog"))
        log.info("Nubra source ready: %d option underlyings", len(self.store.underlyings()))

    def _master_df(self):
        """Nubra's contract list of today (app/refdata.py: from memory, disk or Nubra). It is empty when Nubra has not published
        it (weekends / holidays): download again, then fall back to the latest list of the last 7 days
        (same rule as the main app, app/core.py)."""
        import pandas as pd
        import requests
        from app import refdata
        ok = lambda df: df is not None and not df.empty and "derivative_type" in df.columns \
            and (df["derivative_type"] == "OPT").any()
        try:
            df = refdata.today(self.sdk)
            if ok(df):
                return df
            log.info("Nubra's contract list is empty - downloading today's list again")
            self.sdk._get_instruments()
            df = self.sdk.DF_REF_DATA
            if ok(df):
                return df
        except Exception as e:
            log.warning("Nubra refdata download failed: %s", str(e)[:200])
        headers = dict(getattr(self.sdk, "HEADERS", None) or type(self.sdk).HEADERS)
        today = date.today()
        for k in range(1, 8):
            d = (today - timedelta(days=k)).isoformat()
            rows: list[dict] = []
            for ex in ("NSE", "BSE", "MCX"):
                url = f"{self.sdk.API_BASE_URL}/refdata/refdata/{d}" + ("" if ex == "NSE" else f"?exchange={ex}")
                try:
                    r = requests.get(url, headers=headers, timeout=120)
                except Exception as e:
                    log.warning("Nubra refdata %s (%s) failed: %s", d, ex, str(e)[:150])
                    continue
                data = r.json().get("refdata") if r.status_code == 200 else None
                rows += data if isinstance(data, list) else ([data] if data else [])
            df = pd.DataFrame(rows).rename(columns={"zanskar_name": "nubra_name"}) if rows else None
            if ok(df):
                log.warning("Nubra contract list for today is empty - order flow uses the list of %s (%d rows)", d, len(df))
                return df
        raise RuntimeError("Nubra instrument master is empty (today and the last 7 days)")

    def _load_master(self) -> None:
        df = self._master_df()
        segs = set(self.s.underlyings.include_segments.get("india", []))
        opt = df[(df["derivative_type"] == "OPT") & (df["asset_type"].isin(segs))]
        rows = json.loads(opt.to_json(orient="records"))      # NA -> None (pd.NA is not JSON/bool safe)
        closes = {k: v for k, v in self.s.pricing.expiry_close.items() if k in ("NSE", "BSE", "MCX")}
        self.store.load(nb.instruments(rows, closes).values())
        fut = json.loads(df[df["derivative_type"] == "FUT"][["asset", "exchange", "expiry", "stock_name", "ref_id"]]
                         .to_json(orient="records"))
        self.futures.clear()
        for r in fut:
            if r.get("expiry"):
                self.futures.setdefault(r["asset"].upper(), []).append((nb.ymd(r["expiry"]), r["stock_name"], int(r["ref_id"])))
        for v in self.futures.values():
            v.sort()

    async def stop(self) -> None:
        for t in self._tasks + list(self._closed_tasks.values()):
            t.cancel()
        self._tasks.clear()
        for u in list(self.gens):
            await self.unwatch(u)

    # -------------------------------------------------------------------------------------- REST
    async def _rest_json(self, method: str, path: str, history: bool = False, **kw):
        limiter = self._hist if history else self._rest
        bo = Backoff(self.s.limits.reconnect.initial_s, self.s.limits.reconnect.max_s)
        for attempt in range(5):
            await limiter.acquire()
            try:
                r = await asyncio.to_thread(self._session.call, self._md.client.request, method, self._md._url(path), **kw)
                return r.json()
            except Exception as e:
                msg = str(e)
                if ("429" in msg or "Server error" in msg or "Failed after retries" in msg) and attempt < 4:
                    d = bo.next()
                    log.warning("Nubra %s %s: %s - retry in %.1fs", method, path.split("?")[0], msg[:80], d)
                    await asyncio.sleep(d)
                    continue
                raise

    def history_json(self, query: dict) -> dict:
        """POST charts/timeseries in the calling (worker) thread; the caller holds the history limiter."""
        return self._session.call(self._md.client.request, "post", self._md._url("charts/timeseries"), json=query).json()

    def _q(self, underlying: str) -> str:
        ex = self.store.info(underlying).exchange
        return "" if ex == "NSE" else f"exchange={ex}"

    async def _chain_raw(self, underlying: str, expiry: date, max_age_s: float = 60) -> dict:
        key = (underlying, expiry)
        hit = self._chains.get(key)
        if hit and time.time() - hit[0] < max_age_s:
            return hit[1]
        q = self._q(underlying)
        body = await self._rest_json("get", f"optionchains/{underlying}?{q + '&' if q else ''}expiry={expiry:%Y%m%d}")
        self._chains[key] = (time.time(), body)
        cp = nb.px(body.get("chain", {}).get("cp"))
        if cp:
            self.prices.setdefault(underlying, cp)
        return body

    # ---------------------------------------------------------------------------------- interface
    async def underlyings(self) -> list[str]:
        return self.store.underlyings()

    async def instruments(self, underlying: str):
        u = underlying.upper()
        return {i.key: i for e in self.store.expiries(u) for i in self.store.options(u, e)}

    async def chain(self, underlying: str, expiry: date) -> ChainSnapshot:
        return nb.chain(await self._chain_raw(underlying.upper(), expiry), self.store.by_key)

    async def expiry_stats(self, underlying: str) -> dict[date, ExpiryStats]:
        u = underlying.upper()
        out = {}
        for e in self.store.expiries(u, int(time.time() * 1000)):
            try:
                out[e] = stats_from_chain(await self._chain_raw(u, e, max_age_s=300))
            except Exception as ex:
                log.warning("stats %s %s: %s", u, e, str(ex)[:120])
        return out

    def market_state(self, underlying: str) -> MarketState:
        ex = self.store.info(underlying).exchange if underlying.upper() in self.store else "NSE"
        if not self.in_session(ex):
            return MarketState.MARKET_CLOSED
        g = self.gens.get(underlying.upper())
        stale = self.s.limits.stale_after_s["india_live"]
        if g is not None:
            ref = g.last_msg or g.created
            if time.time() - ref > stale:
                return MarketState.STALE
        return MarketState.LIVE

    def in_session(self, exchange: str, now: datetime | None = None) -> bool:
        from app.tradingcal import is_trading_day
        now = now or datetime.now(IST)
        o, c = (_hm(x) for x in self.s.sessions.get(exchange, ("09:15", "15:30")))
        return is_trading_day(now.date()) and o <= now.time() <= c

    def last_session_date(self, exchange: str, now: datetime | None = None) -> date:
        from app.tradingcal import is_trading_day, prev_trading_day
        now = now or datetime.now(IST)
        o = _hm(self.s.sessions.get(exchange, ("09:15", "15:30"))[0])
        d = now.date()
        return d if is_trading_day(d) and now.time() >= o else prev_trading_day(d)

    def status(self) -> SourceStatus:
        last = max((g.last_msg for g in self.gens.values()), default=0.0)
        states = {self.market_state(u) for u in self.gens} or {MarketState.MARKET_CLOSED if not self.in_session("NSE") else MarketState.LIVE}
        state = MarketState.STALE if MarketState.STALE in states else MarketState.LIVE if MarketState.LIVE in states else MarketState.MARKET_CLOSED
        return SourceStatus(Venue.NUBRA, state, all(g.connected for g in self.gens.values()) if self.gens else self.sdk is not None,
                            snapshot_ts_ms=max(self.snapshot_ts_ms.values(), default=None),
                            last_msg_ms=int(last * 1000) or None,
                            subscriptions=sum(len(g.plan.keys) for g in self.gens.values()),
                            errors=(self.errors + [e for g in self.gens.values() for e in g.errors])[-10:])

    async def events(self) -> AsyncIterator[SourceEvent]:
        while True:
            yield await self.q.get()

    # ------------------------------------------------------------------------------------- watch
    def _budget(self, underlying: str) -> int:
        lim = self.s.limits.nubra
        total = int(lim.max_depth_instruments * lim.depth_budget_share)
        used = sum(len(g.plan.keys) for u, g in self.gens.items() if u != underlying)
        return max(0, total - used)

    async def watch(self, underlying: str, expiries: list[date], force: bool = False,
                    only_if: _Gen | None = None) -> None:
        """`only_if`: do nothing when that generation was replaced meanwhile (watchdog vs. a settings change)."""
        u = underlying.upper()
        lock = self._locks.setdefault(u, asyncio.Lock())
        async with lock:
            if only_if is not None and self.gens.get(u) is not only_if:
                return
            chains = {e: await self._chain_raw(u, e) for e in expiries}
            snaps = {e: nb.chain(b, self.store.by_key) for e, b in chains.items()}
            snap_px = next((s.underlying_price for s in snaps.values() if s.underlying_price), None)
            live = self.prices.get(u)                    # only current while the underlying is being streamed
            price = (live or snap_px) if u in self.gens else (snap_px or live)
            window = self.window_fn(u) if price else None
            inside: set[str] | None = None
            if window is not None:
                inside = set()
                for s in snaps.values():
                    ks = strike_window((i.strike for i in s.instruments.values()), price, window)
                    inside |= {k for k, i in s.instruments.items() if i.strike in ks}
            universe = [(abs(i.strike - (price or i.strike)), k) for s in snaps.values() for k, i in s.instruments.items()
                        if (inside is None or k in inside) and (q := s.quotes.get(k)) and q.ltp and q.ltp > 0]
            budget = self._budget(u)
            keys = tuple(sorted(k for _, k in sorted(universe)[:budget]))
            plan = _Plan(tuple(sorted(expiries)), keys, price, len(universe) > budget, window)
            if plan.limited:
                log.warning("%s: depth budget %d < %d LTP>0 strikes; nearest-ATM strikes kept", u, budget, len(universe))
            if self.on_keys is not None:
                self.on_keys(u, None if inside is None else frozenset(inside))
            for s in snaps.values():
                self._emit_now(s)
            cur = self.gens.get(u)
            if not force and cur and cur.plan.expiries == plan.expiries and cur.plan.keys == plan.keys:
                cur.plan.atm = plan.atm
                return
            await self._switch(u, plan)
            if self.market_state(u) is MarketState.MARKET_CLOSED:
                old = self._closed_tasks.pop(u, None)
                if old:
                    old.cancel()
                self._closed_tasks[u] = asyncio.create_task(self._closed_snapshot(u, plan, snaps), name=f"closed-{u}")

    async def unwatch(self, underlying: str) -> None:
        u = underlying.upper()
        g = self.gens.pop(u, None)
        t = self._closed_tasks.pop(u, None)
        if t:
            t.cancel()
        if g is not None:
            await asyncio.to_thread(self._close_sock, g)

    async def _switch(self, u: str, plan: _Plan) -> None:
        """Open a new generation; once it delivers data (or times out / market closed) make it active
        and close the previous one."""
        self._gen_seq += 1
        g = _Gen(self._gen_seq, u, plan)
        old = self.gens.get(u)
        await asyncio.to_thread(self._open_sock, g)
        if self.market_state(u) is not MarketState.MARKET_CLOSED and old is not None:
            await asyncio.to_thread(g.first_msg.wait, self.s.limits.nubra.switch_timeout_s)
        self.gens[u] = g
        log.info("%s: generation %d active (%d orderbooks, %d expiries)", u, g.gen_id, len(plan.keys), len(plan.expiries))
        if old is not None:
            await asyncio.to_thread(self._close_sock, old)

    # ------------------------------------------------------------------- SDK socket (SDK thread)
    def _open_sock(self, g: _Gen) -> None:
        from nubra_python_sdk.ticker.websocketdata import NubraDataSocket
        info = self.store.info(g.underlying)
        lim = self.s.limits.nubra

        def touch():
            g.last_msg = time.time()
            g.first_msg.set()

        def on_orderbook(d):
            touch()
            try:
                self._emit_threadsafe(g, nb.orderbook(d))
            except Exception as e:
                g.errors.append(f"orderbook: {e}")

        def on_option(c):
            touch()
            try:
                for ev in self._chain_diff(g.underlying, c):
                    self._emit_threadsafe(g, ev)
            except Exception as e:
                g.errors.append(f"chain: {e}")

        def on_index(d):
            touch()
            t = nb.index_ws(d)
            if t is not None and t.underlying == g.underlying:
                self._emit_threadsafe(g, t)

        def on_error(m):
            g.errors.append(str(m)[:200])
            log.warning("%s gen %d socket: %s", g.underlying, g.gen_id, str(m)[:200])

        sock = NubraDataSocket(client=self.sdk, on_orderbook_data=on_orderbook, on_option_data=on_option,
                               on_index_data=on_index, on_error=on_error,
                               on_connect=lambda *_: setattr(g, "connected", True),
                               on_close=lambda *_: setattr(g, "connected", False),
                               reconnect=True, persist_subscriptions=True)
        g.sock = sock
        sock.connect()
        if info.segment in (Segment.INDEX, Segment.STOCK):
            sock.subscribe([g.underlying], data_type="index", exchange=info.exchange)
        sock.subscribe([f"{g.underlying}:{e:%Y%m%d}" for e in g.plan.expiries], data_type="option", exchange=info.exchange)
        refs = [str(self.store.by_key[k].ref_id) for k in g.plan.keys]
        if refs:
            sock.change_orderbook_depth(lim.depth_levels)
            for i in range(0, len(refs), lim.subscribe_batch):
                sock.subscribe(refs[i:i + lim.subscribe_batch], data_type="orderbook")

    @staticmethod
    def _close_sock(g: _Gen) -> None:
        try:
            if g.sock is not None:
                g.sock.close()
        except Exception as e:  # pragma: no cover - SDK shutdown noise
            log.debug("close: %s", e)

    def _chain_diff(self, underlying: str, c) -> list[SourceEvent]:
        """WS option-chain update (the SDK resends the whole merged chain) -> only changed options."""
        out: list[SourceEvent] = []
        cp = nb.px(getattr(c, "current_price", None))
        if cp:
            out.append(UnderlyingTick(Venue.NUBRA, underlying, int(time.time() * 1000), cp, "chain_cp"))
        for o in list(c.ce or []) + list(c.pe or []):
            q = nb.chain_option(o)
            sig = (q.ltp, q.volume, q.oi)
            if self._chain_seen.get(q.key) != sig:
                self._chain_seen[q.key] = sig
                out.append(q)
        return out

    def _emit_threadsafe(self, g: _Gen, ev: SourceEvent) -> None:
        self.loop.call_soon_threadsafe(self._put, g.underlying, g.gen_id, ev)

    def _put(self, u: str, gen_id: int, ev: SourceEvent) -> None:
        cur = self.gens.get(u)
        if cur is not None and cur.gen_id != gen_id and ev.__class__ is not UnderlyingTick:
            return                                   # stale generation after a switch
        if isinstance(ev, UnderlyingTick):
            self.prices[u] = ev.price
        self._emit_now(ev)

    def _emit_now(self, ev: SourceEvent) -> None:
        if self.q.full():
            self.q.get_nowait()
            self.dropped += 1
        self.q.put_nowait(ev)

    # ---------------------------------------------------------------------- market-closed snapshot
    def _snapshot_path(self, u: str, day: date) -> Path:
        d = Path(self._data_dir or "data") / "orderflow" / "snapshots"
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{u}_{day:%Y%m%d}.json.gz"

    async def _closed_snapshot(self, u: str, plan: _Plan, snaps: dict[date, ChainSnapshot]) -> None:
        """Last-session books for ATM +/- N strikes per expiry from REST, cached per session date."""
        info = self.store.info(u)
        path = self._snapshot_path(u, self.last_session_date(info.exchange))
        cache: dict[str, dict] = {}
        if path.exists() and self.s.cache.closed_snapshot_cache:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                cache = json.load(f)
        n = self.s.limits.nubra.closed_snapshot_strikes
        price = self.prices.get(u) or plan.atm or 0
        ranked: list[tuple[int, float, str]] = []
        keys = set(plan.keys)
        for rank, (e, s) in enumerate(sorted(snaps.items())):
            in_plan = [k for k in s.instruments if k in keys]
            strikes = set(sorted({s.instruments[k].strike for k in in_plan}, key=lambda k: abs(k - price))[:2 * n + 1])
            ranked += [(rank, abs(s.instruments[k].strike - price), k) for k in in_plan if s.instruments[k].strike in strikes]
        # nearest expiry first, then closest to ATM: the chart fills from the middle outwards
        picks = [k for _, _, k in sorted(ranked)]
        fetched = unsaved = 0

        def save() -> None:
            if self.s.cache.closed_snapshot_cache and cache:
                tmp = path.with_suffix(".tmp")
                with gzip.open(tmp, "wt", encoding="utf-8") as f:
                    json.dump(cache, f, separators=(",", ":"))
                tmp.replace(path)

        try:
            for k in picks:
                ref = str(self.store.by_key[k].ref_id)
                body = cache.get(ref)
                if body is None:
                    try:
                        body = await self._rest_json("get", f"orderbooks/{ref}?levels={self.s.limits.nubra.depth_levels}")
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        log.warning("snapshot %s %s: %s", u, ref, str(e)[:100])
                        continue
                    cache[ref] = body
                    fetched += 1
                    unsaved += 1
                    if unsaved >= 25:          # save progress: a restart resumes instead of starting over
                        save()
                        unsaved = 0
                q = nb.orderbook(body)
                self.snapshot_ts_ms[u] = max(self.snapshot_ts_ms.get(u, 0), q.ts_ms)
                self._emit_now(q)
        finally:
            if unsaved:
                save()
        ts = self.snapshot_ts_ms.get(u)
        log.info("%s: market closed - last-session snapshot of %d books (%d fetched, %d cached) as of %s",
                 u, len(picks), fetched, len(picks) - fetched,
                 datetime.fromtimestamp(ts / 1000, timezone.utc).astimezone(IST).strftime("%Y-%m-%d %H:%M:%S IST") if ts else "-")

    # ----------------------------------------------------------------------------- watchdog
    async def _watchdog(self) -> None:
        last_recentre = time.time()
        while True:
            await asyncio.sleep(5)
            for u, g in list(self.gens.items()):
                try:
                    dead = g.sock is not None and not getattr(g.sock, "keep_alive", True)
                    if dead or self.market_state(u) is MarketState.STALE:
                        bo = self._backoff.setdefault(u, Backoff(self.s.limits.reconnect.initial_s, self.s.limits.reconnect.max_s))
                        d = bo.next()
                        log.warning("%s: socket %s - reconnecting in %.1fs", u, "gave up" if dead else "stale", d)
                        await asyncio.sleep(d)
                        if self.gens.get(u) is g:
                            await self.watch(u, list(g.plan.expiries), force=True, only_if=g)
                    elif g.last_msg:
                        self._backoff.pop(u, None)
                except Exception as e:
                    self.errors.append(f"watchdog {u}: {e}")
            if time.time() - last_recentre >= self.s.limits.nubra.recentre_every_s:
                last_recentre = time.time()
                for u, g in list(self.gens.items()):
                    if (g.plan.limited or g.plan.window) and g.plan.atm and (p := self.prices.get(u)):
                        step = self.store.strike_step(u, g.plan.expiries[0], around=p) or 0
                        if step and abs(p - g.plan.atm) > max(1, min(2, (g.plan.window or 8) // 4)) * step:
                            log.info("%s: re-centring depth set (%.2f -> %.2f)", u, g.plan.atm, p)
                            try:
                                await self.watch(u, list(g.plan.expiries), only_if=g)
                            except Exception as e:           # keep the watchdog alive; next round retries
                                self.errors.append(f"re-centre {u}: {e}")

    # ------------------------------------------------------------------------------- candles
    async def candles(self, underlying: str, tf: str, start_ms: int, end_ms: int) -> list[Candle]:
        u = underlying.upper()
        info = self.store.info(u)
        if info.segment is Segment.COMMODITY:
            today = datetime.now(IST).date()
            futs = [f for f in self.futures.get(u, []) if f[0] >= today]
            if not futs:
                return []
            typ, value = "FUT", futs[0][1]
        else:
            typ, value = ("INDEX" if info.segment is Segment.INDEX else "STOCK"), u
        out: list[Candle] = []
        t = start_ms
        daily = is_daily(tf)                  # daily and longer: Nubra "1d" bars (SDK interval list), merged locally
        chunk = (180 if daily else 5) * 86_400_000
        while t < end_ms:
            t2 = min(end_ms, t + chunk)
            req = {"exchange": info.exchange, "type": typ, "values": [value],
                   "fields": ["open", "high", "low", "close", "cumulative_volume"],
                   "startDate": datetime.fromtimestamp(t / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                   "endDate": datetime.fromtimestamp(t2 / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                   "interval": "1d" if daily else "1m", "intraDay": False, "realTime": False}
            try:
                body = await self._rest_json("post", "charts/timeseries", history=True, json={"query": [req]})
                out += nb.candles(body, value)
            except Exception as e:
                log.warning("candles %s %s: %s", u, typ, str(e)[:150])
            t = t2
        dedup = {c.ts_ms: c for c in out}
        return resample([dedup[k] for k in sorted(dedup)], tf, IST_OFFSET_MS)


def stats_from_chain(body: dict) -> ExpiryStats:
    """Raw optionchains body -> volume / OI / |dOI| totals for that expiry (units)."""
    c = body.get("chain", body)
    vol = oi = doi = 0.0
    for o in (c.get("ce") or []) + (c.get("pe") or []):
        vol += o.get("volume") or 0
        cur, prev = o.get("oi") or 0, o.get("prev_oi")
        oi += cur
        if prev is not None:
            doi += abs(cur - prev)
    return ExpiryStats(nb.ymd(c["expiry"]), float(vol), float(oi), float(doi))
