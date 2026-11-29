"""Recorder: wires feeds -> live state -> (recorder gate) -> pipeline -> store, plus daily jobs."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import date, datetime, time as dtime, timedelta

from . import tradingcal
from .alerts import Alerter
from .anchors import AnchorBook
from .backfill import Backfiller
from .chain import build_chain, expiries_of
from .hub import Hub
from .instruments import InstrumentMaster, from_nubra_rows
from .livestate import LiveState
from .models import Event
from .pipeline import Pipeline
from .schedules import RecorderGate, ScheduleStore
from .settings import IST, Settings
from .universe import Universe, build_india, plan_shards
from .wal import Wal

log = logging.getLogger("recorder")

JOBS = {"login": dtime(8, 15), "universe": dtime(8, 30), "anchors_close": dtime(15, 30, 30)}


class Recorder:
    def __init__(self, s: Settings, store=None):
        self.s = s
        self.env = s.env
        self.alerter = Alerter(s)
        self.mock = None
        if s.use_mock:
            from .feeds.mock import MockMarket
            self.mock = MockMarket({**s.c("india", default={}), **s.c("crypto", default={})})
        self.store = store or self._make_store()
        self.wal = Wal(s.data_dir / "wal", self.env)
        mb = int(s.c("pipeline", "buffer_mb", default=512))
        self.pipeline = Pipeline(self.store, self.wal, self.env, cap_bytes=mb << 20,
                                 flush_seconds=float(s.c("pipeline", "flush_seconds", default=2.0)),
                                 flush_rows=int(s.c("pipeline", "flush_rows", default=100_000)), alerter=self.alerter)
        self.schedules = ScheduleStore(s.data_dir / "config.sqlite")
        self.schedules.seed_defaults(s.use_mock)
        self.gate = RecorderGate(self.schedules, on_window_end=self._window_end, calendar=not s.use_mock)
        open_t, close_t = (dtime(0, 0), dtime(23, 59, 59)) if s.use_mock else (s.session_open, s.session_close)
        self.anchors = AnchorBook(self.env, open_t, close_t)
        self.master = InstrumentMaster(s, self._load_master)
        self.live = LiveState(self.master, self.anchors)
        from .sr_manager import SRManager
        self.sr = SRManager(self)
        self.hub = Hub(self.live, self.chain, sr_payload=self.sr.ws_payload)
        self.universe: Universe | None = None
        self.session = None
        self.feeds: dict[str, object] = {}
        self.backfill: Backfiller | None = None
        self.started_at = int(time.time() * 1000)
        self._fired: set[tuple[str, date]] = set()
        self._tasks: list[asyncio.Task] = []
        self.crypto_instruments = []
        self.errors: dict[str, str] = {}

    # ------------------------------------------------------------ construction helpers
    def _make_store(self):
        if self.s.use_mock:
            from .storage.memory import MemoryStore
            return MemoryStore(self.env, synth=self.mock, row_budget=400_000)
        if os.getenv("STORAGE", "").lower() == "memory":
            # explicit opt-in for local runs without ClickHouse: live data, nothing persisted
            from .storage.memory import MemoryStore
            log.warning("STORAGE=memory: live data is NOT persisted (no ClickHouse)")
            return MemoryStore(self.env, row_budget=400_000)
        from .storage.clickhouse import ClickHouseStore
        return ClickHouseStore(self.s.clickhouse_url, self.env, self.s.c("retention", default={}))

    def _load_master(self):
        if self.mock is not None:
            return self.mock.master_list()
        from nubra_python_sdk.refdata.instruments import InstrumentData
        idx = self.s.c("india", "index_exchange", default={"NIFTY": "NSE"})
        rows = []
        for ex in sorted(set(idx.values()) | {"NSE"}):
            df = self.session.call(InstrumentData(self.session.sdk).get_instruments_dataframe, exchange=ex)
            rows += df.to_dict("records")
        return from_nubra_rows(rows, idx) + list(self.crypto_instruments)

    # ------------------------------------------------------------ events
    def on_event(self, ev: Event) -> None:
        rows = self.live.on_event(ev)
        if rows and self.gate.records(ev.source, ev.instrument_id):
            for r in rows:
                self.pipeline.put(r)

    def chain(self, symbol: str, expiry: date, basis: str = "spot") -> dict:
        return build_chain(self.master, self.live.snapshot, self.anchors, symbol, expiry, basis,
                           today=datetime.now(IST).date(), ts=int(time.time() * 1000))

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        await self.store.init()
        n = await self.pipeline.replay(boot=True)
        if n:
            log.info("replayed %d WAL segments", n)
        if not self.s.use_mock:
            # Serve immediately with crypto; Nubra (login can take minutes when its API is slow)
            # comes up in the background and is merged in when ready.
            from .auth import NubraSession
            self.session = NubraSession(self.s, self.alerter)
            await self._load_crypto()
            self.master.set(list(self.crypto_instruments))
            await self.rebuild_universe(reason="startup (crypto; Nubra pending)")
            self._tasks.append(asyncio.create_task(self._nubra_boot(), name="nubra-boot"))
        else:
            await asyncio.to_thread(self.master.load)
            await self.rebuild_universe(reason="startup")
        await self._init_anchors(datetime.now(IST))
        self.gate.reconcile(datetime.now(IST))
        self.backfill = Backfiller(self.store, self.env, self.master, self.session)
        self.pipeline.start()
        self.hub.start()
        self._tasks += [asyncio.create_task(self._jobs(), name="jobs"),
                        asyncio.create_task(self.backfill.run(), name="backfill")]
        if not self.s.use_mock:
            self._tasks.append(asyncio.create_task(self._seed_loop(), name="rest-seed"))

    async def _nubra_boot(self) -> None:
        """Log in to Nubra, load the instrument master and start the Nubra feed - retrying every
        minute until it works, without blocking the web server."""
        delay = 60
        while True:
            try:
                # backstop: a login attempt (3 tries + backoff) may not take longer than 3 minutes
                await asyncio.wait_for(asyncio.to_thread(self.session.login, "startup"), timeout=180)
                self.errors.pop("login", None)
                await asyncio.wait_for(asyncio.to_thread(self.master.load), timeout=300)
                await self.rebuild_universe(reason="startup")
                await self._init_anchors(datetime.now(IST))
                self.nubra_ready = True
                log.info("Nubra ready")
                return
            except Exception as e:
                self.errors["login"] = f"Nubra not ready (retrying in {delay}s): {str(e)[:250]}"
                log.warning("Nubra boot failed, retrying in %ss: %s", delay, str(e)[:200])
                await asyncio.sleep(delay)
                delay = min(delay * 2, 600)

    async def _load_crypto(self) -> None:
        import httpx
        from .feeds.binance import RegionBlocked, check_access, load_instruments
        c = self.s.c("crypto", default={})
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                await check_access(client)
                self.crypto_instruments = await load_instruments(client, c.get("symbols", []),
                                                                 c.get("option_underlyings", []),
                                                                 int(c.get("option_expiries", 3)))
        except RegionBlocked as e:
            self.errors["binance"] = str(e)
            self.alerter.alert("binance-blocked", str(e))
        except Exception as e:
            self.errors["binance"] = f"Binance unavailable: {type(e).__name__}: {e}"[:300]

    async def rebuild_universe(self, reason: str) -> None:
        now = datetime.now(IST)
        spot = {i.underlying: (self.live.snapshot(i.instrument_id) or {}).get("ltp") or i.prev_close
                for i in self.master.items.values() if i.kind in ("index", "stock")}
        spot = {k: v for k, v in spot.items() if v}
        india = build_india(list(self.master.items.values()), self.s.c("india", default={}), now, spot,
                            self.s.c("depth", default={}))
        crypto = [i for i in self.master.items.values() if i.exchange == "BINANCE"]
        india.instruments += crypto
        for w in india.warnings:
            log.warning("universe: %s", w)
        self.universe = india
        ids = [i.instrument_id for i in india.instruments]
        log.info("universe (%s): %d instruments, %d depth subscriptions", reason, len(ids), india.depth_count)
        if self.mock is not None:
            from .feeds.mock import MockFeed
            if "mock" not in self.feeds:
                self.feeds["mock"] = MockFeed(self.mock, self.env, self.on_event, ids)
                self.feeds["mock"].start()
            else:
                self.feeds["mock"].set_ids(ids)
            return
        if self.session is not None and self.session.sdk is not None:
            from .feeds.nubra import NubraFeed
            nf = self.feeds.get("nubra")
            if nf is None:
                nf = self.feeds["nubra"] = NubraFeed(self.session, self.env, self.on_event, self.alerter,
                                                     market_open=self.india_open)
            try:
                await nf.apply(india, plan_shards(india))
            except Exception as e:
                self.errors["nubra_feed"] = f"{type(e).__name__}: {e}"[:300]
                self.alerter.alert("nubra-feed", f"Nubra feed failed to start: {e}")
        if crypto and "binance" not in self.feeds and "binance" not in self.errors:
            from .feeds.binance import BinanceFeed
            bf = self.feeds["binance"] = BinanceFeed(self.env, self.on_event, self.s.c("crypto", default={}), self.alerter)
            await bf.start(crypto)

    def _rest_snapshot(self) -> list[Event]:
        """Last traded prices + full index option chains from Nubra REST. Used while the market is
        closed (the WebSocket sends nothing then) so the screens show real numbers. These events
        update the live view only - they are not recorded (no schedule runs outside market hours).

        ~75 requests, run 4 at a time; indices, index futures and option chains go first so the
        option-chain page fills earliest. Stops early if Nubra keeps failing."""
        from concurrent.futures import ThreadPoolExecutor, as_completed

        from nubra_python_sdk.marketdata.market_data import MarketData
        from .feeds.nubra import PRICE_DIVISOR, iv_pct
        md = MarketData(self.session.sdk)
        now = int(time.time() * 1000)
        px = lambda v: None if v is None else v / PRICE_DIVISOR
        u = self.universe
        indices = set(self.s.c("india", "indices", default=[]))
        index_ex = self.s.c("india", "index_exchange", default={})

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
                    evs.append(Event(inst.instrument_id, self.env, "nubra", now, now, "greeks", {
                        "ltp": px(o.last_traded_price), "iv": iv_pct(o.iv), "delta": o.delta, "gamma": o.gamma,
                        "theta": o.theta, "vega": o.vega, "oi": o.open_interest,
                        "prev_oi": o.previous_open_interest, "volume": o.volume}))
            return evs

        jobs = []   # (priority, fn, args)
        for i in u.instruments:
            if i.source != "nubra":
                continue
            if i.kind == "index" or (i.kind == "future" and i.underlying in indices):
                jobs.append((0, price, (i,)))
            elif i.kind == "stock":
                jobs.append((2, price, (i,)))
        for und, exps in u.active_expiries.items():
            if und in indices:
                jobs += [(1, chain, (und, e)) for e in exps]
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
                    log.debug("REST snapshot item failed: %s", e)
                    if fails >= 8 and fails > ok:
                        log.warning("REST snapshot stopped early: Nubra API failing (%s)", str(e)[:120])
                        for g in futs:
                            g.cancel()
                        break
        return out

    async def _seed_loop(self) -> None:
        """Load Nubra REST data as soon as Nubra is ready, then every 5 minutes while the Indian
        market is closed (the WebSocket is silent then). Checks readiness every 5 s."""
        last = 0.0
        while True:
            ready = getattr(self, "nubra_ready", False) and self.session is not None and self.session.sdk is not None
            due = last == 0.0 or (time.time() - last >= 300 and not self.india_open())
            if ready and due:
                t0 = time.time()
                try:
                    events = await asyncio.to_thread(self._rest_snapshot)
                    for ev in events:
                        self.live.on_event(ev)      # live view only; never recorded
                    log.info("REST snapshot: %d instruments refreshed in %.1fs", len(events), time.time() - t0)
                    last = time.time() if events else 0.0      # nothing came back -> retry soon
                except Exception as e:
                    log.warning("REST snapshot failed: %s", e)
                    last = time.time() - 240                    # retry in ~1 minute
            await asyncio.sleep(5)

    def india_open(self) -> bool:
        if self.s.use_mock:
            return True
        st = tradingcal.market_status(datetime.now(IST), self.s.session_open, self.s.session_close)
        return st["open"]

    async def _init_anchors(self, now: datetime) -> None:
        today = now.date()
        self.anchors.start_day(today, int(now.timestamp() * 1000))
        self.anchors.load(await self.store.anchors_for(self.env, today.isoformat()))
        ids = [i.instrument_id for i in (self.universe.instruments if self.universe else []) if i.source == "nubra"]
        missing = [i for i in ids if i not in self.anchors.prev_close]
        if self.mock is not None:
            self._seed_mock_anchors(today, ids)
        elif missing:
            prev = tradingcal.prev_trading_day(today)
            close_ms = int(datetime.combine(prev, self.s.session_close, IST).timestamp() * 1000)
            open_ms = int(datetime.combine(prev, self.s.session_open, IST).timestamp() * 1000)
            rows = await self.store.last_rows_before(self.env, close_ms, open_ms)
            n = self.anchors.reconstruct_prev_close({k: v for k, v in rows.items() if k in set(missing)})
            if n:
                log.warning("reconstructed %d prev_close anchors from stored rows of %s", n, prev)

    def _seed_mock_anchors(self, today: date, ids: list[str]) -> None:
        """Mock: anchors come from the generator (09:15 today / previous weekday 15:30)."""
        from .anchors import STORED
        o_ms = int(datetime.combine(today, dtime(9, 15), IST).timestamp() * 1000)
        prev = today - timedelta(days=1)
        while prev.weekday() >= 5:
            prev -= timedelta(days=1)
        c_ms = int(datetime.combine(prev, dtime(15, 30), IST).timestamp() * 1000)
        for iid in ids:
            if self.mock.instruments.get(iid) is None:
                continue
            for kind, ts in (("day_open", o_ms), ("prev_close", c_ms)):
                st = self.mock.state(iid, ts)
                row = {"trade_date": today.isoformat(), "env": self.env, "instrument_id": iid, "kind": kind,
                       "ts": ts, "flags": 0, **{k: st.get(k) for k in STORED}}
                (self.anchors.day_open if kind == "day_open" else self.anchors.prev_close)[iid] = row

    # ------------------------------------------------------------ daily jobs
    def _due(self, name: str, now: datetime) -> bool:
        key = (name, now.date())
        t = JOBS[name]
        if key in self._fired or now.time() < t:
            return False
        self._fired.add(key)
        # only fire if we are within 10 minutes of the slot (no catch-up at e.g. 14:00 for login)
        return datetime.combine(now.date(), t, IST) + timedelta(minutes=10) > now or name == "anchors_close"

    async def _jobs(self) -> None:
        last_day = datetime.now(IST).date()
        for name, t in JOBS.items():   # don't re-fire today's past jobs right after boot
            if datetime.now(IST).time() > t and name != "anchors_close":
                self._fired.add((name, last_day))
        n = 0
        while True:
            await asyncio.sleep(1)
            now = datetime.now(IST)
            try:
                try:
                    await self.sr.tick()
                    if n % 2 == 0:
                        await self.sr.flush()
                except Exception:
                    log.exception("S/R engine tick failed")
                if n % 5 == 0:
                    self.gate.reconcile(now)
                if now.date() != last_day:
                    last_day = now.date()
                    await self._init_anchors(now)
                trading = tradingcal.is_trading_day(now.date())
                if trading and self._due("login", now) and self.session is not None:
                    await asyncio.to_thread(self.session.login, "daily-08:15", True)
                if trading and self._due("universe", now):
                    await asyncio.to_thread(self.master.load, True)
                    await self.rebuild_universe("daily-08:30")
                if self._backup_due(now):
                    await self._backup(now)
                if trading and not self.s.use_mock and self._due("anchors_close", now):
                    rows = self.anchors.capture_session_end()
                    log.info("captured %d prev_close anchors for the next session", len(rows))
                anchors = self.anchors.drain_writes()
                if anchors:
                    await self.store.insert_anchors(anchors)
                for f in self.feeds.values():
                    gaps = getattr(f, "gaps", None)
                    if gaps is not None:
                        closed = gaps.drain()
                        if closed:
                            for g in closed:
                                g["backfilled"] = 1
                            await self.store.insert_gaps(closed)
                            ids = [i.instrument_id for i in self.universe.instruments
                                   if i.source == g["source"] and i.kind in ("future", "spot", "perp", "index", "stock")]
                            for g in closed:
                                self.backfill.enqueue_gap(g, ids)
                n += 1
            except Exception as e:
                log.exception("jobs loop error")
                self.errors["jobs"] = f"{type(e).__name__}: {e}"[:300]

    def _backup_due(self, now: datetime) -> bool:
        if self.s.use_mock or not self.s.c("backup", "nightly", default=True):
            return False
        t = dtime.fromisoformat(self.s.c("backup", "time", default="02:00"))
        key = ("backup", now.date())
        if key in self._fired or not (t <= now.time() < (datetime.combine(now.date(), t) + timedelta(minutes=10)).time()):
            return False
        self._fired.add(key)
        return True

    async def _backup(self, now: datetime) -> None:
        """Nightly ClickHouse BACKUP to the 'backups' disk (see deploy/clickhouse/backups.xml)."""
        name = f"{self.store.database}-{now:%Y%m%d}.zip"
        try:
            await self.store.command(f"BACKUP DATABASE {self.store.database} TO Disk('backups', '{name}') ASYNC")
            log.info("nightly backup started: %s", name)
        except Exception as e:
            self.alerter.alert("backup", f"Nightly ClickHouse backup failed: {e}")

    def _window_end(self, sched, now: datetime) -> None:
        loop = getattr(self, "loop", None)
        if loop is not None:
            loop.call_soon_threadsafe(lambda: loop.create_task(self._close_day(sched, now)))

    async def _close_day(self, sched, now: datetime) -> None:
        """Flush, verify row counts, mark the day complete."""
        try:
            await self.pipeline.flush()
            day = now.date().isoformat()
            source = {"nubra_india": "nubra", "binance_crypto": "binance"}.get(sched.group, "nubra")
            stored = await self.store.count_day(self.env, day, source)
            expected = self.pipeline.day_counts.get((day, source), 0)
            complete = stored >= expected and self.pipeline.stats["insert_errors"] == 0
            await self.store.mark_day(self.env, day, sched.group, stored, complete)
            if not complete:
                self.alerter.alert("verify", f"{sched.group} {day}: stored {stored} rows, expected >= {expected}")
        except Exception as e:
            self.alerter.alert("verify", f"closing {sched.group} failed: {e}")

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for f in self.feeds.values():
            await f.stop()
        anchors = self.anchors.drain_writes()
        if anchors:
            try:
                await self.store.insert_anchors(anchors)
            except Exception as e:
                log.error("anchor write on shutdown failed: %s", e)
        await self.pipeline.stop()
        await self.store.close()

    # ------------------------------------------------------------ views
    def expiries(self, symbol: str, on: date | None = None) -> list[str]:
        on = on or datetime.now(IST).date()
        exps = expiries_of(self.master, symbol)
        if self.universe and on == datetime.now(IST).date() and symbol in self.universe.active_expiries:
            return self.universe.active_expiries[symbol]
        when = datetime.combine(on, dtime(9, 15), IST)
        return [e.isoformat() for e in tradingcal.active_expiries(exps, when, self.s.c("india", "roll_on",
                                                                                         default="last_expiry_day"))]

    def status(self) -> dict:
        feeds = {}
        for k, f in self.feeds.items():
            feeds[k] = f.refresh_status() if hasattr(f, "refresh_status") else f.status
        for k, v in self.errors.items():
            feeds.setdefault(k, {"state": "error"})["error"] = v
        u = self.universe
        return {"env": self.env, "mock": self.s.use_mock, "started_at": self.started_at,
                "login": self.session.status() if self.session else {"logged_in": False, "mock": True},
                "next_login": self._next_job("login"), "next_universe": self._next_job("universe"),
                "feeds": feeds, "pipeline": self.pipeline.status(), "schedules": self.gate.status(),
                "universe": {"instruments": len(u.instruments) if u else 0, "depth_subscriptions": u.depth_count if u else 0,
                             "depth_limit": u.depth_limit if u else 10000, "trimmed": u.trimmed if u else 0,
                             "warnings": u.warnings if u else [], "active_expiries": u.active_expiries if u else {}},
                "anchors": self.anchors.coverage([i.instrument_id for i in (u.instruments if u else [])
                                                  if i.source == "nubra" and i.kind == "option"]),
                "backfill": self.backfill.status() if self.backfill else None,
                "alerts": list(self.alerter.recent)[:20]}

    def _next_job(self, name: str) -> str | None:
        if self.s.use_mock:
            return None
        d = datetime.now(IST)
        t = JOBS[name]
        day = d.date() if d.time() < t and tradingcal.is_trading_day(d.date()) else tradingcal.next_trading_day(d.date())
        return datetime.combine(day, t, IST).isoformat()
