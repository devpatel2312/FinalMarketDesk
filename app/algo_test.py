"""Algo testing page: runs an algo (app/algos) over past days, one after another, on the historical view's data.

Every day uses its own nearest expiry. A day that was opened before in the historical view is on disk and costs no request.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import OrderedDict
from types import SimpleNamespace

import numpy as np
from fastapi import APIRouter, Body, HTTPException, Query

from .algos import ALGOS
from .orderflow.backfill import _at
from .replay import SR_STEP_S, ReplayService

log = logging.getLogger("algo")
MAX_DAYS = 31
KEEP_RUNS = 10


class AlgoTests:
    def __init__(self, replay: ReplayService):
        self.replay = replay
        self.runs: OrderedDict[str, dict] = OrderedDict()
        self.tasks: dict[str, asyncio.Task] = {}

    def start(self, symbol: str, dates: list[str], algo: str, settings: dict) -> dict:
        if algo not in ALGOS:
            raise HTTPException(400, "unknown algo")
        if not dates or len(dates) > MAX_DAYS or not all(isinstance(d, str) for d in dates):
            raise HTTPException(400, f"choose 1 to {MAX_DAYS} dates")
        keys = [self.replay.key(symbol, d, "current", "10") for d in sorted(set(dates))]        # checks every date
        cfg = clean(ALGOS[algo], settings)
        for rid, t in list(self.tasks.items()):                  # one run at a time: the newest one counts
            t.cancel()
            self.runs[rid]["state"] = "stopped"
        rid = f"{int(time.time() * 1000):x}"
        run = self.runs[rid] = {"id": rid, "symbol": keys[0][0], "algo": algo, "name": ALGOS[algo].NAME, "settings": cfg, "state": "running",
                                "total": ALGOS[algo].summary([]), "days": [{"date": k[1], "state": "waiting"} for k in keys]}
        while len(self.runs) > KEEP_RUNS:
            self.runs.popitem(last=False)
        task = self.tasks[rid] = asyncio.create_task(self._run(run, keys), name=f"algo-{rid}")
        task.add_done_callback(lambda _: self.tasks.pop(rid, None))
        return run

    def stop(self, rid: str) -> None:
        if rid in self.tasks:
            self.tasks.pop(rid).cancel()
            self.runs[rid]["state"] = "stopped"

    async def _run(self, run: dict, keys: list[tuple]) -> None:
        algo = ALGOS[run["algo"]]
        for day, key in zip(run["days"], keys):
            try:
                day["state"] = "loading"
                while (st := self.replay.status(key))["state"] == "running":
                    day["progress"] = [st.get("done", 0), st.get("total", 0)]
                    await asyncio.sleep(0.5)
                if st["state"] == "error":
                    raise RuntimeError(st["error"])
                ds = self.replay.get(key)
                await self.replay.with_before(key, ds)           # the events start at the previous close, as in the list
                day["state"] = "testing"
                report = await asyncio.to_thread(algo.run, self.day_of(ds), run["settings"])
                day.update(report, state="done", expiry=ds.expiry.isoformat(), complete=ds.complete)
            except asyncio.CancelledError:
                raise
            except Exception as e:                               # the other days still count
                log.warning("algo %s %s: %s", run["algo"], key, e)
                day.update(state="error", error=str(getattr(e, "detail", e))[:200])
            run["total"] = algo.summary([t for d in run["days"] for t in d.get("trades", [])])
        run["state"] = "done"

    @staticmethod
    def day_of(ds, until: int | None = None) -> SimpleNamespace:
        """What an algo sees of a day: the price of every second and the support / resistance every SR_STEP_S seconds.
        until: only up to this moment (the historical chart)."""
        end = ds.end if until is None else min(max(until, ds.start), ds.end)
        price = _at(ds.idx_t, ds.idx_p, np.arange(ds.start, end + 1000, 1000))
        return SimpleNamespace(start=ds.start, price=price, levels=ds.derived["sr"], level_step=SR_STEP_S, live=end < ds.end)

    async def replayed(self, key: tuple, algo: str, cfg: dict, t: int) -> dict:
        ds = self.replay.get(key)
        await self.replay.with_before(key, ds)
        out = await asyncio.to_thread(ALGOS[algo].run, self.day_of(ds, t), cfg)
        return {"trades": out["trades"], "notes": out["notes"], "now": out["now"], "history": None, "until": t}


def clean(algo, given: dict) -> dict:
    """The algo's settings: only known names, in a sensible range."""
    defaults = algo.DEFAULTS
    out = dict(defaults)
    for k, v in (given or {}).items():
        if k not in defaults:
            continue
        if isinstance(defaults[k], bool):
            out[k] = bool(v)
        elif k in algo.CHOICES:
            if v not in algo.CHOICES[k]:
                raise HTTPException(400, f"{k}: not a valid choice")
            out[k] = v
        elif isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 100_000:
            out[k] = v
        else:
            raise HTTPException(400, f"{k}: not a valid number")
    return out


def make_router(svc: AlgoTests, live=None) -> APIRouter:
    r = APIRouter(prefix="/api/algo")
    A, C = Query("sr_lines"), Query("{}", max_length=1000)

    def known(algo: str) -> str:
        if algo not in ALGOS:
            raise HTTPException(400, "unknown algo")
        return algo

    def settings_of(algo: str, text: str) -> dict:
        try:
            given = json.loads(text)
        except ValueError:
            given = None
        if not isinstance(given, dict):
            raise HTTPException(400, "settings: not valid")
        return clean(ALGOS[known(algo)], given)

    @r.get("/live")
    async def signals(symbol: str, expiry: str, algo: str = A, settings: str = C):
        """Signals of the running (or last) session for the live order-flow chart."""
        return await live.signals(symbol.upper(), expiry, algo, settings_of(algo, settings))

    @r.get("/replay")
    async def replayed(symbol: str, t: int, day: str | None = Query(None, alias="date"), expiry: str = "current", strikes: str = "10",
                       algo: str = A, settings: str = C):
        """The same for the historical chart, knowing only what had happened at t."""
        return await svc.replayed(svc.replay.key(symbol, day, expiry, strikes), algo, settings_of(algo, settings), t)

    @r.get("/list")
    async def algos():
        return [{"id": a.ID, "name": a.NAME, "about": a.ABOUT, "settings": a.DEFAULTS, "choices": a.CHOICES} for a in ALGOS.values()]

    @r.post("/run")
    async def run(body: dict = Body(...)):
        dates = body.get("dates")
        return svc.start(str(body.get("symbol") or "NIFTY"), dates if isinstance(dates, list) else [], str(body.get("algo") or ""),
                         body.get("settings") if isinstance(body.get("settings"), dict) else {})

    @r.get("/run/{rid}")
    async def status(rid: str):
        if rid not in svc.runs:
            raise HTTPException(404, "this test is no longer available, start it again")
        return svc.runs[rid]

    @r.post("/run/{rid}/stop")
    async def stop(rid: str):
        svc.stop(rid)
        return {"ok": True}

    return r
