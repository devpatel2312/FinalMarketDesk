"""Custom-delta boxes for the order-flow chart.

Custom delta of an option = its price change / the index change, both since the previous close (app/chain.py). 1 counts as
100 %, 0.5 as 50 %. One box (see boxes()): from the PE strike nearest 50 % to the CE strike nearest 50 % (the lower one is
its bottom), within 20 strikes of the price; a single line when they are the same strike. The boxes of a session's close (from CLOSE_AT on) are
kept per symbol and date, and shown the next day as "yesterday's" boxes.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import date, datetime, time
from pathlib import Path

from . import tradingcal
from .settings import IST

log = logging.getLogger("delta_boxes")
MID = 0.5
AROUND = 20                # strikes above and below the price that are looked at
MAX_DELTA = 1.5            # larger values come from a tiny index change since the close: no meaning
CLOSE_AT = time(15, 25)    # boxes from here on are the session's closing boxes


def boxes(chain: dict | None) -> dict | None:
    """One box from a chain (build_chain): {"lo", "hi", "ce", "pe"}. Of the AROUND strikes above and below the price, "ce" is the
    strike whose CE custom delta is nearest 50 %, "pe" the one whose PE custom delta is (by size) nearest 50 %. The box reaches
    from the lower of the two (lo, usually the PE strike) to the higher (hi); the same strike: lo = hi, a single line. One side
    without a usable strike: a line at the other one."""
    rows = (chain or {}).get("rows", [])
    price = (chain or {}).get("spot")
    if price is None or not rows:
        return None
    ks = sorted(r["strike"] for r in rows)
    near_ks = set([k for k in ks if k <= price][-AROUND:]) | set([k for k in ks if k > price][:AROUND])
    got = {}
    for side in ("ce", "pe"):
        pts = [(r["strike"], abs(float((r.get(side) or {})["custom_delta"]))) for r in rows
               if r["strike"] in near_ks and (r.get(side) or {}).get("custom_delta") is not None]
        pts = [p for p in pts if 0 < p[1] <= MAX_DELTA]
        if pts:
            got[side] = min(pts, key=lambda p: (abs(p[1] - MID), abs(p[0] - price)))[0]
    if not got:
        return None
    return {"lo": min(got.values()), "hi": max(got.values()), "ce": got.get("ce"), "pe": got.get("pe")}


def closing(ts_ms: int) -> bool:
    """Is this moment (ms) late enough in its session for the closing boxes?"""
    return datetime.fromtimestamp(ts_ms / 1000, IST).time() >= CLOSE_AT


class Store:
    """{symbol: {date: boxes}} in one small JSON file."""

    def __init__(self, path: Path):
        self.path, self.lock = path, threading.Lock()
        try:
            self.data: dict = json.loads(path.read_text("utf-8"))
            self.data = {u: {d: b for d, b in days.items() if isinstance(b, dict) and "lo" in b} for u, days in self.data.items()}   # older boxes: dropped
        except FileNotFoundError:
            self.data = {}
        except Exception as e:
            log.warning("delta boxes file not readable (%s): starting empty", e)
            self.data = {}

    def put(self, symbol: str, day: date, got: dict) -> None:
        with self.lock:
            if self.data.get(symbol, {}).get(day.isoformat()) == got:
                return
            self.data.setdefault(symbol, {})[day.isoformat()] = got
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.data), "utf-8")
                tmp.replace(self.path)
            except OSError as e:
                log.warning("could not save delta boxes: %s", e)

    def before(self, symbol: str, day: date) -> dict | None:
        """The closing boxes of the session before `day` (holidays skipped), with their date."""
        prev = tradingcal.prev_trading_day(day)
        got = self.data.get(symbol, {}).get(prev.isoformat())
        return {"date": prev.isoformat(), **got} if got else None

    def days(self, symbol: str, upto: date, n: int, include: bool = False) -> list[date]:
        """The n trading days before `upto` (and `upto` itself with include), oldest first."""
        out, d = ([upto] if include else []), upto
        while len(out) < n:
            d = tradingcal.prev_trading_day(d)
            out.append(d)
        return sorted(out)

    def answer(self, symbol: str, day: date, chain: dict | None, ts_ms: int) -> dict:
        """Today's boxes at ts (kept when they are closing boxes) and yesterday's closing boxes."""
        now = boxes(chain)
        if now and closing(ts_ms):
            self.put(symbol, day, now)
        return {"symbol": symbol, "date": day.isoformat(), "ts": ts_ms, "today": now, "yesterday": self.before(symbol, day)}


# ------------------------------------------------------------------------------ for historical sessions with option prices
def closes_of(day) -> tuple[dict, float] | None:
    """{(strike, call): last option price} and the index's last price of a finished session (app/session_data.Day with quotes)."""
    q = day.quotes.data[1]
    legs = {lg: q[j][q[j] > 0][-1] / 100 for j, lg in enumerate(day.legs) if (q[j] > 0).any()}
    p = day.price[day.price == day.price]
    return (legs, float(p[-1])) if legs and p.size else None


class MinuteBoxes:
    """The box lines (both 50 % strikes and the other-side strikes, CE and PE) of a day minute by minute, against the
    previous session's closes (closes_of of the day before, on the same expiry)."""

    def __init__(self, day, prev: tuple[dict, float]):
        self.day, (self.pc, self.ic), self.cache = day, prev, {}

    def box(self, s: int) -> dict | None:
        """The boxes at second s, as boxes() gives them."""
        q, s = self.day.quotes.data[1], min(s, self.day.price.size - 1)
        p = self.day.price[s]
        rows: dict = {}
        if p == p and abs(p - self.ic) >= 5:
            for j, (k, call) in enumerate(self.day.legs):
                if (k, call) in self.pc and q[j][s] > 0:
                    rows.setdefault(k, {"strike": k, "ce": None, "pe": None})["ce" if call else "pe"] = {
                        "custom_delta": (q[j][s] / 100 - self.pc[(k, call)]) / (p - self.ic)}
        return boxes({"rows": [rows[k] for k in sorted(rows)], "spot": float(p)}) if rows else None

    def closing(self) -> dict | None:
        """The session's closing boxes (at CLOSE_AT, else the last second with a price)."""
        s = int((datetime.combine(self.day.date, CLOSE_AT, IST).timestamp() * 1000 - self.day.start) // 1000)
        return self.box(s) or self.box(self.day.price.size - 1)

    def lines(self, s: int) -> list[float]:
        m = s // 60
        if m not in self.cache:
            q, s = self.day.quotes.data[1], min(m * 60 + 59, self.day.price.size - 1)
            p = self.day.price[s]
            rows: dict = {}
            if p == p and abs(p - self.ic) >= 5:
                for j, (k, call) in enumerate(self.day.legs):
                    if (k, call) in self.pc and q[j][s] > 0:
                        rows.setdefault(k, {"strike": k, "ce": None, "pe": None})["ce" if call else "pe"] = {
                            "custom_delta": (q[j][s] / 100 - self.pc[(k, call)]) / (p - self.ic)}
            b = boxes({"rows": [rows[k] for k in sorted(rows)], "spot": float(p)}) if rows else None
            self.cache[m] = sorted({b["lo"], b["hi"]}) if b else []
        return self.cache[m]
