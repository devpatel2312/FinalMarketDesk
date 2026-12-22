"""The option orders of an algo test. SIMULATED: nothing is sent to the broker.

The algo waits for the index (stock, future) at a line and knows the target. This desk only BUYS options: a CE for a BUY, a PE for
a SELL. For each line the algo would trade now it keeps one waiting order:

  choice     every strike is calculated with Black-76 (the app's own pricing): its price when the market is at the line (its own IV,
             from its bid / ask now), and its price at the target as late as the day's close (a trade may be held that long, so the
             time value lost by then counts: low theta wins) at its FAIR IV, the median IV of the SMILE strikes of the same side next
             to it. An option whose IV is below its neighbours' is undervalued and gains that back; a dear one loses it. Half the
             bid / ask spread is paid both times. The strike with the highest return in % is ordered. Only options priced from `option_min`
             to `option_max` (0 = no upper limit) are bought. Each order also shows `theta` (Rs per unit lost by the close, the market standing still) and `value_pct`
             (fair price against the ask, + = undervalued).
  new order  once a minute it is calculated again. The old order is cancelled when the calculated price has moved by more than
             PRICE_MOVED, or when another strike is clearly better (BETTER).
  bought     when the market touches the line and the algo trades: at the option's real ask of that second.
  sold       when the algo's trade ends (target, stop loss, event, day end): at the real bid of that second.
  cancelled  when the events have not allowed the trade for GRACE_S seconds, another trade began, or the trading time is over.
"""
from __future__ import annotations

import zlib
from datetime import datetime

import numpy as np

from .orderflow.pricing.core import black76_price, implied_vol
from .price_check import option_price
from .settings import IST

SMILE = 3                     # strikes on each side whose median IV is an option's fair IV
PRICE_MOVED = 0.10            # part of the order's price
BETTER = 1.15                 # times the return of the ordered strike
CHECK_S = 60                  # a waiting order is calculated again after so many seconds
GRACE_S = 60                  # events that change back within this time cancel nothing
RATE = 0.065
YEAR_MS = 365 * 86_400_000


class Quotes:
    """Best bid and ask of every option for every second, in paise (-1 = none)."""

    def __init__(self, legs: int, seconds: int):
        self.data = np.full((2, legs, seconds), -1, np.int32)
        self.live: tuple[int, np.ndarray] | None = None             # (second, [bid / ask, leg]) of the running session

    @staticmethod
    def paise(rupees) -> np.ndarray:
        x = np.asarray(rupees, float) * 100
        return np.where(np.isfinite(x) & (x > 0), np.rint(np.nan_to_num(x)), -1).astype(np.int32)

    def at(self, s: int) -> np.ndarray:
        """[bid / ask, leg] in Rs, NaN = none."""
        if self.live and s >= self.live[0]:
            q = self.live[1]
        else:
            q = self.data[:, :, min(s, self.data.shape[2] - 1)]
        return np.where(q > 0, q / 100, np.nan)

    def pack(self) -> tuple:
        """Small enough to keep many days: most seconds change nothing."""
        return self.data.shape, zlib.compress(np.diff(self.data, axis=2, prepend=0).astype(np.int32).tobytes(), 1)

    @classmethod
    def unpack(cls, packed: tuple) -> "Quotes":
        q = cls.__new__(cls)
        q.data, q.live = np.cumsum(np.frombuffer(zlib.decompress(packed[1]), np.int32).reshape(packed[0]), axis=2, dtype=np.int32), None
        return q


FOLLOW = 0.0002               # of the price: a line that moves by less is still the same one (NIFTY 5 points)


def same_line(order: dict, line: float | None) -> bool:
    return line is not None and abs(order["line"] - line) <= FOLLOW * line


class Desk:
    def __init__(self, day, least: float, most: float = 0):
        self.quotes, self.start, self.lot, self.least, self.close = day.quotes, day.start, day.lot, least, day.close
        self.most = most                                             # the dearest option bought, 0 = no limit
        end = datetime.fromtimestamp(day.close / 1000, IST)
        self.expires = int(end.replace(year=day.expiry.year, month=day.expiry.month, day=day.expiry.day).timestamp() * 1000)
        self.strike = np.array([k for k, _ in day.legs], float)
        call = np.array([c for _, c in day.legs], bool)
        self.legs = {1: np.flatnonzero(call), -1: np.flatnonzero(~call)}
        at = {(k, c): i for i, (k, c) in enumerate(day.legs)}
        self.pairs = np.array([(at[k, True], at[k, False]) for k in sorted({k for k, _ in day.legs}) if (k, True) in at and (k, False) in at], int).reshape(-1, 2)
        self.orders: list[dict] = []                                # every one of the day, in the order they were placed
        self.waiting: dict[int, dict] = {}                          # way -> order
        self.checked: dict[int, int] = {}                           # way -> second of the last calculation
        self.refused: dict[int, int] = {}                           # way -> since when the algo would not trade any more
        self.held: dict | None = None                               # the order whose option is held now

    # ------------------------------------------------------------------------------------- the calculation
    def returns(self, s: int, price: float, way: int, line: float, goal: float) -> list[dict]:
        """Every option of this side: calculated price at the line and at the target, and the return in %."""
        idx, q = self.legs[way], self.quotes.at(s)
        if not idx.size or not self.pairs.size:
            return []
        mid = (q[0] + q[1]) / 2
        c, p = self.pairs.T
        fwd = float(option_price(self.strike[c], mid[c][:, None], mid[p][:, None], np.array([price]))[0])
        now = self.start + s * 1000
        years = max(self.expires - now, 60_000) / YEAR_MS
        later = max(years - max(self.close - now, 0) / YEAR_MS, 60_000 / YEAR_MS)      # held until the close, at the latest
        if fwd != fwd:
            return []
        k, half, df = self.strike[idx], (q[1] - q[0])[idx] / 2, np.exp(-RATE * years)
        call = way == 1
        iv = implied_vol(mid[idx], fwd, k, years, call, df)
        order = np.argsort(k)
        fair = np.full(k.size, np.nan)
        for j, n in enumerate(order):                                   # the smile of the neighbours
            near = iv[order[max(0, j - SMILE): j + SMILE + 1]]
            near = near[np.isfinite(near)]
            fair[n] = np.median(near) if near.size else iv[n]
        fair = np.where(np.isfinite(fair), fair, iv)
        with np.errstate(invalid="ignore", divide="ignore"):
            buy = black76_price(fwd + line - price, k, years, iv, call, df) + half
            sell = np.maximum(black76_price(fwd + goal - price, k, later, fair, call, df) - half, 0)
            pct = (sell / buy - 1) * 100
            now_px = black76_price(fwd, k, years, iv, call, df)
            theta = now_px - black76_price(fwd, k, later, iv, call, df)
            value = (black76_price(fwd, k, years, fair, call, df) / (mid[idx] + half) - 1) * 100
        return [{"leg": int(i), "strike": float(k[n]), "type": "CE" if call else "PE", "price": round(float(buy[n]), 2),
                 "aim": round(float(sell[n]), 2), "aim_pct": round(float(pct[n]), 1), "theta": round(float(np.nan_to_num(theta[n])), 2),
                 "value_pct": round(float(np.nan_to_num(value[n])), 1)}
                for n, i in enumerate(idx) if np.isfinite(pct[n]) and half[n] >= 0 and buy[n] >= max(self.least, 0.05) and (not self.most or buy[n] <= self.most)]

    # ------------------------------------------------------------------------------------- the orders
    def plan(self, s: int, price: float, wants: dict) -> None:
        """No trade is open. wants: way -> (line, target, why the algo would not trade it now or None)."""
        for way in (1, -1):
            line, goal, no = wants.get(way) or (None, None, "NO LINE")
            o = self.waiting.get(way)
            if o and not same_line(o, line):
                self._cancel(way, s, "NO LINE")
                o = None
            elif o:
                o["line"] = line                                    # the lines of the option chain move a little all the time
            if no:
                if o and s - self.refused.setdefault(way, s) >= GRACE_S:
                    self._cancel(way, s, no)
                continue
            self.refused.pop(way, None)
            if o is None or s - self.checked[way] >= CHECK_S:
                self._order(s, price, way, line, goal)

    def _order(self, s: int, price: float, way: int, line: float, goal: float) -> None:
        self.checked[way] = s
        all_, o = self.returns(s, price, way, line, goal), self.waiting.get(way)
        best = max(all_, key=lambda x: x["aim_pct"], default=None)
        if o:
            same = next((x for x in all_ if x["leg"] == o["leg"]), None)
            if same is None or best["aim_pct"] > max(same["aim_pct"] * BETTER, same["aim_pct"] + 1):
                self._cancel(way, s, "BETTER OPTION" if best else "NO OPTION")
            elif abs(same["price"] / o["price"] - 1) > PRICE_MOVED:
                self._cancel(way, s, "PRICE CHANGED")
            else:
                return
        if best and best["aim_pct"] > 0:
            o = self.waiting[way] = {"id": len(self.orders) + 1, **best, "line": line, "goal": goal, "placed": self.start + s * 1000,
                                     "status": "WAITING", "reason": None, "ended": None, "bought": None, "paid": None, "sold": None, "pct": None, "money": None}
            self.orders.append(o)

    def _cancel(self, way: int, s: int, why: str) -> None:
        o = self.waiting.pop(way, None)
        self.refused.pop(way, None)
        if o:
            o.update(status="CANCELLED", reason=why, ended=self.start + s * 1000)

    def cancel_all(self, s: int, why: str) -> None:
        for way in (1, -1):
            self._cancel(way, s, why)

    def touched(self, s: int, way: int, line: float, why: str) -> None:
        """The line was reached and the algo does not trade."""
        if (o := self.waiting.get(way)) and same_line(o, line):
            self._cancel(way, s, why)

    def buy(self, s: int, price: float, way: int, line: float, goal: float) -> None:
        if (o := self.waiting.get(way)) is None or not same_line(o, line):
            self._cancel(way, s, "NO LINE")
            self._order(s, price, way, line, goal)                  # allowed only now: ordered and bought at once
            o = self.waiting.get(way)
        if o:
            ask = self.quotes.at(s)[1][o["leg"]]
            if ask == ask:
                o.update(status="OPEN", bought=self.start + s * 1000, paid=round(float(ask), 2))
                self.held = self.waiting.pop(way)
            else:
                self._cancel(way, s, "NO OPTION")
        self.cancel_all(s, "OTHER TRADE")

    def bid(self, s: int) -> float | None:
        """The held option's bid now: what it would be sold for."""
        if not self.held:
            return None
        b = self.quotes.at(s)[0][self.held["leg"]]
        return float(b) if b == b else None

    def result(self, s: int) -> dict | None:
        """The held option at second s, sold at the bid."""
        o = self.held
        if not o:
            return None
        bid = self.quotes.at(s)[0][o["leg"]]
        bid = 0.0 if bid != bid else round(float(bid), 2)           # nobody buys it: worth nothing
        return {"id": o["id"], "strike": o["strike"], "type": o["type"], "paid": o["paid"], "sold": bid,
                "pct": round((bid / o["paid"] - 1) * 100, 2), "money": round((bid - o["paid"]) * self.lot, 2)}

    def sell(self, s: int, why: str) -> dict | None:
        r = self.result(s)
        if r:
            self.held.update(status="SOLD", reason=why, ended=self.start + s * 1000, sold=r["sold"], pct=r["pct"], money=r["money"])
            self.held = None
        return r

    def view(self) -> list[dict]:
        return [{k: v for k, v in o.items() if k != "leg"} for o in self.orders]


def summary(trades: list[dict]) -> dict | None:
    """All option trades, one lot each."""
    got = [t["option"] for t in trades if t.get("option")]
    if not got:
        return None
    return {"trades": len(got), "wins": sum(x["pct"] > 0 for x in got), "losses": sum(x["pct"] < 0 for x in got),
            "average_pct": round(sum(x["pct"] for x in got) / len(got), 2), "money": round(sum(x["money"] for x in got), 2)}
