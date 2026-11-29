"""Day-start anchors: previous close and day open per instrument, held in memory.

Convention: an anchor row's `trade_date` is the day it serves. So for trading day T:
  prev_close(T) = last tick/greeks state at or before 15:30 on prev_trading_day(T)
                  (captured at 15:30:30 on that day and written with trade_date = T)
  day_open(T)   = first update with ts >= 09:15:00 on T
Flags (bitmask):
  LATE_OPEN      first update arrived after 09:16:00
  PARTIAL_DAY    the recorder started after 09:15 (open = first tick seen)
  RECONSTRUCTED  prev_close rebuilt after downtime from the last stored row of the previous day
  FROM_FEED      prev_close taken from the feed's previous-close / previous-OI fields
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time

from .settings import IST
from .tradingcal import next_trading_day, prev_trading_day

log = logging.getLogger("anchors")

LATE_OPEN, PARTIAL_DAY, RECONSTRUCTED, FROM_FEED = 1, 2, 4, 8
FLAG_NAMES = {LATE_OPEN: "late_open", PARTIAL_DAY: "partial_day", RECONSTRUCTED: "reconstructed",
              FROM_FEED: "from_feed"}
FIELDS = ("ltp", "oi", "iv", "delta", "gamma", "theta", "vega")
STORED = ("ltp", "oi", "volume", "bid", "ask", "iv", "delta", "gamma", "theta", "vega")
OPEN_FILL_MS = 60_000      # missing day_open fields are filled from updates in the first 60 s


def flag_names(flags: int) -> list[str]:
    return [n for b, n in FLAG_NAMES.items() if flags & b]


def _ms(d: date, t: time) -> int:
    return int(datetime.combine(d, t, IST).timestamp() * 1000)


def pct(cur, base):
    if cur is None or base in (None, 0):
        return None
    return (cur - base) / abs(base) * 100


class AnchorBook:
    def __init__(self, env: str, open_t: time = time(9, 15), close_t: time = time(15, 30),
                 holidays=None, india_only: bool = True):
        self.env = env
        self.open_t, self.close_t = open_t, close_t
        self.late_t = time(open_t.hour, open_t.minute + 1) if open_t.minute < 59 else time(open_t.hour + 1, 0)
        self.holidays = holidays
        self.india_only = india_only
        self.trade_date: date | None = None
        self.started_at_ms: int | None = None
        self.prev_close: dict[str, dict] = {}
        self.day_open: dict[str, dict] = {}
        self.last_in_session: dict[str, dict] = {}   # latest state with ts <= close
        self.pending_writes: list[dict] = []

    # ------------------------------------------------------------ lifecycle
    def start_day(self, d: date, started_at_ms: int) -> None:
        if self.trade_date != d:
            self.trade_date = d
            self.prev_close, self.day_open, self.last_in_session = {}, {}, {}
        self.started_at_ms = started_at_ms

    def load(self, rows: list[dict]) -> None:
        """Rows from store.anchors_for(env, trade_date)."""
        for r in rows:
            (self.prev_close if r["kind"] == "prev_close" else self.day_open)[r["instrument_id"]] = dict(r)

    def reconstruct_prev_close(self, last_rows: dict[str, dict]) -> int:
        """last_rows: store.last_rows_before(prev day 15:30) -> {iid: row}. Fills only missing ones."""
        n = 0
        for iid, r in last_rows.items():
            if iid in self.prev_close:
                continue
            self._set("prev_close", iid, r.get("ts") or 0, r, RECONSTRUCTED)
            n += 1
        return n

    def coverage(self, ids) -> dict:
        ids = list(ids)
        n = max(1, len(ids))
        return {"instruments": len(ids),
                "prev_close_pct": round(sum(1 for i in ids if i in self.prev_close) / n * 100, 1),
                "day_open_pct": round(sum(1 for i in ids if i in self.day_open) / n * 100, 1)}

    # ------------------------------------------------------------ live updates
    def _set(self, kind: str, iid: str, ts: int, state: dict, flags: int) -> dict:
        row = {"trade_date": self.trade_date.isoformat(), "env": self.env, "instrument_id": iid, "kind": kind,
               "ts": int(ts), "flags": flags, **{k: state.get(k) for k in STORED}}
        (self.prev_close if kind == "prev_close" else self.day_open)[iid] = row
        self.pending_writes.append(row)
        return row

    def on_update(self, iid: str, ts: int, state: dict, source: str = "nubra") -> None:
        """Called with the merged state after every update of an instrument."""
        if self.trade_date is None or (self.india_only and source == "binance"):
            return
        d = self.trade_date
        open_ms, close_ms = _ms(d, self.open_t), _ms(d, self.close_t)
        if ts < open_ms or ts > close_ms:
            return
        self.last_in_session[iid] = {**{k: state.get(k) for k in STORED}, "ts": ts}
        cur = self.day_open.get(iid)
        if cur is None:
            flags = 0
            if ts > _ms(d, self.late_t):
                flags |= LATE_OPEN
            if self.started_at_ms is not None and self.started_at_ms > open_ms:
                flags |= PARTIAL_DAY
            self._set("day_open", iid, ts, state, flags)
        elif ts - cur["ts"] <= OPEN_FILL_MS and any(cur.get(k) is None and state.get(k) is not None for k in STORED):
            for k in STORED:
                if cur.get(k) is None and state.get(k) is not None:
                    cur[k] = state[k]
            self.pending_writes.append(cur)
        if iid not in self.prev_close and (state.get("prev_close") or state.get("prev_oi")):
            self._set("prev_close", iid, open_ms - 1,
                      {"ltp": state.get("prev_close"), "oi": state.get("prev_oi")}, FROM_FEED)

    def capture_session_end(self) -> list[dict]:
        """At 15:30:30: persist each instrument's last in-session state as next day's prev_close."""
        if self.trade_date is None:
            return []
        nxt = next_trading_day(self.trade_date, self.holidays).isoformat()
        rows = [{"trade_date": nxt, "env": self.env, "instrument_id": iid, "kind": "prev_close",
                 "ts": int(s["ts"]), "flags": 0, **{k: s.get(k) for k in STORED}}
                for iid, s in self.last_in_session.items()]
        self.pending_writes.extend(rows)
        return rows

    def drain_writes(self) -> list[dict]:
        w, self.pending_writes = self.pending_writes, []
        return w

    # ------------------------------------------------------------ enrichment
    def enrich(self, iid: str, cur: dict) -> dict:
        po, pc = self.day_open.get(iid), self.prev_close.get(iid)
        out = {"prev_close": _pub(pc), "day_open": _pub(po),
               "chg_from_open": changes(cur, po), "chg_from_prev": changes(cur, pc)}
        return out

    def prev_day(self) -> date | None:
        return prev_trading_day(self.trade_date, self.holidays) if self.trade_date else None


def _pub(a: dict | None) -> dict | None:
    if not a:
        return None
    return {**{k: a.get(k) for k in FIELDS}, "ts": a.get("ts"), "flags": flag_names(a.get("flags") or 0)}


def changes(cur: dict, base: dict | None) -> dict | None:
    if not base:
        return None
    out = {}
    for k in FIELDS:
        c, b = cur.get(k), base.get(k)
        out[k] = None if c is None or b is None else c - b
        out[k + "_pct"] = pct(c, b)
    return out


def oi_weighted_totals(rows: list[dict], basis: str = "chg_from_open") -> dict:
    """sum(change x OI) per side and net, for chain-level greek shifts.
    rows: chain rows with row['ce'|'pe'] = {'oi':..., basis: {...}}"""
    out = {}
    for side in ("ce", "pe"):
        tot = {k: 0.0 for k in ("iv", "delta", "gamma", "theta", "vega")}
        for r in rows:
            leg = r.get(side)
            if not leg or not leg.get(basis):
                continue
            oi = leg.get("oi") or 0
            for k in tot:
                v = leg[basis].get(k)
                if v is not None:
                    tot[k] += v * oi
        out[side] = tot
    out["net"] = {k: out["pe"][k] - out["ce"][k] for k in out["ce"]}
    return out
