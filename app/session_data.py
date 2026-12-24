"""Shared session data and support / resistance levels for historical replay.

Contains the session data shape and historical levels used by the replay providers.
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

from .session_quotes import Quotes
from .orderflow.backfill import _at
from .orderflow.models import OptType
from .orderflow.normalize.nubra import PAISE
from .price_check import JUMP, LEARN, PriceCheck, option_price
from .replay import MAX_OPTIONS, SR_STEP_S, ReplayService
from .sr_engine import SREngine, window
from .sr_events import SHIFT_HOLD_MS

log = logging.getLogger("session.data")
SHIFT_GAPS = 0.1              # OI has shifted when its average strike moved by more than this part of a strike gap
OI_NEAR = 3                   # OI shift: the strikes compared, on each side of the price (at or below it, and above it)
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
    "change" is the same for the OI that was added since the open. Both moments use the same strikes: the OI_NEAR strikes at or
    below the price and the OI_NEAR above it (the same for CE and PE); a moving price alone is no shift."""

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
            have = sorted(k for k in oi if k in then)
            ks = [k for k in have if k <= price][-OI_NEAR:] + [k for k in have if k > price][:OI_NEAR]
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
        self.engine = SREngine(day.symbol, day.expiry.isoformat(), "spot", "REPLAY", cfg, rises=(rise,))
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



