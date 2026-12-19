"""Runs one SREngine per (symbol, active expiry, basis) on the live chain (docs/SR_SPEC.md).

Every second: read OI / volume of the chain from LiveState, evaluate, keep the day's changes
in memory (for the events drawer) and raise alerts. Nothing is stored: after a restart the first live
update becomes the baseline (flag `first_live`). A day begins with its market open: what the chain still showed of the day
before is neither the start of today's levels nor listed.
"""
from __future__ import annotations

import logging
import time
from collections import deque
from datetime import date, datetime

from .chain import nearest_future, options_of, spot_id
from .settings import IST
from .sr_engine import SRConfig, SREngine
from .sr_states import ALERT_STATES, STATES

log = logging.getLogger("sr")
MAX_EVENTS = 5000          # per engine and day


class SRManager:
    def __init__(self, core):
        self.core = core
        s = core.s
        self.cfg = SRConfig.from_dict(s.c("sr", default={}))
        self.default_basis = s.c("sr", "basis", default="spot")
        self.alert_kinds = set(s.c("sr", "alerts", default=["support_shift_down", "support_shift_up",
                                                             "resistance_shift_up", "resistance_shift_down", "confusion"]))
        self.engines: dict[str, SREngine] = {}
        self.events: dict[str, deque] = {}
        self.alerts: dict[str, deque] = {}
        self._opts: dict[str, list] = {}
        self._opts_master = None
        self._day = ""

    @staticmethod
    def key(symbol: str, expiry: str, basis: str) -> str:
        return f"{symbol}|{expiry}|{basis}"

    # ------------------------------------------------------------- data from live state
    def _instruments(self, symbol: str, expiry: str) -> list:
        # the master is replaced when it (re)loads, so the cache follows it; an empty result is never cached
        if self._opts_master is not self.core.master.items:
            self._opts, self._opts_master = {}, self.core.master.items
        k = f"{symbol}|{expiry}"
        if k not in self._opts:
            got = options_of(self.core.master, symbol, date.fromisoformat(expiry))
            if not got:
                return []
            self._opts[k] = got
        return self._opts[k]

    def _vals(self, symbol: str, expiry: str) -> tuple[dict, dict]:
        calls, puts = {}, {}
        get, opened = self.core.live.snapshot, self.core.opened_at(symbol) or 0
        for o in self._instruments(symbol, expiry):
            st = get(o.instrument_id)
            if st:
                # no update since the open: OI carries over, volume starts again at zero
                vol = float(st.get("volume") or 0) if (st.get("ts") or 0) >= opened else 0.0
                (calls if o.option_type == "CE" else puts)[o.strike] = (float(st.get("oi") or 0), vol)
        return calls, puts

    def _price(self, symbol: str, basis: str) -> float | None:
        get = self.core.live.snapshot
        sid = spot_id(self.core.master, symbol)
        if basis == "future" or sid is None:          # MCX: no spot, the nearest future is the price
            f = nearest_future(self.core.master, symbol, datetime.now(IST).date())
            if f and (get(f.instrument_id) or {}).get("ltp"):
                return get(f.instrument_id)["ltp"]
        return (get(sid) or {}).get("ltp") if sid else None

    # ------------------------------------------------------------- engines
    def tracked(self) -> list[tuple[str, str, str]]:
        u = self.core.universe
        if u is None:
            return []
        out = [(sym, e, self.default_basis) for sym, expiries in u.active_expiries.items() for e in expiries]
        seen = {self.key(*t) for t in out}
        out += [tuple(k.split("|")) for k in self.engines if k not in seen]     # engines created on demand
        return out

    def engine(self, symbol: str, expiry: str, basis: str) -> SREngine | None:
        k = self.key(symbol, expiry, basis)
        e = self.engines.get(k)
        if e is None:
            insts = self._instruments(symbol, expiry)
            if not insts:
                return None      # instruments not loaded yet: create the engine once they are
            e = self.engines[k] = SREngine(symbol, expiry, basis, self.core.env, self.cfg)
            e.set_step([o.strike for o in insts])
        return e

    def tick(self) -> None:
        now = int(time.time() * 1000)
        today = datetime.now(IST).date().isoformat()
        if today != self._day:                        # new day: fresh engines and history
            self._day = today
            self.engines.clear()
            self.events.clear()
        for symbol, expiry, basis in self.tracked():
            e = self.engine(symbol, expiry, basis)
            price = self._price(symbol, basis) if e is not None else None
            if not price:
                continue
            calls, puts = self._vals(symbol, expiry)
            if not calls and not puts:
                continue
            k, opened = self.key(symbol, expiry, basis), self.core.opened_at(symbol)
            if opened and 0 < e.last_eval < opened:        # it ran before the open, on yesterday's values
                self.engines.pop(k)
                self.events.pop(k, None)
                e = self.engine(symbol, expiry, basis)
            events = e.evaluate(calls, puts, price, now, today)
            rows = e.changes()
            if self.core.market_open_for_symbol(symbol):
                self.events.setdefault(k, deque(maxlen=MAX_EVENTS)).extend(rows)
            self._alerts(e, events)

    def _alerts(self, e: SREngine, events: list[dict]) -> None:
        for ev in events:
            if ev["kind"] in ("CONFUSION_START", "CONFUSION_END"):
                kind = "confusion"
            elif ev["kind"] in ("LEADER_CHANGE", "LEAN_CHANGE", "RETAKE"):
                kind = ALERT_STATES.get(ev.get("state_code") or "")
            else:
                kind = None
            if not kind or kind not in self.alert_kinds:
                continue
            label = {"CONFUSION_START": "Confusion started", "CONFUSION_END": "Confusion ended"}.get(
                ev["kind"]) or STATES[ev["state_code"]][1]
            text = f"{e.symbol} {e.expiry}: {label}" + (f" at {ev['strike']:,.0f}" if ev.get("strike") else "") \
                + (f" (level {ev['level']})" if ev.get("level", 0) > 1 else "") + f" - {datetime.fromtimestamp(ev['ts'] / 1000, IST):%H:%M}"
            k = self.key(e.symbol, e.expiry, e.basis)
            self.alerts.setdefault(k, deque(maxlen=20)).append({"ts": ev["ts"], "kind": kind, "text": text})
            self.core.alerter.alert(f"sr:{k}:{kind}:{ev.get('level')}", text, level="info")

    # ------------------------------------------------------------- API views
    def current(self, symbol: str, expiry: str, basis: str) -> dict | None:
        e = self.engine(symbol, expiry, basis)
        if e is None:
            return None
        if e.price is None:     # never evaluated yet (e.g. on-demand basis): evaluate once now
            price = self._price(symbol, basis)
            calls, puts = self._vals(symbol, expiry)
            if price and (calls or puts):
                e.evaluate(calls, puts, price, int(time.time() * 1000), datetime.now(IST).date().isoformat())
        out = e.current(int(time.time() * 1000))
        out["alerts"] = list(self.alerts.get(self.key(symbol, expiry, basis), []))
        return out

    def ws_payload(self, key: str):
        """(signature, payload) for the WS 'sr' channel; None if the engine does not exist yet."""
        e = self.engines.get(key)
        if e is None or e.price is None:
            return None
        cur = e.current(int(time.time() * 1000))
        cur["alerts"] = list(self.alerts.get(key, []))
        return (e.signature(), len(cur["alerts"])), cur

    def day_events(self, symbol: str, expiry: str) -> dict:
        """Today's changes of the levels, oldest first (kept in memory since the app started)."""
        k = self.key(symbol, expiry, self.default_basis)
        return {"symbol": symbol, "expiry": expiry, "date": self._day, "events": list(self.events.get(k, []))}
