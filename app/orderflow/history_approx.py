"""Approximate historical footprint from Nubra 1-second option history (docs/SPEC.md
"HISTORICAL APPROXIMATE FOOTPRINT"). India only.

Per option per second: `tick_volume` (executed units), `close`, `l1bid`, `l1ask`, `iv_mid`.
  * drop the first tick_volume point of the window (it holds everything before the window start)
  * aggressor: quote rule against the PREVIOUS second's l1bid / l1ask, closer side inside the spread,
    tick rule at the mid, zero-tick = previous direction, else UNKNOWN (split 50/50)
  * delta: our Black-76 with the historical iv_mid, F = index x e^(rT), T to the expiry close
  * footprint price: the index at that second (index_at_trade) or S* of the close (implied)
Candles get status "approx"; they are never mixed with live-captured candles (the API only uses
approximate data for candles with no captured data). Limitation: Nubra's instrument master lists
only unexpired contracts, so a day can be backfilled only for expiries that are still listed.
"""
from __future__ import annotations

import asyncio
import gzip
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timezone
from pathlib import Path

import numpy as np
import orjson

from .candles import TF_MINUTES
from .config import Settings
from .footprint import APPROX, Cell, CandleFlow, FootprintStore
from .instruments import Segment
from .ladder import bucket_floor
from .models import Instrument, OptType
from .normalize.nubra import IST, PAISE
from .pricing import black76_delta, implied_forward
from .ratelimit import SlidingWindow

log = logging.getLogger("orderflow.approx")
YEAR_MS = 365.0 * 86_400_000


def series(body: dict) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """timeseries body -> {field: (ts_ms, values)} (first symbol)."""
    vals = body["result"][0]["values"][0]
    s = next(iter(vals.values()))
    return {k: (np.array([p["ts"] // 1_000_000 for p in pts], np.int64), np.array([p["v"] for p in pts], float))
            for k, pts in s.items() if pts}


def _at(ts: np.ndarray, vals: np.ndarray, t: np.ndarray, strictly_before: bool) -> np.ndarray:
    """Value of a step series at times t (last value at or strictly before t); NaN before the first point."""
    if ts.size == 0:
        return np.full(t.size, np.nan)
    i = np.searchsorted(ts, t, side="left" if strictly_before else "right") - 1
    out = np.where(i >= 0, vals[np.clip(i, 0, None)], np.nan)
    return out


def _ffill_nonzero(x: np.ndarray) -> np.ndarray:
    idx = np.where(x != 0, np.arange(x.size), 0)
    np.maximum.accumulate(idx, out=idx)
    return x[idx]


@dataclass
class OptionFlow:
    t_ms: np.ndarray
    qty: np.ndarray
    direction: np.ndarray        # +1 bullish, -1 bearish, 0 unknown (split)
    dq: np.ndarray
    px: np.ndarray               # footprint price (index space)
    inst: Instrument | None = None


def option_flow(inst: Instrument, ser: dict, idx_t: np.ndarray, idx_p: np.ndarray, r: float,
                price_source: str = "index_at_trade") -> OptionFlow:
    """One option's 1-second history -> classified, delta-weighted executions. Prices in rupees."""
    tv_t, tv = ser["tick_volume"]
    tv_t, tv = tv_t[1:], tv[1:]                              # first point = everything before the window
    m = tv > 0
    t, q = tv_t[m], tv[m]
    p = _at(*ser["close"], t, False) / PAISE
    pb = _at(*ser["l1bid"], t, True) / PAISE if "l1bid" in ser else np.full(t.size, np.nan)
    pa = _at(*ser["l1ask"], t, True) / PAISE if "l1ask" in ser else np.full(t.size, np.nan)
    pc = _at(*ser["close"], t, True) / PAISE
    with np.errstate(invalid="ignore"):
        mid = 0.5 * (pa + pb)
        a = np.zeros(t.size)                                 # +1 buy, -1 sell, 0 unknown
        a = np.where(np.isfinite(pa) & (p >= pa), 1, a)
        a = np.where((a == 0) & np.isfinite(pb) & (p <= pb), -1, a)
        inside = (a == 0) & np.isfinite(mid) & (pa > pb)
        a = np.where(inside & (p > mid), 1, a)
        a = np.where(inside & (p < mid), -1, a)
        tick = np.sign(p - pc)
        a = np.where((a == 0) & np.isfinite(tick), tick, a)
    a = np.where(a == 0, _ffill_nonzero(a) if a.size else a, a)   # zero-tick: previous direction
    direction = a if inst.opt is OptType.CE else -a          # CE buy / PE sell bullish
    S = _at(idx_t, idx_p, t, False)
    T = np.maximum((inst.expiry_ts_ms - t) / YEAR_MS, 60_000 / YEAR_MS)
    F = S * np.exp(r * T)
    iv = _at(*ser["iv_mid"], t, False) if "iv_mid" in ser else np.full(t.size, np.nan)
    c = inst.opt is OptType.CE
    delta = black76_delta(F, inst.strike, T, np.where(np.isfinite(iv) & (iv > 0), iv, 1.0), c)
    delta = np.where(np.isfinite(iv) & (iv > 0), delta, np.nan)
    dq = q * np.abs(delta)
    if price_source == "implied":
        Fs = implied_forward(p, inst.strike, T, iv, c, np.exp(-r * T), F)
        px = Fs - (F - S)
    else:
        px = S
    ok = np.isfinite(dq) & np.isfinite(px)
    return OptionFlow(t[ok], q[ok], direction[ok].astype(int), dq[ok], px[ok], inst)


def aggregate(store: FootprintStore, flows: list[OptionFlow], bucket: float,
              idx_t: np.ndarray, idx_p: np.ndarray) -> None:
    """Add flows to `store` and the index OHLC; status approx. Grouped per option (vectorised per
    timeframe), so every cell keeps its per-expiry copy, CE/PE split and top contributing options."""
    for tf in store.tfs:
        step = TF_MINUTES[tf] * 60_000
        cs = store.candles[tf]
        if idx_t.size:                                        # OHLC from the index 1s closes
            ct = idx_t - idx_t % step
            for k in np.unique(ct):
                sel = idx_p[ct == k]
                c = cs.setdefault(int(k), CandleFlow(int(k), tf, status=APPROX))
                c.open, c.high, c.low, c.close = float(sel[0]), float(sel.max()), float(sel.min()), float(sel[-1])
        for f in flows:
            if f.t_ms.size == 0:
                continue
            ct = f.t_ms - f.t_ms % step
            b = bucket_floor(f.px, bucket)
            key = np.stack([ct.astype(float), b, f.direction.astype(float)], axis=1)
            uniq, inv = np.unique(key, axis=0, return_inverse=True)
            inv = inv.ravel()
            s_dq = np.bincount(inv, weights=f.dq, minlength=len(uniq))
            s_q = np.bincount(inv, weights=f.qty, minlength=len(uniq))
            n = np.bincount(inv, minlength=len(uniq))
            exp = f.inst.expiry.isoformat() if f.inst else None
            opt = f.inst.opt.value if f.inst else None
            label = f"{exp} {f.inst.strike:g} {opt}" if f.inst else None
            lots = (f.inst.lot_size or 1.0) if f.inst else 1.0
            for (ck, bk, dk), xdq, xq, xn in zip(uniq, s_dq.tolist(), s_q.tolist(), n.tolist()):
                c = cs.setdefault(int(ck), CandleFlow(int(ck), tf, status=APPROX))
                cells = [c.cell(float(bk))] + ([c.exp_cell(float(bk), exp)] if exp else [])
                for cell in cells:
                    FootprintStore._add(cell, int(dk), xdq / lots, xq / lots, 0.0, 0.0, opt, label)
                    cell.trades += int(xn) - 1                # _add counted one; this group had xn seconds


# ------------------------------------------------------------------------------------ the job
@dataclass
class Job:
    underlying: str
    day: date
    state: str = "queued"              # queued | running | done | error | unsupported
    done: int = 0
    total: int = 0
    error: str | None = None
    started: float = field(default_factory=time.time)


def _cells_json(cells: dict, ratio: float) -> dict:
    return {str(px): cell.to_dict(ratio) | {"contrib": cell.contrib} for px, cell in cells.items()}


CACHE_VERSION = 2          # v2: quantities in lots x |delta|, per-expiry cells, CE/PE split, contributors


def to_json(store: FootprintStore) -> bytes:
    out: dict = {"_meta": {"version": CACHE_VERSION, "unit": "lots"}}
    for tf in store.tfs:
        rows = []
        for c in store.series(tf):
            d = c.to_dict(store.ratio, store.min_dq)
            d["cells"] = _cells_json(c.cells, store.ratio)
            d["by_exp"] = {e: _cells_json(cells, store.ratio) for e, cells in c.by_exp.items()}
            rows.append(d)
        out[tf] = rows
    return orjson.dumps(out, option=orjson.OPT_SERIALIZE_NUMPY)


def _cell(d: dict, k: float = 1.0) -> Cell:
    return Cell(d["bear"] * k, d["bull"] * k, d["bear_qty"] * k, d["bull_qty"] * k, d["trades"], d["unknown"] * k,
                ce_bull=d.get("ce", {}).get("bull", 0.0) * k, ce_bear=d.get("ce", {}).get("bear", 0.0) * k,
                pe_bull=d.get("pe", {}).get("bull", 0.0) * k, pe_bear=d.get("pe", {}).get("bear", 0.0) * k,
                contrib={key: v * k for key, v in (d.get("contrib") or {}).items()})


def from_json(raw: bytes, tfs: list[str], ratio: float, min_dq: float, lot_size: float = 1.0) -> FootprintStore:
    """Load a cached approx footprint. Caches written before v2 hold units x |delta|: they are converted
    to lots with `lot_size` (and have no per-expiry cells, so the expiry filter is reported unavailable)."""
    st = FootprintStore(tfs, ratio, min_dq)
    data = orjson.loads(raw)
    meta = data.pop("_meta", {})
    scale = 1.0 if meta.get("unit") == "lots" else 1.0 / (lot_size or 1.0)
    for tf, rows in data.items():
        if tf not in st.candles:
            continue
        for r in rows:
            c = CandleFlow(r["t"], tf, status=APPROX, open=r["o"], high=r["h"], low=r["l"], close=r["c"])
            for px, d in r["cells"].items():
                c.cells[float(px)] = _cell(d, scale)
            for e, cells in (r.get("by_exp") or {}).items():     # absent in caches written before v2
                c.by_exp[e] = {float(px): _cell(d, scale) for px, d in cells.items()}
            st.candles[tf][r["t"]] = c
    return st


class HistoryApprox:
    """Background builder + disk cache of approximate footprints per (underlying, day)."""

    def __init__(self, settings: Settings, source, base_dir: Path):
        self.s, self.src = settings, source
        self.dir = Path(base_dir) / "approx"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.limiter = SlidingWindow(settings.historical_approx.requests_per_min)
        self.jobs: dict[tuple[str, date], Job] = {}
        self.cache: dict[tuple[str, date], FootprintStore] = {}
        self._queue: asyncio.Queue = asyncio.Queue()
        self._task: asyncio.Task | None = None

    def _path(self, u: str, d: date) -> Path:
        return self.dir / f"{u}_{d.isoformat()}.json.gz"

    def cached_days(self, u: str) -> list[date]:
        """Days with an approximate footprint on disk for this underlying."""
        out = []
        for p in self.dir.glob(f"{u.upper()}_*.json.gz"):
            try:
                out.append(date.fromisoformat(p.name[len(u) + 1:len(u) + 11]))
            except ValueError:
                pass
        return sorted(out)

    def get(self, u: str, d: date) -> FootprintStore | None:
        key = (u, d)
        if key not in self.cache and self._path(u, d).exists():
            o = self.s.orderflow
            lot = self.src.store.info(u).lot_size if u in self.src.store else 1.0
            self.cache[key] = from_json(gzip.decompress(self._path(u, d).read_bytes()), o.timeframes,
                                        o.imbalance_ratio, o.imbalance_min_dq, lot)
        return self.cache.get(key)

    def enqueue(self, u: str, d: date) -> Job:
        u = u.upper()
        key = (u, d)
        if self.get(u, d) is not None:
            return self.jobs.setdefault(key, Job(u, d, "done"))
        job = self.jobs.get(key)
        if job is None or job.state == "error":
            job = self.jobs[key] = Job(u, d)
            self._queue.put_nowait(job)
            if self._task is None:
                self._task = asyncio.create_task(self._worker(), name="approx-worker")
        return job

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _worker(self) -> None:
        while True:
            job = await self._queue.get()
            try:
                await self._build(job)
            except Exception as e:
                job.state, job.error = "error", str(e)[:300]
                log.warning("approx %s %s failed: %s", job.underlying, job.day, e)

    async def _ts(self, exchange: str, typ: str, value: str, fields: list[str], d: date, open_t: str, close_t: str):
        await self.limiter.acquire()
        a = datetime.combine(d, dtime(*map(int, open_t.split(":"))), IST).astimezone(timezone.utc)
        b = datetime.combine(d, dtime(*map(int, close_t.split(":"))), IST).astimezone(timezone.utc)
        req = {"exchange": exchange, "type": typ, "values": [value], "fields": fields,
               "startDate": a.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "endDate": b.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
               "interval": "1s", "intraDay": False, "realTime": False}
        return await self.src._rest_json("post", "charts/timeseries", history=True, json={"query": [req]})

    def plan(self, u: str, d: date, atm: float) -> list[Instrument]:
        """Options to fetch: nearest + monthly (+ next) expiries listed on day d, ATM +/- N strikes, CE+PE."""
        store = self.src.store
        exps = [e for e in store.expiries(u) if e >= d]
        if not exps:
            return []
        nearest = exps[0]
        monthly = next((e for e in exps if not any(o > e and (o.year, o.month) == (e.year, e.month) for o in exps)), nearest)
        chosen = [nearest] + ([monthly] if monthly != nearest else [])
        for e in exps:
            if len(chosen) >= self.s.expiry_selection.max_expiries:
                break
            if e not in chosen:
                chosen.append(e)
        n = self.s.historical_approx.approx_strikes
        out = []
        for e in sorted(chosen):
            ks = sorted(store.strikes(u, e), key=lambda k: abs(k - atm))[:2 * n + 1]
            out += [i for i in store.options(u, e) if i.strike in ks]
        return out

    async def _build(self, job: Job) -> None:
        u, d = job.underlying, job.day
        info = self.src.store.info(u)
        if info.segment not in (Segment.INDEX, Segment.STOCK):
            job.state, job.error = "unsupported", "approximate footprint needs an index/stock underlying (no MCX)"
            return
        job.state = "running"
        o, c = self.s.sessions.get(info.exchange, ("09:15", "15:30"))
        typ = "INDEX" if info.segment is Segment.INDEX else "STOCK"
        idx = series(await self._ts(info.exchange, typ, u, ["close"], d, o, c))
        idx_t, idx_p = idx["close"][0], idx["close"][1] / PAISE
        if idx_t.size == 0:
            raise RuntimeError(f"no {u} 1s data on {d} (holiday?)")
        insts = self.plan(u, d, float(idx_p[0]))
        job.total = len(insts) + 1
        job.done = 1
        flows = []
        r = self.s.pricing.r["india"]
        src = self.s.orderflow.footprint_price_source
        for inst in insts:
            try:
                body = await self._ts(info.exchange, "OPT", inst.symbol, ["close", "l1bid", "l1ask", "tick_volume", "iv_mid"], d, o, c)
                ser = series(body)
                if "tick_volume" in ser and "close" in ser:
                    flows.append(option_flow(inst, ser, idx_t, idx_p, r, src))
            except Exception as e:
                log.info("approx %s %s %s: %s", u, d, inst.symbol, str(e)[:120])
            job.done += 1
        o_ = self.s.orderflow
        st = FootprintStore(o_.timeframes, o_.imbalance_ratio, o_.imbalance_min_dq)
        aggregate(st, flows, o_.bucket_for(u, float(idx_p[0])), idx_t, idx_p)
        self._path(u, d).write_bytes(gzip.compress(to_json(st)))
        self.cache[(u, d)] = st
        job.state = "done"
        log.info("approx %s %s: %d options, %d candles (1m)", u, d, len(flows), len(st.candles[o_.timeframes[0]]))
