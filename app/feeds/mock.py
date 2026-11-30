"""USE_MOCK=1: realistic synthetic market (no login, no Binance access).

Every value is a deterministic function of (instrument, time), so the live stream, the
History page and the Charts page all agree, and any past day can be "played back" offline.
Mock rows are tagged env=MOCK and only ever go to the in-memory store.
"""
from __future__ import annotations

import asyncio
import math
import random
import time
import zlib
from datetime import date, datetime, timedelta, timezone

from ..candles import TIMEFRAMES, bucket_start, tz_offset_ms
from ..models import Event, Instrument, future_id, option_id
from ..settings import IST

INDEX = {"NIFTY": ("NSE", 24500, 50, 0.13, 75), "BANKNIFTY": ("NSE", 55000, 100, 0.15, 35),
         "FINNIFTY": ("NSE", 26000, 50, 0.14, 65), "SENSEX": ("BSE", 80500, 100, 0.13, 20)}
WEEKLY = {"NIFTY": 1, "SENSEX": 3}             # weekday of weekly expiry (Tue / Thu)
CRYPTO = {"BTC": (95000, 0.5), "ETH": (3400, 0.6), "BNB": (650, 0.5), "SOL": (180, 0.7)}
CRYPTO_STEP = {"BTC": 1000, "ETH": 50}
INDEX_STRIKES = 40
R = 0.065


def hr(*key) -> float:
    """Deterministic pseudo-random in [-1, 1]."""
    return (zlib.crc32("|".join(map(str, key)).encode()) / 0xFFFFFFFF) * 2 - 1


def smooth(key: str, t: float, period: float) -> float:
    s = t / period
    i = math.floor(s)
    f = s - i
    f = f * f * (3 - 2 * f)
    return hr(key, i) * (1 - f) + hr(key, i + 1) * f


def ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def npdf(x):
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def bs(S, K, T, sigma, ce: bool):
    T = max(T, 1e-5)
    sq = sigma * math.sqrt(T)
    d1 = (math.log(S / K) + (R + 0.5 * sigma * sigma) * T) / sq
    d2 = d1 - sq
    disc = math.exp(-R * T)
    if ce:
        price = S * ncdf(d1) - K * disc * ncdf(d2)
        delta = ncdf(d1)
        theta = (-S * npdf(d1) * sigma / (2 * math.sqrt(T)) - R * K * disc * ncdf(d2)) / 365
    else:
        price = K * disc * ncdf(-d2) - S * ncdf(-d1)
        delta = ncdf(d1) - 1
        theta = (-S * npdf(d1) * sigma / (2 * math.sqrt(T)) + R * K * disc * ncdf(-d2)) / 365
    return max(price, 0.05), delta, npdf(d1) / (S * sq), theta, S * npdf(d1) * math.sqrt(T) / 100


def last_weekday(y, m, wd):
    d = date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
    while d.weekday() != wd:
        d -= timedelta(days=1)
    return d


def quarterlies(t: date, n: int = 2) -> list[date]:
    """Binance USD-M quarterly delivery dates (last Friday of Mar/Jun/Sep/Dec) on or after t."""
    out, y, m = [], t.year, t.month
    while len(out) < n:
        if m in (3, 6, 9, 12):
            e = last_weekday(y, m, 4)
            if e >= t:
                out.append(e)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _ist_day_frac(t_ms: int) -> float:
    dt = datetime.fromtimestamp(t_ms / 1000, IST)
    return (dt.hour * 3600 + dt.minute * 60 + dt.second) / 86400


class MockMarket:
    """Instrument master + deterministic state(iid, t)."""

    def __init__(self, cfg: dict, today: date | None = None):
        self.cfg = cfg
        self.today = today or datetime.now(IST).date()
        self.instruments: dict[str, Instrument] = {}
        self._build()

    # ------------------------------------------------------------ master
    def _build(self):
        add = lambda i: self.instruments.__setitem__(i.instrument_id, i)
        t = self.today
        months = [(t.year + (t.month + k - 1) // 12, (t.month + k - 1) % 12 + 1) for k in range(3)]
        fut_months = [(t.year + (t.month + k - 1) // 12, (t.month + k - 1) % 12 + 1) for k in range(4)]
        for name, (ex, base, step, _, lot) in INDEX.items():
            add(Instrument(f"{ex}:{name}", "nubra", ex, "index", name, name, prev_close=base))
            wd = 3 if ex == "BSE" else 1
            monthly = [last_weekday(y, m, wd) for y, m in months]
            # futures: current, next and far month (NSE/BSE list three monthly contracts)
            for e in [e for e in (last_weekday(y, m, wd) for y, m in fut_months) if e >= t][:3]:
                add(Instrument(future_id(ex, name, e), "nubra", ex, "future", name, f"{name}FUT", expiry=e, lot_size=lot))
            exps = set(e for e in monthly if e >= t)
            if name in WEEKLY:
                d = t
                while d <= monthly[-1]:
                    if d.weekday() == WEEKLY[name]:
                        exps.add(d)
                    d += timedelta(days=1)
            atm = round(base / step) * step
            for e in sorted(exps):
                for k in range(-INDEX_STRIKES, INDEX_STRIKES + 1):
                    K = float(atm + k * step)
                    for ot in ("CE", "PE"):
                        add(Instrument(option_id(ex, name, e, K, ot), "nubra", ex, "option", name,
                                       f"{name}{e:%y%m%d}{int(K)}{ot}", expiry=e, strike=K, option_type=ot,
                                       lot_size=lot, meta={"underlying_prev_close": base}))
        stocks = sorted(set(self.cfg.get("nifty50", [])) | set(self.cfg.get("banknifty", [])))
        for s in stocks:
            price = round(150 + (hr("px", s) + 1) * 2400, 1)
            step = 5 if price < 500 else 10 if price < 1500 else 20 if price < 3000 else 50
            lot = max(1, int(round(500000 / price / 25) * 25))
            add(Instrument(f"NSE:{s}", "nubra", "NSE", "stock", s, s, prev_close=price))
            monthly = [last_weekday(y, m, 1) for y, m in months]
            for e in [e for e in (last_weekday(y, m, 1) for y, m in fut_months) if e >= t][:3]:
                add(Instrument(future_id("NSE", s, e), "nubra", "NSE", "future", s, f"{s}FUT", expiry=e, lot_size=lot))
            e = next(e for e in monthly if e >= t)
            atm = round(price / step) * step
            for k in range(-15, 16):
                K = float(atm + k * step)
                if K <= 0:
                    continue
                for ot in ("CE", "PE"):
                    add(Instrument(option_id("NSE", s, e, K, ot), "nubra", "NSE", "option", s, f"{s}{int(K)}{ot}",
                                   expiry=e, strike=K, option_type=ot, lot_size=lot,
                                   meta={"underlying_prev_close": price}))
        for c, (base, _) in CRYPTO.items():
            sym = f"{c}USDT"
            add(Instrument(f"BINANCE:SPOT:{sym}", "binance", "BINANCE", "spot", c, sym, tick_size=0.01, depth_levels=20))
            add(Instrument(f"BINANCE:PERP:{sym}", "binance", "BINANCE", "perp", c, sym, tick_size=0.1, depth_levels=20))
            # USD-M quarterly futures (current + next quarter, last Friday of Mar/Jun/Sep/Dec), as on Binance
            for e in quarterlies(t, 2):
                q = f"{sym}_{e:%y%m%d}"
                add(Instrument(f"BINANCE:FUT:{q}", "binance", "BINANCE", "future", c, q, expiry=e,
                               tick_size=0.1, depth_levels=20))
        for c in self.cfg.get("option_underlyings", ["BTC", "ETH"]):
            base, step = CRYPTO[c][0], CRYPTO_STEP.get(c, 10)
            d, exps = t + timedelta(days=1), []
            while len(exps) < int(self.cfg.get("option_expiries", 3)):
                if d.weekday() == 4:
                    exps.append(d)
                d += timedelta(days=1)
            atm = round(base / step) * step
            for e in exps:
                for k in range(-15, 16):
                    K = float(atm + k * step)
                    for ot, b in (("CE", "C"), ("PE", "P")):
                        sym = f"{c}-{e:%y%m%d}-{int(K)}-{b}"
                        add(Instrument(f"BINANCE:OPT:{sym}", "binance", "BINANCE", "option", c, sym, expiry=e,
                                       strike=K, option_type=ot, lot_size=1, tick_size=5))

    def master_list(self) -> list[Instrument]:
        return list(self.instruments.values())

    # ------------------------------------------------------------ prices
    def _base(self, u: str) -> tuple[float, float]:
        if u in INDEX:
            return INDEX[u][1], INDEX[u][3]
        if u in CRYPTO:
            return CRYPTO[u]
        inst = self.instruments.get(f"NSE:{u}")
        return (inst.prev_close if inst else 1000.0), 0.28

    def underlying_px(self, u: str, t_ms: int) -> float:
        base, vol = self._base(u)
        t = t_ms / 1000
        drift = 0.0
        for k in range(1, 6):   # slow multi-day drift, continuous across days
            drift += 0.012 * smooth(f"{u}d{k}", t, 86400 * (k + 1)) / k
        x = drift + vol / 16 * (0.6 * smooth(u + "a", t, 3600) + 0.3 * smooth(u + "b", t, 600)
                               + 0.12 * smooth(u + "c", t, 60) + 0.04 * smooth(u + "e", t, 8))
        return base * math.exp(x)

    def _cum_volume(self, iid: str, t_ms: int, scale: float) -> float:
        frac = _ist_day_frac(t_ms) if not iid.startswith("BINANCE") else \
            ((t_ms % 86_400_000) / 86_400_000)
        return int(scale * (1.2 + hr("v", iid)) * frac ** 0.85)

    def state(self, iid: str, t_ms: int) -> dict:
        inst = self.instruments[iid]
        u = inst.underlying
        S = self.underlying_px(u, t_ms)
        if inst.kind in ("index", "stock", "spot"):
            px = S
            if inst.kind == "stock":
                px = round(S / 0.05) * 0.05
            prev = self.underlying_px(u, self._prev_close_ms(t_ms, inst))
            return {"ltp": round(px, 2), "volume": self._cum_volume(iid, t_ms, 5e6 if inst.kind != "index" else 0),
                    "prev_close": round(prev, 2)}
        if inst.kind in ("future", "perp"):
            T = ((inst.expiry - datetime.fromtimestamp(t_ms / 1000, IST).date()).days + 0.5) / 365 if inst.expiry else 0
            px = S * math.exp(R * T) + (S * 0.0001 * hr("basis", iid) if inst.kind == "perp" else 0)
            oi = int(1e6 * (1.5 + hr("oi", iid)) * (1 + 0.1 * smooth(iid, t_ms / 1000, 7200)))
            return {"ltp": round(px, 1 if inst.kind == "perp" else 2), "oi": oi,
                    "volume": self._cum_volume(iid, t_ms, 3e6),
                    "prev_oi": int(1e6 * (1.5 + hr("oi", iid))),
                    "prev_close": round(self.underlying_px(u, self._prev_close_ms(t_ms, inst)) * math.exp(R * T), 2)}
        return self._option(inst, S, t_ms)

    def _prev_close_ms(self, t_ms: int, inst: Instrument) -> int:
        d = datetime.fromtimestamp(t_ms / 1000, IST).date() - timedelta(days=1)
        if inst.exchange == "BINANCE":
            return int(datetime.combine(d + timedelta(days=1), datetime.min.time(), timezone.utc).timestamp() * 1000) - 1
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return int(datetime(d.year, d.month, d.day, 15, 30, tzinfo=IST).timestamp() * 1000)

    def _option(self, inst: Instrument, S: float, t_ms: int) -> dict:
        K, ce = inst.strike, inst.option_type == "CE"
        # NSE/BSE options expire 15:30 IST; Binance options 08:00 UTC (13:30 IST)
        hh, mm = (13, 30) if inst.exchange == "BINANCE" else (15, 30)
        exp_close = datetime.combine(inst.expiry, datetime.min.time(), IST).replace(hour=hh, minute=mm)
        T = max((exp_close.timestamp() * 1000 - t_ms) / 1000 / 86400 / 365, 2e-5)
        _, base_iv = self._base(inst.underlying)
        m = math.log(K / S)
        skew = 1 + 16 * m * m - 0.35 * m                    # smile with a put-side skew
        iv = base_iv * skew * (1 + 0.06 * smooth(inst.underlying + "iv", t_ms / 1000, 1800))
        iv = max(iv, 0.05)
        price, delta, gamma, theta, vega = bs(S, K, T, iv, ce)
        moneyness = abs(m) / max(base_iv * math.sqrt(max(T, 1 / 365)), 1e-3)
        scale = 300 if inst.exchange == "BINANCE" else 4e6        # BTC/ETH options trade in single contracts
        oi_base = scale * math.exp(-0.5 * moneyness * moneyness) * (1.2 + hr("oi", inst.instrument_id))
        if (K > S and ce) or (K < S and not ce):
            oi_base *= 1.35       # OTM writing builds bigger OI
        frac = _ist_day_frac(t_ms)
        day = datetime.fromtimestamp(t_ms / 1000, IST).date().toordinal()
        oi = int(oi_base * (1 + 0.25 * frac * hr("oid", inst.instrument_id, day)))
        prev_oi = int(oi_base * (1 + 0.25 * hr("oid", inst.instrument_id, day - 1)) * 0.97)
        tick = inst.tick_size or 0.05
        ltp = max(round(price / tick) * tick, tick)
        spread = max(tick, round(ltp * 0.002 / tick) * tick)
        out = {"ltp": round(ltp, 2), "bid": round(ltp - spread, 2), "ask": round(ltp + spread, 2),
               "volume": self._cum_volume(inst.instrument_id, t_ms, oi_base * 3), "oi": oi, "prev_oi": prev_oi,
               "iv": round(iv * 100, 2), "delta": round(delta, 4), "gamma": round(gamma, 6),
               "theta": round(theta, 3), "vega": round(vega, 3), "lot_size": inst.lot_size}
        if inst.exchange == "BINANCE":      # extra fields the Binance options ticker / mark payloads carry
            out.update(mark_price=round(price, 2), bid_iv=round(iv * 100 - 1.2, 2), ask_iv=round(iv * 100 + 1.3, 2),
                       trade_count=int(out["volume"] / 3) + 1, turnover=round(out["volume"] * ltp, 2),
                       open=round(ltp * (1 - 0.03 * hr("o", inst.instrument_id, day)), 2))
        else:                               # Nubra option payload: price_pcp (paise in the feed)
            out["price_pcp"] = round(ltp * 0.98, 2)
        return out

    def book(self, iid: str, t_ms: int, levels: int = 20) -> dict:
        st = self.state(iid, t_ms)
        inst = self.instruments[iid]
        tick = inst.tick_size or 0.05
        ltp = st["ltp"]
        sec = t_ms // 1000
        bids, asks = [], []
        for i in range(levels):
            q = lambda side: int(50 * (2 + hr(iid, side, i, sec // 2)) * (1 + i * 0.25) * (inst.lot_size or 1) / 10) + 1
            bids.append((round(ltp - tick * (i + 1), 4), q("b"), max(1, int(3 + 3 * hr(iid, "bn", i)))))
            asks.append((round(ltp + tick * (i + 1), 4), q("a"), max(1, int(3 + 3 * hr(iid, "an", i)))))
        return {"bids": bids, "asks": asks, "ltp": ltp, "volume": st.get("volume")}

    # ------------------------------------------------------------ history API used by MemoryStore
    def dates(self) -> list[str]:
        d, out = self.today, []
        while len(out) < 15:
            if d.weekday() < 5 or d == self.today:
                out.append(d.isoformat())
            d -= timedelta(days=1)
        return out

    def candles(self, iid, tf, frm, to, limit):
        if iid not in self.instruments:
            return []
        inst = self.instruments[iid]
        off = tz_offset_ms("binance" if inst.exchange == "BINANCE" else "nubra")
        step = TIMEFRAMES[tf] * 1000
        to = min(to, int(time.time() * 1000))
        start = max(bucket_start(frm, tf, off), to - step * limit)
        start = bucket_start(start, tf, off)
        out, b = [], start
        samples = 6
        while b < to and len(out) < limit:
            pts = [self.state(iid, min(b + step * k // samples, to - 1))["ltp"] for k in range(samples + 1)]
            s0, s1 = self.state(iid, b), self.state(iid, min(b + step - 1, to - 1))
            out.append({"t": b, "o": pts[0], "h": max(pts), "l": min(pts), "c": pts[-1],
                        "v": max(0, (s1.get("volume") or 0) - (s0.get("volume") or 0)), "oi": s1.get("oi")})
            b += step
        return out

    def series(self, iid, frm, to, res_s):
        if iid not in self.instruments:
            return []
        step = res_s * 1000
        to = min(to, int(time.time() * 1000))
        return [[t, self.state(iid, t)] for t in range(frm - frm % step, to, step)]

    def depth_history(self, iid, frm, to):
        out = []
        to = min(to, int(time.time() * 1000))
        for t in range(frm - frm % 1000, to, 1000):
            b = self.book(iid, t)
            out.append({"ts": t, "bid_px": [x[0] for x in b["bids"]], "bid_qty": [x[1] for x in b["bids"]],
                        "bid_n": [x[2] for x in b["bids"]], "ask_px": [x[0] for x in b["asks"]],
                        "ask_qty": [x[1] for x in b["asks"]], "ask_n": [x[2] for x in b["asks"]], "ltp": b["ltp"]})
        return out


class MockFeed:
    """Streams MockMarket state for the universe at realistic cadences."""
    name = "mock"

    def __init__(self, market: MockMarket, env: str, emit, ids: list[str]):
        self.m, self.env, self.emit = market, env, emit
        self.ids = ids
        self.status = {"state": "stopped", "connected": False, "events": 0, "error": None}
        self._task = None
        self._rnd = random.Random(7)

    def set_ids(self, ids: list[str]) -> None:
        self.ids = ids

    async def _run(self):
        self.status.update(state="streaming", connected=True)
        tick = 0
        now = int(time.time() * 1000)
        for iid in self.ids:     # initial full snapshot (the real option-chain stream sends whole chains)
            inst = self.m.instruments.get(iid)
            if inst is None:
                continue
            st = self.m.state(iid, now)
            src = "binance" if inst.exchange == "BINANCE" else "nubra"
            self.emit(Event(iid, self.env, src, now, now, "greeks", dict(st)))
            if inst.kind != "index":
                self.emit(Event(iid, self.env, src, now, now, "depth", self.m.book(iid, now)))
        while True:
            now = int(time.time() * 1000)
            for iid in self.ids:
                inst = self.m.instruments.get(iid)
                if inst is None:
                    continue
                k = inst.kind
                if k in ("index", "stock"):
                    if tick % 4 == 0:      # ~1 s snapshots (like Nubra index/stock feeds)
                        st = self.m.state(iid, now)
                        self.emit(Event(iid, self.env, "nubra", now, now, "snapshot", st))
                        if k == "stock" and self._rnd.random() < 0.5:
                            self.emit(Event(iid, self.env, "nubra", now, now, "depth", self.m.book(iid, now)))
                    continue
                p = 0.9 if k in ("future", "spot", "perp") else 0.06
                if self._rnd.random() < p:
                    st = self.m.state(iid, now)
                    book = self.m.book(iid, now, 300 if inst.exchange == "BINANCE" and k != "option" else 20)
                    src = "binance" if inst.exchange == "BINANCE" else "nubra"
                    if k == "option":
                        self.emit(Event(iid, self.env, src, now, now, "greeks",
                                        {x: v for x, v in st.items() if x not in ("bid", "ask")}))
                    self.emit(Event(iid, self.env, src, now, now, "depth",
                                    {**book, "ltq": int(1 + 20 * abs(hr(iid, now))), "volume": st.get("volume")}))
                    if k == "future" and "oi" in st:
                        self.emit(Event(iid, self.env, src, now, now, "greeks", {"oi": st["oi"], "prev_oi": st["prev_oi"]}))
            self.status["events"] += 1
            tick += 1
            await asyncio.sleep(0.25)

    def start(self):
        self._task = asyncio.create_task(self._run(), name="mock-feed")

    async def stop(self):
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self.status.update(state="stopped", connected=False)
