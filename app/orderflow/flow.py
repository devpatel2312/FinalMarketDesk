"""Order-flow engine: source events -> book state -> trades / consumption / cancels -> footprint +
candle profile, and pricing -> liquidity ladder (docs/SPEC.md "TRADE / CONSUMPTION DETECTION",
"FOOTPRINT", "CANDLE PROFILE").

One UnderlyingFlow per underlying; a FlowRouter dispatches every source event to it.

Per event (cheap, in arrival order), each option is compared with ITS OWN previous update:
  * Nubra book update: executed = rise of cumulative `volume` (never depth shrinkage alone). Aggressor:
    prev best ask -> ASK traded, prev best bid -> BID traded, inside -> nearer side, at the mid -> tick
    rule on the option's LTP, then index direction as a tie-breaker, else 50/50 split (aggressor.classify).
    Shrinking levels are consumed up to the executed qty on the aggressed side, the rest is cancelled;
    dropped order counts on consumed levels become consumed orders.
  * Chain updates: LTP (premium -> MTM), OI changes (-> opening / closing / transfer), chain-only trades.
  * Volume baselines are per source (depth / chain): a REST snapshot then a live book is never a trade.
Everything is queued in arrival order and processed by flush() with one vectorised price/|delta| mapping,
so the footprint and the candle profile see exactly the same trades with the same deltas.

Deterministic timing: pricing runs on a fixed grid of event RECEIVE times (`advance(t)`, every
`recompute_ms`): flush the queue with the greeks valid until now, then reprice if anything changed. The
recorder stores the receive time of every event, so a replay reproduces the same grid and the same numbers.
"""
from __future__ import annotations

import logging
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np

from .backfill import Trades, minute_groups, oi_changes
from .aggressor import Direction, classify, index_direction
from .candles import TF_MINUTES
from .config import Settings
from .consumption import book_changes
from .footprint import FootprintStore
from .instruments import InstrumentStore
from .ladder import Ladder, bucket_floor
from .models import Aggressor, ChainSnapshot, Instrument, OptionQuote, TradeTick, UnderlyingTick
from .pricing import ExpiryInput, ExpiryPricing, PricingEngine, implied_forward
from .profile import ProfileEngine, ProfileTrade

log = logging.getLogger("orderflow.flow")
DEPTH_FRESH_MS = 10_000      # a depth book younger than this hides the same option's top-of-book quotes


@dataclass(slots=True)
class _Greeks:
    iv: float
    delta: float
    F: float
    basis: float
    T: float
    df: float


@dataclass(slots=True)
class _PendingTrade:
    ts_ms: int
    key: str
    price: float
    qty: float                     # units
    aggr: Aggressor
    resolution: str                # ask | bid | near | tick | index | split
    spot: float | None             # index at this tick
    index_prev: float | None       # index at the option's previous update
    ask_orders: float = 0.0
    bid_orders: float = 0.0


@dataclass(slots=True)
class _PendingCancel:
    ts_ms: int
    key: str
    price: float
    qty: float                     # units
    is_ask: bool


class UnderlyingFlow:
    def __init__(self, settings: Settings, market: str, underlying: str, store: InstrumentStore,
                 engine: PricingEngine | None = None):
        self.s, self.market, self.u, self.store = settings, market, underlying.upper(), store
        self.engine = engine or PricingEngine(settings)
        info = store.info(self.u)
        self.exchange, self.lot_size = info.exchange, info.lot_size
        self.expiries: list[date] = []
        self.keys: frozenset[str] | None = None         # options inside the strike window (None = all)
        self.mapping_mode = settings.orderflow.mapping_mode
        self.lots_unit = settings.orderflow.quantity_unit == "lots"
        self.live_from: dict[str, int] = {}             # option -> time its live volume counting began
        self.spans: dict[str, list[tuple[int, int]]] = {}   # option -> periods already in the footprint
        self._chain_hit: set[str] = set()               # options with trades counted from the chain, before any book
        self._seen_ms = 0                               # newest exchange time seen
        self.chain: dict[str, OptionQuote] = {}         # LTP / OI / volume / feed greeks (chain feed), merged
        self.books: dict[str, OptionQuote] = {}         # depth or top-of-book
        self.tops: dict[str, OptionQuote] = {}          # top-of-book of options that also stream depth
        self.vol: dict[tuple[str, str], float] = {}     # (key, source) -> last cumulative volume
        self.last_px: dict[str, float] = {}             # option -> last LTP seen (tick rule, premium changes)
        self.last_oi: dict[str, float] = {}             # option -> last raw OI seen
        self.idx_prev: dict[str, float | None] = {}     # option -> index at its previous update
        self.pending_exec: dict[str, dict[Aggressor, float]] = defaultdict(lambda: defaultdict(float))
        self.q: list[tuple] = []                        # ordered work queue for flush()
        self.greeks: dict[str, _Greeks] = {}
        self.spot: float | None = None
        self.spot_ts: int = 0
        self.chain_cp: float | None = None
        self.bucket: float | None = None
        self.ladder: Ladder | None = None
        self.pricings: list[ExpiryPricing] = []
        tz = "Asia/Kolkata"
        self.tz = ZoneInfo(tz)
        self.fp = FootprintStore(settings.orderflow.timeframes, settings.orderflow.imbalance_ratio,
                                 settings.orderflow.imbalance_min_dq, tz)
        pc = settings.profile
        self.profile = ProfileEngine(self.u, market, self.exchange, pc.oi_in_lots(self.exchange),
                                     settings.orderflow.timeframes, pc.absorption_ratio, pc.top_strikes)
        self.dirty = True
        self.slot = -1                                  # last pricing grid slot
        self.last_recompute_ms = 0
        self.diag: Counter = Counter()
        self.max_levels = settings.limits.nubra.depth_levels if market == "india" else 20

    # --------------------------------------------------------------------------------- control
    def set_expiries(self, expiries: list[date]) -> None:
        self.expiries = sorted(expiries)
        self._drop_inactive()

    def set_keys(self, keys: frozenset[str] | None) -> None:
        """Options inside the strike window; every other option is ignored (None = no window)."""
        if keys != self.keys:
            self.keys = keys
            self._drop_inactive()

    def _drop_inactive(self) -> None:
        """Forget books and volume baselines of options no longer followed: a stale book must not stay in the
        ladder, and an option that comes back must start from a new baseline (not book the gap as one trade)."""
        gone = {k for k in {*self.books, *self.tops, *self.live_from, *(k for k, _ in self.vol)}
                if not self._active(self.store.by_key.get(k))}
        for k in gone:
            self.books.pop(k, None)
            self.tops.pop(k, None)
            self._chain_hit.discard(k)
            if k in self.live_from:
                a = self.live_from.pop(k)
                self.spans.setdefault(k, []).append((a, max(a, self._seen_ms)))
            self.idx_prev.pop(k, None)
            self.last_oi.pop(k, None)
            if k in self.store.by_key:
                self.profile.forget(self.store.by_key[k])
            for src in ("depth", "top", "chain"):
                self.vol.pop((k, src), None)
        self.dirty = True

    def set_mapping_mode(self, mode: str) -> None:
        if mode not in ("implied", "strike"):
            raise ValueError(mode)
        self.mapping_mode = mode
        self.dirty = True

    # ---------------------------------------------------------------------------------- history
    def reset_history(self) -> None:
        """The expiry or strike choice changed: start the footprint and profiles again for the new set (the backfill
        then fills the session up to now)."""
        self.flush()
        self.fp.candles = {tf: {} for tf in self.fp.tfs}
        self.fp.sessions.clear()
        self.fp.dirty.clear()
        self.profile.candles.clear()
        self.profile.pending.clear()
        self.profile.dirty.clear()
        self.spans.clear()
        self.live_from = {k: self._seen_ms for k in self.live_from}

    def unfilled(self, limit: int, gap_ms: int) -> list[Instrument]:
        """Followed options that traded and whose session is not in the footprint yet, nearest strikes first."""
        px = self.spot or self.chain_cp or 0.0
        out = []
        for e in self.expiries:
            for i in self.store.options(self.u, e):
                q = self._merged(i.key) if self._active(i) else None
                if q is not None and q.volume and not any(a == 0 and b >= self.live_from.get(i.key, 0) - gap_ms
                                                          for a, b in self.spans.get(i.key, ())):
                    out.append(i)
        return sorted(out, key=lambda i: (abs(i.strike - px), i.expiry))[:limit]

    def add_history_prices(self, t: np.ndarray, p: np.ndarray) -> None:
        m = t - t % 60_000
        cuts = np.flatnonzero(np.diff(m)) + 1
        for seg_t, seg in zip(np.split(m, cuts), np.split(p, cuts)):
            if seg.size:
                self.fp.add_history_price(int(seg_t[0]), float(seg[0]), float(seg.max()), float(seg.min()), float(seg[-1]))

    def add_history(self, inst: Instrument, tr: Trades, whole: Trades | None = None, since: int = 0) -> None:
        """Add an option's past trades and OI changes that are neither live-captured nor added before.
        `tr` is a piece of the day: `whole` is the day it was cut from, for the OI changes from `since` on."""
        if not self._active(inst) or not self._ensure_bucket():
            return
        end = min(self.live_from.get(inst.key, tr.end + 1), tr.end + 1)
        spans = self.spans.get(inst.key, [])
        mask = tr.t < end
        for a, b in spans:
            mask &= ~((tr.t >= a) & (tr.t < b))
        g = self.greeks.get(inst.key)
        live_delta = abs(g.delta) if g is not None and np.isfinite(g.delta) else None
        rows = minute_groups(tr, mask, self.bucket, live_delta)
        ot, dw = oi_changes(whole or tr, live_delta)
        new = (ot >= since) & (ot < end)
        for a, b in spans:
            new &= ~((ot >= a) & (ot < b))
        minutes, inv = np.unique(ot[new] - ot[new] % 60_000, return_inverse=True)
        for minute, v in zip(minutes.tolist(), np.bincount(inv.ravel(), weights=dw[new], minlength=minutes.size).tolist()):
            self.profile.add_history_oi(minute, inst, v)
        self.spans[inst.key] = [(0, max([end] + [b for a, b in spans if a == 0]))] + [x for x in spans if x[0] > 0 and x[1] > end]
        lot = inst.lot_size or 1.0
        exp, opt = inst.expiry.isoformat(), inst.opt.value
        label = f"{exp} {inst.strike:g} {opt}"
        per_min: dict[int, dict[int, list]] = {}
        for minute, bucket, side, units, dq, rs, n, sp in rows:
            lots, dq = units / lot, dq / lot
            k = 1.0 if self.lots_unit else lot
            self.fp.add_history(minute, bucket, side if opt == "CE" else -side, dq * k, lots * k, n, exp, opt, label, rs)
            x = per_min.setdefault(minute, {}).setdefault(side, [0.0, 0.0, 0.0, 0.0, 0])
            for j, v in enumerate((lots, dq, rs, sp, n)):
                x[j] += v
        for minute, sides in per_min.items():
            d_oi = None
            if tr.oi_t.size:
                i0, i1 = (int(np.searchsorted(tr.oi_t, x)) - 1 for x in (minute, minute + 60_000))
                if i0 >= 0:
                    d_oi = self.profile.oi_lots(inst, float(tr.oi[i1] - tr.oi[i0]))
            out = [(side, lots, dq, rs / (lots * lot), sp / n, n) for side, (lots, dq, rs, sp, n) in sides.items()]
            m, est = self._margin(inst, out[0][4])
            self.profile.add_history(minute, inst, out, d_oi, m, est)

    def _active(self, inst: Instrument | None) -> bool:
        return inst is not None and inst.expiry in self.expiries and (self.keys is None or inst.key in self.keys)

    def _lots(self, inst: Instrument, units: float) -> float:
        return units / (inst.lot_size or 1.0)

    # ---------------------------------------------------------------------------------- events
    def on_event(self, ev) -> None:
        if isinstance(ev, OptionQuote):
            self._on_quote(ev)
        elif isinstance(ev, TradeTick):
            self._on_trade(ev)
        elif isinstance(ev, UnderlyingTick):
            self._on_underlying(ev)
        elif isinstance(ev, ChainSnapshot):
            self._on_chain(ev)

    def _on_underlying(self, t: UnderlyingTick) -> None:
        if t.kind == "chain_cp":
            self.chain_cp = t.price
            if self.spot is not None and t.ts_ms - self.spot_ts < 5000:
                return                                  # a recent index tick wins over the chain's cp
        self.spot, self.spot_ts = t.price, t.ts_ms
        self.fp.on_price(t.ts_ms, t.price)

    def _on_chain(self, snap: ChainSnapshot) -> None:
        if snap.underlying_price:
            self.chain_cp = snap.underlying_price
            if self.spot is None:
                self.spot = snap.underlying_price
        for q in snap.quotes.values():
            self._chain_quote(q, detect=False)
        self.dirty = True

    def _premium(self, ts_ms: int, inst: Instrument | None, key: str, ltp: float | None) -> float | None:
        """Record an LTP; queue a premium change for the profile. Returns the previous LTP."""
        prev = self.last_px.get(key)
        if ltp:
            if ltp != prev and self._active(inst):
                self.q.append(("px", ts_ms, key, ltp))
            self.last_px[key] = ltp
        return prev

    def _chain_quote(self, q: OptionQuote, detect: bool = True) -> None:
        old = self.chain.get(q.key)
        if old is not None:                             # merge: OI-only / LTP-only updates keep the rest
            q = OptionQuote(q.key, q.ts_ms, q.bids, q.asks, q.ltp if q.ltp is not None else old.ltp,
                            q.ltq if q.ltq is not None else old.ltq,
                            q.volume if q.volume is not None else old.volume, q.oi if q.oi is not None else old.oi,
                            q.feed_iv if q.feed_iv is not None else old.feed_iv,
                            q.feed_delta if q.feed_delta is not None else old.feed_delta, q.source)
        self.chain[q.key] = q
        inst = self.store.by_key.get(q.key)
        active = self._active(inst)
        if active and q.oi is not None and q.oi != self.last_oi.get(q.key):
            self.last_oi[q.key] = q.oi
            self.q.append(("oi", q.ts_ms, q.key, float(q.oi), q.ltp))
        has_book = q.key in self.books
        prev_px = self._premium(q.ts_ms, inst, q.key, q.ltp) if not has_book else self.last_px.get(q.key)
        if q.volume is None:
            return
        last = self.vol.get((q.key, "chain"))
        self._seen_ms = max(self._seen_ms, q.ts_ms)
        if active:
            self.live_from.setdefault(q.key, q.ts_ms)
        self.vol[(q.key, "chain")] = q.volume
        # options streamed with a book detect trades from the book; chain-only options use tick / index
        if not detect or last is None or q.volume <= last or has_book or not active or not q.ltp:
            return
        ip = self.idx_prev.get(q.key)
        move = (self.spot - ip) if (self.spot is not None and ip is not None) else None
        aggr, res = classify(q.ltp, None, None, prev_px, move, inst.opt)
        self.diag[f"rule_{res}"] += 1
        self._chain_hit.add(q.key)
        self._queue_trade(q.ts_ms, q.key, q.ltp, q.volume - last, aggr, res, ip)
        self.idx_prev[q.key] = self.spot

    def _on_quote(self, q: OptionQuote) -> None:
        if q.source == "chain":
            self._chain_quote(q)
            self.dirty = True
            return
        inst = self.store.by_key.get(q.key)
        active = self._active(inst)
        if not active:                                   # late message of an expiry / strike no longer followed
            return
        prev = self.books.get(q.key)
        if q.source == "top" and prev is not None and prev.source == "depth" and q.ts_ms - prev.ts_ms < DEPTH_FRESH_MS:
            self.tops[q.key] = q        # depth wins; the top quote only refreshes the venue greeks
            return
        ip = self.idx_prev.get(q.key)
        prev_px = self._premium(q.ts_ms, inst, q.key, q.ltp)
        executed: dict[Aggressor, float] = {}
        trade = None
        if q.volume is not None:                         # Nubra: trades from the cumulative volume
            last = self.vol.get((q.key, q.source))
            self._seen_ms = max(self._seen_ms, q.ts_ms)
            if last is None and q.key not in self._chain_hit:
                self.live_from[q.key] = q.ts_ms           # counting starts at this first book
            self.vol[(q.key, q.source)] = q.volume
            if last is not None and q.volume > last and active:
                price = q.ltp or prev_px
                if price is not None:
                    move = (self.spot - ip) if (self.spot is not None and ip is not None) else None
                    aggr, res = classify(price, prev.best_bid.price if prev and prev.best_bid else None,
                                         prev.best_ask.price if prev and prev.best_ask else None,
                                         prev.ltp if prev and prev.ltp else prev_px, move, inst.opt)
                    self.diag[f"rule_{res}"] += 1
                    executed[aggr] = q.volume - last
                    trade = self._queue_trade(q.ts_ms, q.key, price, q.volume - last, aggr, res, ip)
        else:                                            # feeds with their own trade stream
            executed = dict(self.pending_exec.pop(q.key, {}))
        if active and prev is not None and prev.source == q.source:
            for ch in book_changes(prev, q, executed, self.max_levels):
                if ch.cancelled > 0:
                    self.q.append(("cancel", _PendingCancel(q.ts_ms, q.key, ch.price, ch.cancelled, ch.is_ask)))
                if trade is not None and ch.orders_consumed:
                    if ch.is_ask:
                        trade.ask_orders += ch.orders_consumed
                    else:
                        trade.bid_orders += ch.orders_consumed
        if active:
            lot = inst.lot_size or 1.0
            self.q.append(("book", q.ts_ms, q.key, sum(l.qty for l in q.bids) / lot, sum(l.orders or 0 for l in q.bids),
                           sum(l.qty for l in q.asks) / lot, sum(l.orders or 0 for l in q.asks)))
        self.books[q.key] = q
        self.idx_prev[q.key] = self.spot
        self.dirty = True

    def _on_trade(self, t: TradeTick) -> None:
        inst = self.store.by_key.get(t.key)
        if not self._active(inst):
            return
        ip = self.idx_prev.get(t.key)
        prev_px = self._premium(t.ts_ms, inst, t.key, t.price)
        aggr = t.aggressor
        if aggr is None:
            b = self.books.get(t.key)
            move = (self.spot - ip) if (self.spot is not None and ip is not None) else None
            aggr, res = classify(t.price, b.best_bid.price if b and b.best_bid else None,
                                 b.best_ask.price if b and b.best_ask else None, prev_px, move, inst.opt)
            self.diag[f"rule_{res}"] += 1
        else:
            res = "ask" if aggr is Aggressor.BUY else "bid"          # exchange-reported taker side
            self.diag["rule_exchange"] += 1
        self.pending_exec[t.key][aggr] += t.qty
        self._queue_trade(t.ts_ms, t.key, t.price, t.qty, aggr, res, ip)
        self.idx_prev[t.key] = self.spot

    def _queue_trade(self, ts_ms: int, key: str, price: float, qty: float, aggr: Aggressor, res: str,
                     index_prev: float | None) -> _PendingTrade:
        tr = _PendingTrade(ts_ms, key, price, qty, aggr, res, self.spot, index_prev)
        self.q.append(("trade", tr))
        return tr

    # ------------------------------------------------------------------------------ recompute
    def _merged(self, key: str) -> OptionQuote | None:
        b, ch = self.books.get(key), self.chain.get(key)
        if b is None:
            return ch
        if ch is None or (b.ltp and b.oi is not None):
            return b
        return OptionQuote(key, b.ts_ms, b.bids, b.asks, b.ltp or ch.ltp, b.ltq,
                           b.volume if b.volume is not None else ch.volume, ch.oi,
                           b.feed_iv if b.feed_iv is not None else ch.feed_iv,
                           b.feed_delta if b.feed_delta is not None else ch.feed_delta, b.source, _arr=b._arr)

    def _ensure_bucket(self) -> bool:
        if self.bucket is None:
            px = self.spot or self.chain_cp
            if px is None and self.s.orderflow.buckets.get(self.u, self.s.orderflow.buckets.get("default")) == "auto":
                return False
            self.bucket = self.s.orderflow.bucket_for(self.u, px)
            self.ladder = Ladder(self.bucket, lot_size=self.lot_size, unit=self.s.orderflow.quantity_unit)
        return True

    def _reprice(self, now_ms: int) -> bool:
        if not self._ensure_bucket():
            return False
        spot = self.spot or self.chain_cp
        inputs = []
        if spot:
            for e in self.expiries:
                insts = self.store.options(self.u, e)
                quotes = {i.key: q for i in insts if self._active(i) and (q := self._merged(i.key)) is not None}
                if quotes:
                    inputs.append(ExpiryInput(self.u, self.market, self.exchange, e, insts[0].expiry_ts_ms,
                                              insts, quotes, spot))
        self.pricings = self.engine.price_many(inputs, now_ms, self.mapping_mode) if inputs else []
        for p in self.pricings:
            for i, k in enumerate(p.keys):
                self.greeks[k] = _Greeks(p.iv[i], p.delta[i], p.forward.F, p.forward.basis, p.T, p.df)
        self.ladder.update(self.pricings)
        self.profile.set_forwards(now_ms, {p.expiry.isoformat(): float(p.forward.F) for p in self.pricings})
        self.dirty, self.last_recompute_ms = False, now_ms
        return True

    def advance(self, t_ms: int) -> bool:
        """Grid step at receive time t_ms: on entering a new `recompute_ms` slot, flush the queue (with the
        greeks valid until now) and reprice at the slot start if anything changed. Deterministic in t_ms."""
        slot = t_ms // self.s.orderflow.recompute_ms
        if slot <= self.slot:
            return False
        self.slot = slot
        self.flush()
        return self._reprice(slot * self.s.orderflow.recompute_ms) if self.dirty else False

    def recompute(self, now_ms: int | None = None, force: bool = False) -> bool:
        """Flush, then reprice when due (or forced). Used by tests/CLI; the service uses advance()."""
        now_ms = now_ms or int(time.time() * 1000)
        self.flush()
        rebuilt = False
        if force or (self.dirty and now_ms - self.last_recompute_ms >= self.s.orderflow.recompute_ms):
            rebuilt = self._reprice(now_ms)
        return rebuilt

    def _map_prices(self, keys: list[str], prices: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(chart price per mapping mode, |delta|) for option prices of the given options. NaN = unmappable."""
        n = len(keys)
        iv, dl, F, basis, T, df, K, c = (np.full(n, np.nan) for _ in range(8))
        for j, k in enumerate(keys):
            inst = self.store.by_key[k]
            K[j], c[j] = inst.strike, 1.0 if inst.opt.value == "CE" else 0.0
            g = self.greeks.get(k)
            if g is not None and np.isfinite(g.delta):
                iv[j], dl[j], F[j], basis[j], T[j], df[j] = g.iv, g.delta, g.F, g.basis, g.T, g.df
            else:                                         # not priced yet: venue greeks if present
                fq = next((x for x in (self.books.get(k), self.tops.get(k), self.chain.get(k))
                           if x is not None and x.feed_delta is not None), None)
                if fq is not None and fq.feed_delta is not None:
                    dl[j] = fq.feed_delta
        if self.mapping_mode == "strike" or n == 0:
            return K, np.abs(dl)
        Fs = implied_forward(prices, K, T, iv, c.astype(bool), df, F, self.s.pricing.implied_price.bracket_sd,
                             self.s.pricing.implied_price.tol_points, self.s.pricing.implied_price.max_iter)
        return Fs - basis, np.abs(dl)

    def _margin(self, inst: Instrument, index: float | None) -> tuple[float, bool]:
        """(margin per lot in Rs, estimated?)."""
        lot = inst.lot_size or 1.0
        if index is None:
            return 0.0, True
        frac = inst.native.get("initialMargin") if inst.native else None
        if frac:
            return float(frac) * index * lot, False
        return self.s.profile.margin_pct[self.market] * index * lot, True

    def flush(self) -> None:
        """Process the ordered queue: footprint + candle profile (one vectorised price/|delta| mapping)."""
        if not self.q or not self._ensure_bucket():   # no price bucket yet: keep the queue as it is
            return
        q, self.q = self.q, []
        tr = [x[1] for x in q if x[0] == "trade"]
        cn = [x[1] for x in q if x[0] == "cancel"]
        tpx, tad = self._map_prices([t.key for t in tr], np.array([t.price for t in tr], float))
        cpx, cad = self._map_prices([c.key for c in cn], np.array([c.price for c in cn], float))
        ti = ci = 0
        pc = self.profile
        for item in q:
            kind = item[0]
            if kind == "trade":
                t, p, d = item[1], tpx[ti], tad[ti]
                ti += 1
                if not np.isfinite(d):
                    self.diag["trade_no_delta"] += 1
                    continue
                if self.s.orderflow.footprint_price_source == "index_at_trade":
                    p = t.spot
                if p is None or not np.isfinite(p):
                    self.diag["trade_no_price"] += 1
                    continue
                inst = self.store.by_key[t.key]
                lots = self._lots(inst, t.qty)
                qty = lots if self.lots_unit else t.qty
                direction = index_direction(inst.opt, t.aggr)
                if direction is Direction.UNKNOWN:
                    self.diag["trade_split_5050"] += 1
                exp = inst.expiry.isoformat()
                self.fp.add_trade(t.ts_ms, float(bucket_floor(p, self.bucket)), int(direction), float(qty * d),
                                  float(qty), float(t.ask_orders), float(t.bid_orders), exp, inst.opt.value,
                                  f"{exp} {inst.strike:g} {inst.opt.value}", float(t.price * t.qty))
                m, est = self._margin(inst, t.spot)
                side = {Aggressor.BUY: "ask", Aggressor.SELL: "bid"}.get(t.aggr)
                pc.on_trade(ProfileTrade(t.ts_ms, inst, lots, t.price, side, t.resolution, float(d), t.index_prev,
                                         t.spot, float(t.ask_orders), float(t.bid_orders), m, est))
                self.diag["trades"] += 1
            elif kind == "cancel":
                c, p, d = item[1], cpx[ci], cad[ci]
                ci += 1
                inst = self.store.by_key[c.key]
                lots = self._lots(inst, c.qty)
                pc.on_cancel(c.ts_ms, inst, c.is_ask, lots)
                if not (np.isfinite(p) and np.isfinite(d)):
                    self.diag["cancel_unmapped"] += 1
                    continue
                qty = lots if self.lots_unit else c.qty
                self.fp.add_cancel(c.ts_ms, float(bucket_floor(p, self.bucket)), float(qty), float(qty * d),
                                   inst.expiry.isoformat())
                self.diag["cancels"] += 1
            elif kind == "book":
                _, ts, key, bl, bo, al, ao = item
                pc.on_book(ts, self.store.by_key[key], bl, bo, al, ao)
            elif kind == "px":
                _, ts, key, ltp = item
                pc.on_premium(ts, self.store.by_key[key], ltp)
            elif kind == "oi":
                _, ts, key, oi, ltp = item
                g = self.greeks.get(key)
                ad = abs(g.delta) if g is not None and np.isfinite(g.delta) else 0.0
                pc.on_oi(ts, self.store.by_key[key], oi, ltp, ad)

    # ---------------------------------------------------------------------------------- reads
    def ladder_view(self, expiries: list[date] | None = None):
        return self.ladder.view(expiries) if self.ladder else {}

    def fp_candle(self, tf: str, ts_ms: int, expiries: list[date] | None = None):
        """Footprint candle restricted to the expiry filter (same filter as the ladder and profile)."""
        c = self.fp.candles[tf].get(ts_ms)
        return c.view(expiries) if c is not None else None

    def profile_candle(self, tf: str, ts_ms: int, expiries: list[date] | None = None) -> dict | None:
        b = self.bucket or 1.0
        return self.profile.candle(tf, ts_ms, expiries, self.fp_candle(tf, ts_ms, expiries), b,
                                   self.s.profile.min_move_points(self.u, b))

    def profile_now(self, expiries: list[date] | None = None) -> dict:
        """Resting book and OI right now (also the market-closed last-session snapshot)."""
        return self.profile.now(expiries)

    def profile_series(self, tf: str, start_ms: int = 0, end_ms: int | None = None,
                       expiries: list[date] | None = None) -> list[dict]:
        """Profiles of every candle in range, with the session-cumulative delta."""
        step = TF_MINUTES[tf] * 60_000
        starts = sorted({t - t % step for t in self.profile.candles})
        out, cum, day = [], 0.0, None
        for t in starts:
            d = datetime.fromtimestamp(t / 1000, timezone.utc).astimezone(self.tz).date()
            if d != day:
                cum, day = 0.0, d
            p = self.profile_candle(tf, t, expiries)
            if p is None:
                continue
            cum += p["delta"]
            p["cum_delta"] = cum
            if t >= start_ms and (end_ms is None or t <= end_ms):
                out.append(p)
        return out

    def top_stats(self, expiries: list[date] | None = None) -> dict:
        sup, res = Ladder.totals(self.ladder_view())
        spot = self.spot or self.chain_cp
        return {"underlying": self.u, "spot": None if spot is None else float(spot), "bucket": self.bucket,
                "forwards": {p.expiry.isoformat(): {"F": float(p.forward.F), "method": p.forward.method,
                                                    "basis": float(p.forward.basis)} for p in self.pricings},
                "day": self.fp.day_totals(expiries),
                "support_dq": sup, "resistance_dq": res,
                "mapping_mode": self.mapping_mode, "quantity_unit": self.s.orderflow.quantity_unit,
                "diag": dict(self.diag)}


class FlowRouter:
    """Dispatches source events to per-underlying flows (created on demand for watched underlyings)."""

    def __init__(self, settings: Settings, market: str, store: InstrumentStore, engine: PricingEngine | None = None):
        self.s, self.market, self.store = settings, market, store
        self.engine = engine or PricingEngine(settings)
        self.flows: dict[str, UnderlyingFlow] = {}

    def flow(self, underlying: str) -> UnderlyingFlow:
        u = underlying.upper()
        f = self.flows.get(u)
        if f is None:
            f = self.flows[u] = UnderlyingFlow(self.s, self.market, u, self.store, self.engine)
        return f

    def on_event(self, ev) -> None:
        if isinstance(ev, (OptionQuote, TradeTick)):
            inst = self.store.by_key.get(ev.key)
            if inst is None or inst.underlying not in self.flows:
                return
            self.flows[inst.underlying].on_event(ev)
        elif isinstance(ev, (UnderlyingTick, ChainSnapshot)):
            f = self.flows.get(ev.underlying)
            if f is not None:
                f.on_event(ev)

    def advance(self, t_ms: int) -> list[str]:
        """Grid step for every flow (see UnderlyingFlow.advance); returns the repriced underlyings."""
        return [u for u, f in self.flows.items() if f.advance(t_ms)]

    def recompute(self, now_ms: int | None = None) -> list[str]:
        return self.advance(now_ms or int(time.time() * 1000))
