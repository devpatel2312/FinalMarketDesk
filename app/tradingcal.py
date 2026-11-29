"""Trading calendar (IST) and the active-expiry rule."""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path

from .settings import IST, ROOT

HOLIDAYS_FILE = ROOT / "config" / "holidays.json"


@lru_cache(maxsize=1)
def _holidays(path: str = str(HOLIDAYS_FILE)) -> frozenset[date]:
    p = Path(path)
    if not p.exists():
        return frozenset()
    data = json.loads(p.read_text("utf-8"))
    return frozenset(date.fromisoformat(d) for d in data.get("NSE", []))


def is_trading_day(d: date, holidays: frozenset[date] | None = None) -> bool:
    hol = _holidays() if holidays is None else holidays
    return d.weekday() < 5 and d not in hol


def prev_trading_day(d: date, holidays: frozenset[date] | None = None) -> date:
    d -= timedelta(days=1)
    while not is_trading_day(d, holidays):
        d -= timedelta(days=1)
    return d


def next_trading_day(d: date, holidays: frozenset[date] | None = None) -> date:
    d += timedelta(days=1)
    while not is_trading_day(d, holidays):
        d += timedelta(days=1)
    return d


def now_ist() -> datetime:
    return datetime.now(IST)


def at(d: date, t: time) -> datetime:
    return datetime.combine(d, t, IST)


def market_status(now: datetime, open_t: time, close_t: time, holidays=None) -> dict:
    """{'open': bool, 'next_open': iso, 'seconds_to_open': int}"""
    d = now.date()
    if is_trading_day(d, holidays) and at(d, open_t) <= now < at(d, close_t):
        return {"open": True, "next_open": None, "seconds_to_open": 0, "closes": at(d, close_t).isoformat()}
    nd = d if (is_trading_day(d, holidays) and now < at(d, open_t)) else next_trading_day(d, holidays)
    nxt = at(nd, open_t)
    return {"open": False, "next_open": nxt.isoformat(), "seconds_to_open": int((nxt - now).total_seconds())}


# ---------------------------------------------------------------- expiries
EXPIRY_CLOSE = time(15, 30)


def active_expiries(all_expiries: list[date], now: datetime, roll_on: str = "last_expiry_day") -> list[date]:
    """Every expiry in the current calendar month that has not finished (an expiry finishes at
    15:30 IST on its day). On the month's last expiry day, `roll_on="last_expiry_day"` also adds
    next month's expiries; `after_last_expiry` waits until that day is over. If the month has no
    unfinished expiries left, next month's expiries are used."""
    if roll_on not in ("last_expiry_day", "after_last_expiry"):
        raise ValueError(f"roll_on must be last_expiry_day or after_last_expiry, not {roll_on!r}")
    today = now.date()
    exps = sorted(set(all_expiries))

    def finished(e: date) -> bool:
        return now >= at(e, EXPIRY_CLOSE)

    this_month = [e for e in exps if (e.year, e.month) == (today.year, today.month)]
    live = [e for e in this_month if not finished(e)]

    def following_month() -> list[date]:
        later = [e for e in exps if (e.year, e.month) > (today.year, today.month)]
        if not later:
            return []
        ym = (later[0].year, later[0].month)
        return [e for e in later if (e.year, e.month) == ym]

    if not live:
        return following_month()
    if roll_on == "last_expiry_day" and today == this_month[-1]:
        return live + following_month()
    return live
