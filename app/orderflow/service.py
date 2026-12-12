"""OrderFlowService: runs the pipeline per market and feeds WebSocket clients (docs/WS_PROTOCOL.md).

Runtimes: "india" (NubraSource, live), "crypto" (BinanceSource, live), and at most one "replay"
(ReplaySource over a recorded day). Each runtime: source -> FlowRouter (pricing, ladder, footprint),
ExpirySelector (live) and a recorder (live). A 100 ms tick recomputes due flows and pushes per-client
diffs (changed ladder buckets, changed footprint candles, stats) - at most 10 messages/s per client, a
full snapshot on connect / after a mapping-mode change / after a replay seek, status once a second.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

from . import codec
from .config import Settings, load_events
from .expiry_selector import ExpirySelector, ExpiryService, Selection
from .flow import FlowRouter, UnderlyingFlow
from app.tradingcal import is_trading_day

from .candles import TF_MINUTES, bucket_start
from .footprint import CAPTURED, NO_ORDERFLOW
from .history_approx import HistoryApprox
from .history_approx_crypto import CryptoHistoryApprox
from .ladder import LadderRow, diff as ladder_diff
from .models import MarketState, OptionQuote, SelectionEvent, TradeTick
from .recorder import OrderFlowRecorder
from .sources.replay import ReplayEnd, ReplayReset, ReplaySource

log = logging.getLogger("orderflow.service")
TZ = {"india": "Asia/Kolkata", "crypto": "UTC"}
TZ_OFFSET_MS = {"india": 19_800_000, "crypto": 0}        # daily-bar boundaries (IST has no DST)
SNAPSHOT_CANDLES = 300
SNAPSHOT_PROFILES = 30


def row(r: LadderRow) -> list:
    return [r.price, round(r.res_dq, 2), round(r.sup_dq, 2), round(r.res_qty, 2), round(r.sup_qty, 2),
            int(r.res_orders), int(r.sup_orders)]


@dataclass(eq=False)
class Client:
    symbol: str
    tf: str = "1m"
    expiries: list[date] | None = None
    q: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=64))
    last_ladder: dict = field(default_factory=dict)
    last_stats: dict | None = None
    last_now: dict | None = None
    need_snapshot: bool = True
    sent: int = 0
    dropped: int = 0

    def push(self, msg: dict) -> None:
        if self.q.full():                      # slow client: drop the oldest diff, force a resync
            try:
                self.q.get_nowait()
            except asyncio.QueueEmpty:
                pass
            self.dropped += 1
            self.need_snapshot = True
        self.q.put_nowait(msg)
        self.sent += 1


@dataclass(eq=False)
class Runtime:
    market: str
    mode: str                                  # live | replay
    source: object = None
    router: FlowRouter | None = None
    selector: ExpirySelector | None = None
    expiry_svc: ExpiryService | None = None
    recorder: OrderFlowRecorder | None = None
    approx: HistoryApprox | None = None
    state: str = "starting"                    # starting | ready | disabled | error
    error: str | None = None
    clients: dict[str, set[Client]] = field(default_factory=dict)
    tasks: list[asyncio.Task] = field(default_factory=list)
    selections: dict[str, list[date]] = field(default_factory=dict)
    latency_ms: float | None = None
    attempts: int = 0                          # failed start attempts (retry backoff)
    msg_rate: float = 0.0
    _count: int = 0
    _count_t: float = field(default_factory=time.time)
    _close_timers: dict[str, asyncio.TimerHandle] = field(default_factory=dict)
    _opening: dict[str, asyncio.Task] = field(default_factory=dict)
    _prof_dirty: dict[str, set] = field(default_factory=dict)

    def now_ms(self) -> int:
        if self.mode == "replay" and self.source is not None and self.source.position_ms:
            return int(self.source.position_ms)
        return int(time.time() * 1000)


class OrderFlowService:
    def __init__(self, settings: Settings, app_settings=None, rec=None, data_dir: Path | None = None,
                 markets: tuple[str, ...] = ("india", "crypto")):
        self.s = settings
        self.app_s = app_settings
        self.rec = rec
        env = getattr(app_settings, "env", "PROD") if app_settings else "PROD"
        self.base = Path(data_dir) if data_dir else settings.recording_dir(env)
        self.app_data_dir = getattr(app_settings, "data_dir", None) if app_settings else None
        self.markets = markets
        self.runtimes: dict[str, Runtime] = {}
        self.events = load_events().events

    # --------------------------------------------------------------------------------- lifecycle
    def source_for(self, market: str) -> str:
        """Configured source per venue: settings.sources, overridable by ORDERFLOW_SOURCE_INDIA / _CRYPTO."""
        env = os.getenv(f"ORDERFLOW_SOURCE_{market.upper()}")
        return (env or getattr(self.s.sources, market)).strip().lower()

    def replay_day(self) -> date | None:
        v = os.getenv("ORDERFLOW_REPLAY_DATE")
        return date.fromisoformat(v) if v else self.s.sources.replay_date

    async def start(self) -> None:
        self.replay_markets: set[str] = set()
        for m in self.markets:
            if self.source_for(m) == "replay":
                day = self.replay_day()
                if day is None:
                    log.error("%s source is 'replay' but no replay_date / ORDERFLOW_REPLAY_DATE is set", m)
                    continue
                if self.replay_markets:
                    log.error("only one market can replay at a time; %s stays off", m)
                    continue
                self.replay_markets.add(m)
                try:
                    await self.start_replay(m, day, 1.0)
                    log.info("order flow %s: replaying %s (configured source)", m, day)
                except FileNotFoundError as e:
                    log.error("order flow %s replay: %s", m, e)
                continue
            rt = self.runtimes[m] = Runtime(m, "live")
            rt.tasks.append(asyncio.create_task(self._start_live(rt), name=f"of-start-{m}"))

    async def stop(self) -> None:
        for rt in list(self.runtimes.values()):
            await self._stop_runtime(rt)

    async def _stop_runtime(self, rt: Runtime) -> None:
        for t in rt.tasks:
            t.cancel()
        if rt.expiry_svc:
            await rt.expiry_svc.stop()
        if rt.approx:
            await rt.approx.stop()
        if rt.source is not None:
            try:
                await rt.source.stop()
            except Exception as e:
                log.debug("stop %s: %s", rt.market, e)
        if rt.recorder:
            await asyncio.to_thread(rt.recorder.stop)

    async def _session(self):
        """The app's NubraSession (never a second login). Waits for the app's login to finish."""
        if self.rec is None:
            return None
        for _ in range(300):
            sess = getattr(self.rec, "session", None)
            if sess is not None and sess.sdk is not None:
                return sess
            await asyncio.sleep(1)
        raise RuntimeError("the app's Nubra login did not complete within 5 minutes")

    async def _start_live(self, rt: Runtime) -> None:
        try:
            if rt.market == "india":
                if self.app_s is not None and getattr(self.app_s, "use_mock", False):
                    rt.state, rt.error = "disabled", "USE_MOCK=1 - India order flow runs on real Nubra data only"
                    log.warning(rt.error)
                    return
                from .sources.nubra import NubraSource
                shared = getattr(getattr(self.rec, "backfill", None), "nubra_rl", None)   # the app's 60/min history limiter
                rt.source = NubraSource(self.s, session=await self._session(), data_dir=self.app_data_dir,
                                        history_limiter=shared)
            else:
                from .sources.binance import BinanceSource
                rt.source = BinanceSource(self.s)
            await rt.source.start()
            rt.router = FlowRouter(self.s, rt.source.market, rt.source.store)
            es = self.s.expiry_selection
            rt.selector = ExpirySelector(es.weights, es.max_expiries, self.events, tuple(es.always_include),
                                         es.event_min_oi_share)
            rt.expiry_svc = ExpiryService(rt.selector, rt.source.market, rt.source.expiry_stats, rt.source.bounds,
                                          lambda sel, rt=rt: self._on_selection(rt, sel), es.recompute_minutes * 60,
                                          segment_fn=lambda u, rt=rt: str(rt.source.store.info(u).segment))
            if self.s.recording.enabled:
                rt.recorder = OrderFlowRecorder(self.base, rt.market, TZ[rt.market])
                rt.recorder.start()
            else:
                log.info("order flow %s live recording disabled", rt.market)
            if self.s.historical_approx.enabled:
                rt.approx = (HistoryApprox if rt.market == "india" else CryptoHistoryApprox)(self.s, rt.source, self.base)
            rt.tasks += [asyncio.create_task(self._consume(rt), name=f"of-consume-{rt.market}"),
                         asyncio.create_task(self._tick(rt), name=f"of-tick-{rt.market}")]
            rt.expiry_svc.start()
            rt.state = "ready"
            for u in self.s.underlyings.always_on:
                if u in rt.source.store:
                    await self.open_chart(rt, u)
            log.info("order flow %s ready", rt.market)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # a venue outage at startup (e.g. Nubra login timing out) must not leave the market down until a
            # restart: retry with backoff, 1 min doubling to 10 min, and say so in /status and the UI
            rt.attempts += 1
            wait = min(600, 60 * 2 ** (rt.attempts - 1))
            rt.state, rt.error = "error", f"{type(e).__name__}: {str(e)[:200]} - retrying in {wait}s (attempt {rt.attempts})"
            log.warning("order flow %s failed to start (%s) - retry %d in %ds", rt.market, e, rt.attempts, wait)
            for t in rt.tasks:
                if t is not asyncio.current_task():
                    t.cancel()
            if rt.source is not None:
                try:
                    await rt.source.stop()
                except Exception:
                    pass
            if rt.recorder:
                await asyncio.to_thread(rt.recorder.stop)
            rt.source = rt.router = rt.selector = rt.expiry_svc = rt.recorder = rt.approx = None
            rt.tasks = [asyncio.current_task()]
            await asyncio.sleep(wait)
            rt.state = "starting"
            await self._start_live(rt)

    # ------------------------------------------------------------------------------------ replay
    async def start_replay(self, market: str, day: date, speed: float = 1.0) -> Runtime:
        old = self.runtimes.pop("replay", None)
        if old:
            await self._stop_runtime(old)
        rt = Runtime(market, "replay")
        rt.source = ReplaySource(self.s, market, day, self.base, speed)
        await rt.source.start()
        rt.router = FlowRouter(self.s, market, rt.source.store)
        rt.state = "ready"
        self.runtimes["replay"] = rt
        rt.tasks += [asyncio.create_task(self._consume(rt), name="of-consume-replay"),
                     asyncio.create_task(self._tick(rt), name="of-tick-replay")]
        return rt

    async def stop_replay(self) -> None:
        rt = self.runtimes.pop("replay", None)
        if rt:
            for cs in rt.clients.values():
                for c in cs:
                    c.push({"type": "status", "state": "REPLAY_STOPPED"})
            await self._stop_runtime(rt)

    def replay_dates(self) -> dict[str, list[str]]:
        out = {}
        for m in ("india", "crypto"):
            d = self.base / "rec" / m
            out[m] = sorted(p.stem for p in d.glob("*.sqlite")) if d.exists() else []
        return out

    # -------------------------------------------------------------------------------- charts
    def runtime_for(self, symbol: str, mode: str = "live") -> Runtime:
        u = symbol.upper()
        if mode == "replay":
            rt = self.runtimes.get("replay")
            if rt is None:
                raise KeyError("no replay running - POST /api/orderflow/replay/start first")
            if u not in rt.source.store:
                raise KeyError(f"{u} is not in the recording")
            return rt
        for m in self.markets:
            rt = self.runtimes.get(m)
            if rt and rt.state == "ready" and u in rt.source.store:
                return rt
        rp = self.runtimes.get("replay")                 # a market configured with source = replay
        if rp is not None and rp.market in getattr(self, "replay_markets", set()) and u in rp.source.store:
            return rp
        states = {m: (r.state, r.error) for m, r in self.runtimes.items()}
        raise KeyError(f"{u}: no live market lists it (markets: {states})")

    async def open_chart(self, rt: Runtime, symbol: str) -> UnderlyingFlow:
        u = symbol.upper()
        t = rt._close_timers.pop(u, None)
        if t:
            t.cancel()
        if rt.mode == "live" and u not in rt.expiry_svc.underlyings:
            task = rt._opening.get(u)
            if task is None:                       # concurrent callers share one opening (startup vs a request)
                rt.router.flow(u)
                task = rt._opening[u] = asyncio.ensure_future(rt.expiry_svc.add(u))
                task.add_done_callback(lambda _t, u=u: rt._opening.pop(u, None))
            await asyncio.shield(task)
        return rt.router.flow(u)

    def close_chart_later(self, rt: Runtime, symbol: str, delay_s: float = 60) -> None:
        u = symbol.upper()
        if rt.mode != "live" or rt.clients.get(u) or u in self.s.underlyings.always_on:
            return
        loop = asyncio.get_running_loop()
        rt._close_timers[u] = loop.call_later(delay_s, lambda: asyncio.ensure_future(self._close_chart(rt, u)))

    async def _close_chart(self, rt: Runtime, u: str) -> None:
        if rt.clients.get(u):
            return
        rt.expiry_svc.underlyings.discard(u)
        rt.router.flows.pop(u, None)
        await rt.source.unwatch(u)
        log.info("%s: chart closed, unwatched", u)

    async def _on_selection(self, rt: Runtime, sel: Selection) -> None:
        u = sel.underlying
        rt.selections[u] = sel.selected
        rt.router.flow(u).set_expiries(sel.selected)
        if rt.recorder:
            insts = [i for e in rt.source.store.expiries(u) for i in rt.source.store.options(u, e)]
            rt.recorder.record_instruments(u, insts)
            rt.recorder.record_event(SelectionEvent(u, int(time.time() * 1000), sel.selected), u)
        await rt.source.watch(u, sel.selected)
        for c in rt.clients.get(u, ()):
            c.push({"type": "selection", "selection": sel.to_dict()})

    # ------------------------------------------------------------------------------------ loops
    async def _consume(self, rt: Runtime) -> None:
        store = rt.source.store
        async for ev in rt.source.events():
            if isinstance(ev, ReplayReset):
                rt.router = FlowRouter(self.s, rt.market, store)
                for u, exps in rt.selections.items():
                    rt.router.flow(u).set_expiries(exps)
                for cs in rt.clients.values():
                    for c in cs:
                        c.need_snapshot = True
                continue
            if isinstance(ev, ReplayEnd):
                for cs in rt.clients.values():
                    for c in cs:
                        c.push({"type": "status", "state": "REPLAY_DONE", "position_ms": ev.position_ms})
                continue
            if isinstance(ev, SelectionEvent):
                rt.selections[ev.underlying] = ev.expiries
                rt.router.flow(ev.underlying).set_expiries(ev.expiries)
                continue
            now = rt.now_ms()                       # receive time: live wall clock / replay recorded time
            rt.router.advance(now)                  # pricing grid by receive time (identical in replay)
            rt.router.on_event(ev)
            rt._count += 1
            if isinstance(ev, (OptionQuote, TradeTick)) and rt.mode == "live" and ev.ts_ms:
                lat = time.time() * 1000 - ev.ts_ms            # negative = local clock behind the exchange
                if -10_000 < lat < 60_000:
                    rt.latency_ms = lat if rt.latency_ms is None else 0.9 * rt.latency_ms + 0.1 * lat
            if rt.recorder:
                rt.recorder.record_event(ev, codec.underlying_of(ev, store.by_key), now)

    async def _tick(self, rt: Runtime) -> None:
        last_status = 0.0
        last_snap = 0.0
        while True:
            await asyncio.sleep(0.1)
            try:
                now = rt.now_ms()
                rt.router.advance(now)                  # idle grid step (no-op while events flow)
                t = time.time()
                if t - rt._count_t >= 1:
                    rt.msg_rate, rt._count, rt._count_t = rt._count / (t - rt._count_t), 0, t
                status_due = t - last_status >= 1
                for u, flow in list(rt.router.flows.items()):
                    dirty = flow.fp.take_dirty()
                    pdirty = flow.profile.take_dirty()
                    if rt.recorder and pdirty:
                        rt._prof_dirty.setdefault(u, set()).update(pdirty)
                    for c in list(rt.clients.get(u, ())):
                        msg = self._client_update(rt, flow, c, dirty, now, pdirty)
                        if msg:
                            c.push(msg)
                        if status_due:
                            c.push(self.status_msg(rt, u))
                if status_due:
                    last_status = t
                if rt.recorder and t - last_snap >= self.s.recording.snapshot_every_s:
                    last_snap = t
                    for u, flow in rt.router.flows.items():
                        if flow.ladder is not None:
                            rt.recorder.record_snapshot(u, now, {"ladder": [row(r) for r in flow.ladder_view().values()],
                                                                 "stats": self.stats(flow, now)})
                        for t1 in sorted(rt._prof_dirty.pop(u, set())):
                            prof = flow.profile_candle("1m", t1)
                            if prof:
                                rt.recorder.record_profile(u, t1, prof)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("tick %s", rt.market)

    # --------------------------------------------------------------------------------- messages
    def stats(self, flow: UnderlyingFlow, now_ms: int) -> dict:
        st = flow.top_stats(now_ms)
        st.pop("diag", None)
        st["support_dq"], st["resistance_dq"] = round(st["support_dq"], 2), round(st["resistance_dq"], 2)
        st["session_net_delta"] = round(st["session_net_delta"], 3)
        return st

    def market_state(self, rt: Runtime, u: str) -> tuple[str, int | None]:
        if rt.mode == "replay":
            return MarketState.REPLAY.value, rt.source.position_ms
        st = rt.source.market_state(u)
        snap = getattr(rt.source, "snapshot_ts_ms", {}).get(u) if st is MarketState.MARKET_CLOSED else None
        return st.value, snap

    def status_msg(self, rt: Runtime, u: str) -> dict:
        state, snap = self.market_state(rt, u)
        src = rt.source.status()
        msg = {"type": "status", "state": state, "snapshot_ts": snap, "connected": src.connected,
               "feed_last_ms": src.last_msg_ms, "latency_ms": None if rt.latency_ms is None else round(rt.latency_ms, 1),
               "msg_rate": round(rt.msg_rate, 1), "subscriptions": src.subscriptions, "errors": src.errors[-3:],
               "mode": rt.mode}
        if rt.mode == "replay":
            msg["replay"] = rt.source.replay_info()
        return msg

    def snapshot(self, rt: Runtime, flow: UnderlyingFlow, c: Client, now_ms: int) -> dict:
        state, snap = self.market_state(rt, flow.u)
        view = flow.ladder_view(c.expiries)
        c.last_ladder, c.need_snapshot = view, False
        c.last_stats = self.stats(flow, now_ms)
        sel = rt.selector.last.get(flow.u).to_dict() if rt.selector and flow.u in rt.selector.last else \
            {"selected": [e.isoformat() for e in rt.selections.get(flow.u, [])]}
        live_tf = c.tf in flow.fp.tfs                 # chart-only timeframes (30m .. 1mo) get no live footprint
        fp = [x.view(c.expiries) for x in flow.fp.series(c.tf)[-SNAPSHOT_CANDLES:]] if live_tf else []
        c.last_now = flow.profile_now(c.expiries)
        prof = flow.profile_series(c.tf, expiries=c.expiries)[-SNAPSHOT_PROFILES:] if live_tf else []
        return {"type": "snapshot", "symbol": flow.u, "market": rt.market, "mode": rt.mode, "state": state,
                "snapshot_ts": snap, "t": now_ms, "tf": c.tf, "bucket": flow.bucket,
                "filter": [e.isoformat() for e in c.expiries] if c.expiries else None, "selection": sel,
                "ladder": [row(r) for r in view.values()], "stats": c.last_stats,
                "footprint": [x.to_dict(flow.fp.ratio, flow.fp.min_dq) for x in fp],
                "profile": prof, "profile_now": c.last_now,
                "status": self.status_msg(rt, flow.u)}

    def _client_update(self, rt: Runtime, flow: UnderlyingFlow, c: Client, dirty: set, now_ms: int,
                       pdirty: set = frozenset()) -> dict | None:
        if flow.ladder is None:
            return None
        if c.need_snapshot:
            return self.snapshot(rt, flow, c, now_ms)
        out: dict = {"type": "diff", "t": now_ms}
        view = flow.ladder_view(c.expiries)
        changed, removed = ladder_diff(c.last_ladder, view)
        if changed or removed:
            out["ladder"] = {"u": [row(r) for r in changed], "d": removed}
            c.last_ladder = view
        fp = [flow.fp_candle(tf, ts, c.expiries).to_dict(flow.fp.ratio, flow.fp.min_dq)
              for tf, ts in sorted(dirty) if tf == c.tf]
        if fp:
            out["fp"] = fp
        if pdirty and c.tf in flow.fp.tfs:           # candle profiles that changed, in the client's tf / filter
            step = TF_MINUTES[c.tf] * 60_000
            starts = sorted({t - t % step for t in pdirty})
            prof = [p for t in starts if (p := flow.profile_candle(c.tf, t, c.expiries))]
            if prof:
                out["profile"] = prof
        st = self.stats(flow, now_ms)
        if st != c.last_stats:
            out["stats"] = st
            c.last_stats = st
        pn = flow.profile_now(c.expiries)
        if pn != c.last_now:
            out["profile_now"] = pn
            c.last_now = pn
        return out if len(out) > 2 else None

    # ----------------------------------------------------------------------------------- candles
    async def candles(self, rt: Runtime, symbol: str, tf: str, frm: int, to: int, cells: bool,
                      approx: bool = False, expiries: list[date] | None = None) -> dict:
        u = symbol.upper()
        flow = rt.router.flows.get(u)
        if tf not in self.s.orderflow.timeframes:
            return await self._chart_candles(rt, u, flow, tf, frm, to, cells, expiries)
        hist = await rt.source.candles(u, tf, frm, to)
        by_ts = {c.ts_ms: {"t": c.ts_ms, "o": c.open, "h": c.high, "l": c.low, "c": c.close, "v": c.volume} for c in hist}
        if flow is not None:                              # live candles newer than the history API has
            for c in flow.fp.series(tf, frm, to):
                if c.ts_ms not in by_ts and c.open is not None:
                    by_ts[c.ts_ms] = {"t": c.ts_ms, "o": c.open, "h": c.high, "l": c.low, "c": c.close, "v": None}
        jobs = {}
        rows = []
        tz = TZ[rt.market]
        from zoneinfo import ZoneInfo
        for ts in sorted(by_ts):
            r = by_ts[ts]
            fpc = flow.fp_candle(tf, ts, expiries) if flow is not None else None
            if fpc is not None and any(c.bull_dq or c.bear_dq for c in fpc.cells.values()):
                src = fpc                                 # captured trades (cancellation-only candles do not count)
            else:
                src = None
                if rt.approx is not None:
                    d = datetime.fromtimestamp(ts / 1000, timezone.utc).astimezone(ZoneInfo(tz)).date()
                    ap = rt.approx.get(u, d)
                    if ap is not None:
                        src = ap.candles[tf].get(ts)
                        src = src.view(expiries) if src is not None else None
                    elif approx and (date.today() - d).days <= (self.s.historical_approx.max_days_back if rt.market == "india"
                                                                else self.s.historical_approx.crypto_max_days_back) \
                            and (rt.market != "india" or is_trading_day(d)):
                        j = rt.approx.enqueue(u, d)
                        jobs[d.isoformat()] = j.state
            if src is None:
                r["status"] = NO_ORDERFLOW
            else:
                full = src.to_dict(flow.fp.ratio if flow else self.s.orderflow.imbalance_ratio,
                                   flow.fp.min_dq if flow else self.s.orderflow.imbalance_min_dq)
                r.update(status=full["status"], volume=full["volume"], delta=full["delta"], poc=full["poc"])
                if cells:
                    r["cells"] = full["cells"]
            rows.append(r)
        return {"symbol": u, "tf": tf, "candles": rows, "approx_jobs": jobs}

    async def _chart_candles(self, rt: Runtime, u: str, flow, tf: str, frm: int, to: int, cells: bool,
                             expiries: list[date] | None) -> dict:
        """30m .. 1mo: OHLC from the source; volume / delta / cells summed from 15m footprint candles
        (captured first, approximate history where nothing was captured). No live pushes for these."""
        hist = await rt.source.candles(u, tf, frm, to)
        off = TZ_OFFSET_MS[rt.market]
        fp_tfs = self.s.orderflow.timeframes
        base = "15m" if "15m" in fp_tfs else fp_tfs[-1]
        agg: dict[int, dict] = {}

        def add(fc) -> None:
            traded = {px: c for px, c in fc.cells.items() if c.bull_dq or c.bear_dq}   # cancellations only: no volume
            if not traded:
                return
            a = agg.setdefault(bucket_start(fc.ts_ms, tf, off), {"status": "approx", "cells": {}})
            if fc.status == CAPTURED:
                a["status"] = CAPTURED
            for px, cell in traded.items():
                x = a["cells"].setdefault(px, [0.0, 0.0])
                x[0] += cell.bull_dq
                x[1] += cell.bear_dq

        seen: set[int] = set()
        if flow is not None:
            for fc in flow.fp.series(base, frm, to):
                v = fc.view(expiries)
                if any(c.bull_dq or c.bear_dq for c in v.cells.values()):
                    add(v)
                    seen.add(fc.ts_ms)
        if rt.approx is not None:
            for d in rt.approx.cached_days(u):
                day0 = int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000) - off
                if day0 + 86_400_000 < frm or day0 > to:
                    continue
                st = rt.approx.get(u, d)
                for fc in st.series(base, frm, to) if st is not None and base in st.candles else []:
                    if fc.ts_ms not in seen:
                        add(fc.view(expiries))
        rows = []
        for c in sorted(hist, key=lambda c: c.ts_ms):
            r = {"t": c.ts_ms, "o": c.open, "h": c.high, "l": c.low, "c": c.close, "v": c.volume}
            a = agg.get(c.ts_ms)
            if a is None:
                r["status"] = NO_ORDERFLOW
            else:
                cs = a["cells"]
                r.update(status=a["status"], volume=round(sum(b + s for b, s in cs.values()), 3),
                         delta=round(sum(b - s for b, s in cs.values()), 3),
                         poc=max(cs, key=lambda p: cs[p][0] + cs[p][1]) if cs else None)
                if cells:
                    r["cells"] = {str(px): {"bull": round(b, 3), "bear": round(s, 3), "bull_qty": 0, "bear_qty": 0,
                                            "trades": 0, "unknown": 0, "ask_orders": 0, "bid_orders": 0,
                                            "cancel_qty": 0, "cancel_dq": 0, "imb": None}
                                  for px, (b, s) in sorted(cs.items())}
            rows.append(r)
        return {"symbol": u, "tf": tf, "candles": rows, "approx_jobs": {}}
