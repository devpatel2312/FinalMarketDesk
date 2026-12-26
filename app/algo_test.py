"""Algo testing page: runs an algo (app/algos) over sessions. Every day uses its own nearest expiry.

The algo is fed while a day is still loading (app/algo_days.py), so a trade is reported as soon as it is found and shows its
profit or loss until it closes. When the running session is one of the days, it goes on live until the market closes.

The page asks "what is new since version v" and gets the answer the moment there is something (GET /run/{id}?since=v):
days whose trades changed come whole, days where only the open trade or the progress moved come as a few fields.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from contextlib import aclosing

from fastapi import APIRouter, Body, HTTPException, Query

from .algo_days import AlgoDays
from .algo_options import Desk
from .algos import ALGOS
from .replay import SR_STEP_S, ReplayService

log = logging.getLogger("algo")
MAX_DAYS = 31
KEEP_RUNS = 10
DAYS_AT_ONCE = 2              # the next day is loading while one is being tested
WAIT_S = 15                   # an answer to ?since= comes at the latest after this time
LIGHT = ("state", "open", "at", "progress", "summary", "ignored")            # fields that change without a new or closed trade


class AlgoTests:
    def __init__(self, replay: ReplayService | None, last_expiry, days=None, key=None, max_days: int = MAX_DAYS, at_once: int = DAYS_AT_ONCE):
        """days, key: where the days come from (AlgoDays and ReplayService.key by default: Nubra). The TrueData page has its own."""
        self.replay, self.days = replay, days or AlgoDays(replay, last_expiry)
        self.key, self.max_days, self.at_once = key or replay.key, max_days, at_once
        self.runs: OrderedDict[str, dict] = OrderedDict()
        self.tasks: dict[str, asyncio.Task] = {}
        self.news: dict[str, asyncio.Event] = {}                    # run -> set when something changed

    def start(self, symbol: str, dates: list[str], algo: str, settings: dict) -> dict:
        if algo not in ALGOS:
            raise HTTPException(400, "unknown algo")
        if not dates or len(dates) > self.max_days or not all(isinstance(d, str) for d in dates):
            raise HTTPException(400, f"choose 1 to {self.max_days} dates")
        keys = [self.key(symbol, d, "current", "10") for d in sorted(set(dates))]        # checks every date
        try:
            cfg = ALGOS[algo].clean(settings)
        except ValueError as e:
            raise HTTPException(400, str(e))
        for rid in list(self.tasks):                             # one run at a time: the newest one counts
            self.stop(rid)
        rid = f"{int(time.time() * 1000):x}"
        run = self.runs[rid] = {"id": rid, "symbol": keys[0][0], "algo": algo, "name": ALGOS[algo].NAME, "settings": cfg, "state": "running", "v": 1,
                                "total": ALGOS[algo].summary([]), "days": [{"date": k[1], "state": "waiting", "v": 1, "light": 1} for k in keys]}
        self.news[rid] = asyncio.Event()
        while len(self.runs) > KEEP_RUNS:
            self.news.pop(self.runs.popitem(last=False)[0], None)
        task = self.tasks[rid] = asyncio.create_task(self._run(run, keys), name=f"algo-{rid}")
        task.add_done_callback(lambda _: self.tasks.pop(rid, None))
        return self.view(run)

    def stop(self, rid: str) -> None:
        if rid in self.tasks:
            self.tasks.pop(rid).cancel()
            run = self.runs[rid]
            for day in run["days"]:                              # an open trade stays as it was last seen
                if day["state"] not in ("done", "error"):
                    self._set(run, day, state="stopped")
            self._set(run, None, state="stopped")

    # ------------------------------------------------------------------------------------- news
    def _set(self, run: dict, day: dict | None, **new) -> None:
        """Changes a day (or the run) and tells the pages that wait."""
        if run["state"] != "running":                            # stopped: what still comes in is not shown
            return
        run["v"] += 1
        if day is None:
            run.update(new)
        else:
            heavy = any(k not in LIGHT and day.get(k) != v for k, v in new.items())
            day.update(new, light=run["v"], **({"v": run["v"]} if heavy else {}))
        self.news[run["id"]].set()

    @staticmethod
    def view(run: dict, since: int = 0) -> dict:
        days = [d if d["v"] > since else {"date": d["date"], **{k: d[k] for k in LIGHT if k in d}} for d in run["days"] if d["light"] > since]
        return {**{k: v for k, v in run.items() if k != "days"}, "days": days}

    async def wait(self, run: dict, since: int) -> dict:
        """What changed after version `since`, as soon as there is something."""
        end = time.monotonic() + WAIT_S
        while run["v"] <= since and run["state"] == "running" and (left := end - time.monotonic()) > 0:
            news = self.news[run["id"]]
            if news.is_set():                                    # old news: everybody waits for the next
                news = self.news[run["id"]] = asyncio.Event()
            try:
                await asyncio.wait_for(news.wait(), left)
            except TimeoutError:
                break
        return self.view(run, since)

    # ------------------------------------------------------------------------------------- running
    async def _run(self, run: dict, keys: list[tuple]) -> None:
        if run["algo"] == "sr_strategy" and run["settings"].get("keep_next_day"):
            carry = None
            for day, key in zip(run["days"], keys):
                carry = await self._day(run, day, key, carry)
            self._set(run, None, state="done")
            return
        gate = asyncio.Semaphore(self.at_once)

        async def one(day: dict, key: tuple) -> None:
            async with gate:
                await self._day(run, day, key)
        async with asyncio.TaskGroup() as g:
            for day, key in zip(run["days"], keys):
                g.create_task(one(day, key))
        self._set(run, None, state="done")

    async def _day(self, run: dict, day: dict, key: tuple, carry: dict | None = None) -> dict | None:
        algo, job = ALGOS[run["algo"]], None
        keep_trade = run["algo"] == "sr_strategy" and run["settings"].get("keep_next_day", False)
        try:
            self._set(run, day, state="loading")
            pieces = self.days.stream(key, run["settings"]["rise"], lambda n, of: self._set(run, day, progress=[n, of]), run["settings"]["across"],
                                      run["settings"]["trend_minutes"] if run["settings"]["use_trend"] or run["settings"]["use_chain"] or run["settings"]["use_game"] or "both" in run["settings"]["checks"] else 0,
                                      run["settings"]["shift_minutes"] if run["settings"]["oi_shift"] != "off" else 0,
                                      run["settings"]["stable_minutes"] if "both" in run["settings"]["checks"] and run["settings"]["or_stable"] else 0)
            async with aclosing(pieces):
                async for d, prices, levels, live in pieces:
                    if job is None:
                        job = algo.Run(d.start, run["settings"], d.last_expiry["close"], SR_STEP_S, d.index,
                                       Desk(d, run["settings"]["option_min"], run["settings"]["option_max"])
                                       if getattr(d, "quotes", None) and getattr(algo, "USE_OPTIONS", True) else None)
                        if getattr(algo, "ID", None) == "sr_strategy":
                            strikes = sorted({float(x) for x in getattr(d, "strikes", ()) if float(x) > 0})
                            steps = [b - a for a, b in zip(strikes, strikes[1:]) if b > a]
                            job.strike_step = min(steps, default=0.0)
                            if carry is not None:
                                job.trade = carry
                        if "delta" in run["settings"]["checks"] and hasattr(self.days, "closing_box"):
                            job.close_box = await self.days.closing_box(key)
                        if run["settings"]["box_target"] and hasattr(self.days, "prev_closes") and getattr(d, "quotes", None):
                            from .delta_boxes import MinuteBoxes
                            prev = await self.days.prev_closes(key)
                            job.boxes = MinuteBoxes(d, prev) if prev else None
                        self._set(run, day, state="testing", expiry=d.expiry.isoformat(), complete=d.complete, last_expiry=d.last_expiry,
                                  minute_prices=getattr(d, "minute_prices", False))
                    if live:                                     # one second: no thread needed
                        job.feed(prices, levels)
                    else:
                        await asyncio.to_thread(job.feed, prices, levels)
                    self._show(run, day, job, "live" if live else "testing", d.ignored)
            if job is None:
                raise RuntimeError("no data for this day")
            if keep_trade:
                job.finish(keep_open=True)
            else:
                job.finish()
            self._show(run, day, job, "done", d.ignored)
            return job.trade if keep_trade else None
        except asyncio.CancelledError:
            raise
        except Exception as e:                                   # the other days still count
            log.warning("algo %s %s: %s", run["algo"], key, e)
            self._set(run, day, state="error", error=str(getattr(e, "detail", e))[:200], open=None)
            self._sum(run)
            return carry

    def _show(self, run: dict, day: dict, job, state: str, ignored: int) -> None:
        self._set(run, day, state=state, ignored=ignored, **job.view())
        self._sum(run)

    @staticmethod
    def _sum(run: dict) -> None:
        run["total"] = ALGOS[run["algo"]].summary([t for d in run["days"] if d["state"] != "error" for t in d.get("trades", [])])


def make_router(svc: AlgoTests, prefix: str = "/api/algo") -> APIRouter:
    r = APIRouter(prefix=prefix)

    @r.get("/list")
    async def algos():
        return [{"id": a.ID, "name": a.NAME, "about": a.ABOUT} for a in ALGOS.values()]

    @r.post("/run")
    async def run(body: dict = Body(...)):
        dates = body.get("dates")
        return svc.start(str(body.get("symbol") or "NIFTY"), dates if isinstance(dates, list) else [], str(body.get("algo") or ""),
                         body.get("settings") if isinstance(body.get("settings"), dict) else {})

    @r.get("/run/{rid}")
    async def status(rid: str, since: int = Query(0, ge=0)):
        """since = 0: everything now. Otherwise only what changed after that version, as soon as something did."""
        if rid not in svc.runs:
            raise HTTPException(404, "this test is no longer available, start it again")
        run = svc.runs[rid]
        return await svc.wait(run, since) if since else svc.view(run)

    @r.post("/run/{rid}/stop")
    async def stop(rid: str):
        svc.stop(rid)
        return {"ok": True}

    return r
