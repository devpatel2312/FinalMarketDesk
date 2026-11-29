"""In-memory store (USE_MOCK=1 and tests). Bounded; never touches ClickHouse.

With `synth` (the mock generator) set, ranges with no recorded rows are answered from the
deterministic generator, so History and Charts work offline for any past day.
"""
from __future__ import annotations

import time
from collections import deque
from datetime import datetime

from ..candles import aggregate, tz_offset_ms
from ..models import Event
from ..settings import IST
from .base import NUM

ROW_BUDGET = 1_000_000


class MemoryStore:
    name = "memory"

    def __init__(self, env: str, synth=None, row_budget: int = ROW_BUDGET):
        self.env = env
        self.database = f"memory_{env.lower()}"
        self.synth = synth
        self.row_budget = row_budget
        self.ticks: dict[str, deque] = {}
        self.depth: dict[str, deque] = {}
        self.anchors: dict[tuple, dict] = {}
        self.gap_rows: list[dict] = []
        self.backfill: list[dict] = []
        self.days: dict[tuple, dict] = {}
        self.rows_by_day: dict[tuple, int] = {}
        self.inserted = 0
        self.fail_next = 0          # tests: make the next N inserts raise
        self.sr_event_rows: list[dict] = []
        self.sr_sample_rows: list[dict] = []

    async def init(self) -> None:
        return None

    def _maxlen(self) -> int:
        return max(500, self.row_budget // max(1, len(self.ticks) + 1))

    async def insert_events(self, events: list[Event]) -> int:
        if self.fail_next:
            self.fail_next -= 1
            raise ConnectionError("simulated storage failure")
        ml = self._maxlen()
        for e in events:
            if e.env != self.env:
                raise ValueError(f"refusing to store env={e.env} rows in env={self.env} store")
            day = datetime.fromtimestamp(e.ts_exchange / 1000, IST).date().isoformat()
            k = (day, e.source, "depth" if e.kind == "depth" else "ticks")
            self.rows_by_day[k] = self.rows_by_day.get(k, 0) + 1
            if e.kind == "depth":
                dq = self.depth.setdefault(e.instrument_id, deque(maxlen=3000))
                dq.append({"ts": e.ts_exchange, **e.fields})
            else:
                dq = self.ticks.get(e.instrument_id)
                if dq is None or dq.maxlen < ml // 2:
                    dq = self.ticks[e.instrument_id] = deque(dq or (), maxlen=ml)
                dq.append({"ts": e.ts_exchange, "kind": e.kind, "source": e.source,
                           **{k2: e.fields.get(k2) for k2 in NUM}})
        self.inserted += len(events)
        return len(events)

    async def insert_anchors(self, rows: list[dict]) -> None:
        for r in rows:   # ReplacingMergeTree semantics: last write wins
            self.anchors[(r["trade_date"], r["env"], r["instrument_id"], r["kind"])] = dict(r)

    async def insert_gaps(self, rows: list[dict]) -> None:
        self.gap_rows.extend(rows)

    async def insert_backfill(self, rows: list[dict]) -> None:
        self.backfill.extend(rows)

    def _rows(self, iid: str, frm: int, to: int) -> list[dict] | None:
        dq = self.ticks.get(iid)
        if dq and dq[0]["ts"] <= frm:
            return [r for r in dq if frm <= r["ts"] < to]
        if self.synth is not None:
            return None
        return [r for r in (dq or ()) if frm <= r["ts"] < to]

    async def candles(self, env, iid, tf, frm, to, limit):
        src = "binance" if iid.startswith("BINANCE:") else "nubra"
        rows = self._rows(iid, frm, to)
        if rows is None:
            return self.synth.candles(iid, tf, frm, to, limit)
        return aggregate(rows, tf, tz_offset_ms(src))[-limit:]

    async def series(self, env, ids, frm, to, res_s):
        out = {}
        step = res_s * 1000
        for iid in ids:
            rows = self._rows(iid, frm, to)
            if rows is None:
                out[iid] = self.synth.series(iid, frm, to, res_s)
                continue
            buckets: dict[int, dict] = {}
            for r in rows:
                buckets[r["ts"] - r["ts"] % step] = r
            out[iid] = [[t, {k: v for k, v in r.items() if k in NUM}] for t, r in sorted(buckets.items())]
        return out

    async def last_rows_before(self, env, before_ms, after_ms):
        out = {}
        for iid, dq in self.ticks.items():
            for r in reversed(dq):
                if after_ms <= r["ts"] <= before_ms:
                    out[iid] = r
                    break
        return out

    async def depth_history(self, env, iid, frm, to):
        dq = self.depth.get(iid)
        if (not dq or dq[0]["ts"] > frm) and self.synth is not None:
            return self.synth.depth_history(iid, frm, to)
        return [r for r in (dq or ()) if frm <= r["ts"] <= to]

    async def anchors_for(self, env, trade_date):
        return [r for (d, e, _, _), r in self.anchors.items() if d == trade_date and e == env]

    async def gaps(self, env, limit):
        return [g for g in self.gap_rows if g["env"] == env][-limit:][::-1]

    async def recorded_dates(self, env, prefix):
        days = {d for (d, _, _) in self.rows_by_day}
        if self.synth is not None:
            days |= set(self.synth.dates())
        return sorted(days, reverse=True)

    async def count_day(self, env, day, source):
        return sum(v for (d, s, _), v in self.rows_by_day.items() if d == day and s == source)

    async def mark_day(self, env, day, group, rows, complete):
        self.days[(day, group)] = {"day": day, "group": group, "rows": rows, "complete": complete,
                                   "ts": int(time.time() * 1000)}

    async def recording_days(self, env, limit):
        return sorted(self.days.values(), key=lambda d: d["day"], reverse=True)[:limit]

    async def stats(self, env):
        per: dict[str, dict] = {}
        for (d, _, table), n in self.rows_by_day.items():
            t = per.setdefault(table, {})
            t[d] = t.get(d, 0) + n
        approx = {"ticks": 90, "depth": 260}
        return {"engine": "memory", "database": self.database,
                "tables": {t: [{"day": d, "rows": n, "bytes": n * approx.get(t, 100)} for d, n in sorted(v.items())]
                           for t, v in per.items()}}

    async def insert_sr_events(self, rows: list[dict]) -> None:
        self.sr_event_rows.extend(dict(r) for r in rows)

    async def insert_sr_samples(self, rows: list[dict]) -> None:
        self.sr_sample_rows.extend(dict(r) for r in rows)
        if len(self.sr_sample_rows) > 200_000:
            del self.sr_sample_rows[:50_000]

    async def sr_events(self, env, symbol, expiry, trade_date):
        return sorted((r for r in self.sr_event_rows if r["env"] == env and r["symbol"] == symbol
                       and r["expiry"] == expiry and r["trade_date"] == trade_date), key=lambda r: r["ts"])

    async def sr_samples(self, env, symbol, expiry, trade_date):
        return sorted((r for r in self.sr_sample_rows if r["env"] == env and r["symbol"] == symbol
                       and r["expiry"] == expiry and r["trade_date"] == trade_date), key=lambda r: r["ts"])

    async def close(self) -> None:
        return None


