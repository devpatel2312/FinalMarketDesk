"""Recording schedules (SQLite) and the recorder gate.

Schedule = {group: nubra_india | binance_crypto | custom, instruments (custom only), start_time,
end_time, days (0=Mon..6=Sun), enabled}. reconcile() is called every few seconds AND right after
any save, so saving a schedule inside its window starts recording immediately. On boot the first
reconcile() resumes everything that should be running. nubra_india skips NSE/BSE holidays;
binance_crypto ignores holidays (24/7). When a window ends the day is flushed, verified and marked.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, time
from pathlib import Path

from .tradingcal import is_trading_day

log = logging.getLogger("schedules")
GROUPS = ("nubra_india", "binance_crypto", "custom")


@dataclass
class Schedule:
    id: int | None
    group: str
    start_time: str
    end_time: str
    days: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4])
    enabled: bool = True
    instruments: list[str] = field(default_factory=list)
    name: str = ""

    def validate(self) -> None:
        if self.group not in GROUPS:
            raise ValueError(f"group must be one of {GROUPS}")
        for t in (self.start_time, self.end_time):
            time.fromisoformat(t)
        if not all(isinstance(d, int) and 0 <= d <= 6 for d in self.days):
            raise ValueError("days must be integers 0 (Mon) .. 6 (Sun)")
        if self.group == "custom" and not self.instruments:
            raise ValueError("custom schedules need a list of instruments")

    def window_contains(self, now: datetime, holidays=None, calendar: bool = True) -> bool:
        if not self.enabled or now.weekday() not in self.days:
            return False
        if calendar and self.group == "nubra_india" and not is_trading_day(now.date(), holidays):
            return False
        s, e, t = time.fromisoformat(self.start_time), time.fromisoformat(self.end_time), now.time()
        return s <= t < e if s <= e else (t >= s or t < e)     # supports overnight windows


class ScheduleStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS schedules (id INTEGER PRIMARY KEY AUTOINCREMENT,
            grp TEXT, start_time TEXT, end_time TEXT, days TEXT, enabled INTEGER, instruments TEXT, name TEXT)""")
        self.db.execute("CREATE TABLE IF NOT EXISTS prefs (k TEXT PRIMARY KEY, v TEXT)")
        self.db.commit()

    def seed_defaults(self, mock: bool) -> None:
        if self.list():
            return
        if mock:   # mock market is "open" all day so the UI is alive at any hour
            self.save(Schedule(None, "nubra_india", "00:00", "23:59:59", list(range(7)), True, [], "India (mock)"))
        else:
            self.save(Schedule(None, "nubra_india", "09:15", "15:30", [0, 1, 2, 3, 4], True, [], "India market hours"))
        self.save(Schedule(None, "binance_crypto", "00:00", "23:59:59", list(range(7)), True, [], "Crypto 24/7"))

    def _row(self, r) -> Schedule:
        return Schedule(r[0], r[1], r[2], r[3], json.loads(r[4]), bool(r[5]), json.loads(r[6] or "[]"), r[7] or "")

    def list(self) -> list[Schedule]:
        with self._lock:
            rows = self.db.execute("SELECT id, grp, start_time, end_time, days, enabled, instruments, name "
                                   "FROM schedules ORDER BY id").fetchall()
        return [self._row(r) for r in rows]

    def get(self, sid: int) -> Schedule | None:
        return next((s for s in self.list() if s.id == sid), None)

    def save(self, s: Schedule) -> Schedule:
        s.validate()
        vals = (s.group, s.start_time, s.end_time, json.dumps(s.days), int(s.enabled), json.dumps(s.instruments), s.name)
        with self._lock:
            if s.id is None:
                cur = self.db.execute("INSERT INTO schedules (grp, start_time, end_time, days, enabled, instruments, name) "
                                      "VALUES (?,?,?,?,?,?,?)", vals)
                s.id = cur.lastrowid
            else:
                self.db.execute("UPDATE schedules SET grp=?, start_time=?, end_time=?, days=?, enabled=?, instruments=?, "
                                "name=? WHERE id=?", (*vals, s.id))
            self.db.commit()
        return s

    def delete(self, sid: int) -> bool:
        with self._lock:
            n = self.db.execute("DELETE FROM schedules WHERE id=?", (sid,)).rowcount
            self.db.commit()
        return n > 0


class RecorderGate:
    """Decides which events are persisted, from the set of running schedules."""

    def __init__(self, store: ScheduleStore, holidays=None, on_window_end=None, calendar: bool = True):
        self.store = store
        self.calendar = calendar      # False in mock mode: the synthetic market never closes
        self.holidays = holidays
        self.on_window_end = on_window_end
        self.running: dict[int, Schedule] = {}
        self.started_at: dict[int, int] = {}
        self._groups: set[str] = set()
        self._custom: set[str] = set()

    def reconcile(self, now: datetime) -> dict:
        should = {s.id: s for s in self.store.list() if s.window_contains(now, self.holidays, self.calendar)}
        started = [s for sid, s in should.items() if sid not in self.running]
        ended = [s for sid, s in self.running.items() if sid not in should]
        for s in started:
            self.started_at[s.id] = int(now.timestamp() * 1000)
            log.info("recording started: %s (%s)", s.name or s.group, s.id)
        for s in ended:
            self.started_at.pop(s.id, None)
            log.info("recording window ended: %s (%s)", s.name or s.group, s.id)
            if self.on_window_end:
                self.on_window_end(s, now)
        self.running = should
        self._groups = {s.group for s in should.values()}
        self._custom = {i for s in should.values() if s.group == "custom" for i in s.instruments}
        return {"started": [s.id for s in started], "ended": [s.id for s in ended]}

    def records(self, source: str, iid: str) -> bool:
        if source == "nubra" and "nubra_india" in self._groups:
            return True
        if source == "binance" and "binance_crypto" in self._groups:
            return True
        return iid in self._custom

    def status(self) -> list[dict]:
        return [{**asdict(s), "running": s.id in self.running, "started_at": self.started_at.get(s.id)}
                for s in self.store.list()]
