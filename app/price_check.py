"""Is a sudden jump of an index real? Nubra's index price sometimes jumps 30 - 50 points (SENSEX) for 10 - 40 seconds while no
option moves. The options give the index price a second time: strike + call - put.

Every second knows only the past. Index and options are normally a steady distance apart (futures premium, rounding). After a
jump that puts the index clearly off that distance, its price is ignored (NaN) until it fits again. A real move takes the
options along and is never ignored for more than the second or two they may need.
"""
from __future__ import annotations

from collections import deque

import numpy as np

JUMP = 0.0003               # of the price, from one second to the next: 25 points of SENSEX, 8 of NIFTY
FITS = 0.00015              # so near to the normal distance is right (12 points of SENSEX), also again after a jump
WINDOW = 600                # the normal distance: median of the last 10 minutes
LEARN = 60                  # seconds needed before anything is judged
FOLLOW_S = 5                # the options may follow a real move this much later
MAX_S = 120                 # a "wrong" price that stays so long is the new truth
STRIKES = 4                 # option price: median over the strikes nearest to the price


def option_price(strikes: np.ndarray, calls: np.ndarray, puts: np.ndarray, price: np.ndarray) -> np.ndarray:
    """The index price according to the options, per second. strikes [k], calls and puts [k, seconds]."""
    if not strikes.size:
        return np.full(price.size, np.nan)
    with np.errstate(invalid="ignore"):
        each = strikes[:, None] + calls - puts
        away = np.where(np.isfinite(each), np.abs(strikes[:, None] - price), np.inf)
    near = np.argsort(away, axis=0, kind="stable")[:STRIKES]
    best = np.where(np.isfinite(np.take_along_axis(away, near, 0)), np.take_along_axis(each, near, 0), np.nan)
    out = np.full(price.size, np.nan)
    ok = np.isfinite(best).any(axis=0)
    out[ok] = np.nanmedian(best[:, ok], axis=0)
    return out


class PriceCheck:
    """Takes the next seconds and gives them back without the prices that are wrong."""

    def __init__(self):
        self.away: deque[float] = deque(maxlen=WINDOW)      # index minus options
        self.normal: float | None = None
        self.last: float | None = None                      # the index a second ago, right or wrong
        self.before = 0.0                                   # how far off it was
        self.wrong_for: int | None = None                   # seconds since the jump, None = the price is right
        self.jump = 0.0                                     # its size
        self.opts: deque[float] = deque(maxlen=3)           # option prices before it
        self.ignored = 0
        self.seen = 0

    def feed(self, prices: np.ndarray, options: np.ndarray) -> np.ndarray:
        out = np.array(prices, float)
        for i, (p, o) in enumerate(zip(prices.tolist(), options.tolist())):
            if p != p:
                continue
            known = o == o and self.normal is not None
            off = abs(p - o - self.normal) if known else None
            if self.wrong_for is not None:
                self.wrong_for += 1
                if self.wrong_for >= MAX_S or (known and (off < FITS * p or (self.wrong_for <= FOLLOW_S and self._followed(o)))):
                    self.wrong_for = None
            elif known and self.last is not None and abs(p - self.last) > JUMP * p and off > FITS * p and off > self.before:
                self.jump = p - self.last
                if not self._followed(o):
                    self.wrong_for = 0
            if self.wrong_for is not None:
                out[i] = np.nan
                self.ignored += 1
            self.last, self.before = p, off if off is not None else 0.0
            if o == o:
                if self.wrong_for is None:
                    self.opts.append(o)
                self.away.append(p - o)
                self.seen += 1
                if self.seen >= LEARN and self.seen % 10 == 0:
                    self.normal = float(np.median(self.away))
        return out

    def _followed(self, option: float) -> bool:
        """The options have made at least half of the jump as well: the move is real."""
        return bool(self.opts) and (option - float(np.median(self.opts))) * (1 if self.jump > 0 else -1) > abs(self.jump) / 2
