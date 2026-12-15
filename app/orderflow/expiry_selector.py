"""Smart expiry selection (docs/SPEC.md "SMART EXPIRY SELECTION").

    score = w_vol * volume share + w_oi * OI share + w_doi * |dOI| share + w_evt * event_bonus

event_bonus: for every upcoming event that applies to the underlying, the FIRST expiry on or after the
event date gets that event's `bonus` (sum capped at 1). Nearest and current monthly are always
selected; the remaining slots up to max_expiries take the best scores. The user can pin (force in) or
unpin (force out) expiries. On a closed market the stats are the last session's, which is what the
source returns then.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from typing import Awaitable, Callable

from .config import Event, Weights

log = logging.getLogger("orderflow.expiry")
HARD_MAX = 5


@dataclass(frozen=True, slots=True)
class ExpiryStats:
    expiry: date
    volume: float      # today's (or last session's) traded volume, units
    oi: float          # open interest
    doi: float         # |OI change today|


@dataclass(slots=True)
class ExpiryScore:
    expiry: date
    score: float = 0.0
    vol_share: float = 0.0
    oi_share: float = 0.0
    doi_share: float = 0.0
    event_bonus: float = 0.0
    events: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)   # nearest | monthly | pinned | score
    selected: bool = False
    pinned: bool = False
    excluded: bool = False


@dataclass(slots=True)
class Selection:
    underlying: str
    computed_at_ms: int
    selected: list[date]
    scores: list[ExpiryScore]
    nearest: date | None
    monthly: date | None
    choice: str = "smart"                      # current | smart | YYYY-MM-DD (feed_prefs)
    strikes: int | str = "all"                 # strikes above and below ATM with a book, or all
    expiries: list[date] = field(default_factory=list)      # every listed expiry (the dropdown)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["selected"] = [e.isoformat() for e in self.selected]
        d["nearest"] = self.nearest.isoformat() if self.nearest else None
        d["monthly"] = self.monthly.isoformat() if self.monthly else None
        d["expiries"] = [e.isoformat() for e in self.expiries]
        for s in d["scores"]:
            s["expiry"] = s["expiry"].isoformat()
        return d


def _shares(values: dict[date, float]) -> dict[date, float]:
    tot = sum(max(0.0, v) for v in values.values())
    return {k: (max(0.0, v) / tot if tot > 0 else 0.0) for k, v in values.items()}


def score_expiries(stats: dict[date, ExpiryStats], events: list[Event], market: str, underlying: str,
                   weights: Weights, today: date, segment: str | None = None,
                   min_oi_share: float = 0.0) -> dict[date, ExpiryScore]:
    """Score every expiry in `stats`. Events dated before `today`, or not for this market / underlying /
    segment, are ignored. An event's bonus goes to the first expiry on or after its date whose OI share
    is at least `min_oi_share` (so an untraded far expiry cannot win on the event alone)."""
    exps = sorted(stats)
    vol = _shares({e: stats[e].volume for e in exps})
    oi = _shares({e: stats[e].oi for e in exps})
    doi = _shares({e: stats[e].doi for e in exps})
    out = {e: ExpiryScore(e, vol_share=vol[e], oi_share=oi[e], doi_share=doi[e]) for e in exps}
    for ev in events:
        if ev.date < today or not ev.applies_to(market, underlying, segment):
            continue
        covering = next((e for e in exps if e >= ev.date and oi[e] >= min_oi_share), None)
        if covering is not None:
            s = out[covering]
            s.event_bonus = min(1.0, s.event_bonus + ev.bonus)
            s.events.append(f"{ev.date.isoformat()} {ev.name}" + (" (verify)" if ev.verify else ""))
    for s in out.values():
        s.score = (weights.vol * s.vol_share + weights.oi * s.oi_share + weights.doi * s.doi_share
                   + weights.evt * s.event_bonus)
    return out


def select(scores: dict[date, ExpiryScore], nearest: date | None, monthly: date | None, max_expiries: int,
           pinned: set[date] = frozenset(), excluded: set[date] = frozenset(),
           always_include: tuple[str, ...] = ("nearest", "monthly")) -> list[date]:
    """Pick expiries: mandatory (nearest, monthly) + pins first, then best scores up to max_expiries.
    An explicit unpin (excluded) beats the mandatory rule. Never more than HARD_MAX, never duplicates."""
    chosen: list[date] = []

    def add(e: date | None, reason: str) -> None:
        if e is None or e in excluded or e not in scores:
            return
        if reason not in scores[e].reasons:
            scores[e].reasons.append(reason)
        if e not in chosen:
            chosen.append(e)

    if "nearest" in always_include:
        add(nearest, "nearest")
    if "monthly" in always_include:
        add(monthly, "monthly")
    for e in sorted(pinned):
        add(e, "pinned")
    for s in sorted(scores.values(), key=lambda s: (-s.score, s.expiry)):
        if len(chosen) >= max_expiries:
            break
        if s.expiry not in chosen and s.expiry not in excluded:
            add(s.expiry, "score")
    chosen = chosen[:HARD_MAX]
    for e, s in scores.items():
        s.selected, s.pinned, s.excluded = e in chosen, e in pinned, e in excluded
    return sorted(chosen)


class ExpirySelector:
    """Holds pins per underlying and the latest Selection; pure (no I/O)."""

    def __init__(self, weights: Weights, max_expiries: int, events: list[Event],
                 always_include: tuple[str, ...] = ("nearest", "monthly"), event_min_oi_share: float = 0.0):
        self.weights, self.max_expiries, self.events = weights, max_expiries, events
        self.event_min_oi_share = event_min_oi_share
        self.always_include = tuple(always_include)
        self.pins: dict[str, set[date]] = {}
        self.excluded: dict[str, set[date]] = {}
        self.last: dict[str, Selection] = {}

    def compute(self, underlying: str, market: str, stats: dict[date, ExpiryStats], nearest: date | None,
                monthly: date | None, now_ms: int | None = None, segment: str | None = None) -> Selection:
        now_ms = now_ms or int(time.time() * 1000)
        today = datetime.fromtimestamp(now_ms / 1000, timezone.utc).date()
        u = underlying.upper()
        scores = score_expiries(stats, self.events, market, u, self.weights, today, segment, self.event_min_oi_share)
        sel = select(scores, nearest, monthly, self.max_expiries, self.pins.get(u, set()),
                     self.excluded.get(u, set()), self.always_include)
        out = Selection(u, now_ms, sel, sorted(scores.values(), key=lambda s: s.expiry), nearest, monthly)
        self.last[u] = out
        return out

    def fixed(self, underlying: str, expiry: date | None, nearest: date | None, monthly: date | None,
              now_ms: int) -> Selection:
        """Exactly one expiry, no scoring (and therefore no chain request per expiry)."""
        u = underlying.upper()
        out = self.last[u] = Selection(u, now_ms, [expiry] if expiry else [], [], nearest, monthly)
        return out

    def pin(self, underlying: str, expiry: date) -> None:
        u = underlying.upper()
        self.pins.setdefault(u, set()).add(expiry)
        self.excluded.setdefault(u, set()).discard(expiry)

    def unpin(self, underlying: str, expiry: date) -> None:
        """Remove a pin; if the expiry was not pinned, exclude it (even nearest/monthly)."""
        u = underlying.upper()
        if expiry in self.pins.get(u, set()):
            self.pins[u].discard(expiry)
        else:
            self.excluded.setdefault(u, set()).add(expiry)

    def reset(self, underlying: str) -> None:
        u = underlying.upper()
        self.pins.pop(u, None)
        self.excluded.pop(u, None)


class ExpiryService:
    """Recomputes the selection on startup and every `every_s`, and tells the source to watch it.

    `stats_fn(und)` and `bounds_fn(und, now_ms)` -> (nearest, monthly) come from the source; `on_change`
    is awaited with the new Selection whenever the selected set changes (typically source.watch).
    """

    def __init__(self, selector: ExpirySelector, market: str,
                 stats_fn: Callable[[str], Awaitable[dict[date, ExpiryStats]]],
                 bounds_fn: Callable[[str, int], tuple[date | None, date | None]],
                 on_change: Callable[[Selection], Awaitable[None]], every_s: float = 900,
                 segment_fn: Callable[[str], str | None] = lambda u: None,
                 prefs_fn: Callable[[str], dict] = lambda u: {"expiry": "smart", "strikes": "all"},
                 expiries_fn: Callable[[str, int], list[date]] = lambda u, now_ms: []):
        self.prefs_fn, self.expiries_fn = prefs_fn, expiries_fn
        self.selector, self.market, self.segment_fn = selector, market, segment_fn
        self.stats_fn, self.bounds_fn, self.on_change, self.every_s = stats_fn, bounds_fn, on_change, every_s
        self.underlyings: set[str] = set()
        self._task: asyncio.Task | None = None

    async def refresh(self, underlying: str, force_notify: bool = False) -> Selection:
        u = underlying.upper()
        now_ms = int(time.time() * 1000)
        prev = self.selector.last.get(u)
        prefs, listed = self.prefs_fn(u), self.expiries_fn(u, now_ms)
        choice = prefs["expiry"]
        if choice == "smart":                         # the only mode that loads every expiry's chain
            stats = await self.stats_fn(u)
            nearest, monthly = self.bounds_fn(u, now_ms)
            sel = self.selector.compute(u, self.market, stats, nearest, monthly, now_ms, self.segment_fn(u))
        else:
            nearest, monthly = self.bounds_fn(u, now_ms)
            want = next((e for e in listed if e.isoformat() == choice), None)
            choice = choice if want else "current"    # a chosen date that has expired falls back to the nearest
            sel = self.selector.fixed(u, want or nearest, nearest, monthly, now_ms)
        sel.choice, sel.strikes, sel.expiries = choice, prefs["strikes"], listed
        log.info("%s expiries %s (nearest %s, monthly %s)", u, [e.isoformat() for e in sel.selected], nearest, monthly)
        if force_notify or prev is None or prev.selected != sel.selected:
            await self.on_change(sel)
        return sel

    async def add(self, underlying: str) -> Selection:
        sel = await self.refresh(underlying, force_notify=True)
        self.underlyings.add(underlying.upper())    # only once the first selection exists
        return sel

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name=f"expiry-{self.market}")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.every_s)
            for u in sorted(self.underlyings):
                try:
                    await self.refresh(u)
                except Exception as e:  # keep the loop alive; next round retries
                    log.warning("expiry refresh %s failed: %s", u, e)
