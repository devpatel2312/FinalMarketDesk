"""One-session backfill of an open order-flow chart: traded buy / sell volume, delta, value in Rs and candle profiles
from the session start up to the moment live data took over, for exactly the options the chart follows.

Source: Nubra 1-second option history (docs/NUBRA_API_NOTES.md section 6): tick_volume, close, l1bid, l1ask, iv_mid and
cumulative_oi per option, plus the 1-second price of the underlying (index / stock, or the MCX future).
  * the first tick_volume point of a window holds everything before it: dropped
  * aggressor: the trade second's close against the PREVIOUS second's bid / ask, nearer side inside the spread, tick
    rule at the mid, unchanged price = previous direction, otherwise split 50/50
  * |delta|: Black-76 with the historical iv_mid (the live delta when there is none)
  * every option is filled only up to its own live baseline (UnderlyingFlow.live_from), so nothing counts twice
Not available in history: the order book, so no consumed orders, cancellations or resting-book change.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime

import numpy as np

from app.ratelimit import iso_utc

from .instruments import Segment
from .ladder import bucket_floor
from .models import Instrument, OptType
from .normalize.nubra import IST, PAISE
from .pricing import black76_delta

log = logging.getLogger("orderflow.backfill")
YEAR_MS = 365.0 * 86_400_000
FIELDS = ["close", "l1bid", "l1ask", "tick_volume", "iv_mid", "cumulative_oi"]
KEEP_CHARTS = 4           # underlyings whose fetched history stays in memory (reopening asks only for the rest)
GAP_MS = 10_000           # history ending this much before the live data counts as incomplete


def series(values: dict) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """One symbol's fields -> {field: (ts_ms, values)}."""
    return {k: (np.array([p["ts"] // 1_000_000 for p in pts], np.int64), np.array([p["v"] for p in pts], float))
            for k, pts in values.items() if isinstance(pts, list) and pts}


def parse(body: dict) -> dict[str, dict]:
    """timeseries body -> {symbol: series}."""
    return {sym: series(v) for res in body.get("result") or [] for d in res.get("values") or [] for sym, v in d.items()}


def _at(ts: np.ndarray, vals: np.ndarray, t: np.ndarray, before: bool = False) -> np.ndarray:
    """Step series at times t: last value at (or strictly before) t; NaN before the first point."""
    if ts.size == 0:
        return np.full(t.size, np.nan)
    i = np.searchsorted(ts, t, side="left" if before else "right") - 1
    return np.where(i >= 0, vals[np.clip(i, 0, None)], np.nan)


@dataclass
class Trades:
    """One option's traded seconds (t ascending, all <= end) and its OI series."""
    t: np.ndarray
    units: np.ndarray
    price: np.ndarray                 # option price, Rs
    side: np.ndarray                  # +1 bought at the ask, -1 sold at the bid, 0 unknown
    delta: np.ndarray                 # |delta|, NaN = unknown
    spot: np.ndarray
    oi_t: np.ndarray
    oi: np.ndarray
    end: int                          # history is complete up to here

    def extend(self, o: "Trades") -> "Trades":
        n, m = o.t > self.end, o.oi_t > (self.oi_t[-1] if self.oi_t.size else -1)
        cat = lambda f, k: np.concatenate([getattr(self, f), getattr(o, f)[k]])
        return Trades(*(cat(f, n) for f in ("t", "units", "price", "side", "delta", "spot")),
                      cat("oi_t", m), cat("oi", m), max(self.end, o.end))


def classify_seconds(inst: Instrument, ser: dict, idx_t: np.ndarray, idx_p: np.ndarray, r: float, end: int,
                     spot_is_forward: bool = False) -> Trades:
    none = (np.empty(0, np.int64), np.empty(0))
    tv_t, tv = ser.get("tick_volume", none)
    tv_t, tv = tv_t[1:], tv[1:]
    m = (tv > 0) & (tv_t <= end)
    t, q = tv_t[m], tv[m]
    get = lambda f, before=False: _at(*ser.get(f, none), t, before)
    p, pb, pa, pc = get("close") / PAISE, get("l1bid", True) / PAISE, get("l1ask", True) / PAISE, get("close", True) / PAISE
    with np.errstate(invalid="ignore"):
        mid = 0.5 * (pa + pb)
        a = np.where(p >= pa, 1, np.where(p <= pb, -1, 0))
        inside = (a == 0) & (pa > pb)
        a = np.where(inside & (p > mid), 1, np.where(inside & (p < mid), -1, a))
        tick = np.nan_to_num(np.sign(p - pc))
    a = np.where(a == 0, tick, a)
    if a.size:                                               # unchanged price: previous direction
        a = a[np.maximum.accumulate(np.where(a != 0, np.arange(a.size), 0))]
    S = _at(idx_t, idx_p, t)
    T = np.maximum((inst.expiry_ts_ms - t) / YEAR_MS, 60_000 / YEAR_MS)
    iv = get("iv_mid")
    ok_iv = np.isfinite(iv) & (iv > 0)
    d = np.abs(black76_delta(S if spot_is_forward else S * np.exp(r * T), inst.strike, T, np.where(ok_iv, iv, 1.0),
                             inst.opt is OptType.CE))
    d = np.where(ok_iv, d, np.nan)
    ok = np.isfinite(p) & np.isfinite(S)
    oi_t, oi = ser.get("cumulative_oi", none)
    return Trades(t[ok], q[ok], p[ok], a[ok].astype(int), d[ok], S[ok], oi_t, oi, end)


def minute_groups(tr: Trades, mask: np.ndarray, bucket: float, fallback_delta: float | None) -> list[tuple]:
    """Rows per (minute, price bucket, side): (minute, bucket, side, units, units x |delta|, Rs, seconds, spot sum)."""
    d = np.where(np.isfinite(tr.delta), tr.delta, np.nan if fallback_delta is None else fallback_delta)
    mask = mask & np.isfinite(d)
    if not mask.any():
        return []
    t, q, p, s, d, sp = tr.t[mask], tr.units[mask], tr.price[mask], tr.side[mask], d[mask], tr.spot[mask]
    key = np.stack([(t - t % 60_000).astype(float), bucket_floor(sp, bucket), s.astype(float)], axis=1)
    uniq, inv = np.unique(key, axis=0, return_inverse=True)
    inv = inv.ravel()
    agg = lambda w: np.bincount(inv, weights=w, minlength=len(uniq)).tolist()
    n = np.bincount(inv, minlength=len(uniq)).tolist()
    return [(int(m), float(b), int(sd), *rest) for (m, b, sd), *rest in
            zip(uniq.tolist(), agg(q), agg(q * d), agg(q * p), n, agg(sp))]


def oi_changes(tr: Trades, fallback_delta: float | None) -> tuple[np.ndarray, np.ndarray]:
    """(time, OI change x |delta|) of every change in the OI series, with the delta of the latest trade by then
    (before the first trade: of the first one). The first OI value is the baseline."""
    d = np.diff(tr.oi)
    at = np.flatnonzero(np.isfinite(d) & (d != 0))
    t, d = tr.oi_t[at + 1], d[at]
    ok = np.isfinite(tr.delta)
    if ok.any():
        i = np.searchsorted(tr.t[ok], t, side="right") - 1
        return t, d * np.abs(tr.delta[ok][np.clip(i, 0, None)])
    return (t, d * abs(fallback_delta)) if fallback_delta is not None else (t[:0], d[:0])


@dataclass
class _History:
    """What was fetched for one underlying and session day."""
    day: date
    idx_t: np.ndarray = field(default_factory=lambda: np.empty(0, np.int64))
    idx_p: np.ndarray = field(default_factory=lambda: np.empty(0))
    trades: dict[str, Trades] = field(default_factory=dict)


class Backfill:
    """Runs at most one job per open chart; `start` again while it runs just makes it look for new options."""

    def __init__(self, settings, source):
        self.s, self.src = settings, source
        self.batch = settings.backfill.symbols_per_request
        self.hist: OrderedDict[str, _History] = OrderedDict()
        self.jobs: dict[str, asyncio.Task] = {}
        self.again: set[str] = set()
        self.state: dict[str, dict] = {}          # underlying -> {state, done, total, seq, error}
        self.requests = 0

    # ------------------------------------------------------------------------------------ control
    def start(self, u: str, flow) -> None:
        if not self.s.backfill.enabled:
            return
        if u in self.jobs:
            self.again.add(u)
            return
        task = self.jobs[u] = asyncio.create_task(self._run(u, flow), name=f"backfill-{u}")
        task.add_done_callback(lambda t: self.jobs.pop(u, None) if self.jobs.get(u) is t else None)

    def stop(self, u: str) -> None:
        t = self.jobs.pop(u, None)
        if t is not None:
            t.cancel()
        self.again.discard(u)
        self.state.pop(u, None)

    def stop_all(self) -> None:
        for u in list(self.jobs):
            self.stop(u)

    def _set(self, u: str, **kw) -> None:
        self.state[u] = {"state": "running", "done": 0, "total": 0, "seq": 0, "error": None} | self.state.get(u, {}) | kw

    async def _run(self, u: str, flow) -> None:
        try:
            await asyncio.sleep(self.s.backfill.settle_s)          # let the live baselines arrive first
            late = False
            while True:
                self.again.discard(u)
                gap = await self._fill(u, flow)
                if u in self.again:
                    continue
                if not gap or late:
                    return
                late = True                                        # Nubra's history lags behind live: once more
                await asyncio.sleep(self.s.backfill.lag_retry_s)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("%s: backfill failed: %s", u, e)
            self._set(u, state="error", error=str(e)[:160])

    # --------------------------------------------------------------------------------------- data
    async def _fetch(self, exchange: str, typ: str, symbols: list[str], fields: list[str], a: int, b: int,
                     interval: str = "1s") -> dict[str, dict]:
        """{symbol: series}; the large JSON bodies are downloaded and parsed off the event loop."""
        req = {"exchange": exchange, "type": typ, "values": symbols, "fields": fields, "startDate": iso_utc(a),
               "endDate": iso_utc(b), "interval": interval, "intraDay": False, "realTime": False}
        await self.src._hist.acquire()                              # 60 requests / minute, shared with Compare
        self.requests += 1
        return await asyncio.to_thread(lambda: parse(self.src.history_json({"query": [req]})))

    async def _options(self, exchange: str, insts: list[Instrument], a: int, b: int, fields: list[str] = FIELDS,
                       interval: str = "1s", per_request: int | None = None):
        """Yields (instruments, {symbol: series}) per request. When Nubra does not answer lists: one option at a time."""
        todo, size = list(insts), self.batch if self.batch == 1 else per_request or self.batch
        while todo:
            part, todo = todo[:size], todo[size:]
            try:
                got = await self._fetch(exchange, "OPT", [i.symbol for i in part], fields, a, b, interval)
            except Exception as e:
                log.info("backfill %s: %s", ", ".join(i.symbol for i in part), str(e)[:120])
                if len(part) > 1:
                    size, todo = 1, part + todo                      # maybe too large or refused: this job goes singly
                    continue
                got = {}
            if len(part) > 1 and len(got) <= 1:
                log.info("backfill: Nubra answers one option per request")
                self.batch, size, todo = 1, 1, part + todo
                continue
            yield part, got

    def _window(self, info) -> tuple[date, int, int]:
        day = self.src.last_session_date(info.exchange)
        o, c = (dtime(*map(int, x.split(":"))) for x in self.s.sessions.get(info.exchange, ("09:15", "15:30")))
        ms = lambda t: int(datetime.combine(day, t, IST).timestamp() * 1000)
        return day, ms(o), min(int(time.time() * 1000), ms(c))

    def _underlying(self, u: str, info, flow) -> tuple[str, str]:
        if info.segment is not Segment.COMMODITY:
            return ("INDEX" if info.segment is Segment.INDEX else "STOCK"), u
        first = flow.expiries[0] if flow.expiries else date.today()     # the future the options settle into
        fut = next((f for f in self.src.futures.get(u, []) if f[0] >= first), None)
        if fut is None:
            raise RuntimeError(f"no {u} future for the options' expiry")
        return "FUT", fut[1]

    async def _fill(self, u: str, flow) -> bool:
        """Fetch and add what is missing. True when the history still ends clearly before the live data begins."""
        info = self.src.store.info(u)
        day, start, end = self._window(info)
        h = self.hist.get(u)
        if h is None or h.day != day:
            h = self.hist[u] = _History(day)
        self.hist.move_to_end(u)
        while len(self.hist) > KEEP_CHARTS:
            self.hist.popitem(last=False)
        insts = flow.unfilled(self.s.backfill.max_options, GAP_MS)
        if not insts or end <= start:
            self._set(u, state="done")
            return False
        self._set(u, state="running", done=0, total=len(insts), error=None)
        typ, sym = self._underlying(u, info, flow)
        need = max(min(flow.live_from.get(i.key, end), end) for i in insts)
        have = int(h.idx_t[-1]) if h.idx_t.size else 0
        if have < need - 1000:
            got = await self._fetch(info.exchange, typ, [sym], ["close"], max(start, have - 60_000), end)
            t, p = next(iter(got.values()), {}).get("close", (np.empty(0, np.int64), np.empty(0)))
            new = t > have
            h.idx_t, h.idx_p = np.concatenate([h.idx_t, t[new]]), np.concatenate([h.idx_p, p[new] / PAISE])
        if not h.idx_t.size:
            raise RuntimeError(f"Nubra has no 1-second {u} prices for {day:%d %b}")
        flow.add_history_prices(h.idx_t, h.idx_p)
        known = int(h.idx_t[-1])                                    # how far Nubra's history reaches now
        groups: dict[int, list[Instrument]] = {}                    # stored history ends at -> options to ask for
        done = 0
        for i in insts:
            tr = h.trades.get(i.key)
            if tr is not None and tr.end >= min(flow.live_from.get(i.key, end), end, known) - 1000:
                flow.add_history(i, tr)
                done += 1
                await asyncio.sleep(0)
            else:
                groups.setdefault(tr.end if tr is not None else 0, []).append(i)
        r = self.s.pricing.r["india"]
        for since, wanted in groups.items():
            async for part, got in self._options(info.exchange, wanted, max(start, since - 60_000), end):
                for i in part:
                    ser = got.get(i.symbol)
                    if ser:
                        tr = await asyncio.to_thread(classify_seconds, i, ser, h.idx_t, h.idx_p, r, known, typ == "FUT")
                        old = h.trades.get(i.key)
                        h.trades[i.key] = tr = old.extend(tr) if old is not None else tr
                        flow.add_history(i, tr)
                    done += 1
                    await asyncio.sleep(0)                          # keep the live stream flowing
                self._set(u, done=done)
        self._set(u, state="done", done=len(insts), seq=self.state.get(u, {}).get("seq", 0) + 1)
        log.info("%s: backfilled %d options of %s (%d history requests since the start)", u, len(insts), day, self.requests)
        return need - known > GAP_MS
