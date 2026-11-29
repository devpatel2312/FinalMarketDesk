"""Gap backfill: Nubra historical (max 60 requests/minute, queued) and Binance klines.
Backfilled candles go to candles_backfill and are flagged `bf=1` in /api/candles."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from datetime import datetime, timezone

import httpx

log = logging.getLogger("backfill")


class RateLimiter:
    """Sliding window: at most `n` acquisitions per `per` seconds."""

    def __init__(self, n: int = 60, per: float = 60.0, clock=time.monotonic):
        self.n, self.per, self.clock = n, per, clock
        self.hits: deque[float] = deque()

    def wait_time(self) -> float:
        now = self.clock()
        while self.hits and now - self.hits[0] >= self.per:
            self.hits.popleft()
        return 0.0 if len(self.hits) < self.n else self.per - (now - self.hits[0])

    async def acquire(self) -> None:
        while (w := self.wait_time()) > 0:
            await asyncio.sleep(w)
        self.hits.append(self.clock())


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Backfiller:
    def __init__(self, store, env: str, master, session=None):
        self.store, self.env, self.master, self.session = store, env, master, session
        self.q: asyncio.Queue = asyncio.Queue(maxsize=10000)
        self.nubra_rl = RateLimiter(60, 60)
        self.done = 0
        self.failed = 0

    def enqueue_gap(self, gap: dict, instrument_ids: list[str]) -> None:
        for iid in instrument_ids:
            try:
                self.q.put_nowait((iid, gap["start"], gap["end"]))
            except asyncio.QueueFull:
                break

    async def _nubra(self, inst, frm, to) -> list[dict]:
        from nubra_python_sdk.marketdata.market_data import MarketData
        await self.nubra_rl.acquire()
        md = MarketData(self.session.sdk)
        typ = {"index": "INDEX", "stock": "STOCK", "future": "FUT", "option": "OPT"}[inst.kind]
        req = {"exchange": inst.exchange, "type": typ, "values": [inst.symbol],
               "fields": ["open", "high", "low", "close", "cumulative_volume", "cumulative_oi"],
               "startDate": _iso(frm), "endDate": _iso(to), "interval": "1m", "intraDay": False, "realTime": False}
        res = await asyncio.to_thread(self.session.call, md.historical_data, req)
        rows: dict[int, dict] = {}
        for chart in (res.result or []):
            for d in chart.values:
                for _, sc in d.items():
                    for f, key in (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c"),
                                   ("cumulative_volume", "v"), ("cumulative_oi", "oi")):
                        for p in getattr(sc, f, None) or []:
                            t = p.timestamp // 1_000_000
                            div = 100.0 if key in "ohlc" else 1.0
                            rows.setdefault(t, {"t": t})[key] = p.value / div
        return list(rows.values())

    async def _binance(self, inst, frm, to) -> list[dict]:
        base = "https://api.binance.com/api/v3/klines" if inst.kind == "spot" else "https://fapi.binance.com/fapi/v1/klines"
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(base, params={"symbol": inst.symbol, "interval": "1m", "startTime": frm, "endTime": to,
                                          "limit": 1000})
            r.raise_for_status()
            return [{"t": k[0], "o": float(k[1]), "h": float(k[2]), "l": float(k[3]), "c": float(k[4]),
                     "v": float(k[5]), "oi": 0} for k in r.json()]

    async def run(self) -> None:
        while True:
            iid, frm, to = await self.q.get()
            inst = self.master.get(iid)
            if inst is None:
                continue
            try:
                if inst.source == "binance" and inst.kind in ("spot", "perp"):
                    rows = await self._binance(inst, frm, to)
                elif inst.source == "nubra" and self.session is not None and self.session.sdk is not None:
                    rows = await self._nubra(inst, frm, to)
                else:
                    continue
                await self.store.insert_backfill([{**r, "env": self.env, "instrument_id": iid, "tf": "1m"} for r in rows])
                self.done += 1
            except Exception as e:
                self.failed += 1
                log.warning("backfill %s failed: %s", iid, e)

    def status(self) -> dict:
        return {"queued": self.q.qsize(), "done": self.done, "failed": self.failed,
                "nubra_rate_wait_s": round(self.nubra_rl.wait_time(), 1)}
