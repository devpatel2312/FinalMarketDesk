"""A session for the algo, piece by piece: the price of every second and the support / resistance every SR_STEP_S seconds.

Only what an algo needs is loaded (the underlying's price, OI and volume of the options) and nothing of the order-flow chart.
Where a day comes from, the first that has it:
  memory    tested before since the app started
  disk      loaded before, here or by the historical view
  Nubra     in PIECES parts of the session; each part is handed on as soon as it is there, the next one is loading meanwhile
  live      the running session goes on with the app's own live prices and option chain, second by second (no history requests)
An index price that jumps while the options stand still is left out (app/price_check.py): NaN for the algo, not for the levels.
The levels are those of the historical view (the same engine and strikes; they begin with the open, nothing is taken over from the
day before), unless the algo looks further past
the price than one strike (`across`).
"""
from __future__ import annotations

import asyncio
import gzip
import logging
import pickle
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from datetime import date
from types import SimpleNamespace
from typing import AsyncIterator, Callable

import numpy as np

from .algo_options import Quotes
from .orderflow.backfill import _at
from .orderflow.models import OptType
from .orderflow.normalize.nubra import PAISE
from .price_check import JUMP, LEARN, PriceCheck, option_price
from .replay import MAX_OPTIONS, SR_STEP_S, ReplayService
from .sr_engine import SREngine, window
from .sr_events import SHIFT_HOLD_MS

log = logging.getLogger("algo.days")
SHIFT_GAPS = 0.1              # OI has shifted when its average strike moved by more than this part of a strike gap
FIELDS = ["cumulative_oi", "cumulative_volume"]
FIELDS_OF = ("oi", "volume")  # the same two, as the levels call them
QUOTES = ["l1bid", "l1ask"]
CHECK_STRIKES = 5             # strikes around the price of a piece that check it
VERSION = 3
TREND_POINTS = 1.0            # a WTT / WTB % that moved no more than this is stable (the same as the arrows of the chain)
PIECES = 3                    # parts of a session that is loaded from Nubra
PER_REQUEST = 10              # options per request: less data than one request of the historical view
PARALLEL = 3                  # requests at the same time (all of them count for the 60 per minute)
SLICE = 360                   # steps handed on together when nothing has to be loaded: one hour
KEEP = 40                     # finished days in memory


@dataclass
class Day:
    symbol: str
    date: date
    start: int                                   # ms
    close: int                                   # end of the session, also when it still runs
    expiry: date
    n: int | None                                # strikes each side of the price (None = all)
    strikes: np.ndarray                          # every loaded strike, ascending
    legs: list[tuple[float, bool]]               # (strike, is call)
    price: np.ndarray                            # per second, NaN before the first one
    oi: np.ndarray                               # [leg, step]
    volume: np.ndarray
    complete: bool
    index: bool = False                          # its price is calculated by the exchange, not traded
    options: np.ndarray | None = None            # per second: the index price according to the options (NaN = unknown)
    ignored: int = 0                             # seconds left out because the index price was wrong
    future: str | None = None                    # MCX: the future behind the price
    last_expiry: dict = field(default_factory=dict)
    lot: int = 1
    quotes: Quotes | None = None                 # bid and ask of every leg, per second
    minute_prices: bool = False                  # TrueData: no ticks that day, the price comes from 1-minute bars


def _cuts(seconds: int) -> list[int]:
    """The steps at which the pieces of a session begin, and its end."""
    total = -(-seconds // SR_STEP_S)
    return [round(total * k / PIECES) for k in range(PIECES + 1)]


def _jumps(price: np.ndarray) -> bool:
    with np.errstate(invalid="ignore"):
        return bool((np.abs(np.diff(price[LEARN:])) > JUMP * price[LEARN + 1:]).any())


def _around(strikes: np.ndarray, price: np.ndarray) -> list[float]:
    """The CHECK_STRIKES strikes nearest to the middle price of a piece."""
    p = price[np.isfinite(price)]
    return strikes[np.argsort(np.abs(strikes - np.median(p)), kind="stable")[:CHECK_STRIKES]].tolist() if p.size and strikes.size else []


class OIShift:
    """Where the OI moves: its average strike (each strike weighted with its OI) now against `minutes` ago, for CE and PE.
    "change" is the same for the OI that was added since the open. Both moments use the same strikes, those in which the
    resistance (CE) and the support (PE) are looked for now; a moving price alone is no shift."""

    def __init__(self, minutes: int, cfg, gap: float):
        self.minutes, self.cfg, self.gap = minutes, cfg, gap
        self.past: deque = deque()                                      # (ts, CE {strike: OI}, PE {strike: OI})
        self.first: tuple[dict, dict] = ({}, {})                        # OI at the open

    def at(self, ts: int, price: float, calls: dict, puts: dict) -> tuple:
        """((CE, PE) by OI, (CE, PE) by OI change): +1 to higher strikes, -1 to lower ones, 0 stable or not known."""
        now = tuple({k: v[0] for k, v in side.items() if v[0] > 0} for side in (calls, puts))
        for first, side in zip(self.first, now):
            for k, oi in side.items():
                first.setdefault(k, oi)
        self.past.append((ts, *now))
        while len(self.past) > 1 and self.past[1][0] <= ts - self.minutes * 60_000:
            self.past.popleft()
        out = ([], [])
        for i, name in enumerate("RS"):
            then, oi, first = self.past[0][i + 1], now[i], self.first[i]
            ks = window([k for k in oi if k in then], price, name, self.cfg.depth, self.cfg.across)
            out[0].append(self._moved(ks, then, oi))
            out[1].append(self._moved(ks, *({k: max(0.0, x[k] - first[k]) for k in ks} for x in (then, oi))))
        return tuple(out[0]), tuple(out[1])

    def _moved(self, ks: list, then: dict, now: dict) -> int:
        a, b = sum(then[k] for k in ks), sum(now[k] for k in ks)
        if a <= 0 or b <= 0:
            return 0
        move = sum(k * now[k] for k in ks) / b - sum(k * then[k] for k in ks) / a
        return 0 if abs(move) <= SHIFT_GAPS * self.gap else 1 if move > 0 else -1


class Levels:
    """Support / resistance step by step, for one value of `rise`. With `trend` (minutes) a WTT / WTB also says whether the %
    of its strike is rising, flat or falling compared with that long ago (with the open, when that is later), and each side says
    the same of the strongest strike above its level ("up") and below it ("down"): who is trying to take over? With `shift`
    (minutes) the levels also say where the OI has moved since then (OIShift). With `hold` (minutes) the event also has "steady":
    the same three directions (trend, up, down) over that longer time, None until the level has been there for all of it."""

    def __init__(self, cfg, day: Day, rise: int, trend: int = 0, shift: int = 0, hold: int = 0):
        self.hold, self.long = hold if trend else 0, {c: deque() for c in "SR"}
        self.shift = OIShift(shift, cfg, float(np.diff(day.strikes).min()) if day.strikes.size > 1 else 0.0) if shift else None
        self.trend, self.past = trend, {c: deque() for c in "SR"}       # side -> (ts, {strike: (OI, volume)}, the highest of both)
        self.win: dict[str, list] = {"S": [], "R": []}                  # the strikes in which the level is looked for now
        self.taken: dict[str, list] = {"S": [], "R": []}                # (level, since when): the present one last, the one before it first
        self.day, self.today = day, day.date.isoformat()
        self.engine = SREngine(day.symbol, day.expiry.isoformat(), "spot", "ALGO", cfg, rises=(rise,))
        self.engine.set_step(day.strikes.tolist())
        self.seen: dict[tuple, dict] = {}                               # equal levels are one object: thousands of steps stay small

    def at(self, ts: int, price: float, calls: dict, puts: dict) -> dict:
        self.engine.evaluate(calls, puts, price, ts, self.today)
        self.engine.changes()                                           # the events list is not shown here
        if self.trend:
            for c, vals in (("S", puts), ("R", calls)):
                self._remember(c, ts, price, vals)
        return self._one(*(self._side(c, ts) for c in "SR"),
                         self.shift.at(ts, price, calls, puts) if self.shift else None)

    def _remember(self, side: str, ts: int, price: float, vals: dict) -> None:
        win = window(vals, price, side, self.engine.cfg.depth, self.engine.cfg.across)
        self.win[side], past = win, self.past[side]
        past.append((ts, vals, tuple(max((vals[k][i] for k in win), default=0) for i in (0, 1))))
        for kept, minutes in ((past, self.trend), (self.long[side], self.hold)):
            if kept is not past and minutes:
                kept.append(past[-1])
            while len(kept) > 1 and kept[1][0] <= ts - minutes * 60_000:
                kept.popleft()

    def _since(self, side: str, strike: float, ts: int) -> int:
        """When the side's level moved to this strike (a move that did not last is forgotten); 0 = it has not moved."""
        taken = self.taken[side]
        if not taken:
            taken.append((strike, 0))
        elif taken[-1][0] != strike:
            if len(taken) > 1 and taken[0][0] == strike and ts - taken[-1][1] < SHIFT_HOLD_MS:
                taken.pop()
            else:
                self.taken[side] = [taken[-1], (strike, ts)]
        return self.taken[side][-1][1]

    def _rivals(self, side: str, level: float, since: int, past: deque) -> tuple:
        """Where the % of the strongest strike above and below the level goes: "rising", "flat", "falling", None = no strike there.
        Compared from the moment the level moved, when that is later: before it the old level was at 100 % by itself. OI and volume
        each have their own strongest strike, as far as the level was picked by them; one that rises is enough."""
        metric = self.engine._lean_metric(self.engine.sides[side])
        then, (_, vals, _) = next((x for x in past if x[0] >= since), past[-1]), past[-1]
        out = []
        for ks in ([k for k in self.win[side] if k > level], [k for k in self.win[side] if k < level]):
            ways = {self._direction((then, past[-1]), max(ks, key=lambda k: (vals[k][i], -abs(k - level))), m) if ks else None
                    for i, m in enumerate(FIELDS_OF) if metric in (m, "oi+vol", "either")}
            out.append(next((w for w in ("rising", "falling", "flat") if w in ways), None))
        return tuple(out)

    @staticmethod
    def _direction(past, strike: float, metric: str) -> str | None:
        """The % of one strike (of the highest OI or volume, never mixed) now against the oldest remembered one."""
        i, pct = int(metric == "volume"), []
        for _, vals, top in (past[0], past[-1]):
            if strike not in vals or not top[i]:
                return None
            pct.append(vals[strike][i] / top[i] * 100)
        return "rising" if pct[1] - pct[0] > TREND_POINTS else "falling" if pct[0] - pct[1] > TREND_POINTS else "flat"

    def _side(self, side: str, ts: int) -> tuple | None:
        snap, past = self.engine.sides[side].snapshot, self.past[side]
        if not snap:
            return None
        e = snap["events"][0]                                           # one value of `rise`: one event
        weak = e["challenger"] if e["state"] in ("WTT", "WTB") else None
        since = self._since(side, snap["strike"], ts)
        ways = lambda p: (self._direction(p, weak, e["metric"]) if weak is not None else None, *self._rivals(side, snap["strike"], since, p))
        long, whole = self.long[side], ts - self.hold * 60_000
        steady = ways(long) if self.hold and long and long[0][0] <= whole and since <= whole else None
        return (snap["strike"], e["state"], e["origin"], weak, e["moving"], *(ways(past) if past else (None,) * 3), steady, e["pct"] if weak is not None else None)

    def _one(self, s: tuple | None, r: tuple | None, shift: tuple | None) -> dict:
        if (s, r, shift) not in self.seen:
            full = lambda x: x and {"strike": x[0], "events": [dict(zip(("state", "origin", "challenger", "moving", "trend", "up", "down", "steady", "pct"), x[1:]), rises=None)]}
            self.seen[s, r, shift] = {"support": full(s), "resistance": full(r), "oi_shift": shift and dict(zip(("oi", "change"), shift))}
        return self.seen[s, r, shift]

    def steps(self, a: int, b: int) -> list[dict | None]:
        """Steps a .. b-1 of the stored day; None while there is no price."""
        d, out = self.day, []
        for i in range(a, b):
            p = float(d.price[i * SR_STEP_S])
            if p != p:
                out.append(None)
                continue
            lo, hi = ReplayService._near(d.strikes, p, d.n)
            calls, puts = {}, {}
            for (k, call), oi, vol in zip(d.legs, d.oi[:, i].tolist(), d.volume[:, i].tolist()):
                if lo <= k <= hi:
                    (calls if call else puts)[k] = (oi, vol)
            out.append(self.at(d.start + i * SR_STEP_S * 1000, p, calls, puts))
        return out


class AlgoDays:
    def __init__(self, replay: ReplayService, last_expiry):
        self.replay, self.last_expiry = replay, last_expiry
        self.dir = replay.dir.parent / "algo_days"
        self.memory: OrderedDict[tuple, tuple] = OrderedDict()          # (key, rise, across, trend, shift, hold) -> (Day, levels, its quotes packed)
        self.gate = asyncio.Semaphore(PARALLEL)

    async def stream(self, key: tuple, rise: int, progress: Callable[[int, int], None], across: int = 1, trend: int = 0,
                     shift: int = 0, hold: int = 0) -> AsyncIterator[tuple[Day, np.ndarray, list, bool]]:
        """Yields (day, prices, levels, live): the next seconds and the levels of the steps that begin in them.
        across: strikes past the price in which support and resistance are looked for (SRConfig.across).
        trend: minutes over which the % of a WTT / WTB is compared, 0 = not (Levels). shift: the same for the OI (OIShift). hold: the longer time for "steady"."""
        kept = (key, rise, across, trend, shift, hold)
        hit = self.memory.get(kept)
        if hit:
            self.memory.move_to_end(kept)
            day = replace(hit[0], quotes=await asyncio.to_thread(Quotes.unpack, hit[2]))
            yield day, day.price, hit[1], False
            return
        day = await asyncio.to_thread(self._stored, key)
        if day is None:
            pieces = self._load(key, progress)
        else:
            day.last_expiry = await self.last_expiry.get(key[0], key[1], day.future)
            pieces = self._slices(day)
        maker, done, made, right, check = None, 0, [], [], PriceCheck()
        try:
            async for day, steps in pieces:                             # `steps`: so far filled
                if maker is None:
                    maker = await asyncio.to_thread(Levels, replace(self.replay.core.sr.cfg, across=across), day, rise, trend, shift, hold)
                new = await asyncio.to_thread(maker.steps, done, steps)
                a, b = done * SR_STEP_S, min(steps * SR_STEP_S, day.price.size)
                done = steps
                made += new
                right.append(day.price[a:b] if day.options is None else check.feed(day.price[a:b], day.options[a:b]))
                day.ignored = check.ignored
                yield day, right[-1], new, False
        finally:
            await pieces.aclose()
        if day.complete:
            self.memory[kept] = (replace(day, price=np.concatenate(right), oi=None, volume=None, options=None, quotes=None), made,
                                 await asyncio.to_thread(day.quotes.pack))
            while len(self.memory) > KEEP:
                self.memory.popitem(last=False)
        elif time.time() * 1000 < day.close:
            async for prices, new in self._follow(day, maker, day.price.size, done, check):
                yield day, prices, new, True

    # ------------------------------------------------------------------------------------- stored
    async def _slices(self, day: Day):
        total = -(-day.price.size // SR_STEP_S)
        for b in range(SLICE, total + SLICE, SLICE):
            yield day, min(b, total)

    def _path(self, key: tuple):
        return self.dir / ("_".join(key).replace("/", "-") + ".pkl.gz")

    def _stored(self, key: tuple) -> Day | None:
        try:
            with gzip.open(self._path(key), "rb") as f:
                version, day = pickle.load(f)                           # written by this app only
            if version == VERSION:
                day.quotes = Quotes.unpack(day.quotes)
                return day
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("saved algo day %s is not readable (%s): loading it again", self._path(key).name, e)
        ds = self.replay.sets.get(key) or self.replay._read(key)        # the historical view has the whole day
        if ds is None or not ds.complete:
            return None
        step, price = slice(None, None, SR_STEP_S), _at(ds.idx_t, ds.idx_p, np.arange(ds.start, ds.end + 1000, 1000))
        strikes = np.array(sorted({o.inst.strike for o in ds.opts}))
        grid = lambda f: np.stack([np.nan_to_num(o.grid[f][step]) for o in ds.opts])
        quotes = Quotes(len(ds.opts), price.size)
        for j, o in enumerate(ds.opts):
            for i, f in enumerate(("bid", "ask")):
                quotes.data[i, j] = Quotes.paise(o.grid[f][:price.size])
        return Day(ds.symbol, ds.day, ds.start, ds.end, ds.expiry, ds.n, strikes,
                   [(o.inst.strike, o.inst.opt is OptType.CE) for o in ds.opts],
                   price, grid("oi"), grid("volume"), True, index := self._is_index(ds.symbol),
                   self._checked(ds, price, strikes) if index and _jumps(price) else None, future=ds.fut_symbol,
                   lot=ds.lot, quotes=quotes)

    def _is_index(self, symbol: str) -> bool:
        return symbol in self.replay.core.s.c("india", "indices", default=[])

    @staticmethod
    def _checked(ds, price: np.ndarray, strikes: np.ndarray) -> np.ndarray:
        """The option price of a day of the historical view, from the same strikes as when it is loaded here."""
        mid = {(o.inst.strike, o.inst.opt is OptType.CE): (o.grid["bid"].astype(float) + o.grid["ask"]) / 2 for o in ds.opts}
        out, cuts = [], _cuts(price.size)
        for a, b in zip(cuts, cuts[1:]):
            a, b = a * SR_STEP_S, min(b * SR_STEP_S, price.size)
            ks = np.array([k for k in _around(strikes, price[a:b]) if (k, True) in mid and (k, False) in mid])
            out.append(option_price(ks, *(np.array([mid[k, c][a:b] for k in ks]) for c in (True, False)), price[a:b]))
        return np.concatenate(out)

    def _write(self, key: tuple, day: Day) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self._path(key).with_suffix(".tmp")
            with gzip.open(tmp, "wb", compresslevel=3) as f:
                pickle.dump((VERSION, replace(day, quotes=day.quotes.pack())), f, protocol=pickle.HIGHEST_PROTOCOL)
            tmp.replace(self._path(key))
        except OSError as e:
            log.warning("could not save %s: %s", self._path(key).name, e)

    # ------------------------------------------------------------------------------------- Nubra
    async def _get(self, o: SimpleNamespace, insts: list, a: int, b: int) -> dict:
        """Some options (OI, volume, bid and ask in one request), a .. b: {symbol: series}."""
        out: dict = {}
        async with self.gate:
            async for _, got in o.rt.backfill._options(o.info.exchange, insts, a, b, FIELDS + QUOTES, "1s", PER_REQUEST):
                out.update(got)
        return out

    async def _load(self, key: tuple, progress):
        """The day from Nubra. Yields it after every piece, with the number of steps filled so far."""
        rp = self.replay
        o = await rp._open(key)
        future = o.sym if o.commodity else None
        tasks: list[asyncio.Task] = []
        job = lambda c: tasks.append(asyncio.create_task(c)) or tasks[-1]
        try:
            price_job = job(o.rt.backfill._fetch(o.info.exchange, o.typ, [o.sym], ["close"], o.start, o.end))
            expiry_job = job(self.last_expiry.get(key[0], key[1], future))
            idx_t, idx_p = next(iter((await price_job).values()), {}).get("close", (np.empty(0, np.int64), np.empty(0)))
            if idx_t.size < 2:
                raise RuntimeError(f"Nubra has no second-by-second {o.u} prices for {o.day:%d %b %Y}")
            idx_p = idx_p / PAISE
            complete = o.end >= o.close and time.time() * 1000 > o.close + 300_000
            # a running session: only as far as Nubra's history reaches, the live prices follow
            end = o.end if o.end >= o.close else min(o.end, int(idx_t[-1]) - int(idx_t[-1]) % 1000)
            insts = rp._chosen([i for i in o.options if i.expiry == o.expiry], idx_p, o.n)[:MAX_OPTIONS]
            price = _at(idx_t, idx_p, np.arange(o.start, end + 1000, 1000))
            total = -(-price.size // SR_STEP_S)
            cuts = _cuts(price.size)
            ms = lambda step: o.start + step * SR_STEP_S * 1000
            parts = [insts[k:k + PER_REQUEST] for k in range(0, len(insts), PER_REQUEST)]
            got_parts = 0
            index = self._is_index(o.u)
            check = index and _jumps(price)                            # nothing to check on a day without jumps

            async def piece(k: int) -> dict:
                nonlocal got_parts
                out: dict = {}
                until = end if k == PIECES - 1 else ms(cuts[k + 1])
                for f in asyncio.as_completed([self._get(o, p, ms(cuts[k]), until) for p in parts]):
                    out.update(await f)
                    got_parts += 1
                    progress(got_parts, len(parts) * PIECES)
                if check:
                    out["options"] = self._by_options(insts, out, price[cuts[k] * SR_STEP_S:cuts[k + 1] * SR_STEP_S], ms(cuts[k]))
                return out

            next_job, day = job(piece(0)), None
            for k in range(PIECES):
                got = await next_job
                if k + 1 < PIECES:
                    next_job = job(piece(k + 1))                        # loads while this piece is being tested
                if day is None:
                    insts = [i for i in insts if got.get(i.symbol)]
                    if not insts:
                        raise RuntimeError(f"Nubra has no option history for {o.u} on {o.day:%d %b %Y}")
                    zeros = lambda: np.zeros((len(insts), total))
                    day = Day(o.u, o.day, o.start, o.close, o.expiry, o.n, np.array(sorted({i.strike for i in insts})),
                              [(i.strike, i.opt is OptType.CE) for i in insts], price, zeros(), zeros(), complete, index,
                              np.full(price.size, np.nan) if check else None, future=future, last_expiry=await expiry_job,
                              lot=int(insts[0].lot_size or 1), quotes=Quotes(len(insts), price.size))
                a, b = cuts[k], cuts[k + 1]
                t = o.start + np.arange(a, b) * SR_STEP_S * 1000
                sa, sb = a * SR_STEP_S, min(b * SR_STEP_S, price.size)
                ts = o.start + np.arange(sa, sb) * 1000
                for j, i in enumerate(insts):
                    ser = got.get(i.symbol) or {}
                    for f, grid in zip(FIELDS, (day.oi, day.volume)):
                        v = _at(*ser[f], t) if f in ser else np.full(t.size, np.nan)
                        # no update yet in this piece: the value before it
                        grid[j, a:b] = np.where(np.isfinite(v), v, grid[j, a - 1] if a else 0.0)
                    for f, grid in zip(QUOTES, day.quotes.data):
                        v = _at(*ser[f], ts) if f in ser else np.full(ts.size, np.nan)
                        grid[j, sa:sb] = np.where(np.isfinite(v), Quotes.paise(v / PAISE), grid[j, sa - 1] if sa else -1)
                if check:
                    day.options[a * SR_STEP_S:b * SR_STEP_S] = got["options"]
                yield day, b
            if complete:
                await asyncio.to_thread(self._write, key, day)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    def _by_options(insts: list, got: dict, price: np.ndarray, a: int) -> np.ndarray:
        """The index price according to the options around it, for the seconds of one piece (from a on)."""
        by = {(i.strike, i.opt is OptType.CE): i for i in insts}
        ks = [k for k in _around(np.array(sorted({i.strike for i in insts})), price) if (k, True) in by and (k, False) in by]
        t = a + np.arange(price.size) * 1000

        def mid(i) -> np.ndarray:
            ser = got.get(i.symbol) or {}
            return (_at(*ser["l1bid"], t) + _at(*ser["l1ask"], t)) / 2 / PAISE if all(f in ser for f in QUOTES) else np.full(t.size, np.nan)
        return option_price(np.array(ks), *(np.array([mid(by[k, c]) for k in ks]) for c in (True, False)), price)

    # -------------------------------------------------------------------------------------- live
    def _live_options(self, symbol: str, expiry: str, price: float) -> float:
        """The same from the live option chain (last prices)."""
        ltp = {(i.strike, i.option_type == "CE"): (self.replay.core.live.snapshot(i.instrument_id) or {}).get("ltp")
               for i in self.replay.core.sr._instruments(symbol, expiry)}
        ks = _around(np.array(sorted({k for k, _ in ltp if ltp.get((k, True)) and ltp.get((k, False))})), np.array([price]))
        return float(option_price(np.array(ks), *(np.array([[ltp[k, c]] for k in ks], float) for c in (True, False)), np.array([price]))[0])

    def _live_quotes(self, day: Day, s: int) -> None:
        by = {(i.strike, i.option_type == "CE"): i.instrument_id for i in self.replay.core.sr._instruments(day.symbol, day.expiry.isoformat())}
        get = lambda leg, f: (self.replay.core.live.snapshot(by.get(leg)) or {}).get(f) or np.nan
        new = Quotes.paise([[get(leg, f) for leg in day.legs] for f in ("bid", "ask")])
        old = day.quotes.live[1] if day.quotes.live else day.quotes.data[:, :, -1]
        day.quotes.live = (s, np.where(new > 0, new, old))              # no quote yet: the last one known

    async def _follow(self, day: Day, maker: Levels, seconds: int, steps: int, check: PriceCheck):
        """The running session from the app's live feed, until it closes."""
        core, sym, expiry = self.replay.core, day.symbol, day.expiry.isoformat()
        basis = core.sr.default_basis
        while (now := time.time() * 1000) < day.close:
            core.touched[sym] = time.time()                             # keep its option chain subscribed
            if sym not in core.loaded_symbols:
                await core.load_symbol(sym)
            price, (calls, puts) = core.sr._price(sym, basis), core.sr._vals(sym, expiry)
            s = int(now - day.start) // 1000
            if price and calls and puts and s >= seconds:
                prices = np.full(s - seconds + 1, np.nan)               # seconds without a price are left out
                prices[-1] = price
                levels: list = []
                if s // SR_STEP_S >= steps:
                    levels = [None] * (s // SR_STEP_S - steps) + [maker.at(day.start + s * 1000, float(price), calls, puts)]
                    steps = s // SR_STEP_S + 1
                seconds = s + 1
                if day.index:
                    options = np.full(prices.size, np.nan)
                    options[-1] = self._live_options(sym, expiry, float(price))
                    prices = check.feed(prices, options)
                    day.ignored = check.ignored
                self._live_quotes(day, s)
                yield prices, levels
            await asyncio.sleep(1.02 - time.time() % 1)
