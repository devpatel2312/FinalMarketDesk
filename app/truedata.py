"""TrueData history provider for historical replay: nothing here ever asks Nubra.

TrueData's history service (https://history.truedata.in, login at https://auth.truedata.in/token) keeps about 6 months:
  index price     ticks of the session (every trade of the index), or 1-minute bars where there are no ticks
  options         1-minute bars with OI, one request per strike and side: SYMBOL + YYMMDD (expiry) + STRIKE + CE / PE
  last expiry     the index's end-of-day bar on that expiry
A day is built from these into the same session data shape used by the historical replay (app/session_data.py), so its levels and the page
are the same. What differs:
  - OI and volume move once a minute (at the end of each bar, never earlier: nothing is known before it happened).
  - Options are bought and sold at the close of the last minute: TrueData's bars have no bid and ask.
  - The expiries are found by asking which option symbols have bars (TrueData has no list of expired contracts).
Finished days are kept on disk (data/<env>/td_days), so a day is loaded only once.

Login: TRUEDATA_USER and TRUEDATA_PASSWORD in .env. They are never logged or returned.
"""
from __future__ import annotations

import asyncio
import csv
import gzip
import io
import json
import logging
import math
import os
import pickle
import time
from dataclasses import replace
from datetime import date, datetime, timedelta

import httpx
import numpy as np
from fastapi import HTTPException

from . import tradingcal
from .session_data import KEEP, Day, Levels, SR_STEP_S
from .session_quotes import Quotes
from .settings import IST

log = logging.getLogger("truedata")
AUTH_URL = "https://auth.truedata.in/token"
HISTORY_URL = "https://history.truedata.in"
MONTHS = 6                     # how far back TrueData keeps history
PER_SECOND = 8                 # requests; TrueData allows 10 a second and 600 a minute for bars, 5 a second for ticks
PER_MINUTE = 500
TICKS_PER_SECOND = 4           # TrueData allows 5 tick requests a second
AT_ONCE = 6                    # requests on the way at the same time
STRIKES = 10                   # strikes each side of the day's lowest and highest price
EXPIRY_AHEAD = 40              # days in which the next expiry of a day is looked for (monthly ones: up to about 35)
VERSION = 2

# underlying -> (TrueData index symbol, step between strikes, lot size). Lot sizes change now and then: they only change rupees.
SYMBOLS = {
    "NIFTY": ("NIFTY 50", 50, 65),
    "BANKNIFTY": ("NIFTY BANK", 100, 30),
    "FINNIFTY": ("NIFTY FIN SERVICE", 50, 60),
    "MIDCPNIFTY": ("NIFTY MID SELECT", 25, 120),
    "SENSEX": ("SENSEX", 100, 20),
}
OPEN, CLOSE = "09:15", "15:30"


class TrueDataError(HTTPException):
    def __init__(self, msg: str, status: int = 502):
        super().__init__(status, msg)


def option_symbol(u: str, expiry: date, strike: float, call: bool) -> str:
    k = int(strike) if float(strike).is_integer() else strike
    return f"{u}{expiry:%y%m%d}{k}{'CE' if call else 'PE'}"


def stamp(t: datetime) -> str:
    return t.strftime("%y%m%dT%H:%M:%S")


def parse(text: str) -> dict[str, list]:
    """TrueData's CSV: a header row, then one row per bar or tick. Columns by lower-case name; timestamps in ms (IST)."""
    rows = list(csv.reader(io.StringIO(text.strip())))
    if not rows or len(rows) < 2:
        return {}
    head = [h.strip().lower().replace(" ", "").replace("_", "") for h in rows[0]]
    if "timestamp" not in head:                                         # "No data exists for this symbol" and the like
        return {}
    cols: dict[str, list] = {h: [] for h in head}
    for r in rows[1:]:
        if len(r) != len(head):
            continue
        for h, v in zip(head, r):
            cols[h].append(v)
    t = [int(datetime.fromisoformat(x.replace(" ", "T")).replace(tzinfo=IST).timestamp() * 1000) for x in cols.pop("timestamp")]
    out: dict[str, list] = {"t": t}
    for h, v in cols.items():
        try:
            out[h] = [float(x) if x not in ("", "NaN") else math.nan for x in v]
        except ValueError:
            pass                                                        # a text column
    return out


def column(data: dict, *names: str) -> list | None:
    return next((data[n] for n in names if n in data), None)


class Client:
    """Login and requests with TrueData's limits. One for the whole app: every page shares the limits."""

    def __init__(self, user: str | None = None, password: str | None = None, http: httpx.AsyncClient | None = None):
        self.user, self.password = user if user is not None else os.getenv("TRUEDATA_USER", "").strip(), \
            password if password is not None else os.getenv("TRUEDATA_PASSWORD", "").strip()
        self.http = http
        self.token: tuple[str, float] | None = None                    # (token, valid until)
        self.sent: list[float] = []                                     # times of the requests of the last minute
        self.lock = asyncio.Lock()
        self.gate = asyncio.Semaphore(AT_ONCE)
        self.requests = 0
        self.tick_gate, self.next_tick = asyncio.Lock(), 0.0

    @property
    def configured(self) -> bool:
        return bool(self.user and self.password)

    def _http(self) -> httpx.AsyncClient:
        if self.http is None:
            self.http = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=15))
        return self.http

    async def _login(self) -> str:
        if not self.configured:
            raise TrueDataError("TrueData login is missing: add TRUEDATA_USER and TRUEDATA_PASSWORD to the .env file and restart.", 503)
        if self.token and time.time() < self.token[1]:
            return self.token[0]
        r = await self._http().post(AUTH_URL, data={"username": self.user, "password": self.password, "grant_type": "password"})
        got = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code != 200 or not got.get("access_token"):
            self.token = None
            raise TrueDataError(f"TrueData login failed: {got.get('error_description') or got.get('error') or r.status_code}", 401)
        self.token = (got["access_token"], time.time() + float(got.get("expires_in", 3600)) - 60)
        return self.token[0]

    async def _pace(self) -> None:
        async with self.lock:
            while True:
                now = time.monotonic()
                self.sent = [x for x in self.sent if now - x < 60]
                wait = max(self.sent[-PER_SECOND] + 1 - now if len(self.sent) >= PER_SECOND else 0,
                           self.sent[0] + 60 - now if len(self.sent) >= PER_MINUTE else 0)
                if wait <= 0:
                    self.sent.append(now)
                    return
                await asyncio.sleep(wait)

    async def get(self, end_point: str, **params) -> dict[str, list]:
        """One history request: its columns, {} when TrueData has nothing."""
        async with self.gate:
            for attempt in range(4):
                token = await self._login()
                await self._pace()
                self.requests += 1
                try:
                    r = await self._http().get(f"{HISTORY_URL}/{end_point}", params={**params, "response": "csv"},
                                               headers={"Authorization": f"Bearer {token}"})
                except httpx.HTTPError as e:
                    if attempt == 3:
                        raise TrueDataError(f"TrueData cannot be reached ({type(e).__name__})")
                    await asyncio.sleep(2 ** attempt)
                    continue
                if r.status_code == 401:
                    self.token = None
                    continue
                if r.status_code == 429 or r.status_code >= 500:
                    await asyncio.sleep(2 ** attempt)
                    continue
                if r.status_code != 200:
                    return {}
                return parse(r.text)
            raise TrueDataError("TrueData does not answer: try again in a minute")

    async def bars(self, symbol: str, a: datetime, b: datetime, interval: str = "1min") -> dict[str, list]:
        return await self.get("getbars", symbol=symbol, **{"from": stamp(a), "to": stamp(b)}, interval=interval)

    async def ticks(self, symbol: str, a: datetime, b: datetime, bidask: bool = False) -> dict[str, list]:
        async with self.tick_gate:
            await asyncio.sleep(max(0.0, self.next_tick - time.monotonic()))
            self.next_tick = max(self.next_tick, time.monotonic()) + 1 / TICKS_PER_SECOND
        return await self.get("getticks", symbol=symbol, **{"from": stamp(a), "to": stamp(b)}, bidask=int(bidask))


# ------------------------------------------------------------------------------------- building a day
def session(d: date) -> tuple[datetime, datetime]:
    at = lambda hm: datetime.combine(d, datetime.strptime(hm, "%H:%M").time(), IST)
    return at(OPEN), at(CLOSE)


def per_second(t: list, p: list, start: int, seconds: int) -> np.ndarray:
    """The last price of every second, NaN before the first one."""
    out = np.full(seconds, np.nan)
    s = (np.asarray(t, np.int64) - start) // 1000
    ok = (s >= 0) & (s < seconds) & np.isfinite(np.asarray(p, float))
    out[s[ok]] = np.asarray(p, float)[ok]                               # the last one of a second wins
    idx = np.where(np.isfinite(out), np.arange(seconds), -1)
    np.maximum.accumulate(idx, out=idx)
    return np.where(idx >= 0, out[np.maximum(idx, 0)], np.nan)


def from_bars(bars: dict, start: int, seconds: int) -> np.ndarray:
    """No ticks: a path through every 1-minute bar, open - nearer extreme - other extreme - close, straight between them."""
    o, h, low, c = (bars.get(k) for k in ("open", "high", "low", "close"))
    if not bars or c is None:
        return np.full(seconds, np.nan)
    t, p = [], []
    for ts, oo, hh, ll, cc in zip(bars["t"], o or c, h or c, low or c, c):
        first, second = (ll, hh) if cc >= oo else (hh, ll)
        for at, v in ((0, oo), (15, first), (40, second), (59, cc)):
            t.append(ts + at * 1000)
            p.append(v)
    s = (np.asarray(t, np.int64) - start) / 1000
    out = np.interp(np.arange(seconds), s, p, left=np.nan, right=np.nan)
    after = np.arange(seconds) > s.max()
    out[after] = p[-1]
    return np.round(out, 2)


def at_bar_end(bars: dict, name: str, steps_ms: np.ndarray, total: bool = False) -> np.ndarray:
    """A bar's value from the end of its minute on: what was known at each step. total: the sum of the bars so far (volume)."""
    v = column(bars, name)
    if not bars or v is None:
        return np.full(steps_ms.size, np.nan)
    ends, vals = np.asarray(bars["t"], np.int64) + 60_000, np.nan_to_num(np.asarray(v, float))
    if total:
        vals = np.cumsum(vals)
    i = np.searchsorted(ends, steps_ms, side="right") - 1
    return np.where(i >= 0, vals[np.maximum(i, 0)], np.nan)


class Expiries:
    """Which expiry was the nearest on a day: found once by asking for option symbols, then kept on disk."""

    def __init__(self, client: Client, path):
        self.client, self.path = client, path
        try:
            self.known: dict[str, dict] = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            self.known = {}
        self.locks: dict[str, asyncio.Lock] = {}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.known), "utf-8")
        except OSError as e:
            log.warning("could not save %s: %s", self.path.name, e)

    async def _listed(self, u: str, on: date, expiry: date, strike: float) -> bool:
        """Had the option of this expiry bars on that day? Two strikes, in case one was not traded."""
        a, b = session(on)
        step = SYMBOLS[u][1]
        for k in (strike, strike + step * 2):
            if (await self.client.bars(option_symbol(u, expiry, k, True), a, b)).get("t"):
                return True
        return False

    async def next(self, u: str, day: date, strike: float) -> date:
        """The nearest expiry on or after `day`: the first date from `day` on with option bars on `day`. Dates of no contract are
        remembered as well, so each date is asked once."""
        mine = self.known.setdefault(u, {"expiries": [], "none": []})
        async with self.locks.setdefault(u, asyncio.Lock()):
            for k in range(EXPIRY_AHEAD):
                e = day + timedelta(days=k)
                if e.isoformat() in mine["expiries"]:
                    return e
                if e.isoformat() in mine["none"] or not tradingcal.is_trading_day(e):
                    continue
                if await self._listed(u, day, e, strike):
                    mine["expiries"] = sorted(set(mine["expiries"]) | {e.isoformat()})
                    self._save()
                    return e
                mine["none"].append(e.isoformat())
                self._save()
            raise TrueDataError(f"TrueData has no {u} options of an expiry within {EXPIRY_AHEAD} days after {day:%d %b %Y}")

    async def last(self, u: str, day: date, price_on) -> date:
        """The expiry before `day`: going back day by day, the first one on which an option of that very date traded.
        price_on(date): the index price of that day, for a strike that surely traded."""
        mine = self.known.setdefault(u, {"expiries": [], "none": []})
        step = SYMBOLS[u][1]
        for k in range(1, EXPIRY_AHEAD + 1):
            e = day - timedelta(days=k)
            if not tradingcal.is_trading_day(e):
                continue
            if e.isoformat() in mine["expiries"]:
                return e
            if e.isoformat() in mine.setdefault("not_on_day", []):
                continue
            try:
                price = await price_on(e)
            except TrueDataError:                                       # no session that day (a holiday the calendar does not know)
                price = None
            if price is not None and await self._listed(u, e, e, round(price / step) * step):
                mine["expiries"] = sorted(set(mine["expiries"]) | {e.isoformat()})
                self._save()
                return e
            mine["not_on_day"].append(e.isoformat())                    # no option of that date traded on it: no expiry
            self._save()
        raise TrueDataError(f"the last {u} expiry before {day:%d %b %Y} could not be found")


class TDDays:
    """The days of the TrueData historical replay, with the same stream() interface as historical replay."""

    def __init__(self, client: Client, data_dir, sr_cfg):
        self.client, self.sr_cfg = client, sr_cfg
        self.dir = data_dir / "td_days"
        self.expiries = Expiries(client, data_dir / "td_expiries.json")
        self.closes_path = data_dir / "td_closes.json"
        try:
            self.closes: dict[str, float] = json.loads(self.closes_path.read_text("utf-8"))
        except (OSError, ValueError):
            self.closes = {}
        self.memory: dict[tuple, tuple] = {}
        self.loading: dict[tuple, asyncio.Future] = {}

    # ---------------------------------------------------------------------------------- the same as the Nubra historical replay
    async def stream(self, key: tuple, rise: int, progress, across: int = 1, trend: int = 0, shift: int = 0, hold: int = 0):
        day = await self.day(key, progress)
        kept = (key, rise, across, trend, shift, hold)
        if kept not in self.memory:
            cfg = replace(self.sr_cfg, across=across)
            maker = await asyncio.to_thread(Levels, cfg, day, rise, trend, shift, hold)
            steps = -(-day.price.size // SR_STEP_S)
            self.memory[kept] = (day, await asyncio.to_thread(maker.steps, 0, steps))
            while len(self.memory) > KEEP:
                self.memory.pop(next(iter(self.memory)))
        day, levels = self.memory[kept]
        yield day, day.price, levels, False

    async def prev_closes(self, key: tuple) -> tuple[dict, float] | None:
        """The option and index closes of the session before key's day, when it has the same expiry (for delta boxes)."""
        from .delta_boxes import closes_of
        today = date.fromisoformat(key[1])
        prev = tradingcal.prev_trading_day(today)
        try:
            a, b = await asyncio.gather(self.day((key[0], today.isoformat(), *key[2:]), lambda *x: None),
                                        self.day((key[0], prev.isoformat(), *key[2:]), lambda *x: None))
        except Exception as e:
            log.info("no previous session for the delta boxes of %s: %s", key, e)
            return None
        return closes_of(b) if a.expiry == b.expiry else None

    async def closing_box(self, key: tuple) -> dict | None:
        """The closing custom-delta box of the session before key's day (it needs the session before that, same expiry)."""
        from .delta_boxes import MinuteBoxes, closes_of
        prev = tradingcal.prev_trading_day(date.fromisoformat(key[1]))
        try:
            a, b = await asyncio.gather(self.day((key[0], prev.isoformat(), *key[2:]), lambda *x: None),
                                        self.day((key[0], tradingcal.prev_trading_day(prev).isoformat(), *key[2:]), lambda *x: None))
        except Exception as e:
            log.info("no closing box before %s: %s", key, e)
            return None
        return MinuteBoxes(a, closes_of(b)).closing() if a.expiry == b.expiry and closes_of(b) else None

    async def day(self, key: tuple, progress) -> Day:
        """Built once; the same day asked twice at the same time is loaded once."""
        path = self.dir / f"{key[0]}_{key[1]}.pkl.gz"
        try:
            with gzip.open(path, "rb") as f:
                version, day = pickle.load(f)                           # written by this app only
            if version == VERSION:
                return replace(day, quotes=Quotes.unpack(day.quotes))
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("saved TrueData day %s is not readable (%s): loading it again", path.name, e)
        if key not in self.loading:
            self.loading[key] = asyncio.ensure_future(self._build(key[0], date.fromisoformat(key[1]), progress))
        try:
            day = await asyncio.shield(self.loading[key])
        finally:
            if self.loading.get(key) is not None and self.loading[key].done():
                self.loading.pop(key, None)
        await asyncio.to_thread(self._write, path, day)
        return day

    def _write(self, path, day: Day) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            with gzip.open(tmp, "wb", compresslevel=3) as f:
                pickle.dump((VERSION, replace(day, quotes=day.quotes.pack())), f, protocol=pickle.HIGHEST_PROTOCOL)
            tmp.replace(path)
        except OSError as e:
            log.warning("could not save %s: %s", path.name, e)

    # ---------------------------------------------------------------------------------- from TrueData
    async def _build(self, u: str, d: date, progress) -> Day:
        index, step, lot = SYMBOLS[u]
        a, b = session(d)
        start, seconds = int(a.timestamp() * 1000), int((b - a).total_seconds())
        progress(0, 1)
        ticks = await self.client.ticks(index, a, b)
        price_t, price_p = ticks.get("t"), column(ticks, "ltp", "price", "close", "last")
        minute = not price_t or price_p is None
        if minute:
            price = from_bars(await self.client.bars(index, a, b), start, seconds)
        else:
            price = per_second(price_t, price_p, start, seconds)
        if not np.isfinite(price).any():
            raise TrueDataError(f"TrueData has no {u} prices for {d:%d %b %Y}")
        first = float(price[np.isfinite(price)][0])
        atm = round(first / step) * step
        expiry, last = await asyncio.gather(self.expiries.next(u, d, atm), self.expiries.last(u, d, lambda x: self._close(u, index, x)))
        last_close = await self._close(u, index, last)
        lo, hi = np.nanmin(price), np.nanmax(price)
        ks = [k * step for k in range(math.floor(lo / step) - STRIKES, math.ceil(hi / step) + STRIKES + 1)]
        legs = [(float(k), c) for k in ks for c in (True, False)]
        done = 0

        async def leg(k: float, call: bool) -> dict:
            nonlocal done
            got = await self.client.bars(option_symbol(u, expiry, k, call), a, b)
            done += 1
            progress(done, len(legs))
            return got
        got = await asyncio.gather(*(leg(k, c) for k, c in legs))
        have = [(lg, g) for lg, g in zip(legs, got) if g.get("t")]
        if not have:
            raise TrueDataError(f"TrueData has no {u} option bars of the {expiry:%d %b %Y} expiry on {d:%d %b %Y}")
        total = -(-seconds // SR_STEP_S)
        steps_ms = start + np.arange(total) * SR_STEP_S * 1000
        secs_ms = start + np.arange(seconds) * 1000
        oi = np.stack([np.nan_to_num(at_bar_end(g, "oi" if "oi" in g else "openinterest", steps_ms)) for _, g in have])
        volume = np.stack([np.nan_to_num(at_bar_end(g, "volume", steps_ms, total=True)) for _, g in have])
        quotes = Quotes(len(have), seconds)
        for j, (_, g) in enumerate(have):
            last_price = Quotes.paise(at_bar_end(g, "close", secs_ms))
            quotes.data[0, j] = quotes.data[1, j] = last_price
        day = Day(u, d, start, int(b.timestamp() * 1000), expiry, STRIKES, np.array(sorted({k for (k, _), _ in have})),
                  [lg for lg, _ in have], price, oi, volume, True, True, None, lot=lot, quotes=quotes,
                  last_expiry={"expiry": last.isoformat(), "close": last_close}, minute_prices=minute)
        return day

    async def _close(self, u: str, index: str, on: date) -> float:
        k = f"{u}|{on}"
        if k not in self.closes:
            a, b = session(on)
            got = await self.client.bars(index, a.replace(hour=0, minute=0), b.replace(hour=23, minute=59), "eod")
            c = column(got, "close")
            if not c:
                got = await self.client.bars(index, b - timedelta(minutes=5), b)          # no daily bar: the last minute
                c = column(got, "close")
            if not c:
                raise TrueDataError(f"TrueData has no {u} close for {on:%d %b %Y}")
            self.closes[k] = round(float(c[-1]), 2)
            try:
                self.closes_path.write_text(json.dumps(self.closes), "utf-8")
            except OSError:
                pass
        return self.closes[k]


# ------------------------------------------------------------------------------------- the page's own checks
def first_day() -> date:
    return date.today() - timedelta(days=MONTHS * 31)


def key(symbol: str, day: str | None, *_) -> tuple:
    """The same key as the Nubra page, checked against what TrueData has."""
    u = symbol.upper().strip()
    if u not in SYMBOLS:
        raise HTTPException(400, f"{u} is not available with TrueData here; choose one of {', '.join(SYMBOLS)}")
    try:
        d = date.fromisoformat(day or "")
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")
    if d >= date.today() or not tradingcal.is_trading_day(d):
        raise HTTPException(400, f"{d:%d %b %Y} is no finished trading day")
    if d < first_day():
        raise HTTPException(400, f"TrueData keeps about {MONTHS} months: {d:%d %b %Y} is too old")
    return u, d.isoformat(), "current", "10"


def calendar() -> dict:
    last, first = tradingcal.prev_trading_day(date.today() - timedelta(days=1)), first_day()
    days = [first + timedelta(days=k) for k in range((last - first).days + 1)]
    return {"first": first.isoformat(), "last": last.isoformat(), "days": [x.isoformat() for x in days if tradingcal.is_trading_day(x)]}


async def check(client: Client, days: TDDays, symbol: str = "NIFTY") -> list[dict]:
    """What the login can get, step by step, for the page's "Check TrueData" button."""
    u, out = symbol.upper(), []
    index, step, _ = SYMBOLS[u]
    recent = tradingcal.prev_trading_day(date.today() - timedelta(days=1))
    old = tradingcal.next_trading_day(first_day() + timedelta(days=7))

    async def item(name: str, job) -> object:
        try:
            got = await job
            out.append({"name": name, "ok": True, "text": got if isinstance(got, str) else "OK"})
            return got
        except HTTPException as e:
            out.append({"name": name, "ok": False, "text": str(e.detail)})
        except Exception as e:                                          # anything else: say what it was
            out.append({"name": name, "ok": False, "text": f"{type(e).__name__}: {e}"})
        return None

    async def login() -> str:
        await client._login()
        return "OK"                                                     # never the token itself
    if await item("Login", login()) is None:
        return out
    for d, when in ((recent, "recent"), (old, f"{MONTHS} months ago")):
        a, b = session(d)

        async def prices() -> str:
            t = await client.ticks(index, a, b)
            if t.get("t"):
                return f"{len(t['t']):,} ticks"
            bars = await client.bars(index, a, b)
            if bars.get("t"):
                return f"no ticks, {len(bars['t'])} minute bars"
            raise TrueDataError("no ticks and no minute bars")
        await item(f"{u} price, {d:%d %b %Y} ({when})", prices())

        async def options() -> str:
            bars = await client.bars(index, a, b)
            if not bars.get("t"):
                raise TrueDataError("no index price to find the strikes")
            atm = round(column(bars, "close")[0] / step) * step
            e = await days.expiries.next(u, d, atm)
            got = await client.bars(option_symbol(u, e, atm, True), a, b)
            oi = column(got, "oi", "openinterest")
            if not oi or not any(x > 0 for x in oi if x == x):
                raise TrueDataError(f"bars of {option_symbol(u, e, atm, True)} have no OI")
            return f"{option_symbol(u, e, atm, True)}: {len(got['t'])} minute bars with OI"
        await item(f"{u} options, {d:%d %b %Y} ({when})", options())
    return out

