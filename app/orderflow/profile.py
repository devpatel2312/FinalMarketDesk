"""CANDLE PROFILE (docs/SPEC.md "CANDLE PROFILE", Prompt 9).

Per option, tick by tick: what traded on which side of the option's own book, how the open interest
moved, who deployed or released capital (bulls = CE buyers + PE writers, bears = CE writers + PE
buyers), the mark-to-market transfer, and the resting book - aggregated incrementally per candle.

Storage is per 1-minute candle (`BASE_TF`) x section (expiry, CE|PE); 3m/5m/15m candles are the sum of
their minutes on read. Inputs arrive from UnderlyingFlow.flush() in event order:
  on_trade    one volume increase (Nubra), already classified
  on_cancel   depth reduction without a trade
  on_book     the option's resting book totals after an update
  on_oi       a CHANGED open interest -> allocates opening / closing / transfer lots to the trades
              since the option's previous OI change, then books the money flow
  on_premium  an LTP change -> MTM transfer = oi_lots x lot x d_premium
Trades whose OI interval is still open are "unallocated" until the next OI change.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, fields
from datetime import date

from .aggressor import Direction, agrees_with_index, index_direction
from .candles import TF_MINUTES, bucket_start
from .models import Aggressor, Instrument, OptType

BASE_TF = "1m"
BULL, BEAR = "bull", "bear"
PREMIUM, MARGIN = "premium", "margin"

# (option, traded side) -> {kind: (party, sign, capital)} - the aggressor's money flow (spec table)
FLOW = {
    (OptType.CE, "ask"): {"open": (BULL, +1, PREMIUM), "close": (BEAR, -1, MARGIN), "transfer": (BULL, +1, PREMIUM)},
    (OptType.CE, "bid"): {"open": (BEAR, +1, MARGIN), "close": (BULL, -1, PREMIUM), "transfer": (BEAR, +1, PREMIUM)},
    (OptType.PE, "ask"): {"open": (BEAR, +1, PREMIUM), "close": (BULL, -1, MARGIN), "transfer": (BEAR, +1, PREMIUM)},
    (OptType.PE, "bid"): {"open": (BULL, +1, MARGIN), "close": (BEAR, -1, PREMIUM), "transfer": (BULL, +1, PREMIUM)},
}
# the passive counterparty (secondary stat): opening -> its new capital, closing -> its released capital
PASSIVE = {
    (OptType.CE, "ask"): {"open": (BEAR, +1, MARGIN), "close": (BULL, -1, PREMIUM)},   # seller: new writer / long exiting
    (OptType.CE, "bid"): {"open": (BULL, +1, PREMIUM), "close": (BEAR, -1, MARGIN)},   # buyer: new long / writer covering
    (OptType.PE, "ask"): {"open": (BULL, +1, MARGIN), "close": (BEAR, -1, PREMIUM)},
    (OptType.PE, "bid"): {"open": (BEAR, +1, PREMIUM), "close": (BULL, -1, MARGIN)},
}


def buildup(d_premium: float, d_oi: float) -> str | None:
    """premium up/down x OI up/down -> build-up label (None when either did not move)."""
    if not d_premium or not d_oi:
        return None
    if d_oi > 0:
        return "LONG BUILD-UP" if d_premium > 0 else "SHORT BUILD-UP"
    return "SHORT COVERING" if d_premium > 0 else "LONG UNWINDING"


@dataclass(slots=True)
class ProfileTrade:
    """One classified execution as the profile sees it."""
    ts_ms: int
    inst: Instrument
    lots: float
    price: float                    # option LTP at the trade
    side: str | None                # "ask" | "bid" | None (50/50 split)
    resolution: str                 # ask | bid | near | tick | index | split
    abs_delta: float
    index_prev: float | None
    index_now: float | None
    orders_ask: float = 0.0         # orders consumed on the option's ask / bid side
    orders_bid: float = 0.0
    margin_per_lot: float = 0.0
    margin_estimated: bool = True


@dataclass
class Acc:
    """Additive accumulator for one candle x section (expiry, CE|PE)."""
    # executions (lots, lots x |delta|)
    volume_lots: float = 0.0
    volume_dq: float = 0.0
    trades: int = 0
    ask_lots: float = 0.0
    ask_dq: float = 0.0
    ask_orders: float = 0.0
    ask_trades: int = 0
    bid_lots: float = 0.0
    bid_dq: float = 0.0
    bid_orders: float = 0.0
    bid_trades: int = 0
    inside_lots: float = 0.0
    inside_dq: float = 0.0
    res_near: float = 0.0           # lots resolved by: nearer side / tick rule / index / 50-50 split
    res_tick: float = 0.0
    res_index: float = 0.0
    res_split: float = 0.0
    bull_dq: float = 0.0            # index-side aggression (footprint green / red)
    bear_dq: float = 0.0
    confirm_agree: int = 0
    confirm_total: int = 0
    cancel_ask_lots: float = 0.0
    cancel_bid_lots: float = 0.0
    # open interest
    oi_change_lots: float = 0.0
    oi_change_dq: float = 0.0
    oi_change_dw: float = 0.0       # OI change x |delta| in the exchange's own OI unit, like the chain's Delta Wtd OI
    opening_lots: float = 0.0
    closing_lots: float = 0.0
    transfer_lots: float = 0.0
    unallocated_lots: float = 0.0
    bu_long: int = 0                # option-level build-up labels in this candle
    bu_short: int = 0
    bu_cover: int = 0
    bu_unwind: int = 0
    # money flow (Rs): aggressor side, raw and delta-weighted
    bull_raw: float = 0.0
    bear_raw: float = 0.0
    bull_dw: float = 0.0
    bear_dw: float = 0.0
    bull_added_dw: float = 0.0
    bull_released_dw: float = 0.0
    bear_added_dw: float = 0.0
    bear_released_dw: float = 0.0
    passive_bull_dw: float = 0.0
    passive_bear_dw: float = 0.0
    estimated_margin_lots: float = 0.0
    # mark to market (Rs) and premium direction signal (sum oi_lots x d_premium)
    bull_pnl: float = 0.0
    mtm_signal: float = 0.0
    # index vwap at trade times
    vwap_num: float = 0.0
    vwap_den: float = 0.0
    # snapshots (not summed): OI and resting book at the first / last touch of the candle
    oi_start: float | None = None
    oi_end: float | None = None
    book_open: tuple | None = None   # (bid_lots, bid_orders, ask_lots, ask_orders)
    book_close: tuple | None = None

    def add(self, o: "Acc") -> None:
        for f in _SUM_FIELDS:
            setattr(self, f, getattr(self, f) + getattr(o, f))


_SUM_FIELDS = [f.name for f in fields(Acc) if f.name not in ("oi_start", "oi_end", "book_open", "book_close")]


@dataclass
class _Pending:
    candle: int
    sec: tuple
    trade: ProfileTrade


@dataclass
class CandleProfile:
    ts_ms: int
    sections: dict[tuple[date, str], Acc] = field(default_factory=dict)
    top: dict[tuple[str, float, str], list] = field(default_factory=lambda: defaultdict(lambda: [0.0, 0.0]))
    forwards: dict[str, float] = field(default_factory=dict)


def _sec(inst: Instrument) -> tuple[date, str]:
    return inst.expiry, inst.opt.value


class ProfileEngine:
    def __init__(self, underlying: str, market: str, exchange: str, oi_in_lots: bool, timeframes: list[str],
                 absorption_ratio: float = 2.0, top_n: int = 5):
        self.u, self.market, self.exchange = underlying, market, exchange
        self.oi_in_lots = oi_in_lots
        self.tfs = [tf for tf in timeframes if tf in TF_MINUTES]
        self.ratio, self.top_n = absorption_ratio, top_n
        self.candles: dict[int, CandleProfile] = {}
        self.pending: dict[str, list[_Pending]] = defaultdict(list)
        self.oi_last: dict[str, float] = {}        # option -> OI (lots) at its last OI change
        self.ltp_at_oi: dict[str, float] = {}      # option -> LTP at its last OI change (build-up)
        self.oi_tot: dict[tuple, float] = defaultdict(float)
        self.book_last: dict[str, tuple] = {}
        self.book_tot: dict[tuple, list] = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])
        self.last_ltp: dict[str, float] = {}
        self.forwards_now: dict[str, float] = {}   # latest forward per expiry (copied into new candles)
        self.dirty: set[int] = set()

    # ------------------------------------------------------------------------------- plumbing
    def _candle(self, ts_ms: int) -> CandleProfile:
        b = bucket_start(ts_ms, BASE_TF)
        c = self.candles.get(b)
        if c is None:
            c = self.candles[b] = CandleProfile(b, forwards=dict(self.forwards_now))
        self.dirty.add(b)
        return c

    def _touch(self, c: CandleProfile, sec: tuple) -> Acc:
        a = c.sections.get(sec)
        if a is None:
            a = c.sections[sec] = Acc(oi_start=self.oi_tot.get(sec), book_open=tuple(self.book_tot[sec]))
        return a

    def _close(self, a: Acc, sec: tuple) -> None:
        a.oi_end = self.oi_tot.get(sec)
        a.book_close = tuple(self.book_tot[sec])

    def oi_lots(self, inst: Instrument, oi_raw: float) -> float:
        return oi_raw if self.oi_in_lots else oi_raw / (inst.lot_size or 1.0)

    # ---------------------------------------------------------------------------------- inputs
    def on_trade(self, t: ProfileTrade) -> None:
        sec = _sec(t.inst)
        c = self._candle(t.ts_ms)
        a = self._touch(c, sec)
        dq = t.lots * t.abs_delta
        a.volume_lots += t.lots
        a.volume_dq += dq
        a.trades += 1
        if t.side == "ask":
            a.ask_lots += t.lots; a.ask_dq += dq; a.ask_trades += 1
        elif t.side == "bid":
            a.bid_lots += t.lots; a.bid_dq += dq; a.bid_trades += 1
        else:                                       # 50/50 split, flagged
            a.ask_lots += t.lots / 2; a.ask_dq += dq / 2
            a.bid_lots += t.lots / 2; a.bid_dq += dq / 2
        a.ask_orders += t.orders_ask
        a.bid_orders += t.orders_bid
        if t.resolution not in ("ask", "bid"):
            a.inside_lots += t.lots
            a.inside_dq += dq
            setattr(a, f"res_{t.resolution}", getattr(a, f"res_{t.resolution}") + t.lots)
        aggr = {"ask": Aggressor.BUY, "bid": Aggressor.SELL}.get(t.side, Aggressor.UNKNOWN)
        direction = index_direction(t.inst.opt, aggr)
        if direction is Direction.BULLISH:
            a.bull_dq += dq
        elif direction is Direction.BEARISH:
            a.bear_dq += dq
        else:
            a.bull_dq += dq / 2; a.bear_dq += dq / 2
        move = (t.index_now - t.index_prev) if (t.index_now is not None and t.index_prev is not None) else None
        agree = agrees_with_index(direction, move)
        if agree is not None:
            a.confirm_total += 1
            a.confirm_agree += int(agree)
        if t.index_now is not None:
            a.vwap_num += t.index_now * t.lots
            a.vwap_den += t.lots
        a.unallocated_lots += t.lots
        self.pending[t.inst.key].append(_Pending(c.ts_ms, sec, t))
        self._close(a, sec)

    def add_history(self, minute: int, inst: Instrument, rows: list[tuple], d_oi: float | None, margin: float,
                    margin_est: bool) -> None:
        """One option's trades of one past minute: rows = (side +1 ask / -1 bid / 0, lots, lots x |delta|, price, spot,
        trades). d_oi = OI change (lots) in that minute, or None when unknown: then no money flow is booked."""
        sec = _sec(inst)
        c = self.candles.get(minute)
        if c is None:
            c = self.candles[minute] = CandleProfile(minute)
        a = c.sections.get(sec)
        if a is None:
            a = c.sections[sec] = Acc()                 # no resting book in history
        total, pend = 0.0, []
        for side, lots, dq, price, spot, n in rows:
            name = {1: "ask", -1: "bid"}.get(side)
            ask = {1: 1.0, -1: 0.0}.get(side, 0.5)
            bull = ask if inst.opt is OptType.CE else 1 - ask
            a.volume_lots += lots; a.volume_dq += dq; a.trades += n
            a.ask_lots += lots * ask; a.ask_dq += dq * ask
            a.bid_lots += lots * (1 - ask); a.bid_dq += dq * (1 - ask)
            a.bull_dq += dq * bull; a.bear_dq += dq * (1 - bull)
            if side > 0:
                a.ask_trades += n
            elif side < 0:
                a.bid_trades += n
            else:
                a.inside_lots += lots; a.inside_dq += dq; a.res_split += lots
            a.vwap_num += spot * lots; a.vwap_den += lots
            a.unallocated_lots += lots
            total += lots
            pend.append(_Pending(minute, sec, ProfileTrade(minute, inst, lots, price, name, name or "split",
                                                           dq / lots, None, spot, 0.0, 0.0, margin, margin_est)))
        if d_oi is not None and total > 0:
            a.oi_change_lots += d_oi
            split = allocate(d_oi, total)
            was = minute in self.dirty
            for p in pend:
                self._book_flow(p, *(x * p.trade.lots / total for x in split))
            if not was:
                self.dirty.discard(minute)              # clients reload after a backfill, no per-candle pushes

    def add_history_oi(self, minute: int, inst: Instrument, change_dw: float) -> None:
        """OI change x |delta| of one option in a past minute, whether it traded in that minute or not."""
        c = self.candles.setdefault(minute, CandleProfile(minute))
        c.sections.setdefault(_sec(inst), Acc()).oi_change_dw += change_dw

    def forget(self, inst: Instrument) -> None:
        """No longer followed: when it comes back its OI is a new baseline, not one big change (the backfill has the gap)."""
        self.oi_tot[_sec(inst)] -= self.oi_last.pop(inst.key, 0.0)
        self.ltp_at_oi.pop(inst.key, None)

    def on_cancel(self, ts_ms: int, inst: Instrument, is_ask: bool, lots: float) -> None:
        sec = _sec(inst)
        c = self._candle(ts_ms)
        a = self._touch(c, sec)
        if is_ask:
            a.cancel_ask_lots += lots
        else:
            a.cancel_bid_lots += lots
        self._close(a, sec)

    def on_book(self, ts_ms: int, inst: Instrument, bid_lots: float, bid_orders: float, ask_lots: float,
                ask_orders: float) -> None:
        sec = _sec(inst)
        c = self._candle(ts_ms)
        a = self._touch(c, sec)                     # book_open = totals BEFORE this update
        new = (bid_lots, bid_orders, ask_lots, ask_orders)
        first = inst.key not in self.book_last
        old = self.book_last.get(inst.key, (0.0, 0.0, 0.0, 0.0))
        tot = self.book_tot[sec]
        for i in range(4):
            tot[i] += new[i] - old[i]
        if first and a.book_open is not None:          # first sight of this book is a baseline, not a change
            a.book_open = tuple(a.book_open[i] + new[i] for i in range(4))
        self.book_last[inst.key] = new
        self._close(a, sec)

    def on_premium(self, ts_ms: int, inst: Instrument, ltp: float | None) -> None:
        if not ltp:
            return
        prev = self.last_ltp.get(inst.key)
        self.last_ltp[inst.key] = ltp
        oi = self.oi_last.get(inst.key)
        if prev is None or oi is None or ltp == prev:
            return
        d = ltp - prev
        sec = _sec(inst)
        a = self._touch(self._candle(ts_ms), sec)
        mtm = oi * (inst.lot_size or 1.0) * d       # Rs moved between longs and writers
        a.bull_pnl += mtm if inst.opt is OptType.CE else -mtm
        a.mtm_signal += oi * d
        self._close(a, sec)

    def on_oi(self, ts_ms: int, inst: Instrument, oi_raw: float, ltp: float | None, abs_delta: float) -> None:
        """A changed OI value: book the change and allocate it over the trades since the last change."""
        key, sec = inst.key, _sec(inst)
        oi = self.oi_lots(inst, oi_raw)
        prev = self.oi_last.get(key)
        if prev is not None and oi == prev:
            return
        self.oi_last[key] = oi
        self.oi_tot[sec] += oi - (prev or 0.0)
        prev_ltp = self.ltp_at_oi.get(key)
        if ltp:
            self.ltp_at_oi[key] = ltp
        if prev is None:                            # first sight: baseline only
            return
        d_oi = oi - prev
        c = self._candle(ts_ms)
        a = self._touch(c, sec)
        a.oi_change_lots += d_oi
        a.oi_change_dq += d_oi * abs_delta
        a.oi_change_dw += (d_oi if self.oi_in_lots else d_oi * (inst.lot_size or 1.0)) * abs_delta
        label = buildup((ltp - prev_ltp) if (ltp and prev_ltp) else 0.0, d_oi)
        if label:
            attr = {"LONG BUILD-UP": "bu_long", "SHORT BUILD-UP": "bu_short", "SHORT COVERING": "bu_cover",
                    "LONG UNWINDING": "bu_unwind"}[label]
            setattr(a, attr, getattr(a, attr) + 1)
        self._close(a, sec)
        pend = self.pending.pop(key, [])
        total = sum(p.trade.lots for p in pend)
        if total <= 0:
            return
        opening, closing, transfer = allocate(d_oi, total)
        for p in pend:
            share = p.trade.lots / total
            self._book_flow(p, opening * share, closing * share, transfer * share)

    # ---------------------------------------------------------------------------- money flow
    def _book_flow(self, p: _Pending, o: float, cl: float, tr: float) -> None:
        cp = self.candles[p.candle]
        a = cp.sections[p.sec]
        t = p.trade
        self.dirty.add(p.candle)
        a.opening_lots += o
        a.closing_lots += cl
        a.transfer_lots += tr
        a.unallocated_lots -= t.lots
        sides = [(t.side, 1.0)] if t.side in ("ask", "bid") else [("ask", 0.5), ("bid", 0.5)]
        lot = t.inst.lot_size or 1.0
        per = {PREMIUM: t.price * lot, MARGIN: t.margin_per_lot}
        top = cp.top[(t.inst.expiry.isoformat(), t.inst.strike, t.inst.opt.value)]
        for side, w in sides:
            for kind, lots in (("open", o * w), ("close", cl * w), ("transfer", tr * w)):
                if lots <= 0:
                    continue
                party, sign, cap = FLOW[(t.inst.opt, side)][kind]
                raw = sign * lots * per[cap]
                dw = raw * t.abs_delta
                if cap == MARGIN and t.margin_estimated:
                    a.estimated_margin_lots += lots
                if party == BULL:
                    a.bull_raw += raw; a.bull_dw += dw; top[0] += dw
                    if dw >= 0:
                        a.bull_added_dw += dw
                    else:
                        a.bull_released_dw -= dw
                else:
                    a.bear_raw += raw; a.bear_dw += dw; top[1] += dw
                    if dw >= 0:
                        a.bear_added_dw += dw
                    else:
                        a.bear_released_dw -= dw
                pas = PASSIVE[(t.inst.opt, side)].get(kind)
                if pas:
                    pparty, psign, pcap = pas
                    pdw = psign * lots * per[pcap] * t.abs_delta
                    if pparty == BULL:
                        a.passive_bull_dw += pdw
                    else:
                        a.passive_bear_dw += pdw

    def set_forwards(self, ts_ms: int, forwards: dict[str, float]) -> None:
        """Latest forwards: updates the candle at ts_ms if it already has activity, never creates one
        (a reprice on a closed market must not invent an empty 'live' candle)."""
        if not forwards:
            return
        self.forwards_now.update(forwards)
        c = self.candles.get(bucket_start(ts_ms, BASE_TF))
        if c is not None:
            c.forwards.update(forwards)
            self.dirty.add(c.ts_ms)

    # ----------------------------------------------------------------------------------- reads
    def now(self, expiries=None) -> dict:
        """Current resting book (lots / orders) and OI (lots) per CE / PE / TOTAL, filterable by expiry.
        Zeros - never errors - before any book or OI has been seen."""
        want = set(expiries) if expiries else None
        out = {t: {"bid_lots": 0.0, "bid_orders": 0.0, "ask_lots": 0.0, "ask_orders": 0.0, "oi_lots": 0.0}
               for t in ("CE", "PE", "TOTAL")}
        for sec, tot in self.book_tot.items():
            if want is None or sec[0] in want:
                for name, v in zip(("bid_lots", "bid_orders", "ask_lots", "ask_orders"), tot):
                    out[sec[1]][name] += v
                    out["TOTAL"][name] += v
        for sec, oi in self.oi_tot.items():
            if want is None or sec[0] in want:
                out[sec[1]]["oi_lots"] += oi
                out["TOTAL"]["oi_lots"] += oi
        return out

    def take_dirty(self) -> set[int]:
        d, self.dirty = self.dirty, set()
        return d

    def _gather(self, tf: str, ts_ms: int, expiries) -> tuple[dict[str, Acc], list[CandleProfile]]:
        step = TF_MINUTES[tf] * 60_000
        minutes = [self.candles[t] for t in range(ts_ms, ts_ms + step, 60_000) if t in self.candles]
        want = set(expiries) if expiries else None
        out = {"CE": Acc(), "PE": Acc()}
        firsts: dict[tuple, Acc] = {}
        lasts: dict[tuple, Acc] = {}
        for cp in minutes:
            for sec, a in cp.sections.items():
                if want is not None and sec[0] not in want:
                    continue
                out[sec[1]].add(a)
                firsts.setdefault(sec, a)
                lasts[sec] = a
        for typ in ("CE", "PE"):
            secs = [s for s in firsts if s[1] == typ]
            o = out[typ]
            if secs:
                o.oi_start = sum(firsts[s].oi_start or 0.0 for s in secs)
                o.oi_end = sum(lasts[s].oi_end or 0.0 for s in secs)
                o.book_open = tuple(sum((firsts[s].book_open or (0, 0, 0, 0))[i] for s in secs) for i in range(4))
                o.book_close = tuple(sum((lasts[s].book_close or (0, 0, 0, 0))[i] for s in secs) for i in range(4))
        return out, minutes

    def candle(self, tf: str, ts_ms: int, expiries=None, fp=None, bucket: float | None = None,
               min_move: float = 0.0) -> dict | None:
        """Profile of one candle (tf start ts_ms). `fp` = footprint CandleFlow of the same candle
        (index OHLC, POC, cells for the absorption bucket)."""
        secs, minutes = self._gather(tf, ts_ms, expiries)
        if not minutes:
            return None
        total = Acc()
        total.add(secs["CE"]); total.add(secs["PE"])
        for f in ("oi_start", "oi_end"):
            v = [getattr(secs[t], f) for t in ("CE", "PE") if getattr(secs[t], f) is not None]
            setattr(total, f, sum(v) if v else None)
        for f in ("book_open", "book_close"):
            v = [getattr(secs[t], f) for t in ("CE", "PE") if getattr(secs[t], f) is not None]
            setattr(total, f, tuple(sum(x[i] for x in v) for i in range(4)) if v else None)
        top: dict[tuple, list] = defaultdict(lambda: [0.0, 0.0])
        forwards: dict[str, float] = {}
        want = {e.isoformat() for e in expiries} if expiries else None
        for cp in minutes:
            forwards.update(cp.forwards)
            for k, v in cp.top.items():
                if want is None or k[0] in want:
                    top[k][0] += v[0]; top[k][1] += v[1]
        o = h = l = cl = None
        poc = None
        if fp is not None:
            o, h, l, cl, poc = fp.open, fp.high, fp.low, fp.close, fp.poc
        verdict = self.verdict(total, o, cl, fp, min_move)
        return {
            "t": ts_ms, "tf": tf, "underlying": self.u,
            "price": {"o": o, "h": h, "l": l, "c": cl,
                      "vwap": total.vwap_num / total.vwap_den if total.vwap_den else None, "forwards": forwards},
            "CE": section_dict(secs["CE"]), "PE": section_dict(secs["PE"]), "TOTAL": section_dict(total),
            "delta": total.bull_dq - total.bear_dq, "poc": poc,
            "trade_count_approx": self.market == "india",
            "verdict": verdict,
            "top_bull": [{"expiry": k[0], "strike": k[1], "type": k[2], "flow": v[0]}
                         for k, v in sorted(top.items(), key=lambda kv: -kv[1][0])[:self.top_n] if v[0] > 0],
            "top_bear": [{"expiry": k[0], "strike": k[1], "type": k[2], "flow": v[1]}
                         for k, v in sorted(top.items(), key=lambda kv: -kv[1][1])[:self.top_n] if v[1] > 0],
        }

    def verdict(self, a: Acc, o: float | None, c: float | None, fp=None, min_move: float = 0.0) -> dict:
        """BUYERS PUSH / SELLERS PUSH / ABSORPTION / BALANCED (+ the absorbing price bucket)."""
        bull, bear = a.bull_dq, a.bear_dq
        move = (c - o) if (o is not None and c is not None) else 0.0
        if bull <= 0 and bear <= 0:
            return {"label": "BALANCED", "move": move}
        dom = BULL if bull >= bear else BEAR
        big, small = max(bull, bear), min(bull, bear)
        strong = big >= self.ratio * small
        if dom == BULL and move >= min_move:
            return {"label": "BUYERS PUSH", "move": move}
        if dom == BEAR and move <= -min_move:
            return {"label": "SELLERS PUSH", "move": move}
        if strong:
            bucket = None
            if fp is not None and fp.cells:
                key = (lambda kv: kv[1].bull_dq) if dom == BULL else (lambda kv: kv[1].bear_dq)
                bucket = max(fp.cells.items(), key=key)[0]
            return {"label": "ABSORPTION", "move": move, "aggressor": dom, "absorbed_at": bucket,
                    "absorbed_by": BEAR if dom == BULL else BULL}
        return {"label": "BALANCED", "move": move}


def allocate(d_oi: float, traded: float) -> tuple[float, float, float]:
    """Opening / closing / transfer lots of an OI interval (spec §4); |dOI| beyond the volume is clipped."""
    opening = min(max(d_oi, 0.0), traded)
    closing = min(max(-d_oi, 0.0), traded)
    return opening, closing, traded - opening - closing


def section_dict(a: Acc) -> dict:
    bull_gross = a.bull_added_dw
    bear_gross = a.bear_added_dw
    share = bull_gross / (bull_gross + bear_gross) if (bull_gross + bear_gross) > 0 else None
    bo, bc = a.book_open, a.book_close
    label = buildup(a.mtm_signal, a.oi_change_lots)
    return {
        "volume": {"lots": a.volume_lots, "dq": a.volume_dq, "trades": a.trades},
        "ask": {"lots": a.ask_lots, "dq": a.ask_dq, "orders": a.ask_orders, "trades": a.ask_trades},
        "bid": {"lots": a.bid_lots, "dq": a.bid_dq, "orders": a.bid_orders, "trades": a.bid_trades},
        "inside": {"lots": a.inside_lots, "dq": a.inside_dq,
                   "resolved": {"near": a.res_near, "tick": a.res_tick, "index": a.res_index, "split": a.res_split}},
        "aggression": {"bull_dq": a.bull_dq, "bear_dq": a.bear_dq, "delta": a.bull_dq - a.bear_dq},
        "confirmation": {"agree": a.confirm_agree, "total": a.confirm_total,
                         "pct": 100 * a.confirm_agree / a.confirm_total if a.confirm_total else None},
        "book": {"open": bo, "close": bc,
                 "change": tuple(bc[i] - bo[i] for i in range(4)) if bo and bc else None,
                 "fields": ["bid_lots", "bid_orders", "ask_lots", "ask_orders"]},
        "cancelled": {"ask_lots": a.cancel_ask_lots, "bid_lots": a.cancel_bid_lots},
        "oi": {"start": a.oi_start, "end": a.oi_end, "change_lots": a.oi_change_lots, "change_dq": a.oi_change_dq,
               "change_dw": a.oi_change_dw,
               "opening": a.opening_lots, "closing": a.closing_lots, "transfer": a.transfer_lots,
               "unallocated": a.unallocated_lots, "buildup": label,
               "buildup_counts": {"LONG BUILD-UP": a.bu_long, "SHORT BUILD-UP": a.bu_short,
                                  "SHORT COVERING": a.bu_cover, "LONG UNWINDING": a.bu_unwind}},
        "money": {"bull": a.bull_dw, "bear": a.bear_dw, "net": a.bull_dw - a.bear_dw,
                  "bull_raw": a.bull_raw, "bear_raw": a.bear_raw, "bull_share_pct": None if share is None else 100 * share,
                  "added": a.bull_added_dw + a.bear_added_dw, "released": a.bull_released_dw + a.bear_released_dw,
                  "bull_added": a.bull_added_dw, "bull_released": a.bull_released_dw,
                  "bear_added": a.bear_added_dw, "bear_released": a.bear_released_dw,
                  "passive_bull": a.passive_bull_dw, "passive_bear": a.passive_bear_dw,
                  "margin_estimated_lots": a.estimated_margin_lots},
        "pnl": {"bull": a.bull_pnl, "bear": -a.bull_pnl},
    }
