"""Runs one SREngine per (index, active expiry, basis) inside the recorder.

Every second: read OI/volume for the chain from LiveState, evaluate, queue sr_events / sr_samples
for storage, raise alerts. Engines are seeded at first use from today's stored events (restart
recovery) or else from the prev_close anchors (baseline), so the state path always starts at the
previous close.
"""
from __future__ import annotations

import logging
import time
from collections import deque
from datetime import date, datetime

from .anchors import FROM_FEED, RECONSTRUCTED
from .chain import nearest_future, options_of, spot_id
from .settings import IST
from .sr_engine import SRConfig, SREngine
from .sr_states import ALERT_STATES, STATES
from .sr_story import build_story, hhmm

log = logging.getLogger("sr")


class SRManager:
    def __init__(self, rec):
        self.rec = rec
        self.cfg = SRConfig.from_dict(rec.s.c("sr", default={}))
        self.default_basis = rec.s.c("sr", "basis", default="spot")
        self.alert_kinds = set(rec.s.c("sr", "alerts", default=["support_shift_down", "support_shift_up",
                                                                 "resistance_shift_up", "resistance_shift_down",
                                                                 "confusion"]))
        self.engines: dict[str, SREngine] = {}
        self.opts: dict[str, list] = {}
        self._opts_master = None        # the master.items dict the cache was built from
        self.pending_events: list[dict] = []
        self.pending_samples: list[dict] = []
        self.alerts: dict[str, deque] = {}
        self._seeding: set[str] = set()
        # USE_MOCK only: scripted walk through every state (docs/SR_SPEC.md section 2)
        self.scenario = None
        if rec.s.use_mock:
            from .sr_scenario import ScenarioPlayer
            self.scenario = ScenarioPlayer(rec.env)

    @staticmethod
    def key(symbol: str, expiry: str, basis: str) -> str:
        return f"{symbol}|{expiry}|{basis}"

    # ------------------------------------------------------------- data from live state
    def _instruments(self, symbol: str, expiry: str) -> list:
        # The master is replaced when it (re)loads - e.g. Nubra comes up after crypto at startup, or the
        # daily reload - so the cache follows it. An empty result is never cached: an early request
        # (before Nubra's instruments arrive) must not pin "no options" for the rest of the day.
        if self._opts_master is not self.rec.master.items:
            self.opts, self._opts_master = {}, self.rec.master.items
        k = f"{symbol}|{expiry}"
        if k not in self.opts:
            got = options_of(self.rec.master, symbol, date.fromisoformat(expiry))
            if not got:
                return []
            self.opts[k] = got
        return self.opts[k]

    def _vals(self, symbol: str, expiry: str, get) -> tuple[dict, dict]:
        calls, puts = {}, {}
        for o in self._instruments(symbol, expiry):
            st = get(o.instrument_id)
            if not st:
                continue
            v = (float(st.get("oi") or 0), float(st.get("volume") or 0))
            (calls if o.option_type == "CE" else puts)[o.strike] = v
        return calls, puts

    def _price(self, symbol: str, basis: str, get) -> float | None:
        if basis == "future":
            f = nearest_future(self.rec.master, symbol, datetime.now(IST).date())
            if f and (get(f.instrument_id) or {}).get("ltp"):
                return get(f.instrument_id)["ltp"]
        sid = spot_id(self.rec.master, symbol)
        return (get(sid) or {}).get("ltp") if sid else None

    # ------------------------------------------------------------- engines
    def tracked(self) -> list[tuple[str, str, str]]:
        u = self.rec.universe
        if u is None:
            return []
        indices = self.rec.s.c("india", "indices", default=[])
        out = [(sym, e, self.default_basis) for sym in indices for e in u.active_expiries.get(sym, [])]
        # plus every engine created on demand (crypto chains, the other basis) so they keep updating
        seen = {self.key(*t) for t in out}
        out += [tuple(k.split("|")) for k in self.engines if k not in seen]
        return out

    async def engine(self, symbol: str, expiry: str, basis: str) -> SREngine | None:
        k = self.key(symbol, expiry, basis)
        e = self.engines.get(k)
        if e is not None or k in self._seeding:
            return e
        insts = self._instruments(symbol, expiry)
        if not insts:
            return None     # instruments not loaded yet: create the engine once they are (not a dead one now)
        self._seeding.add(k)
        try:
            e = SREngine(symbol, expiry, basis, self.rec.env, self.cfg)
            e.set_step([o.strike for o in insts])
            today = datetime.now(IST).date().isoformat()
            stored = await self.rec.store.sr_events(self.rec.env, symbol, expiry, today) if basis == self.default_basis else []
            if stored:
                e.restore(stored)
                log.info("S/R %s restored from %d events", k, len(stored))
            else:
                self._seed_baseline(e, symbol, expiry, today)
            self.engines[k] = e
            return e
        finally:
            self._seeding.discard(k)

    def _seed_baseline(self, e: SREngine, symbol: str, expiry: str, today: str) -> None:
        """Baseline from the prev_close anchors (OI + volume at the previous close)."""
        pc = self.rec.anchors.prev_close
        if not pc:
            return      # no anchors: the first live update becomes the baseline (flagged first_live)
        calls, puts = self._vals(symbol, expiry, lambda iid: pc.get(iid))
        sid = spot_id(self.rec.master, symbol)
        price = (pc.get(sid) or {}).get("ltp") if sid else None
        if not (calls or puts) or not price:
            return
        flags = [(pc.get(o.instrument_id) or {}).get("flags") or 0 for o in self._instruments(symbol, expiry)]
        recon = any(f & (RECONSTRUCTED | FROM_FEED) for f in flags)
        ts = max([(pc.get(o.instrument_id) or {}).get("ts") or 0 for o in self._instruments(symbol, expiry)] or [0])
        ev = e.seed_baseline(calls, puts, price, ts or int(time.time() * 1000), today, reconstructed=recon)
        if e.basis == self.default_basis:
            self.pending_events += ev

    # ------------------------------------------------------------- every second
    async def tick(self) -> None:
        if self.scenario is not None:
            self.scenario.tick()
        now = int(time.time() * 1000)
        today = datetime.now(IST).date().isoformat()
        get = self.rec.live.snapshot
        for symbol, expiry, basis in self.tracked():
            e = await self.engine(symbol, expiry, basis)
            if e is None:
                continue
            price = self._price(symbol, basis, get)
            if not price:
                continue
            calls, puts = self._vals(symbol, expiry, get)
            if not calls and not puts:
                continue
            events = e.evaluate(calls, puts, price, now, today)
            if basis == self.default_basis:
                self.pending_events += events
                self.pending_samples += e.samples(now)
            self._alerts(e, events)

    def _alerts(self, e: SREngine, events: list[dict]) -> None:
        for ev in events:
            kind = None
            if ev["kind"] in ("CONFUSION_START", "CONFUSION_END"):
                kind = "confusion"
            elif ev["kind"] in ("LEADER_CHANGE", "LEAN_CHANGE", "RETAKE"):
                kind = ALERT_STATES.get(ev.get("state_code") or "")
            if not kind or kind not in self.alert_kinds:
                continue
            label = "Confusion started" if ev["kind"] == "CONFUSION_START" else "Confusion ended" \
                if ev["kind"] == "CONFUSION_END" else STATES[ev["state_code"]][1]
            text = f"{e.symbol} {e.expiry}: {label}" + (f" at {ev['strike']:,.0f}" if ev.get("strike") else "") \
                + (f" (level {ev['level']})" if ev.get("level", 0) > 1 else "") + f" - {hhmm(ev['ts'])}"
            k = self.key(e.symbol, e.expiry, e.basis)
            self.alerts.setdefault(k, deque(maxlen=20)).append({"ts": ev["ts"], "kind": kind, "text": text})
            self.rec.alerter.alert(f"sr:{k}:{kind}:{ev.get('level')}", text, level="info")

    async def flush(self) -> None:
        if self.pending_events:
            rows, self.pending_events = self.pending_events, []
            try:
                await self.rec.store.insert_sr_events(rows)
            except Exception as ex:
                self.pending_events = rows + self.pending_events
                log.warning("sr_events insert failed (kept for retry): %s", ex)
        if self.pending_samples:
            rows, self.pending_samples = self.pending_samples, []
            try:
                await self.rec.store.insert_sr_samples(rows)
            except Exception as ex:
                self.pending_samples = (rows + self.pending_samples)[-5000:]
                log.warning("sr_samples insert failed (kept for retry): %s", ex)

    # ------------------------------------------------------------- API views
    async def current(self, symbol: str, expiry: str, basis: str) -> dict | None:
        e = await self.engine(symbol, expiry, basis)
        if e is None:
            return None
        if e.price is None:     # never evaluated yet (e.g. on-demand basis): evaluate once now
            get = self.rec.live.snapshot
            price = self._price(symbol, basis, get)
            calls, puts = self._vals(symbol, expiry, get)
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

    async def story(self, symbol: str, expiry: str, day: str) -> dict:
        events = await self.rec.store.sr_events(self.rec.env, symbol, expiry, day)
        samples = await self.rec.store.sr_samples(self.rec.env, symbol, expiry, day)
        today = datetime.now(IST).date().isoformat()
        if day == today:      # include rows not flushed yet
            events += [r for r in self.pending_events if r["symbol"] == symbol and r["expiry"] == expiry]
            samples += [r for r in self.pending_samples if r["symbol"] == symbol and r["expiry"] == expiry]
            end = int(time.time() * 1000)
        else:
            close = datetime.combine(date.fromisoformat(day), self.rec.s.session_close, IST)
            end = int(close.timestamp() * 1000)
        e = self.engines.get(self.key(symbol, expiry, self.default_basis))
        step = e._step if e else None
        story = build_story(events, samples, end, step)
        story.update(symbol=symbol, expiry=expiry, date=day, threshold=self.cfg.threshold)
        return story
