"""Nubra market-data feed built on the SDK's NubraDataSocket (one socket per shard).

Facts this is designed around (see README "Nubra session rules"):
  * The batch WebSocket URL comes from GET /userinfo -> env_info.market_ws_url; the SDK reads it
    at login and NubraDataSocket uses it.
  * Subscriptions are fixed for a session: the full set is computed first, and a changed set is
    applied by an overlap reconnect (new generation, confirm data, close old).
  * Order-book depth is a per-connection setting (max 20), so shards are grouped by depth level.
  * Index/stock updates are ~1 s snapshots (kind="snapshot"); options/futures are per update.
  * Prices arrive as exchange integers in paise -> divided by PRICE_DIVISOR. Verify with one
    known instrument after first login (README "Things to verify").
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time

from ..auth import looks_like_auth_error
from ..models import Event
from ..universe import Shard
from ..fields import map_payload
from .base import GapTracker, GenerationGate, now_ms, to_ms

log = logging.getLogger("nubra.feed")
PRICE_DIVISOR = 100.0
STALL_S = 15          # silent shard during market hours -> restart (with overlap)
OUTAGE_ALERT_S = 30
MAX_PENDING_EVENTS = 20_000
DRAIN_BATCH_SIZE = 1_000


def _px(v):
    return None if v is None else v / PRICE_DIVISOR


def iv_pct(v):
    """Nubra sends IV as a fraction (0.1555 = 15.55%); the app shows percent."""
    return None if v is None else v * 100 if abs(v) < 5 else v


class _ShardConn:
    def __init__(self, feed: "NubraFeed", gen: int, shard: Shard):
        self.feed, self.gen, self.shard = feed, gen, shard
        self.sock = None
        self.last_msg = 0.0
        self.connected = False
        self.error: str | None = None
        self._last_chain: dict[int, tuple] = {}

    # SDK callbacks run on the SDK's own thread -> hop onto our loop
    def _emit(self, iid, ts, kind, fields):
        self.last_msg = time.time()
        ev = Event(iid, self.feed.env, "nubra", ts, now_ms(), kind, fields)
        self.feed.queue_shard_event(self.gen, self.shard.name, ev)

    def on_index(self, d):
        ex = getattr(d, "exchange", None) or "NSE"
        name = getattr(d, "indexname", None)
        inst = self.feed.by_symbol.get((str(ex).upper(), name)) or self.feed.by_symbol.get(("NSE", name))
        if inst is None:
            return
        # every IndexDataWrapper field (fields.json sources['nubra.index']): ltp, high, low, volume, prev_close, ...
        self._emit(inst.instrument_id, to_ms(d.timestamp), "snapshot", map_payload("nubra.index", d))

    def on_orderbook(self, d):
        inst = self.feed.by_ref.get(d.ref_id)
        if inst is None:
            return
        bids = [(_px(b.price), b.quantity, b.num_orders) for b in (d.bids or []) if b.price]
        asks = [(_px(a.price), a.quantity, a.num_orders) for a in (d.asks or []) if a.price]
        self._emit(inst.instrument_id, to_ms(d.timestamp), "depth",
                   {**map_payload("nubra.orderbook", d), "bids": bids, "asks": asks})

    def _option(self, o):
        inst = self.feed.by_ref.get(o.ref_id)
        if inst is None:
            return
        key = (o.last_traded_price, o.open_interest, o.iv, o.delta, o.volume)
        if self._last_chain.get(o.ref_id) == key:      # chain stream resends whole chains
            return
        self._last_chain[o.ref_id] = key
        # every OptionData field (fields.json sources['nubra.option']), not only the ones the UI used to show
        self._emit(inst.instrument_id, to_ms(o.timestamp), "greeks", map_payload("nubra.option", o))

    def on_greeks(self, o):
        self._option(o)

    def on_chain(self, chain):
        for o in list(chain.ce or []) + list(chain.pe or []):
            self._option(o)

    def on_error(self, msg):
        self.error = str(msg)[:300]
        log.warning("shard %s/%s error: %s", self.gen, self.shard.name, self.error)
        if looks_like_auth_error(self.error):
            self.feed.loop.call_soon_threadsafe(self.feed.request_relogin)

    def on_connect(self, *_):
        self.connected = True

    def on_close(self, *_):
        self.connected = False

    def open(self, sdk):
        from nubra_python_sdk.ticker.websocketdata import NubraDataSocket
        s = self.shard
        self.sock = NubraDataSocket(client=sdk, on_index_data=self.on_index, on_orderbook_data=self.on_orderbook,
                                    on_greeks_data=self.on_greeks, on_option_data=self.on_chain,
                                    on_error=self.on_error, on_close=self.on_close, on_connect=self.on_connect,
                                    reconnect=True, persist_subscriptions=True)
        self.sock.connect()
        by_ex: dict[str, list[str]] = {}
        for sym, ex in s.index_symbols:
            by_ex.setdefault(ex, []).append(sym)
        for ex, syms in by_ex.items():
            for k in range(0, len(syms), 200):
                self.sock.subscribe(syms[k:k + 200], data_type="index", exchange=ex)
        by_ex_chain: dict[str, list[str]] = {}
        for asset, exp, ex in s.option_chains:
            by_ex_chain.setdefault(ex, []).append(f"{asset}:{exp}")
        for ex, keys in by_ex_chain.items():
            self.sock.subscribe(keys, data_type="option", exchange=ex)
        if s.greeks_ref_ids:
            for k in range(0, len(s.greeks_ref_ids), 500):
                self.sock.subscribe([str(r) for r in s.greeks_ref_ids[k:k + 500]], data_type="greeks")
        if s.orderbook_ref_ids:
            self.sock.change_orderbook_depth(s.depth_levels)      # as deep as the universe asks (no fixed cap)
            for k in range(0, len(s.orderbook_ref_ids), 500):
                self.sock.subscribe([str(r) for r in s.orderbook_ref_ids[k:k + 500]], data_type="orderbook")
        self.last_msg = time.time()

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception as e:
                log.debug("close: %s", e)


class NubraFeed:
    name = "nubra"

    def __init__(self, session, env: str, emit, alerter=None, market_open=lambda: True):
        self.session, self.env, self.emit, self.alerter = session, env, emit, alerter
        self.market_open = market_open
        self.loop: asyncio.AbstractEventLoop | None = None
        self.by_ref: dict = {}
        self.by_symbol: dict = {}
        self.gate = GenerationGate()
        self.gens: dict[int, list[_ShardConn]] = {}
        self._gen = 0
        self.gaps = GapTracker(env, "nubra")
        self.subscription_key = None
        self.status = {"state": "stopped", "generation": None, "shards": [], "error": None, "subscriptions": 0}
        self._relogin_lock = asyncio.Lock()
        self._watch: asyncio.Task | None = None
        self._universe_ref = None
        # Keep only the newest state per instrument and event kind while the loop is busy.
        # This bounds pending market events instead of letting SDK threads build an unbounded
        # call_soon_threadsafe backlog.
        self._pending_events: dict[tuple[int, str, str], tuple[int, str, Event]] = {}
        self._pending_lock = threading.Lock()
        self._drain_scheduled = False

    def queue_shard_event(self, gen: int, shard: str, ev: Event) -> None:
        key = (gen, ev.instrument_id, ev.kind)
        schedule = False
        with self._pending_lock:
            if key not in self._pending_events and len(self._pending_events) >= MAX_PENDING_EVENTS:
                self._pending_events.pop(next(iter(self._pending_events)))
            self._pending_events[key] = (gen, shard, ev)
            if not self._drain_scheduled:
                self._drain_scheduled = True
                schedule = True
        if schedule:
            try:
                self.loop.call_soon_threadsafe(self._drain_shard_events)
            except RuntimeError:
                with self._pending_lock:
                    self._drain_scheduled = False

    def _drain_shard_events(self) -> None:
        batch = []
        with self._pending_lock:
            for _ in range(min(DRAIN_BATCH_SIZE, len(self._pending_events))):
                batch.append(self._pending_events.pop(next(iter(self._pending_events))))
            more = bool(self._pending_events)
            if not more:
                self._drain_scheduled = False
        for gen, shard, ev in batch:
            self.on_shard_event(gen, shard, ev)
        if more:
            self.loop.call_soon(self._drain_shard_events)

    def set_universe(self, instruments) -> None:
        self.by_ref = {i.ref_id: i for i in instruments if i.ref_id is not None}
        self.by_symbol = {(i.exchange, i.symbol): i for i in instruments if i.kind in ("index", "stock")}

    def on_shard_event(self, gen: int, shard: str, ev: Event) -> None:
        if self.gate.saw(gen, shard):
            g = self.gaps.close(f"{gen}:{shard}", ev.ts_received)
            if g:
                log.info("gap closed on %s (%.1fs)", shard, (g["end"] - g["start"]) / 1000)
            self.emit(ev)

    async def apply(self, universe, shards: list[Shard]) -> None:
        """Start, or overlap-reconnect when the subscription set changed."""
        key = universe.subscription_key()
        if key == self.subscription_key and self.gate.active is not None:
            return
        self.loop = asyncio.get_running_loop()
        self._universe_ref = universe
        self.set_universe(universe.instruments)
        self._gen += 1
        gen = self._gen
        conns = [_ShardConn(self, gen, s) for s in shards]
        self.gens[gen] = conns
        self.gate.open(gen, {s.name for s in shards})
        sdk = self.session.sdk
        for c in conns:
            await asyncio.to_thread(c.open, sdk)
        self.subscription_key = key
        self.status.update(state="streaming", subscriptions=sum(len(s.orderbook_ref_ids) for s in shards))
        if self.gate.active != gen:
            await self._confirm_and_switch(gen)
        self.status["generation"] = self.gate.active
        if self._watch is None:
            self._watch = asyncio.create_task(self._watchdog(), name="nubra-watchdog")

    async def _confirm_and_switch(self, gen: int, timeout: float = 30.0) -> None:
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.gate.ready(gen) or not self.market_open():
                break
            await asyncio.sleep(0.5)
        if not self.gate.ready(gen) and self.market_open():
            log.warning("generation %s not fully confirmed after %ss; switching anyway", gen, timeout)
        old = self.gate.promote()
        for c in self.gens.pop(old, []):
            await asyncio.to_thread(c.close)

    def request_relogin(self) -> None:
        asyncio.ensure_future(self._relogin())

    async def _relogin(self) -> None:
        if self._relogin_lock.locked():
            return
        async with self._relogin_lock:
            try:
                await asyncio.to_thread(self.session.login, "ws-auth-error", True)
                self.subscription_key = None   # force a fresh generation with the new token
                shards = [c.shard for c in self.gens.get(self.gate.active, [])]
                if shards and self._universe_ref:
                    await self.apply(self._universe_ref, shards)
            except Exception as e:
                self.status["error"] = f"relogin failed: {e}"

    async def _watchdog(self) -> None:
        while True:
            await asyncio.sleep(5)
            now = time.time()
            conns = self.gens.get(self.gate.active, [])
            self.status["shards"] = [{"name": c.shard.name, "connected": c.connected, "silent_s": round(now - c.last_msg, 1),
                                      "depth_levels": c.shard.depth_levels, "error": c.error} for c in conns]
            if not self.market_open():
                self.status["state"] = "idle (market closed)" if all(c.connected for c in conns) else "connecting"
                continue
            self.status["state"] = "streaming"
            for c in conns:
                if now - c.last_msg > STALL_S:
                    if self.gaps.open(f"{c.gen}:{c.shard.name}", int(c.last_msg * 1000), "stall"):
                        log.warning("shard %s silent %.0fs - reopening", c.shard.name, now - c.last_msg)
                        await asyncio.to_thread(c.close)
                        await asyncio.to_thread(c.open, self.session.sdk)
            if self.gaps.outage_ms(int(now * 1000)) > OUTAGE_ALERT_S * 1000 and self.alerter:
                self.alerter.alert("nubra-outage", "Nubra feed silent for more than 30 s")

    async def stop(self) -> None:
        if self._watch:
            self._watch.cancel()
        for conns in self.gens.values():
            for c in conns:
                await asyncio.to_thread(c.close)
        self.gens.clear()
        self.status["state"] = "stopped"
