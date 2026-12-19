"""Support / resistance events (docs/SR_SPEC.md section 3): what the events drawer lists. Pure logic: no I/O.

An event is the level's STATE together with where the level came from (ORIGIN):

    state    SHIFT (has just moved) | STRONG (no other strike >= threshold) | WTT (one above) | WTB (one below)
    origin   None (has not moved) | BOTTOM (moved up, from a lower strike) | TOP (moved down, from a higher strike)

Right after a move the previous strike is still at 99 % and looks like WTB / WTT, although it is only fading. So the previous
strike is ignored until its % has RISEN by `rise` points from its lowest value since the move. Every other strike counts at once.

`rise` is chosen on the page, per browser. All allowed values are followed side by side and a row names the values it
belongs to (`rises`, None = all), so changing it needs no new calculation and no request.
"""
from __future__ import annotations

from dataclasses import dataclass, field

RISES = tuple(range(1, 21))
MARGIN = 2.0          # points: a WTT / WTB ends this far below the threshold, and a rival strike must lead by this much
SHIFT_HOLD_MS = 30_000   # a level must stay this long at the new strike; the row keeps the time at which it moved
METRICS = ("oi", "volume", "either")


def _value(pct: tuple[float, float], metric: str) -> float:
    return pct[0] if metric == "oi" else pct[1] if metric == "volume" else max(pct)


def direction(side: str, state: str, origin: str | None) -> int:
    """+1 bullish, -1 bearish: the same as the signals in web/src/lib/srEvents.ts."""
    if state in ("WTT", "WTB"):
        return 1 if state == "WTT" else -1
    if origin:
        return 1 if origin == "BOTTOM" else -1
    return 1 if side == "S" else -1


def state_for(snapshot: dict, rise: int) -> dict | None:
    """One side's event in a snapshot, for the chosen rise."""
    return next((e for e in snapshot.get("events") or () if e["rises"] is None or rise in e["rises"]), None)


@dataclass
class _Track:
    """One side, for one value of `rise`."""
    rise: float
    low: dict = field(default_factory=dict)        # metric -> lowest % of the previous strike since the move
    back: set = field(default_factory=set)         # metrics on which the previous strike is growing again: it counts
    state: str = "STRONG"
    shown: tuple | None = None                     # (state, challenger) of the last row
    pending: tuple | None = None                   # ((state, challenger), since)


class EventSide:
    """Turns the evaluations of one side into rows. `lean` and `join` are sr_engine._lean_one and
    join_both bound to the settings."""

    def __init__(self, side: str, threshold: float, hold_ms: float, lean, join, rises=RISES):
        self.side, self.threshold, self.hold_ms, self.lean, self.join = side, threshold, hold_ms, lean, join
        self.level: float | None = None
        self.prev: float | None = None
        self.origin: str | None = None
        self.moving: tuple | None = None            # (new strike, since, metrics, % of the old strike then): not listed yet
        self.tracks = [_Track(r) for r in rises]

    def take_over(self, other: "EventSide") -> None:
        """Continue from where `other` (the rebuilt history) ended."""
        self.level, self.prev, self.origin = other.level, other.prev, other.origin
        self.moving = other.moving
        self.tracks = [_Track(t.rise, dict(t.low), set(t.back), t.state, t.shown, t.pending) for t in other.tracks]

    def step(self, ts: int, level: float, metric: str, pcts: dict, new_day: bool = False) -> list[dict]:
        """new_day: first values of a session, the level, its state and its WTT / WTB strike are taken at once. pcts: strike -> (OI %, volume %) of the scanned strikes; metric: what the level was picked by."""
        metrics = ("oi", "volume") if metric == "oi+vol" else (metric,)
        listed: list[dict] = []
        if self.level is not None and level != self.level and new_day:
            self.moving = (level, ts, metrics, pcts.get(self.level))
            listed = self._moved(pcts)
        elif self.level is not None and level != self.level:
            if self.moving is None or self.moving[0] != level:
                self.moving = (level, ts, metrics, pcts.get(self.level))
            return self._moved(pcts) if ts - self.moving[1] >= min(SHIFT_HOLD_MS, 3 * self.hold_ms) else []
        self.moving = None
        first, self.level = self.level is None or new_day, level
        old = pcts.get(self.prev) if self.prev is not None else None
        others = {k: v for k, v in pcts.items() if k != self.prev}
        seen: dict[tuple, dict] = {}                # the 20 tracks need only a few different calculations
        rows: dict[tuple, tuple[dict, list]] = {}
        for t in self.tracks:
            if old is not None:
                self._follow_previous(t, old)
            use = tuple(m in t.back for m in metrics)
            k = (use, t.state if t.state in ("WTT", "WTB") else "STRONG")
            if k not in seen:
                found = [self.lean(pcts if u else others, level, m, k[1]) for m, u in zip(metrics, use)]
                seen[k] = self.join(*found, self.side) if len(found) == 2 else found[0]
            li = seen[k]
            state = li["lean"]
            if state == "STRONG" and t.state == "SHIFT" and old is not None \
                    and any(_value(old, m) >= self.threshold for m in metrics):
                state = "SHIFT"                     # the previous strike is still fading: nothing new yet
            up, dn = (li["up_strike"], li["up_pct"]), (li["down_strike"], li["down_pct"])
            strike, pct = up if state == "WTT" else dn if state == "WTB" else max(up, dn, key=lambda x: x[1])
            key = (state, strike if state in ("WTT", "WTB") else None)
            if state == "SHIFT" or key == t.shown or (not first and self._holds(t, state, li["metric"], pcts, metrics, use)):
                t.pending = None
                continue
            if not first:                           # a change must last, or a % around the threshold fills the list
                if t.pending is None or t.pending[0] != key:
                    t.pending = (key, ts)
                if ts - t.pending[1] < self.hold_ms:
                    continue
            t.state, t.shown, t.pending = state, key, None
            rows.setdefault(key, (self._row(ts, state, li["metric"], strike, pct), []))[1].append(t.rise)
        return listed + self._out(rows.values())

    def now(self, level: float, metric: str, pcts: dict) -> list[dict]:
        """The state as of the last step() with today's %, for the cards: one entry per different state, like the rows.
        A move that is not listed yet is shown as a shift with `moving`."""
        metrics = ("oi", "volume") if metric == "oi+vol" else (metric,)
        moving = level != self.level
        prev = self.level if moving else self.prev
        origin = self.origin if not moving else "BOTTOM" if level > self.level else "TOP"
        best = lambda k: max((_value(pcts[k], m), m) for m in metrics)
        # a previous strike that is still high but fading is not "the closest strike"
        free = [k for k in pcts if k != level and (k != prev or best(k)[0] < self.threshold)]
        closest = max(free, key=lambda k: best(k)[0], default=None)
        groups: dict[tuple, list] = {}
        for t in self.tracks:
            groups.setdefault(("SHIFT", None) if moving else t.shown, []).append(t.rise)
        out = []
        for (state, strike), who in groups.items():
            k = strike if state in ("WTT", "WTB") else closest
            pct, m = best(k) if k in pcts else (None, metrics[0])
            if k in pcts and state in ("WTT", "WTB"):       # OI first, like the rows; not the larger of an OI and a volume %
                pct, m = next(((v, x) for x in metrics if (v := _value(pcts[k], x)) >= self.threshold), (pct, m))
            out.append({"state": state, "origin": origin, "prev": prev, "challenger": k, "pct": None if pct is None else round(pct, 1),
                        "metric": m, "moving": moving, "rises": None if len(who) == len(self.tracks) else who})
        return out

    def _holds(self, t: _Track, state: str, metric: str, pcts: dict, metrics: tuple, use: tuple) -> bool:
        """The WTT / WTB strike shown is still good enough: it has not clearly faded and no other strike clearly leads it.
        OI is compared with OI and volume with volume only. `metric`: the column that decided the new state."""
        strike = t.shown[1] if t.shown else None
        if t.state not in ("WTT", "WTB") or strike not in pcts:
            return False

        def top(m: str, u: bool, way: str) -> float:         # the highest % of one column above (WTT) or below (WTB) the level
            return max((_value(pcts[k], m) for k in pcts if k != self.level and (k > self.level) == (way == "WTT") and (u or k != self.prev)), default=0.0)
        if len(metrics) == 2 and t.state == ("WTB" if self.side == "S" else "WTT"):              # needs OI and volume (join_both)
            if any(top(m, u, t.state) < self.threshold - MARGIN for m, u in zip(metrics, use)):
                return False
        for m, u in zip(metrics, use):
            now = _value(pcts[strike], m) if u or strike != self.prev else 0.0
            if now >= self.threshold - MARGIN and (state == "STRONG" or (state == t.state or m == metric) and top(m, u, state) < now + MARGIN):
                return True
        return False

    def _moved(self, pcts: dict) -> list[dict]:
        level, ts, metrics, then = self.moving
        self.moving = None
        self.origin = "BOTTOM" if level > self.level else "TOP"
        self.prev, self.level = self.level, level
        old = pcts.get(self.prev)
        for t in self.tracks:
            t.low = {m: _value(old, m) for m in METRICS} if old is not None else {}
            t.back, t.state, t.shown, t.pending = set(), "SHIFT", ("SHIFT", None), None
        m = metrics[0] if then is None else max(metrics, key=lambda x: _value(then, x))
        return [{**self._row(ts, "SHIFT", m, self.prev, None if then is None else _value(then, m)), "rises": None}]

    def _follow_previous(self, t: _Track, old: tuple[float, float]) -> None:
        for m in METRICS:
            v = _value(old, m)
            if v < self.threshold - MARGIN and m in t.back:
                t.back.discard(m)
                t.low[m] = v
            t.low[m] = min(v, t.low.get(m, v))
            if v >= self.threshold and v - t.low[m] >= t.rise:
                t.back.add(m)

    def _row(self, ts: int, state: str, metric: str, challenger: float | None, pct: float | None) -> dict:
        return {"ts": int(ts), "side": self.side, "strike": self.level, "state": state, "origin": self.origin, "prev": self.prev,
                "challenger": challenger, "pct": None if challenger is None or pct is None else round(pct, 1), "metric": metric}

    def _out(self, rows) -> list[dict]:
        return [{**r, "rises": None if len(who) == len(self.tracks) else who} for r, who in rows]
