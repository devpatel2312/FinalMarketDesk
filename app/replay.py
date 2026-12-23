"""Historical view: the option chain, support / resistance and order flow of one past (or the current) session at any
second, from Nubra's 1-second history (the same data and trade rules as app/orderflow/backfill.py).

One DaySet = one underlying + day + expiry + strike window. Loading it costs about one request per 4 options; a finished
session is kept on disk (data/<ENV>/replay), so opening it again costs none. Stepping through time is local.
Not in Nubra's history: order-book quantities, so there is no liquidity ladder and only the best bid / ask.
"""
from __future__ import annotations

import asyncio
import gzip
import logging
import pickle
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time as dtime, timedelta
from types import SimpleNamespace

import numpy as np
from fastapi import APIRouter, HTTPException, Query

from . import tradingcal
from .chain import build_chain, change_of
from .futures import summary as futures_summary
from .models import Instrument as AppInstrument, future_id, option_id
from .day_lines import minute_marks
from .orderflow.backfill import Trades, _at, classify_seconds
from .orderflow.candles import TF_MINUTES, resample
from .orderflow.flow import UnderlyingFlow
from .orderflow.footprint import NO_ORDERFLOW
from .orderflow.instruments import InstrumentStore, Segment
from .orderflow.models import OptType, Venue
from .orderflow.normalize import nubra as nb
from .orderflow.pricing.core import _d1, _npdf, black76_delta, black76_vega
from .ratelimit import iso_utc
from .settings import IST
from .sr_engine import SREngine
from .sr_history import BEFORE_CLOSE_MS, FIELDS as SR_FIELDS, PER_REQUEST, _last

log = logging.getLogger("replay")
VERSION = 1
KEEP = 3                     # day sets in memory
MAX_OPTIONS = 150
SR_STEP_S = 10               # support / resistance is re-evaluated every 10 s of the session
CONTEXT_DAYS = 5             # plain candles before the session (chart background, previous close)
MONTH_LIMIT_DAYS = 90        # Nubra keeps about 3 months of intraday history


@dataclass
class Opt:
    inst: object                                     # orderflow Instrument
    trades: Trades
    grid: dict[str, np.ndarray]                      # per second: ltp bid ask iv (float32), oi volume (float64)


@dataclass
class DaySet:
    symbol: str
    day: date
    expiry: date
    n: int | None                                    # strikes each side (None = all)
    start: int
    end: int
    complete: bool                                   # the whole session is in
    exchange: str
    commodity: bool
    fut_symbol: str | None
    expiries: list[date]
    futures: list[tuple[date, str, int]]
    idx_t: np.ndarray
    idx_p: np.ndarray
    context: list                                    # 1m candles of the days before
    prev_close: float | None
    opts: list[Opt]
    lot: int = 1
    # previous session's close: {"ts", "price", "legs": [(strike, is call, OI, volume, LTP)]};
    # loaded with the events drawer or the Custom Delta column
    before: dict | None = None
    derived: dict = field(default_factory=dict)      # rebuilt after loading, not saved

    def sec(self, t: int) -> int:
        return int(min(max(t, self.start), self.end) - self.start) // 1000


class ReplayService:
    def __init__(self, core, orderflow):
        self.core, self.of = core, orderflow
        self.sets: OrderedDict[tuple, DaySet] = OrderedDict()
        self.jobs: dict[tuple, asyncio.Task] = {}
        self.state: dict[tuple, dict] = {}
        self.asked: dict[tuple, float] = {}              # when a page last asked for this key
        self.dir = core.s.data_dir / "replay"
        self.lists: OrderedDict[tuple, dict] = OrderedDict()     # (exchange, day) -> asset -> contract rows
        self.lists_lock = asyncio.Lock()

    # ---------------------------------------------------------------------------------- loading
    def _rt(self, u: str):
        try:
            return self.of.runtime_for(u)
        except KeyError:
            raise HTTPException(503, f"{u} is not available yet (waiting for the Nubra login)")

    def key(self, symbol: str, day: str | None, expiry: str, strikes: str) -> tuple:
        u = symbol.upper().strip()
        rt = self._rt(u)
        info = rt.source.store.info(u)
        last = rt.source.last_session_date(info.exchange)
        try:
            d = date.fromisoformat(day) if day else last
            e = expiry if expiry == "current" else date.fromisoformat(expiry).isoformat()
            n = "all" if strikes == "all" else str(min(200, max(1, int(strikes))))
        except ValueError:
            raise HTTPException(400, "date and expiry must be YYYY-MM-DD, strikes a number or all")
        if d > last:
            raise HTTPException(400, f"no {u} session on {d:%d %b %Y} yet")
        if not tradingcal.is_trading_day(d):
            raise HTTPException(400, f"the market was closed on {d:%a %d %b %Y}")
        if (last - d).days > MONTH_LIMIT_DAYS:
            raise HTTPException(400, "Nubra keeps about 3 months of second-by-second history")
        return u, d.isoformat(), e, n

    def load(self, key: tuple, refresh: bool = False) -> dict:
        self.asked[key] = time.time()
        ds = self.sets.get(key)
        # by state, not by job: a finished job stays listed for a moment
        loading = (self.state.get(key) or {}).get("state") == "running"
        if not loading and ds is not None and not (refresh and not ds.complete):
            self.sets.move_to_end(key)
            return {"state": "done", **self.info(ds, key)}
        if not loading:
            for k, t in list(self.jobs.items()):         # nobody waits for it any more: stop asking Nubra
                if time.time() - self.asked.get(k, 0) > 5:
                    t.cancel()
            self.state[key] = {"state": "running", "done": 0, "total": 0, "error": None}
            task = self.jobs[key] = asyncio.create_task(self._job(key), name=f"replay-{key[0]}-{key[1]}")
            task.add_done_callback(lambda t: self.jobs.pop(key, None) if self.jobs.get(key) is t else None)
        return {**self.state[key], "date": key[1]}

    def status(self, key: tuple) -> dict:
        """Progress; starts the load when needed. An error is reported once, then a new request tries again."""
        st = self.state.get(key)
        if key not in self.sets and key not in self.jobs and st and st["state"] == "error":
            self.state.pop(key)
            return {**st, "date": key[1]}
        return self.load(key)

    def info(self, ds: DaySet, key: tuple) -> dict:
        return {"symbol": ds.symbol, "date": ds.day.isoformat(), "start": ds.start, "end": ds.end, "complete": ds.complete,
                "expiry": ds.expiry.isoformat(), "choice": key[2], "strikes": key[3],
                "expiries": [e.isoformat() for e in ds.expiries], "options": len(ds.opts)}

    async def _job(self, key: tuple) -> None:
        try:
            ds = await asyncio.to_thread(self._read, key)
            if ds is None:
                ds = await self._fetch(key)
                await asyncio.to_thread(self._derive, ds)
                if ds.complete:
                    await asyncio.to_thread(self._write, key, ds)
            else:
                await asyncio.to_thread(self._derive, ds)
            self.sets[key] = ds
            self.sets.move_to_end(key)
            while len(self.sets) > KEEP:
                self.sets.popitem(last=False)
            self.state[key] = {"state": "done"}
        except asyncio.CancelledError:
            self.state.pop(key, None)
            raise
        except Exception as e:
            log.warning("replay %s: %s", key, e)
            self.state[key] = {"state": "error", "done": 0, "total": 0, "error": str(getattr(e, "detail", e))[:200]}

    def _path(self, key: tuple):
        return self.dir / ("_".join(key).replace("/", "-") + ".pkl.gz")

    def _read(self, key: tuple) -> DaySet | None:
        p = self._path(key)
        if not p.exists():
            return None
        try:
            with gzip.open(p, "rb") as f:                # written only by this app, into its own data folder
                version, ds = pickle.load(f)
            if version == VERSION and ds.before and len(ds.before["legs"][0]) < 5:
                ds.before = None                         # saved before closing prices were kept
            return ds if version == VERSION else None
        except Exception as e:
            log.warning("saved day %s is not readable (%s): loading it again", p.name, e)
            return None

    def _write(self, key: tuple, ds: DaySet) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self._path(key).with_suffix(".tmp")
        saved = replace(ds, derived={})                  # a copy: pages keep reading `ds` while this is written
        try:
            with gzip.open(tmp, "wb", compresslevel=1) as f:
                pickle.dump((VERSION, saved), f, protocol=pickle.HIGHEST_PROTOCOL)
            tmp.replace(self._path(key))
        except OSError as e:
            log.warning("could not save %s: %s", tmp.name, e)

    async def _contracts(self, rt, u: str, info, day: date) -> tuple[list, list]:
        """Options and futures as they were listed on that day (expired contracts are gone from today's list)."""
        src = rt.source
        live = [i for e in src.store.expiries(u) for i in src.store.options(u, e)], list(src.futures.get(u, []))
        if day >= datetime.now(IST).date():
            return live

        def fetch():
            import requests
            sdk = src.sdk
            headers = dict(getattr(sdk, "HEADERS", None) or type(sdk).HEADERS)
            url = f"{sdk.API_BASE_URL}/refdata/refdata/{day.isoformat()}" + ("" if info.exchange == "NSE" else f"?exchange={info.exchange}")
            r = src._session.call(requests.get, url, headers=headers, timeout=120)
            data = r.json().get("refdata") if r.status_code == 200 else None
            by: dict[str, list] = {}
            for x in data or []:
                if x.get("derivative_type") in ("OPT", "FUT") and str(x.get("exchange") or "NSE").upper() == info.exchange:
                    by.setdefault(str(x.get("asset") or "").upper(), []).append(x)
            return by

        def parsed(rows):
            closes = {k: v for k, v in self.of.s.pricing.expiry_close.items() if k in ("NSE", "BSE", "MCX")}
            opts = list(nb.instruments([x for x in rows if x.get("derivative_type") == "OPT"], closes).values())
            futs = sorted((nb.ymd(x["expiry"]), x["stock_name"], int(x["ref_id"])) for x in rows
                          if x.get("derivative_type") == "FUT" and x.get("expiry"))
            return opts, futs
        try:
            k = (info.exchange, day)
            async with self.lists_lock:                      # one download serves every instrument of that day
                if not self.lists.get(k):
                    self.lists[k] = await asyncio.to_thread(fetch)
                    while len(self.lists) > 2:
                        self.lists.popitem(last=False)
            opts, futs = parsed(self.lists[k].get(u, []))
            if opts:
                return opts, futs or live[1]
        except Exception as e:
            log.warning("contract list of %s failed: %s", day, str(e)[:160])
        return live

    def calendar(self, symbol: str) -> dict:
        """Days the historical view can open."""
        rt = self._rt(symbol.upper())
        last = rt.source.last_session_date(rt.source.store.info(symbol.upper()).exchange)
        first = last - timedelta(days=MONTH_LIMIT_DAYS)
        days = (first + timedelta(days=k) for k in range((last - first).days + 1))
        return {"first": first.isoformat(), "last": last.isoformat(), "days": [d.isoformat() for d in days if tradingcal.is_trading_day(d)]}

    async def expiries(self, symbol: str, day: str) -> list[str]:
        """Expiries that were listed on a day, nearest first."""
        u, d, _, _ = self.key(symbol, day, "current", "10")
        rt, d = self._rt(u), date.fromisoformat(d)
        opts, _ = await self._contracts(rt, u, rt.source.store.info(u), d)
        return [e.isoformat() for e in sorted({i.expiry for i in opts if i.expiry >= d})]

    async def _open(self, key: tuple) -> SimpleNamespace:
        """What a day consists of: its contracts, expiry, hours and the instrument behind the price."""
        u, day_s, choice, n_s = key
        rt = self._rt(u)
        info, day, n = rt.source.store.info(u), date.fromisoformat(day_s), None if n_s == "all" else int(n_s)
        o, c = (dtime(*map(int, x.split(":"))) for x in self.of.s.sessions.get(info.exchange, ("09:15", "15:30")))
        ms = lambda t: int(datetime.combine(day, t, IST).timestamp() * 1000)
        start, close, now = ms(o), ms(c), int(time.time() * 1000)
        end = min(close, now - now % 1000)
        options, futures = await self._contracts(rt, u, info, day)
        expiries = sorted({i.expiry for i in options if i.expiry >= day})
        if not expiries:
            raise RuntimeError(f"no {u} options were listed on {day:%d %b %Y}")
        expiry = expiries[0] if choice == "current" else next((e for e in expiries if e.isoformat() == choice), None)
        if expiry is None:
            raise RuntimeError(f"{u} had no expiry {choice} on {day:%d %b %Y}")
        commodity = info.segment is Segment.COMMODITY
        futures = [f for f in futures if f[0] >= day]
        fut = next((f for f in futures if f[0] >= expiry), None) if commodity else None
        if commodity and fut is None:
            raise RuntimeError(f"no {u} future for the expiry {expiry:%d %b}")
        typ, sym = ("FUT", fut[1]) if commodity else ("INDEX" if info.segment is Segment.INDEX else "STOCK", u)
        return SimpleNamespace(rt=rt, u=u, info=info, day=day, n=n, start=start, close=close, end=end, options=options, futures=futures,
                               expiries=expiries, expiry=expiry, commodity=commodity, typ=typ, sym=sym)

    @staticmethod
    def _chosen(options: list, prices: np.ndarray, n: int | None) -> list:
        """Enough strikes for the whole range of the day, nearest to its middle price first."""
        ks = sorted({i.strike for i in options})
        if n is not None:
            near = lambda p: min(range(len(ks)), key=lambda j: abs(ks[j] - p))
            keep = set(ks[max(0, near(float(prices.min())) - n): near(float(prices.max())) + n + 1])
            options = [i for i in options if i.strike in keep]
        mid = float(np.median(prices))
        return sorted(options, key=lambda i: abs(i.strike - mid))

    async def _fetch(self, key: tuple) -> DaySet:
        o = await self._open(key)
        rt, u, info, day, n, start, close, end = o.rt, o.u, o.info, o.day, o.n, o.start, o.close, o.end
        now, options, futures, expiries, expiry, commodity, typ, sym = int(time.time() * 1000), o.options, o.futures, o.expiries, o.expiry, o.commodity, o.typ, o.sym
        bf = rt.backfill
        got = await bf._fetch(info.exchange, typ, [sym], ["close"], start, end)
        idx_t, idx_p = next(iter(got.values()), {}).get("close", (np.empty(0, np.int64), np.empty(0)))
        if idx_t.size < 2:
            raise RuntimeError(f"Nubra has no second-by-second {u} prices for {day:%d %b %Y}")
        idx_p = idx_p / nb.PAISE
        context = await self._context(rt, info.exchange, typ, sym, start)

        chosen = self._chosen([i for i in options if i.expiry == expiry], idx_p, n)[:MAX_OPTIONS]
        self.state[key] = {"state": "running", "done": 0, "total": len(chosen), "error": None}
        grid_t = np.arange(start, end + 1000, 1000)
        r, opts, done = self.of.s.pricing.r["india"], [], 0
        async for part, data in bf._options(info.exchange, chosen, start, end):
            for i in part:
                if data.get(i.symbol):
                    opts.append(await asyncio.to_thread(self._option, i, data[i.symbol], idx_t, idx_p, r, end, commodity, grid_t))
                done += 1
            self.state[key]["done"] = done
        if not opts:
            raise RuntimeError(f"Nubra has no option history for {u} on {day:%d %b %Y}")
        return DaySet(u, day, expiry, n, start, end, end >= close and now > close + 300_000, info.exchange, commodity,
                      sym if commodity else None, expiries, futures, idx_t, idx_p, context,
                      context[-1].close if context else None, opts, int(opts[0].inst.lot_size or 1))

    async def _context(self, rt, exchange: str, typ: str, sym: str, start: int) -> list:
        req = {"exchange": exchange, "type": typ, "values": [sym], "fields": ["open", "high", "low", "close"],
               "startDate": iso_utc(start - CONTEXT_DAYS * 86_400_000), "endDate": iso_utc(start - 1000),
               "interval": "1m", "intraDay": False, "realTime": False}
        try:
            await rt.source._hist.acquire()
            body = await asyncio.to_thread(rt.source.history_json, {"query": [req]})
            return [c for c in nb.candles(body, sym) if c.ts_ms < start]
        except Exception as e:
            log.info("replay: no candles before the session (%s)", str(e)[:120])
            return []

    @staticmethod
    def _option(inst, ser: dict, idx_t, idx_p, r: float, end: int, spot_is_forward: bool, grid_t) -> Opt:
        tr = classify_seconds(inst, ser, idx_t, idx_p, r, end, spot_is_forward)
        bad = ~np.isfinite(tr.delta)                     # seconds without an IV: nearest known delta
        if bad.any() and not bad.all():
            good = np.flatnonzero(~bad)
            tr.delta = tr.delta[good[np.clip(np.searchsorted(good, np.arange(bad.size)), 0, good.size - 1)]]
        none = (np.empty(0, np.int64), np.empty(0))
        at = lambda f, k=1.0: _at(*ser.get(f, none), grid_t) * k
        tv_t, tv = ser.get("tick_volume", none)
        grid = {"ltp": at("close", 1 / nb.PAISE).astype(np.float32), "bid": at("l1bid", 1 / nb.PAISE).astype(np.float32),
                "ask": at("l1ask", 1 / nb.PAISE).astype(np.float32), "iv": at("iv_mid").astype(np.float32),
                "oi": at("cumulative_oi"), "volume": _at(tv_t, np.cumsum(tv), grid_t)}
        return Opt(inst, tr, grid)

    # --------------------------------------------------------------------------- derived (CPU only)
    def _flow(self, ds: DaySet) -> UnderlyingFlow:
        store = ds.derived.get("store")
        if store is None:
            store = ds.derived["store"] = InstrumentStore(Venue.NUBRA).load(o.inst for o in ds.opts)
        f = UnderlyingFlow(self.of.s, "india", ds.symbol, store)
        f.expiries, f.spot = [ds.expiry], float(ds.idx_p[0])     # same price -> same bucket size all day
        return f

    def _derive(self, ds: DaySet) -> None:
        self._derive_flow(ds)
        ds.derived["sr"], ds.derived["sr_events"] = self._levels(ds)

    def _derive_flow(self, ds: DaySet) -> None:
        """The order flow of the day and its running totals (everything but the levels)."""
        flow = self._flow(ds)
        flow.add_history_prices(ds.idx_t, ds.idx_p)
        for o in ds.opts:
            flow.add_history(o.inst, o.trades)
        ds.derived["flow"] = flow
        # running totals of the day and the moments at which something happened
        t = np.concatenate([o.trades.t for o in ds.opts])
        order = np.argsort(t, kind="stable")
        cols = []
        for o in ds.opts:
            tr, lot, sign = o.trades, o.inst.lot_size or 1.0, 1 if o.inst.opt is OptType.CE else -1
            bull = np.where(tr.side * sign > 0, 1.0, np.where(tr.side * sign < 0, 0.0, 0.5))
            dq, rs = np.nan_to_num(tr.units * tr.delta) / lot, tr.units * tr.price
            cols.append(np.stack([dq * bull, dq * (1 - bull), rs * bull, rs * (1 - bull)]))
        ds.derived["day_t"] = t[order]
        ds.derived["day_cum"] = np.cumsum(np.concatenate(cols, axis=1)[:, order], axis=1)
        moved = ds.idx_t[1:][np.diff(ds.idx_p) != 0]
        ds.derived["ticks"] = np.unique(np.concatenate([t, moved, [ds.start, ds.end]]))

    def _levels(self, ds: DaySet) -> tuple[list, list]:
        """Runs the live S/R engine over the session (same strike window around the price as the live feed).
        (levels every SR_STEP_S, changes). It begins with the open: nothing is taken over from the day before."""
        e = SREngine(ds.symbol, ds.expiry.isoformat(), "spot", "REPLAY", self.core.sr.cfg)
        ks = sorted({o.inst.strike for o in ds.opts})
        e.set_step(ks)
        arr = np.array(ks)
        legs = [(o.inst.strike, o.inst.opt is OptType.CE, np.nan_to_num(o.grid["oi"]), np.nan_to_num(o.grid["volume"])) for o in ds.opts]
        snaps, events, today = [], [], ds.day.isoformat()
        price = _at(ds.idx_t, ds.idx_p, np.arange(ds.start, ds.end + 1000, 1000))
        for s in range(0, price.size, SR_STEP_S):
            p = price[s]
            if np.isfinite(p):
                near = self._near(arr, float(p), ds.n)
                calls, puts = {}, {}
                for k, ce, oi, vol in legs:
                    if near[0] <= k <= near[1]:
                        (calls if ce else puts)[k] = (float(oi[s]), float(vol[s]))
                ts = ds.start + s * 1000
                e.evaluate(calls, puts, float(p), ts, today)
                events += e.changes()
                snaps.append({**e.current(ts), "alerts": []})
            else:
                snaps.append(None)
        events.sort(key=lambda r: r["ts"])          # a shift is listed at the time it began
        ds.derived["sr_engine"] = e                 # a session that goes on (TrueData live) continues with it
        return snaps, events

    @staticmethod
    def _near(ks: np.ndarray, p: float, n: int | None) -> tuple[float, float]:
        if n is None:
            return float(ks[0]), float(ks[-1])
        i = int(np.argmin(np.abs(ks - p)))
        return float(ks[max(0, i - n)]), float(ks[min(ks.size - 1, i + n)])

    # ------------------------------------------------------------------------------------ views
    def get(self, key: tuple) -> DaySet:
        ds = self.sets.get(key)
        if ds is None:
            raise HTTPException(409, "this day is not loaded")
        self.sets.move_to_end(key)
        return ds

    @staticmethod
    def price_at(ds: DaySet, t: int) -> float | None:
        v = float(_at(ds.idx_t, ds.idx_p, np.array([t]))[0])
        return v if np.isfinite(v) else None

    def clock(self, ds: DaySet, t: int) -> dict:
        ticks = ds.derived["ticks"]
        i, j = int(np.searchsorted(ticks, t, side="right")), int(np.searchsorted(ticks, t, side="left")) - 1
        return {"t": t, "next_tick": int(ticks[i]) if i < ticks.size else None, "prev_tick": int(ticks[j]) if j >= 0 else None}

    def levels(self, ds: DaySet, t: int) -> dict | None:
        s = ds.derived["sr"]
        return s[min(ds.sec(t) // SR_STEP_S, len(s) - 1)]

    def chain(self, ds: DaySet, t: int) -> dict:
        s, price = ds.sec(t), self.price_at(ds, t)
        u, ex, items, states = ds.symbol, ds.exchange, {}, {}
        if ds.commodity:
            f = next(x for x in ds.futures if x[1] == ds.fut_symbol)
            und = AppInstrument(future_id(ex, u, f[0]), "nubra", ex, "future", u, f[1], expiry=f[0])
        else:
            und = AppInstrument(f"{ex}:{u}", "nubra", ex, "index", u, u)
        items[und.instrument_id] = und
        states[und.instrument_id] = {"ltp": price, "ts": t, "prev_close": ds.prev_close}
        lo, hi = self._near(np.array(sorted({o.inst.strike for o in ds.opts})), price or float(ds.idx_p[0]), ds.n)
        shown = [o for o in ds.opts if lo <= o.inst.strike <= hi]
        g = {k: np.array([o.grid[k][s] for o in shown], float) for k in ("ltp", "bid", "ask", "iv", "oi", "volume")}
        K, ce = np.array([o.inst.strike for o in shown]), np.array([o.inst.opt is OptType.CE for o in shown])
        T = max((shown[0].inst.expiry_ts_ms - t) / (365.0 * 86_400_000), 60.0 / (365 * 86_400))
        r = self.of.s.pricing.r["india"]
        F, df = (price or np.nan) * (1.0 if ds.commodity else np.exp(r * T)), np.exp(-r * T)
        with np.errstate(all="ignore"):
            iv = np.where(g["iv"] > 0, g["iv"], np.nan)
            d1, v = _d1(F, K, T, iv)
            greeks = {"iv": iv * 100, "delta": black76_delta(F, K, T, iv, ce), "gamma": df * _npdf(d1) / (F * v),
                      "vega": black76_vega(F, K, T, iv, df) / 100,
                      "theta": (r * np.nan_to_num(g["ltp"]) - df * F * _npdf(d1) * iv / (2 * np.sqrt(T))) / 365}
        closes = {(k, ce): px for k, ce, _, _, px in ds.before["legs"]} if ds.before else {}
        for j, o in enumerate(shown):
            i = o.inst
            iid = option_id(ex, u, i.expiry, i.strike, i.opt.value)
            items[iid] = AppInstrument(iid, "nubra", ex, "option", u, i.symbol, expiry=i.expiry, strike=i.strike,
                                       option_type=i.opt.value, lot_size=int(i.lot_size or 1))
            first = o.trades.oi[0] if o.trades.oi.size else np.nan
            raw = {**{k: x[j] for k, x in g.items() if k != "iv"}, **{k: x[j] for k, x in greeks.items()}, "prev_oi": first}
            st = {k: round(float(x), 6) for k, x in raw.items() if np.isfinite(x)}
            if st and (pc := closes.get((i.strike, i.opt is OptType.CE))):
                st["prev_close"] = round(pc, 2)
            if st:
                states[iid] = {**st, "lot_size": int(i.lot_size or 1), "ts": t}
        out = build_chain(SimpleNamespace(items=items, get=items.get), states.get, u, ds.expiry, "spot", today=ds.day, ts=t)
        out["data_ts"] = t
        return out

    def option_line(self, ds: DaySet, strike: float, side: str, t: int) -> dict:
        o = next((o for o in ds.opts if o.inst.strike == strike and o.inst.opt.value == side.upper()), None)
        if o is None:
            raise HTTPException(404, "this contract is not in the loaded strikes")
        s = np.arange(0, ds.sec(t) + 1, 60)
        if s[-1] != ds.sec(t):
            s = np.append(s, ds.sec(t))
        num = lambda x: None if not np.isfinite(x) else round(float(x), 2)
        return {"points": [[ds.start + int(k) * 1000, num(o.grid["ltp"][k])] for k in s],
                "bid": num(o.grid["bid"][s[-1]]), "ask": num(o.grid["ask"][s[-1]])}

    async def _load_before(self, key: tuple, ds: DaySet) -> None:
        """Closing OI, volume and price of the session before (a few 1-minute requests), for the price changes in the chain; kept
        with the saved day."""
        st = ds.derived["before"]
        try:
            if not ds.context:
                raise RuntimeError("Nubra has no prices before this session")
            rt = self._rt(ds.symbol)
            options, _ = await self._contracts(rt, ds.symbol, rt.source.store.info(ds.symbol), ds.day)
            shown = [o.inst for o in ds.opts]
            ds.before = await self._closing(rt, ds.exchange, ds.day, ds.n, float(ds.context[-1].close),
                                            [i for i in options if i.expiry == ds.expiry] or shown, shown)
            st.update(state="done", error=None)
            if ds.complete:
                await asyncio.to_thread(self._write, key, ds)
        except Exception as e:
            log.warning("replay %s: previous close: %s", key, e)
            st.update(state="error", error=str(e)[:160], retry=time.time() + 60)

    async def _closing(self, rt, exchange: str, day: date, n: int | None, price: float, options: list, shown: list) -> dict:
        """The previous session's close of the strikes around its price, and of those `shown` during the day."""
        close = dtime.fromisoformat(self.of.s.sessions.get(exchange, ("09:15", "15:30"))[1])
        end = int(datetime.combine(tradingcal.prev_trading_day(day), close, IST).timestamp() * 1000)
        lo, hi = self._near(np.array(sorted({i.strike for i in options})), price, n)
        want = sorted((i for i in options if lo <= i.strike <= hi), key=lambda i: abs(i.strike - price))[:MAX_OPTIONS]
        # also the strikes shown during the day, for their price change
        have = {(i.strike, i.opt) for i in want}
        want += [i for i in shown if (i.strike, i.opt) not in have]
        legs = []
        async for part, got in rt.backfill._options(exchange, want, end - BEFORE_CLOSE_MS, end, [*SR_FIELDS, "close"], "1m", PER_REQUEST):
            for i in part:
                ser = got.get(i.symbol) or {}
                if ser:
                    oi, vol, px = (_last(ser.get(f), end, 0) for f in (*SR_FIELDS, "close"))
                    legs.append((i.strike, i.opt is OptType.CE, oi, vol, px / nb.PAISE or None))
        if not legs:
            raise RuntimeError("Nubra has no option history for the session before")
        return {"ts": end, "price": price, "legs": legs}

    def need_before(self, key: tuple, ds: DaySet) -> dict:
        """Starts loading the previous session's close when it is not there yet; returns {state, error}."""
        st = ds.derived.setdefault("before", {"state": "done" if ds.before else "new", "error": None})
        if st["state"] == "new" or (st["state"] == "error" and time.time() >= st["retry"]):
            st.update(state="running", error=None)
            ds.derived["before_task"] = asyncio.create_task(self._load_before(key, ds), name=f"replay-before-{ds.symbol}")
        return {"state": st["state"], "error": st["error"]}

    def events(self, ds: DaySet, t: int) -> dict:
        """Changes of the levels from the open up to t."""
        return {"symbol": ds.symbol, "expiry": ds.expiry.isoformat(), "date": ds.day.isoformat(),
                "events": [e for e in ds.derived["sr_events"] if e["ts"] <= t]}

    def flow_line(self, ds: DaySet, t: int) -> dict:
        """[time, delta, revenue] of the day per minute up to t."""
        at = minute_marks(ds.start, t)
        k = np.searchsorted(ds.derived["day_t"], at, side="right") - 1
        bull, bear, bv, sv = np.where(k >= 0, ds.derived["day_cum"][:, np.clip(k, 0, None)], 0.0)
        return {"points": [[int(x), round(float(a), 2), round(float(b))] for x, a, b in zip(at, bull - bear, bv - sv)]}

    def chain_line(self, ds: DaySet, t: int, lo: float, hi: float) -> dict:
        """PE - CE Delta Wtd OI of the strikes lo..hi per minute up to t, with the deltas of the historical chain."""
        at = minute_marks(ds.start, t)
        s = (at - ds.start) // 1000
        price = _at(ds.idx_t, ds.idx_p, at)
        r = self.of.s.pricing.r["india"]
        out = np.zeros(at.size)
        for o in ds.opts:
            if not lo <= o.inst.strike <= hi:
                continue
            T = np.maximum((o.inst.expiry_ts_ms - at) / (365.0 * 86_400_000), 60.0 / (365 * 86_400))
            iv, ce = o.grid["iv"][s].astype(float), o.inst.opt is OptType.CE
            with np.errstate(all="ignore"):
                d = black76_delta(price * (1.0 if ds.commodity else np.exp(r * T)), o.inst.strike, T, np.where(iv > 0, iv, np.nan), ce)
                v = np.nan_to_num(o.grid["oi"][s] * np.abs(d))
            out += -v if ce else v
        return {"points": [[int(x), round(v)] for x, v in zip(at, out.tolist())]}

    async def futures(self, ds: DaySet, t: int) -> dict:
        """Asked for on click: one request for the day's futures prices, then local."""
        if "fut" not in ds.derived:
            rt, want = self._rt(ds.symbol), ds.futures[:3]
            got: dict = {}
            async with ds.derived.setdefault("fut_lock", asyncio.Lock()):
                if "fut" not in ds.derived:
                    for f in want:
                        try:
                            got.update(await rt.backfill._fetch(ds.exchange, "FUT", [f[1]], ["close"], ds.start, ds.end))
                        except Exception as e:
                            log.info("replay future %s: %s", f[1], str(e)[:100])
                    ds.derived["fut"] = [(f, got.get(f[1], {}).get("close")) for f in want]
        items, states = [], {}
        if not ds.commodity:
            und = AppInstrument(f"{ds.exchange}:{ds.symbol}", "nubra", ds.exchange, "index", ds.symbol, ds.symbol)
            items.append(und)
            states[und.instrument_id] = {"ltp": self.price_at(ds, t), "prev_close": ds.prev_close, "ts": t}
        for f, ser in ds.derived["fut"]:
            i = AppInstrument(future_id(ds.exchange, ds.symbol, f[0]), "nubra", ds.exchange, "future", ds.symbol, f[1], expiry=f[0])
            items.append(i)
            v = float(_at(*ser, np.array([t]))[0]) / nb.PAISE if ser is not None else np.nan
            if np.isfinite(v):
                states[i.instrument_id] = {"ltp": v, "ts": t}
        out = futures_summary(ds.symbol, items, states.get, lambda i: None, {i.instrument_id for i in items}, ds.day, False)
        return {**out, "market_open": False, "server_ts": t}

    # ------------------------------------------------------------------------------- order flow
    def _candle(self, flow, tf: str, ts: int) -> dict | None:
        c = flow.fp.candles[tf].get(ts)
        if c is None or c.open is None:
            return None
        d = c.to_dict(flow.fp.ratio, flow.fp.min_dq)
        if not any(x.bull_dq or x.bear_dq for x in c.cells.values()):
            d["status"] = NO_ORDERFLOW
        return d

    def flow_base(self, ds: DaySet, tf: str) -> dict:
        """Every candle of the session (the page shows only those finished at its time) and the days before."""
        flow = ds.derived["flow"]
        before = [{"t": c.ts_ms, "o": c.open, "h": c.high, "l": c.low, "c": c.close, "status": NO_ORDERFLOW}
                  for c in resample(list(ds.context), tf)]
        rows = [d for ts in sorted(flow.fp.candles[tf]) if (d := self._candle(flow, tf, ts))]
        return {"tf": tf, "bucket": flow.bucket, "candles": before + rows, "profiles": flow.profile_series(tf)}

    def flow_at(self, ds: DaySet, tf: str, t: int) -> dict:
        step = TF_MINUTES[tf] * 60_000
        a = t - t % step
        part = self._flow(ds)
        part.bucket, part.ladder = ds.derived["flow"].bucket, ds.derived["flow"].ladder
        m = (ds.idx_t >= a) & (ds.idx_t <= t)
        if m.any():
            part.add_history_prices(ds.idx_t[m], ds.idx_p[m])
        for o in ds.opts:
            tr = o.trades
            i, j = np.searchsorted(tr.t, a), np.searchsorted(tr.t, t, side="right")
            if j > i or ((tr.oi_t >= a) & (tr.oi_t <= t)).any():
                part.add_history(o.inst, Trades(tr.t[i:j], tr.units[i:j], tr.price[i:j], tr.side[i:j], tr.delta[i:j],
                                                tr.spot[i:j], tr.oi_t[tr.oi_t <= t], tr.oi[tr.oi_t <= t], t), tr, a)
        k = int(np.searchsorted(ds.derived["day_t"], t, side="right")) - 1
        bull, bear, bv, sv = ds.derived["day_cum"][:, k] if k >= 0 else (0.0, 0.0, 0.0, 0.0)
        price = self.price_at(ds, t)
        chg, pct = change_of(price, ds.prev_close)
        return {"candle": self._candle(part, tf, a), "profile": part.profile_candle(tf, a),
                "stats": {"underlying": ds.symbol, "spot": price, "chg": chg, "chg_pct": pct, "bucket": part.bucket,
                          "forwards": {}, "support_dq": 0, "resistance_dq": 0, "mapping_mode": "implied",
                          "day": {"date": ds.day.isoformat(), "buy": round(bull, 2), "sell": round(bear, 2),
                                  "delta": round(bull - bear, 2), "buy_val": round(bv), "sell_val": round(sv)}}}


def make_router(svc: ReplayService, prefix: str = "/api/replay") -> APIRouter:
    r = APIRouter(prefix=prefix)
    S, D, E = Query(..., min_length=1, max_length=40), Query(None, alias="date"), Query("current")
    N = Query("10", alias="strikes")

    def at(key: tuple, t: int) -> tuple[DaySet, int]:
        ds = svc.get(key)
        return ds, min(max(t - t % 1000, ds.start), ds.end)

    @r.get("/calendar")
    async def calendar(symbol: str = S):
        return svc.calendar(symbol)

    @r.get("/expiries")
    async def expiries(symbol: str = S, day: str = Query(..., alias="date")):
        return await svc.expiries(symbol, day)

    @r.get("/load")
    async def load(symbol: str = S, day: str | None = D, expiry: str = E, strikes: str = N, refresh: bool = False):
        key = svc.key(symbol, day, expiry, strikes)
        return svc.load(key, True) if refresh else svc.status(key)

    @r.get("/chain")
    async def chain(t: int, symbol: str = S, day: str | None = D, expiry: str = E, strikes: str = N, prev: bool = False):
        """prev: the Custom Delta column is shown and needs the options' previous close."""
        key = svc.key(symbol, day, expiry, strikes)
        ds, t = at(key, t)
        return {**svc.clock(ds, t), "prev": svc.need_before(key, ds) if prev else None, "chain": svc.chain(ds, t), "sr": svc.levels(ds, t)}

    from .delta_boxes import Store
    boxes = Store(svc.dir.parent / f"delta_boxes{prefix.replace('/api/replay', '').replace('/api/', '_')}.json")

    @r.get("/delta-boxes")
    async def delta_boxes(t: int, symbol: str = S, day: str | None = D, expiry: str = E, strikes: str = N):
        """Custom-delta boxes at t (app/delta_boxes.py); they need the options' previous close, loaded once like the column's."""
        key = svc.key(symbol, day, expiry, strikes)
        ds, t = at(key, t)
        prev = svc.need_before(key, ds)
        if prev["state"] != "done":
            return {"state": prev["state"], "error": prev["error"]}
        return {"state": "done", **boxes.answer(ds.symbol, ds.day, svc.chain(ds, t), t)}

    @r.get("/delta-boxes/days")
    async def delta_box_days(symbol: str = S, day: str | None = D, n: int = Query(5, ge=1, le=130)):
        """The closing boxes of the n sessions before `day`, one entry per day (TrueData builds missing ones from its days)."""
        u, d = svc.key(symbol, day, "current", "10")[:2]
        want = boxes.days(u, date.fromisoformat(d), n)
        gate = asyncio.Semaphore(4)                                  # a few days at once: TrueData's limits are kept by its client

        async def one(x: date) -> dict | None:
            got = boxes.data.get(u, {}).get(x.isoformat())
            if got is None and hasattr(svc, "closing_boxes"):
                async with gate:
                    got = await svc.closing_boxes(u, x)
                if got:
                    boxes.put(u, x, got)
            return {"date": x.isoformat(), **got} if got else None
        return {"symbol": u, "days": [x for x in await asyncio.gather(*(one(x) for x in want)) if x]}

    @r.get("/events")
    async def events(t: int, symbol: str = S, day: str | None = D, expiry: str = E, strikes: str = N):
        key = svc.key(symbol, day, expiry, strikes)
        ds, t = at(key, t)
        return svc.events(ds, t)

    @r.get("/option")
    async def option(t: int, strike: float, side: str = Query(pattern="^(ce|pe)$"), symbol: str = S, day: str | None = D,
                     expiry: str = E, strikes: str = N):
        ds, t = at(svc.key(symbol, day, expiry, strikes), t)
        return svc.option_line(ds, strike, side, t)

    @r.get("/chain-line")
    async def chain_line(t: int, lo: float, hi: float, symbol: str = S, day: str | None = D, expiry: str = E, strikes: str = N):
        ds, t = at(svc.key(symbol, day, expiry, strikes), t)
        return await asyncio.to_thread(svc.chain_line, ds, t, lo, hi)

    @r.get("/flow-line")
    async def flow_line(t: int, symbol: str = S, day: str | None = D, expiry: str = E, strikes: str = N):
        ds, t = at(svc.key(symbol, day, expiry, strikes), t)
        return svc.flow_line(ds, t)

    @r.get("/futures")
    async def futures(t: int, symbol: str = S, day: str | None = D, expiry: str = E, strikes: str = N):
        ds, t = at(svc.key(symbol, day, expiry, strikes), t)
        return await svc.futures(ds, t)

    @r.get("/flow")
    async def flow(tf: str = "1m", symbol: str = S, day: str | None = D, expiry: str = E, strikes: str = N):
        ds = svc.get(svc.key(symbol, day, expiry, strikes))
        if tf not in ds.derived["flow"].fp.candles:
            raise HTTPException(400, "timeframe not available in the historical view")
        return await asyncio.to_thread(svc.flow_base, ds, tf)

    @r.get("/flow/at")
    async def flow_at(t: int, tf: str = "1m", symbol: str = S, day: str | None = D, expiry: str = E, strikes: str = N):
        ds, t = at(svc.key(symbol, day, expiry, strikes), t)
        if tf not in ds.derived["flow"].fp.candles:
            raise HTTPException(400, "timeframe not available in the historical view")
        return {**svc.clock(ds, t), **await asyncio.to_thread(svc.flow_at, ds, tf, t), "sr": svc.levels(ds, t)}

    return r
