"""Compare chart data (TASK 6): OHLC fetched ON DEMAND - never stored - with a short in-memory LRU cache.

Sources and their documented limits (also served by GET /api/compare/limits):

  Nubra historical  POST charts/timeseries (SDK MarketData.historical_data)
    intervals  1s 1m 2m 3m 5m 15m 30m 1h 1d 1w 1mth
    history    intraday (< 1d): about the last 3 months; 1d and above: up to 10 years (stocks / indices);
               1s: a recent short window only. Expired options: last 3 months. Expired futures: not documented.
    rate       60 requests / minute (shared with the gap backfill through one limiter); up to 5 symbols / request
    units      dates in UTC; timestamps in ns; prices in paise; volume is cumulative (differenced here)
  Binance klines    spot GET /api/v3/klines (max 1000 / request), USD-M GET /fapi/v1/klines (max 1500)
    intervals  1s (spot only) 1m 3m 5m 15m 30m 1h 2h 4h 6h 8h 12h 1d 3d 1w 1M - no 2m (built from 1m here)
    history    since listing

Timeframes the compare chart offers are in COMPARE_TF. When a source lacks one natively it is built
from a smaller one (resample) and the response says so; a range a source cannot serve is refused with a
message saying why.

Continuous futures ("CONT:<EX>:<UNDERLYING>:FUT") stitch the monthly contracts at each expiry with an
additive back-adjustment, so an expiry roll never shows up as a price jump; the roll points are returned.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from datetime import date, datetime, time as dtime, timedelta, timezone

import httpx

from .backfill import RateLimiter, _iso
from .candles import IST_OFFSET_MS
from .settings import IST

log = logging.getLogger("compare")

COMPARE_TF: dict[str, int] = {"1m": 60, "2m": 120, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
                              "1h": 3600, "1d": 86400, "1w": 604800}
MAX_BARS = 5000
NUBRA_TF = {"1m", "2m", "3m", "5m", "15m", "30m", "1h", "1d", "1w"}
BINANCE_TF = {"1m", "3m", "5m", "15m", "30m", "1h", "1d", "1w"}
NUBRA_INTRADAY_DAYS = 92                    # "intraday (< 1d): up to 3 months"
NUBRA_DAILY_DAYS = 3650                     # "1d and above: up to 10 years"
NUBRA_CHUNK_DAYS = {"intraday": 5, "daily": 365}
BINANCE_LIMIT = {"spot": 1000, "futures": 1000}   # futures max is 1500; 1000 keeps request weight at 5
SPOT_REST, FUT_REST = "https://api.binance.com", "https://fapi.binance.com"
WEEK_ANCHOR_MS = 4 * 86_400_000             # epoch day 0 was a Thursday: +4 days -> weeks start on Monday

LIMITS = {
    "nubra": {"intervals": ["1s", "1m", "2m", "3m", "5m", "15m", "30m", "1h", "1d", "1w", "1mth"],
              "intraday_history_days": NUBRA_INTRADAY_DAYS, "daily_history_years": 10,
              "rate_per_minute": 60, "symbols_per_request": 5,
              "notes": ["1s covers a recent short window only",
                        "expired options: last 3 months; expired futures: not documented",
                        "prices in paise, timestamps in ns, dates in UTC; volume is cumulative"]},
    "binance": {"intervals": ["1s", "1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M"],
                "max_per_request": {"spot": 1000, "usdm_futures": 1500}, "history": "since listing",
                "notes": ["1s klines on spot only", "no 2m interval (built from 1m here)"]},
}


class Unsupported(ValueError):
    """The interval / range cannot be served by this source; the message says why."""


# ------------------------------------------------------------------ time buckets / resampling
def bucket(t: int, tf: str, off: int) -> int:
    step = COMPARE_TF[tf] * 1000
    if tf == "1w":
        return (t + off - WEEK_ANCHOR_MS) // step * step + WEEK_ANCHOR_MS - off
    return (t + off) // step * step - off


def resample(rows: list[dict], tf: str, off: int) -> list[dict]:
    """Aggregate smaller candles into tf buckets (open first, high max, low min, close last, volume sum)."""
    out: dict[int, dict] = {}
    for r in sorted(rows, key=lambda x: x["t"]):
        b = bucket(r["t"], tf, off)
        c = out.get(b)
        if c is None:
            out[b] = {"t": b, "o": r["o"], "h": r["h"], "l": r["l"], "c": r["c"], "v": r.get("v") or 0}
        else:
            c["h"], c["l"], c["c"] = max(c["h"], r["h"]), min(c["l"], r["l"]), r["c"]
            c["v"] = (c["v"] or 0) + (r.get("v") or 0)
    return [out[k] for k in sorted(out)]


def base_tf(tf: str, native: set[str]) -> str:
    """The timeframe to fetch: tf itself when the source has it, else the largest native tf dividing it."""
    if tf in native:
        return tf
    cands = [b for b in native if COMPARE_TF.get(b) and COMPARE_TF[tf] % COMPARE_TF[b] == 0]
    if not cands:
        raise Unsupported(f"{tf} is not available from this source")
    return max(cands, key=lambda b: COMPARE_TF[b])


def volume_from_cumulative(cum: list[float | None]) -> list[float]:
    """Nubra returns cumulative day volume: per-candle volume is the difference to the previous candle.
    A drop means a new trading day started (the counter reset): that candle's volume is the value itself."""
    out, prev = [], None
    for cv in cum:
        if cv is None:
            out.append(0.0)
            continue
        out.append(cv if prev is None or cv < prev else cv - prev)
        prev = cv
    return out


# ------------------------------------------------------------------ continuous futures
def expiry_close_ms(d: date) -> int:
    return int(datetime.combine(d, dtime(15, 30), IST).timestamp() * 1000)


def stitch(segments: list[tuple[str, int, list[dict]]]) -> tuple[list[dict], list[dict]]:
    """segments: [(contract_id, segment_end_ms, candles of that contract)] sorted by expiry. Contract k
    covers (end_{k-1}, end_k]. At each roll the older part is shifted by (new - old) close at the last
    bar of the old contract (additive back-adjustment), so the joined series has no jump.
    Returns (candles, rolls)."""
    parts: list[tuple[str, list[dict]]] = []
    prev_end = -1
    for cid, end, rows in segments:
        parts.append((cid, [dict(r) for r in rows if prev_end < r["t"] <= end]))
        prev_end = end
    out: list[dict] = []
    rolls: list[dict] = []
    for i, (cid, rows) in enumerate(parts):
        if not rows:
            continue
        if out:
            old_last = out[-1]
            full_new = segments[i][2]
            at = [r for r in full_new if r["t"] <= old_last["t"]]
            ref = at[-1]["c"] if at else rows[0]["o"]
            offset = ref - old_last["c"]
            for r in out:
                for k in ("o", "h", "l", "c"):
                    r[k] = r[k] + offset
            rolls.append({"t": rows[0]["t"], "from": parts[i - 1][0] if i else None, "to": cid,
                          "offset": round(offset, 4)})
        out.extend(rows)
    return out, rolls


# ------------------------------------------------------------------ LRU cache
class LRU:
    def __init__(self, size: int = 256, clock=time.time):
        self.size, self.clock = size, clock
        self.d: OrderedDict = OrderedDict()
        self.hits = self.misses = 0

    def get(self, k):
        v = self.d.get(k)
        if v is None or v[0] < self.clock():
            self.d.pop(k, None)
            self.misses += 1
            return None
        self.d.move_to_end(k)
        self.hits += 1
        return v[1]

    def put(self, k, v, ttl: float) -> None:
        self.d[k] = (self.clock() + ttl, v)
        self.d.move_to_end(k)
        while len(self.d) > self.size:
            self.d.popitem(last=False)


# ------------------------------------------------------------------ the service
class CompareService:
    def __init__(self, rec):
        self.rec = rec
        self.cache = LRU(256)
        self._nubra_lock = asyncio.Lock()
        self._own_rl = RateLimiter(60, 60)
        self.nubra_calls = 0
        self.binance_calls = 0

    @property
    def nubra_rl(self) -> RateLimiter:
        bf = getattr(self.rec, "backfill", None)
        return bf.nubra_rl if bf is not None else self._own_rl          # one quota for backfill + compare

    def status(self) -> dict:
        return {"cache_entries": len(self.cache.d), "cache_hits": self.cache.hits, "cache_misses": self.cache.misses,
                "nubra_calls": self.nubra_calls, "binance_calls": self.binance_calls,
                "nubra_wait_s": round(self.nubra_rl.wait_time(), 1)}

    # ---------------------------------------------------------------- public
    async def candles(self, iid: str, tf: str, frm: int, to: int) -> dict:
        if tf not in COMPARE_TF:
            raise Unsupported(f"timeframe must be one of {', '.join(COMPARE_TF)}")
        now = int(time.time() * 1000)
        to = min(to, now)
        if frm >= to:
            raise Unsupported("the start must be before the end")
        if iid.startswith("CONT:"):
            return await self._continuous(iid, tf, frm, to)
        inst = self.rec.master.get(iid)
        if inst is None:
            raise KeyError(iid)
        off = 0 if inst.exchange == "BINANCE" else IST_OFFSET_MS
        step = COMPARE_TF[tf] * 1000
        frm, to = bucket(frm, tf, off), to
        more_older = False
        if (to - frm) // step > MAX_BARS:                       # newest MAX_BARS; the chart loads older on scroll
            frm, more_older = bucket(to - step * MAX_BARS, tf, off), True
        key = (iid, tf, frm, to // 60_000 if to > now - 2 * step else to)
        hit = self.cache.get(key)
        if hit is not None:
            return {**hit, "cached": True}
        notes: list[str] = []
        if self.rec.mock is not None:
            rows, native = self._mock(iid, tf, frm, to, off), tf
        elif inst.source == "binance":
            rows, native = await self._binance(inst, tf, frm, to, off, notes)
        else:
            rows, native = await self._nubra(inst, tf, frm, to, off, notes)
        if native != tf:
            notes.append(f"{tf} is not a native {inst.source} interval: built from {native} candles")
        body = {"instrument": iid, "tf": tf, "source": "mock" if self.rec.mock is not None else inst.source,
                "native_tf": native, "from": frm, "to": to, "more_older": more_older or bool(rows and rows[0]["t"] > frm + step),
                "candles": rows, "rolls": [], "notes": notes}
        self.cache.put(key, body, 30 if to > now - 2 * step else 1800)
        return body

    # ---------------------------------------------------------------- sources
    def _mock(self, iid: str, tf: str, frm: int, to: int, off: int) -> list[dict]:
        from .candles import TIMEFRAMES
        m = self.rec.mock
        if tf in TIMEFRAMES:
            return [{k: r[k] for k in ("t", "o", "h", "l", "c", "v")} for r in m.candles(iid, tf, frm, to, MAX_BARS)]
        base = "1m" if COMPARE_TF[tf] < 86400 else "1d"
        rows = m.candles(iid, base, frm, to, MAX_BARS * (COMPARE_TF[tf] // COMPARE_TF[base]))
        return resample([{k: r[k] for k in ("t", "o", "h", "l", "c", "v")} for r in rows], tf, off)

    async def _binance(self, inst, tf, frm, to, off, notes) -> tuple[list[dict], str]:
        if inst.kind == "option":
            raise Unsupported("Binance option klines are not offered here (use spot, perpetual or futures)")
        native = base_tf(tf, BINANCE_TF)
        futures = inst.kind in ("perp", "future")
        url = f"{FUT_REST}/fapi/v1/klines" if futures else f"{SPOT_REST}/api/v3/klines"
        limit = BINANCE_LIMIT["futures" if futures else "spot"]
        rows: list[dict] = []
        start = frm
        async with httpx.AsyncClient(timeout=15) as c:
            while start < to and len(rows) < MAX_BARS * (COMPARE_TF[tf] // COMPARE_TF[native]):
                r = await c.get(url, params={"symbol": inst.symbol, "interval": native, "startTime": start,
                                             "endTime": to - 1, "limit": limit})
                self.binance_calls += 1
                if r.status_code in (418, 429):
                    raise Unsupported(f"Binance rate limit (HTTP {r.status_code}) - try again in a minute")
                r.raise_for_status()
                k = r.json()
                if not k:
                    break
                rows += [{"t": int(x[0]), "o": float(x[1]), "h": float(x[2]), "l": float(x[3]), "c": float(x[4]),
                          "v": float(x[5])} for x in k]
                if len(k) < limit:
                    break
                start = int(k[-1][0]) + COMPARE_TF[native] * 1000
        return (resample(rows, tf, off) if native != tf else rows), native

    async def _nubra(self, inst, tf, frm, to, off, notes) -> tuple[list[dict], str]:
        sess = self.rec.session
        if sess is None or sess.sdk is None:
            raise Unsupported("Nubra is not logged in yet - historical data is unavailable")
        typ = {"index": "INDEX", "stock": "STOCK", "future": "FUT", "option": "OPT"}.get(inst.kind)
        if typ is None:
            raise Unsupported(f"Nubra has no historical data for {inst.kind}")
        native = base_tf(tf, NUBRA_TF)
        intraday = COMPARE_TF[native] < 86400
        days = NUBRA_INTRADAY_DAYS if intraday else NUBRA_DAILY_DAYS
        oldest = int(time.time() * 1000) - days * 86_400_000
        if to <= oldest:
            raise Unsupported(f"Nubra keeps {'about 3 months of intraday' if intraday else '10 years of daily'} history: "
                              f"this range ends before {datetime.fromtimestamp(oldest / 1000, IST):%d %b %Y}"
                              + (" - use the 1d timeframe for older data" if intraday else ""))
        if frm < oldest:
            notes.append(f"Nubra intraday history starts {datetime.fromtimestamp(oldest / 1000, IST):%d %b %Y} (about 3 months)"
                         if intraday else "Nubra daily history is limited to 10 years")
            frm = oldest
        if inst.kind in ("future", "option") and inst.expiry and inst.expiry < date.today():
            notes.append("expired contract: Nubra documents expired options for the last 3 months; expired futures are not documented")
        chunk = NUBRA_CHUNK_DAYS["intraday" if intraday else "daily"] * 86_400_000
        rows: dict[int, dict] = {}
        from nubra_python_sdk.marketdata.market_data import MarketData
        md = MarketData(sess.sdk)
        start = frm
        while start < to:
            end = min(to, start + chunk)
            req = {"exchange": inst.exchange, "type": typ, "values": [inst.symbol],
                   "fields": ["open", "high", "low", "close", "cumulative_volume"],
                   "startDate": _iso(start), "endDate": _iso(end), "interval": native, "intraDay": False, "realTime": False}
            async with self._nubra_lock:                    # one at a time, inside the shared 60 / minute quota
                await self.nubra_rl.acquire()
                res = await asyncio.to_thread(sess.call, md.historical_data, req)
                self.nubra_calls += 1
            for chart in (getattr(res, "result", None) or []):
                for d in chart.values or []:
                    for _, sc in d.items():
                        for f, k in (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c"), ("cumulative_volume", "cv")):
                            for p in getattr(sc, f, None) or []:
                                if p.value is None:
                                    continue
                                t = int(p.timestamp // 1_000_000)
                                rows.setdefault(t, {"t": t})[k] = p.value / (100.0 if k != "cv" else 1.0)
            start = end
        out = [r for r in sorted(rows.values(), key=lambda r: r["t"]) if all(k in r for k in "ohlc")]
        out = [{**r, "v": v} for r, v in zip(out, volume_from_cumulative([r.pop("cv", None) for r in out]))]
        return (resample(out, tf, off) if native != tf else out), native

    async def _continuous(self, cid: str, tf: str, frm: int, to: int) -> dict:
        _, ex, und, _ = cid.split(":")
        futs = sorted((i for i in self.rec.master.items.values()
                       if i.kind == "future" and i.underlying == und and i.exchange == ex and i.expiry), key=lambda i: i.expiry)
        if not futs:
            raise KeyError(cid)
        segs, notes, prev_end = [], [], -1
        for f in futs:
            end = expiry_close_ms(f.expiry)
            if end <= frm:
                prev_end = end
                continue
            body = await self.candles(f.instrument_id, tf, max(frm, prev_end - 2 * COMPARE_TF[tf] * 1000), min(to, end))
            segs.append((f.instrument_id, end, body["candles"]))
            notes += [n for n in body["notes"] if n not in notes]
            prev_end = end
            if end >= to:
                break
        first_exp = futs[0].expiry
        if frm < expiry_close_ms(first_exp) - 100 * 86_400_000:
            notes.append(f"earlier contracts are not in the instrument list: the series starts with {futs[0].instrument_id}")
        rows, rolls = stitch(segs)
        return {"instrument": cid, "tf": tf, "source": "continuous", "native_tf": tf, "from": frm, "to": to,
                "more_older": False, "candles": rows, "rolls": rolls,
                "notes": notes + (["back-adjusted at each expiry roll (no jump at the roll)"] if rolls else [])}
