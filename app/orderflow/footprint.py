"""Footprint: executed delta-weighted volume per candle per price bucket, split by index direction
(docs/SPEC.md "FOOTPRINT", "TRADE / CONSUMPTION DETECTION", "CANDLE PROFILE" §3).

Per cell: bearish (sell-aggressor as seen by the index - CE bid / PE ask traded, RED, left column) and
bullish (CE ask / PE bid traded, GREEN, right) quantity x |delta| (lots x |delta| by default), the raw
quantity, trade count, the 50/50-split share, consumed ask/bid order counts, cancelled quantity, the CE vs
PE split and the top contributing options (expiry / strike / type) for the tooltip.

Cells are kept per expiry as well as combined, so the expiry filter applies to the footprint exactly as it
does to the ladder and the candle profile (`CandleFlow.view(expiries)`). Candles we never captured are
reported as "no_orderflow".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .candles import bucket_start

CAPTURED, NO_ORDERFLOW = "captured", "no_orderflow"
TOP_CONTRIB = 5


@dataclass(slots=True)
class Cell:
    bear_dq: float = 0.0
    bull_dq: float = 0.0
    bear_qty: float = 0.0
    bull_qty: float = 0.0
    trades: int = 0
    unknown_dq: float = 0.0          # part of bear/bull that came from a 50/50 split (flagged)
    ask_orders_consumed: float = 0.0
    bid_orders_consumed: float = 0.0
    cancelled_qty: float = 0.0
    cancelled_dq: float = 0.0
    ce_bull: float = 0.0             # CE vs PE split of bull / bear dq
    ce_bear: float = 0.0
    pe_bull: float = 0.0
    pe_bear: float = 0.0
    contrib: dict = field(default_factory=dict)   # "YYYY-MM-DD strike CE|PE" -> dq
    bull_val: float = 0.0            # traded premium value in Rs (option price x units), same split as bull / bear dq
    bear_val: float = 0.0

    @property
    def total(self) -> float:
        return self.bear_dq + self.bull_dq

    def merge(self, o: "Cell") -> None:
        for f in ("bear_dq", "bull_dq", "bear_qty", "bull_qty", "trades", "unknown_dq", "ask_orders_consumed",
                  "bid_orders_consumed", "cancelled_qty", "cancelled_dq", "ce_bull", "ce_bear", "pe_bull", "pe_bear",
                  "bull_val", "bear_val"):
            setattr(self, f, getattr(self, f) + getattr(o, f))
        for k, v in o.contrib.items():
            self.contrib[k] = self.contrib.get(k, 0.0) + v

    def imbalance(self, ratio: float, min_dq: float = 0.0) -> str | None:
        """'bull' / 'bear' when one side is >= ratio x the other (and above min_dq)."""
        if self.bull_dq > min_dq and self.bull_dq >= ratio * self.bear_dq and self.bull_dq > 0:
            return "bull"
        if self.bear_dq > min_dq and self.bear_dq >= ratio * self.bull_dq and self.bear_dq > 0:
            return "bear"
        return None

    def to_dict(self, ratio: float, min_dq: float = 0.0) -> dict:
        top = sorted(self.contrib.items(), key=lambda kv: -kv[1])[:TOP_CONTRIB]
        return {"bear": round(self.bear_dq, 3), "bull": round(self.bull_dq, 3), "bear_qty": self.bear_qty,
                "bull_qty": self.bull_qty, "trades": self.trades, "unknown": round(self.unknown_dq, 3),
                "ask_orders": round(self.ask_orders_consumed, 2), "bid_orders": round(self.bid_orders_consumed, 2),
                "cancel_qty": self.cancelled_qty, "cancel_dq": round(self.cancelled_dq, 3),
                "ce": {"bull": round(self.ce_bull, 3), "bear": round(self.ce_bear, 3)},
                "pe": {"bull": round(self.pe_bull, 3), "bear": round(self.pe_bear, 3)},
                "val": {"bull": round(self.bull_val, 2), "bear": round(self.bear_val, 2)},
                "top": [[k, round(v, 3)] for k, v in top],
                "imb": self.imbalance(ratio, min_dq)}


@dataclass
class CandleFlow:
    ts_ms: int
    tf: str
    cells: dict[float, Cell] = field(default_factory=dict)            # all expiries
    by_exp: dict[str, dict[float, Cell]] = field(default_factory=dict)  # expiry (ISO) -> cells
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    status: str = CAPTURED
    backfilled: bool = False          # includes trades rebuilt from 1-second history
    hist_px: bool = False             # close comes from history (a live tick replaces it)
    filtered: bool = True             # False when per-expiry cells are unknown

    def cell(self, px: float, expiry: str | None = None) -> Cell:
        c = self.cells.get(px)
        if c is None:
            c = self.cells[px] = Cell()
        return c

    def exp_cell(self, px: float, expiry: str) -> Cell:
        d = self.by_exp.setdefault(expiry, {})
        c = d.get(px)
        if c is None:
            c = d[px] = Cell()
        return c

    def tick(self, px: float) -> None:
        self.hist_px = False
        if self.open is None:
            self.open = self.high = self.low = px
        self.high, self.low, self.close = max(self.high, px), min(self.low, px), px

    def view(self, expiries=None) -> "CandleFlow":
        """This candle restricted to the given expiries (dates or ISO strings); itself when None."""
        if not expiries:
            return self
        want = {e if isinstance(e, str) else e.isoformat() for e in expiries}
        if not self.by_exp and self.cells:            # no per-expiry data recorded: cannot filter
            v = CandleFlow(self.ts_ms, self.tf, self.cells, {}, self.open, self.high, self.low, self.close, self.status)
            v.filtered = False
            v.backfilled = self.backfilled
            return v
        cells: dict[float, Cell] = {}
        for e, d in self.by_exp.items():
            if e not in want:
                continue
            for px, c in d.items():
                cells.setdefault(px, Cell()).merge(c)
        return CandleFlow(self.ts_ms, self.tf, cells, {}, self.open, self.high, self.low, self.close, self.status,
                          self.backfilled)

    @property
    def volume(self) -> float:
        return sum(c.total for c in self.cells.values())

    @property
    def delta(self) -> float:
        return sum(c.bull_dq - c.bear_dq for c in self.cells.values())

    @property
    def poc(self) -> float | None:
        traded = [(c.total, px) for px, c in self.cells.items() if c.total > 0]
        return max(traded)[1] if traded else None

    def to_dict(self, ratio: float, min_dq: float = 0.0) -> dict:
        d = {"t": self.ts_ms, "tf": self.tf, "status": self.status,
             "o": self.open, "h": self.high, "l": self.low, "c": self.close,
             "volume": round(self.volume, 3), "delta": round(self.delta, 3), "poc": self.poc,
             "cells": {str(px): c.to_dict(ratio, min_dq) for px, c in sorted(self.cells.items())}}
        if self.backfilled:
            d["backfilled"] = True
        if not self.filtered:
            d["expiry_filter"] = "unavailable"
        return d


class FootprintStore:
    """Footprint candles for one underlying, every configured timeframe at once."""

    def __init__(self, timeframes: list[str], imbalance_ratio: float, imbalance_min_dq: float = 0.0,
                 session_tz: str = "Asia/Kolkata"):
        self.tfs = list(timeframes)
        self.ratio, self.min_dq = imbalance_ratio, imbalance_min_dq
        self.candles: dict[str, dict[int, CandleFlow]] = {tf: {} for tf in self.tfs}
        self.tz = ZoneInfo(session_tz)
        # session date (local) -> expiry -> [bull dq, bear dq, bull Rs, bear Rs]
        self.sessions: dict[str, dict[str, list[float]]] = {}
        self.dirty: set[tuple[str, int]] = set()          # (tf, candle ts) changed since last take_dirty()

    def _candles(self, ts_ms: int):
        for tf in self.tfs:
            b = bucket_start(ts_ms, tf)
            c = self.candles[tf].get(b)
            if c is None:
                c = self.candles[tf][b] = CandleFlow(b, tf)
            self.dirty.add((tf, b))
            yield c

    def session_key(self, ts_ms: int) -> str:
        return datetime.fromtimestamp(ts_ms / 1000, timezone.utc).astimezone(self.tz).date().isoformat()

    # ---------------------------------------------------------------------------------- writes
    @staticmethod
    def _add(cell: Cell, direction: int, dq: float, qty: float, ask_orders: float, bid_orders: float,
             opt: str | None, contrib: str | None, val: float = 0.0) -> None:
        if direction > 0:
            cell.bull_dq += dq; cell.bull_qty += qty
        elif direction < 0:
            cell.bear_dq += dq; cell.bear_qty += qty
        else:
            cell.bull_dq += dq / 2; cell.bear_dq += dq / 2
            cell.bull_qty += qty / 2; cell.bear_qty += qty / 2
            cell.unknown_dq += dq
        bull = dq if direction > 0 else dq / 2 if direction == 0 else 0.0
        bear = dq if direction < 0 else dq / 2 if direction == 0 else 0.0
        share = 1.0 if direction > 0 else 0.0 if direction < 0 else 0.5
        cell.bull_val += val * share
        cell.bear_val += val * (1.0 - share)
        if opt == "CE":
            cell.ce_bull += bull; cell.ce_bear += bear
        elif opt == "PE":
            cell.pe_bull += bull; cell.pe_bear += bear
        if contrib:
            cell.contrib[contrib] = cell.contrib.get(contrib, 0.0) + dq
        cell.trades += 1
        cell.ask_orders_consumed += ask_orders
        cell.bid_orders_consumed += bid_orders

    def on_price(self, ts_ms: int, px: float) -> None:
        for c in self._candles(ts_ms):
            c.tick(px)

    def _day(self, ts_ms: int, direction: int, dq: float, val: float, expiry: str | None) -> None:
        x = self.sessions.setdefault(self.session_key(ts_ms), {}).setdefault(expiry or "", [0.0, 0.0, 0.0, 0.0])
        bull = 1.0 if direction > 0 else 0.0 if direction < 0 else 0.5
        x[0] += dq * bull; x[1] += dq * (1 - bull); x[2] += val * bull; x[3] += val * (1 - bull)

    def add_trade(self, ts_ms: int, bucket_px: float, direction: int, dq: float, qty: float,
                  ask_orders: float = 0.0, bid_orders: float = 0.0, expiry: str | None = None,
                  opt: str | None = None, contrib: str | None = None, val: float = 0.0) -> None:
        """direction +1 bullish, -1 bearish, 0 unknown (split 50/50 between both columns, flagged)."""
        for c in self._candles(ts_ms):
            self._add(c.cell(bucket_px), direction, dq, qty, ask_orders, bid_orders, opt, contrib, val)
            if expiry:
                self._add(c.exp_cell(bucket_px, expiry), direction, dq, qty, ask_orders, bid_orders, opt, contrib, val)
        self._day(ts_ms, direction, dq, val, expiry)

    def _quiet(self, ts_ms: int):
        """Candles of every timeframe at ts_ms without marking them changed (history: clients reload instead)."""
        for tf in self.tfs:
            b = bucket_start(ts_ms, tf)
            c = self.candles[tf].get(b)
            if c is None:
                c = self.candles[tf][b] = CandleFlow(b, tf)
            yield c

    def add_history(self, ts_ms: int, bucket_px: float, direction: int, dq: float, qty: float, trades: int, expiry: str,
                    opt: str, contrib: str, val: float) -> None:
        for c in self._quiet(ts_ms):
            c.backfilled = True
            for cell in (c.cell(bucket_px), c.exp_cell(bucket_px, expiry)):
                self._add(cell, direction, dq, qty, 0.0, 0.0, opt, contrib, val)
                cell.trades += trades - 1
        self._day(ts_ms, direction, dq, val, expiry)

    def add_history_price(self, ts_ms: int, o: float, h: float, l: float, cl: float) -> None:
        """One minute of underlying prices, called in time order; a live close always wins."""
        for c in self._quiet(ts_ms):
            live = c.close is not None and not c.hist_px
            if c.open is None or ts_ms == c.ts_ms:
                c.open = o
            c.high = h if c.high is None else max(c.high, h)
            c.low = l if c.low is None else min(c.low, l)
            if not live:
                c.close, c.hist_px = cl, True

    def add_cancel(self, ts_ms: int, bucket_px: float, qty: float, dq: float, expiry: str | None = None) -> None:
        for c in self._candles(ts_ms):
            for cell in (c.cell(bucket_px), c.exp_cell(bucket_px, expiry) if expiry else None):
                if cell is not None:
                    cell.cancelled_qty += qty
                    cell.cancelled_dq += dq

    # ----------------------------------------------------------------------------------- reads
    def candle(self, tf: str, ts_ms: int) -> CandleFlow | None:
        return self.candles[tf].get(bucket_start(ts_ms, tf))

    def series(self, tf: str, start_ms: int = 0, end_ms: int | None = None) -> list[CandleFlow]:
        return [c for t, c in sorted(self.candles[tf].items()) if t >= start_ms and (end_ms is None or t <= end_ms)]

    def status(self, tf: str, candle_ts: list[int]) -> dict[int, str]:
        """captured for candles we hold, no_orderflow for every other candle."""
        have = self.candles[tf]
        return {t: (have[t].status if t in have else NO_ORDERFLOW) for t in candle_ts}

    def day_totals(self, expiries=None) -> dict | None:
        """Buy / sell / delta / Rs value of the newest session held (today, or the last one when the market is closed),
        backfilled and live trades together; None before the first trade."""
        if not self.sessions:
            return None
        day = max(self.sessions)
        want = {e if isinstance(e, str) else e.isoformat() for e in expiries} if expiries else None
        rows = [x for e, x in self.sessions[day].items() if want is None or e in want]
        bull, bear, bv, sv = (sum(x[i] for x in rows) for i in range(4))
        return {"date": day, "buy": round(bull, 2), "sell": round(bear, 2), "delta": round(bull - bear, 2),
                "buy_val": round(bv), "sell_val": round(sv)}

    def day_line(self, expiries=None) -> list[list]:
        """[end of the minute, buy - sell (lots x |delta|), buy - sell (Rs)], added up since the start of the newest session."""
        if not self.sessions or "1m" not in self.candles:
            return []
        day, out, dq, rs = max(self.sessions), [], 0.0, 0.0
        for ts in sorted(self.candles["1m"]):
            if self.session_key(ts) != day:
                continue
            cells = list(self.candles["1m"][ts].view(expiries).cells.values())
            dq += sum(c.bull_dq - c.bear_dq for c in cells)
            rs += sum(c.bull_val - c.bear_val for c in cells)
            out.append([ts + 60_000, round(dq, 2), round(rs)])
        return out

    def take_dirty(self) -> set[tuple[str, int]]:
        d, self.dirty = self.dirty, set()
        return d
