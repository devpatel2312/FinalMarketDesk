"""The historical option chain and order-flow chart from TrueData only (/api/tdreplay): the same views as app/replay.py, whose
DaySet is filled here from TrueData instead of Nubra. Nothing of this file asks Nubra.

Per option, the same series the Nubra view uses are made from TrueData:
  recent days    ticks with bid and ask (TrueData keeps them about a week): trades are buys or sells by the quote, as with Nubra
  older days     1-minute bars, each counted at the end of its minute: a bar that closed higher counts as bought, lower as sold
The IV is calculated from the option price (TrueData's history has none). Futures are not shown.

Today (live): the session so far comes from the history like any day, then TrueData's live feed (app/td_live.py) carries it on
second by second: the index, the trades with the bid / ask before them, OI and volume of the strikes nearest to the price (the
feed allows LIVE_LEGS options next to the index). Support / resistance goes on every SR_STEP_S, the order flow is rebuilt
every FLOW_EVERY_S. One instrument is live at a time; at the close the day is saved like any other.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timedelta

import numpy as np
from fastapi import HTTPException

from . import tradingcal, truedata as td
from .orderflow.models import Candle, Instrument, OptType, Venue
from .orderflow.normalize.nubra import PAISE
from .orderflow.pricing.core import implied_vol
from .orderflow.backfill import Trades
from .orderflow.pricing.core import black76_delta
from .replay import CONTEXT_DAYS, MAX_OPTIONS, SR_STEP_S, DaySet, ReplayService
from .td_live import Feed
from .settings import IST

log = logging.getLogger("td_replay")
EXCHANGE = {"SENSEX": "BSE"}
LIVE_LEGS = 48                # options in the live feed next to the index (the trial allows 50 symbols)
SNAP_WAIT_S = 6               # instant view: how long to wait for the feed's first quotes
FLOW_EVERY_S = 5


def contract(u: str, expiry: date, strike: float, call: bool) -> Instrument:
    sym = td.option_symbol(u, expiry, strike, call)
    end = int(td.session(expiry)[1].timestamp() * 1000)
    return Instrument(f"td:{sym}", Venue.NUBRA, EXCHANGE.get(u, "NSE"), u, sym, expiry, end, float(strike),
                      OptType.CE if call else OptType.PE, float(td.SYMBOLS[u][2]), tick_size=0.05)


def series(got: dict, ticks: bool, idx_t: np.ndarray, idx_p: np.ndarray, inst: Instrument, r: float) -> dict:
    """TrueData's ticks or bars as the Nubra series of app/replay.py (prices in paise, times in ms)."""
    if not got.get("t"):
        return {}
    t = np.asarray(got["t"], np.int64) + (0 if ticks else 59_000)          # a bar is known at the end of its minute
    price = np.asarray(td.column(got, "ltp", "close"), float)
    out = {"close": (t, price * PAISE), "tick_volume": (t, np.nan_to_num(np.asarray(got["volume"], float))),
           "cumulative_oi": (t, np.asarray(td.column(got, "oi", "openinterest"), float))}
    if ticks and "bid" in got:
        for f, name in (("bid", "l1bid"), ("ask", "l1ask")):
            v = np.asarray(got[f], float)
            out[name] = (t, np.where(v > 0, v * PAISE, np.nan))
    S = np.interp(t, idx_t, idx_p)
    T = np.maximum((inst.expiry_ts_ms - t) / (365.0 * 86_400_000), 60.0 / (365 * 86_400))
    with np.errstate(all="ignore"):
        iv = implied_vol(price, S * np.exp(r * T), inst.strike, T, inst.opt is OptType.CE, np.exp(-r * T))
    out["iv_mid"] = (t, np.where(np.isfinite(iv), iv, np.nan))
    return out


class TDReplayService(ReplayService):
    def __init__(self, core, orderflow, days: td.TDDays):
        super().__init__(core, orderflow)
        self.td, self.client = days, days.client
        self.history: dict[tuple, dict] = {}         # today's keys shown from the live feed while their history loads
        self.dir = core.s.data_dir / "td_replay"
        self.feed: Feed | None = None
        self.live: dict[tuple, asyncio.Task] = {}

    # ---------------------------------------------------------------------------------- today
    @staticmethod
    def today() -> date | None:
        """Today, once its session has begun."""
        now = datetime.now(IST)
        d = now.date()
        return d if tradingcal.is_trading_day(d) and now >= td.session(d)[0] else None

    async def closing_boxes(self, u: str, d: date) -> dict | None:
        """The closing custom-delta boxes of a finished session, from TrueData's day and the one before (same expiry only)."""
        from .delta_boxes import MinuteBoxes, closes_of
        noop = lambda *a: None
        try:
            a, b = await asyncio.gather(self.td.day((u, d.isoformat(), "current", "10"), noop),
                                        self.td.day((u, tradingcal.prev_trading_day(d).isoformat(), "current", "10"), noop))
        except Exception as e:
            log.info("no closing boxes for %s %s: %s", u, d, e)
            return None
        prev = closes_of(b) if a.expiry == b.expiry else None
        return MinuteBoxes(a, prev).closing() if prev else None

    def _rt(self, u: str):
        raise HTTPException(500, "the TrueData view never asks Nubra")      # every use of it is replaced below

    def key(self, symbol: str, day: str | None, expiry: str, strikes: str) -> tuple:
        today = self.today()
        if today and (day in (None, "", today.isoformat())):
            u = symbol.upper().strip()
            if u not in td.SYMBOLS:
                raise HTTPException(400, f"{u} is not available with TrueData here; choose one of {', '.join(td.SYMBOLS)}")
            d = today.isoformat()
        else:
            u, d, _, _ = td.key(symbol, day or td.calendar()["last"])
        try:
            n = "all" if strikes == "all" else str(min(60, max(1, int(strikes))))
        except ValueError:
            raise HTTPException(400, "strikes must be a number")
        return u, d, "current", n                                       # only the nearest expiry: TrueData lists no others

    def calendar(self, symbol: str) -> dict:
        cal, today = td.calendar(), self.today()
        return {**cal, "last": today.isoformat(), "days": cal["days"] + [today.isoformat()]} if today else cal

    async def expiries(self, symbol: str, day: str) -> list[str]:
        u, d, _, _ = self.key(symbol, day, "current", "10")
        d = date.fromisoformat(d)
        a, b = td.session(d)
        bars = await self.client.bars(td.SYMBOLS[u][0], a, b)
        c = td.column(bars, "close")
        if not c:
            raise HTTPException(404, f"TrueData has no {u} prices for {d:%d %b %Y}")
        step = td.SYMBOLS[u][1]
        return [(await self.td.expiries.next(u, d, round(c[0] / step) * step)).isoformat()]

    async def _index(self, u: str, d: date) -> tuple[np.ndarray, np.ndarray, bool]:
        a, b = td.session(d)
        b = min(b, datetime.now(IST).replace(microsecond=0))
        index = td.SYMBOLS[u][0]
        ticks = await self.client.ticks(index, a, b)
        p = td.column(ticks, "ltp", "price", "close")
        if ticks.get("t") and p:
            t, p = np.asarray(ticks["t"], np.int64), np.asarray(p, float)
            ok = p > 0
            return t[ok], p[ok], True
        start = int(a.timestamp() * 1000)
        seconds = int((b - a).total_seconds())
        path = td.from_bars(await self.client.bars(index, a, b), start, seconds)
        ok = np.isfinite(path)
        return start + np.flatnonzero(ok) * 1000, path[ok], False

    async def _fetch(self, key: tuple) -> DaySet:
        u, day_s, _, n_s = key
        d, n = date.fromisoformat(day_s), None if n_s == "all" else int(n_s)
        a, b = td.session(d)
        start, close = int(a.timestamp() * 1000), int(b.timestamp() * 1000)
        now = int(time.time() * 1000)
        end = min(close, now - now % 1000)
        b = min(b, datetime.now(IST).replace(microsecond=0))
        idx_t, idx_p, ticks = await self._index(u, d)
        if idx_t.size < 2:
            raise RuntimeError(f"TrueData has no {u} prices for {d:%d %b %Y}")
        step = td.SYMBOLS[u][1]
        expiry = await self.td.expiries.next(u, d, round(float(idx_p[0]) / step) * step)
        context = await self._context(u, d, start)
        lo, hi = float(idx_p.min()), float(idx_p.max())
        n_side = n if n is not None else 30
        ks = [k * step for k in range(int(lo // step) - n_side, int(-(-hi // step)) + n_side + 1)]
        mid = float(np.median(idx_p))
        legs = sorted(((k, c) for k in ks for c in (True, False)), key=lambda x: abs(x[0] - mid))[:MAX_OPTIONS]
        sk = ("_full",) + key if key in self.history else key           # behind the instant view: its own progress
        self.state[sk] = {"state": "running", "done": 0, "total": len(legs), "error": None}
        r, grid_t = self.of.s.pricing.r["india"], np.arange(start, end + 1000, 1000)

        async def one(k: float, call: bool):
            inst = contract(u, expiry, k, call)
            got = await (self.client.ticks(inst.symbol, a, b, bidask=True) if ticks else self.client.bars(inst.symbol, a, b))
            if ticks and not got.get("t"):                              # no ticks of this one: its bars
                got, used = await self.client.bars(inst.symbol, a, b), False
            else:
                used = ticks
            self.state[sk]["done"] += 1
            ser = series(got, used, idx_t, idx_p, inst, r)
            return await asyncio.to_thread(self._option, inst, ser, idx_t, idx_p, r, end, False, grid_t) if ser else None
        opts = [o for o in await asyncio.gather(*(one(k, c) for k, c in legs)) if o is not None]
        if not opts:
            raise RuntimeError(f"TrueData has no {u} option history of the {expiry:%d %b %Y} expiry on {d:%d %b %Y}")
        opts.sort(key=lambda o: (o.inst.strike, o.inst.opt.value))
        return DaySet(u, d, expiry, n, start, end, end >= close and now > close + 60_000, EXCHANGE.get(u, "NSE"), False, None, [expiry], [], idx_t, idx_p,
                      context, context[-1].close if context else None, opts, td.SYMBOLS[u][2])

    async def _context(self, u: str, d: date, start: int) -> list:
        """1-minute candles of the days before (chart background, previous close)."""
        first = d - timedelta(days=CONTEXT_DAYS + 4)
        try:
            bars = await self.client.bars(td.SYMBOLS[u][0], datetime.combine(first, datetime.min.time(), IST), td.session(d)[0] - timedelta(seconds=1))
        except HTTPException as e:
            log.info("TrueData: no candles before the session (%s)", e.detail)
            return []
        if not bars.get("t"):
            return []
        return [Candle(int(t), "1m", o, h, low, c) for t, o, h, low, c in zip(bars["t"], bars["open"], bars["high"], bars["low"], bars["close"])
                if t < start]

    async def _load_before(self, key: tuple, ds: DaySet) -> None:
        """The previous session's close of every loaded strike: its last OI and price, and its volume of that day."""
        st = ds.derived["before"]
        try:
            prev = tradingcal.prev_trading_day(ds.day - timedelta(days=1))
            a, b = td.session(prev)

            async def one(o):
                got = await self.client.bars(o.inst.symbol, a, b)
                if not got.get("t"):
                    return None
                last = lambda f: next((x for x in reversed(td.column(got, *f) or []) if x == x), None)
                return (o.inst.strike, o.inst.opt is OptType.CE, last(("oi", "openinterest")) or 0.0,
                        float(np.nansum(got["volume"])), last(("close",)))
            legs = [x for x in await asyncio.gather(*(one(o) for o in ds.opts)) if x]
            if not legs:
                raise RuntimeError("TrueData has no option bars of the session before")
            ds.before = {"ts": int(b.timestamp() * 1000), "price": ds.prev_close, "legs": legs}
            st.update(state="done", error=None)
            await asyncio.to_thread(self._write, key, ds)
        except Exception as e:
            log.warning("TrueData view %s: previous close: %s", key, e)
            st.update(state="error", error=str(getattr(e, "detail", e))[:160], retry=time.time() + 60)

    async def futures(self, ds: DaySet, t: int) -> dict:
        from .futures import summary
        from .models import Instrument as AppInstrument
        und = AppInstrument(f"{ds.exchange}:{ds.symbol}", "truedata", ds.exchange, "index", ds.symbol, ds.symbol)
        out = summary(ds.symbol, [und], {und.instrument_id: {"ltp": self.price_at(ds, t), "prev_close": ds.prev_close, "ts": t}}.get,
                      lambda i: None, {und.instrument_id}, ds.day, False)
        return {**out, "market_open": False, "server_ts": t}

    # ---------------------------------------------------------------------------------- instant: today at once
    async def _job(self, key: tuple) -> None:
        """Today: first a day built from the live feed's snapshot (only the newest second is known, within seconds), then the
        whole session from TrueData's history in the background, which replaces it. Other days: as before."""
        today = self.today()
        if today is None or key[1] != today.isoformat() or key in self.sets:
            return await super()._job(key)
        try:
            ds = await self._snapshot(key)
            await asyncio.to_thread(self._derive, ds)
        except asyncio.CancelledError:
            self.state.pop(key, None)
            raise
        except Exception as e:                                          # no snapshot: the normal way
            log.info("TrueData instant view %s: %s; loading the history first", key, e)
            return await super()._job(key)
        self.sets[key] = ds
        self.state[key] = {"state": "done"}
        self.history[key] = {"done": 0, "total": 0}
        try:
            full = await self._fetch(key)
            await asyncio.to_thread(self._derive, full)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("TrueData history of %s: %s; staying with the live view", key, e)
            self.history[key] = {"error": str(getattr(e, "detail", e))[:160]}
            return
        self.state.pop(("_full",) + key, None)
        live = self.live.pop(key, None)                                 # the live loop goes on with the full day
        if live:
            live.cancel()
        self.sets[key] = full
        self.history.pop(key, None)

    async def _snapshot(self, key: tuple) -> DaySet:
        u, day_s, _, n_s = key
        d = date.fromisoformat(day_s)
        a, b = td.session(d)
        start, close = int(a.timestamp() * 1000), int(b.timestamp() * 1000)
        now = int(time.time() * 1000)
        end = min(close, now - now % 1000)
        if self.feed is None:
            self.feed = Feed(self.client.user, self.client.password)
        feed, index, step = self.feed, td.SYMBOLS[u][0], td.SYMBOLS[u][1]
        context_job = asyncio.create_task(self._context(u, d, start))

        async def quotes(symbols: list[str], share: float) -> dict:
            await feed.want(symbols)
            for _ in range(SNAP_WAIT_S * 10):
                _, q = feed.take()
                if sum(1 for s in symbols if np.isfinite((q.get(s) or {}).get("ltp", np.nan))) >= share * len(symbols):
                    break
                await asyncio.sleep(0.1)
            return feed.take()[1]
        q = await quotes([index], 1.0)
        p = (q.get(index) or {}).get("ltp", np.nan)
        if not np.isfinite(p) or p <= 0:
            context_job.cancel()
            raise RuntimeError(feed.error or "no index price from the live feed")
        expiry = await self.td.expiries.next(u, d, round(p / step) * step)
        atm = round(p / step) * step
        ks = sorted((atm + i * step for i in range(-(LIVE_LEGS // 4), LIVE_LEGS // 4)), key=lambda k: abs(k - p))
        insts = [contract(u, expiry, float(k), c) for k in ks for c in (True, False)][:LIVE_LEGS]
        q = await quotes([index] + [i.symbol for i in insts], 0.8)
        r, grid_t = self.of.s.pricing.r["india"], np.arange(start, end + 1000, 1000)
        idx_t, idx_p = np.array([end - 1000, end], np.int64), np.array([p, p])
        opts, before = [], []
        for inst in insts:
            x = q.get(inst.symbol) or {}
            ltp = x.get("ltp", np.nan)
            if not np.isfinite(ltp) or ltp <= 0:
                continue
            val = lambda k: [x[k] if x.get(k) is not None and np.isfinite(x[k]) else np.nan]
            ser = series({"t": [end], "ltp": [ltp], "volume": val("volume"), "oi": val("oi"), "bid": val("bid"), "ask": val("ask")},
                         True, idx_t, idx_p, inst, r)
            opts.append(await asyncio.to_thread(self._option, inst, ser, idx_t, idx_p, r, end, False, grid_t))
            if np.isfinite(x.get("prev_close", np.nan)) and x["prev_close"] > 0:
                before.append((inst.strike, inst.opt is OptType.CE, x.get("prev_oi") or 0.0, 0.0, x["prev_close"]))
        if not opts:
            context_job.cancel()
            raise RuntimeError(feed.error or "no option quotes from the live feed")
        opts.sort(key=lambda o: (o.inst.strike, o.inst.opt.value))
        context = await context_job
        prev = (q.get(index) or {}).get("prev_close")
        prev = prev if prev and np.isfinite(prev) else (context[-1].close if context else None)
        ds = DaySet(u, d, expiry, None if n_s == "all" else int(n_s), start, end, False, EXCHANGE.get(u, "NSE"), False, None, [expiry], [],
                    idx_t, idx_p, context, prev, opts, td.SYMBOLS[u][2])
        if before:
            ds.before = {"ts": start - 1, "price": prev, "legs": before}
        ds.derived["instant"] = True
        return ds

    # ---------------------------------------------------------------------------------- live
    def load(self, key: tuple, refresh: bool = False) -> dict:
        out = super().load(key, refresh and key not in self.live)                      # a live day is never loaded again
        ds = self.sets.get(key)
        if ds is not None and not ds.complete and key not in self.live and out.get("state") == "done":
            for k, task in list(self.live.items()):                                     # one instrument at a time
                task.cancel()
                self.live.pop(k, None)
            self.live[key] = asyncio.create_task(self._go_live(key, ds), name=f"td-live-{key[0]}")
            self.live[key].add_done_callback(lambda t, k=key: self.live.pop(k, None) if self.live.get(k) is t else None)
        if ds is not None and key in self.live:
            out["live"] = True
            out["feed_error"] = self.feed.error if self.feed else None
        if ds is not None and key in self.history:                      # today shown from the live feed; its history still loading
            h = self.history[key]
            out["history"] = h if "error" in h else {**h, **{k: v for k, v in (self.state.get(("_full",) + key) or {}).items() if k in ("done", "total")}}
        return out

    async def _go_live(self, key: tuple, ds: DaySet) -> None:
        if self.feed is None:
            self.feed = Feed(self.client.user, self.client.password)
        feed, u = self.feed, ds.symbol
        index = td.SYMBOLS[u][0]
        close = int(td.session(ds.day)[1].timestamp() * 1000)
        size = (close - ds.start) // 1000 + 1
        for o in ds.opts:                                                               # room for the rest of the session
            for k, g in list(o.grid.items()):
                if g.size < size:
                    o.grid[k] = np.concatenate([g, np.full(size - g.size, g[-1] if g.size else np.nan, g.dtype)])
        last = ds.sec(ds.end)
        r = self.of.s.pricing.r["india"]
        step = (last // SR_STEP_S + 1) * SR_STEP_S
        picked, flow_at = 0.0, time.monotonic()
        try:
            while True:
                if time.monotonic() - picked > 60:                                      # the strikes nearest to the price
                    p = float(ds.idx_p[-1])
                    near = sorted(ds.opts, key=lambda o: abs(o.inst.strike - p))[:LIVE_LEGS]
                    await feed.want([index] + [o.inst.symbol for o in near])
                    picked = time.monotonic()
                await asyncio.sleep(1)
                now = int(time.time() * 1000)
                s = min((now - ds.start) // 1000, size - 1)
                trades, quotes = feed.take()
                q = quotes.get(index) or {}
                if np.isfinite(q.get("ltp", np.nan)) and q["ltp"] > 0:
                    ds.idx_t, ds.idx_p = np.append(ds.idx_t, ds.start + s * 1000), np.append(ds.idx_p, q["ltp"])
                spot = float(ds.idx_p[-1])
                for o in ds.opts:
                    self._live_leg(o, trades.get(o.inst.symbol, []), quotes.get(o.inst.symbol), last, s, spot, r, now)
                ds.end = ds.start + s * 1000
                last = s
                while step <= s:
                    self._level_step(ds, step)
                    step += SR_STEP_S
                if time.monotonic() - flow_at >= FLOW_EVERY_S:
                    await asyncio.to_thread(self._derive_flow, ds)
                    flow_at = time.monotonic()
                if now > close + 60_000:
                    ds.complete = True
                    await asyncio.to_thread(self._derive_flow, ds)
                    await asyncio.to_thread(self._write, key, ds)
                    return
        finally:
            await feed.want([])

    @staticmethod
    def _live_leg(o, got: list, q: dict | None, last: int, s: int, spot: float, r: float, now: int) -> None:
        """One option's new trades and its values for the seconds last+1 .. s."""
        inst, g = o.inst, o.grid
        T = max((inst.expiry_ts_ms - now) / (365.0 * 86_400_000), 60.0 / (365 * 86_400))
        F, df = spot * np.exp(r * T), np.exp(-r * T)
        if got:
            t, price, qty, bid, ask, oi = (np.array(x, float) for x in zip(*got))
            prev = np.concatenate([[o.trades.price[-1] if o.trades.price.size else np.nan], price[:-1]])
            with np.errstate(invalid="ignore"):
                side = np.where(price >= ask, 1, np.where(price <= bid, -1, np.sign(np.nan_to_num(price - prev))))
                iv = implied_vol(price, F, inst.strike, T, inst.opt is OptType.CE, df)
                delta = np.abs(black76_delta(F, inst.strike, T, iv, inst.opt is OptType.CE))
            t = t.astype(np.int64)
            o.trades = o.trades.extend(Trades(t, qty, price, side.astype(int), np.where(np.isfinite(iv), delta, np.nan),
                                              np.full(t.size, spot), t, oi, now))
        if s <= last:
            return
        if q:
            vol = g["volume"][last] + (float(np.sum([x[2] for x in got])) if got else 0.0)
            with np.errstate(invalid="ignore"):
                iv = implied_vol(np.array([q.get("ltp", np.nan)]), F, inst.strike, T, inst.opt is OptType.CE, df)[0]
            for k, v in (("ltp", q.get("ltp")), ("bid", q.get("bid")), ("ask", q.get("ask")), ("oi", q.get("oi")), ("volume", vol), ("iv", iv)):
                if v is not None and np.isfinite(v) and (v > 0 or k == "volume"):
                    g[k][last + 1:s + 1] = v
                else:
                    g[k][last + 1:s + 1] = g[k][last]
        else:
            for k in g:
                g[k][last + 1:s + 1] = g[k][last]

    def _level_step(self, ds: DaySet, s: int) -> None:
        """The levels of one more step of a session that goes on (the loop body of ReplayService._levels)."""
        e = ds.derived["sr_engine"]
        p = float(np.interp(ds.start + s * 1000, ds.idx_t, ds.idx_p))
        near = self._near(np.array(sorted({o.inst.strike for o in ds.opts})), p, ds.n)
        calls, puts = {}, {}
        for o in ds.opts:
            if near[0] <= o.inst.strike <= near[1]:
                (calls if o.inst.opt is OptType.CE else puts)[o.inst.strike] = (float(np.nan_to_num(o.grid["oi"][s])), float(np.nan_to_num(o.grid["volume"][s])))
        ts = ds.start + s * 1000
        e.evaluate(calls, puts, p, ts, ds.day.isoformat())
        ds.derived["sr_events"] += e.changes()
        ds.derived["sr"].append({**e.current(ts), "alerts": []})
