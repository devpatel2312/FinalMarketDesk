"""Support / resistance engine v2 (docs/sr-engine-spec.md). Pure logic: no I/O.

One SREngine per (symbol, expiry, basis). Feed it the chain once per second:

    eng.evaluate(rows, price, ts_ms)   rows = {strike: (oi, volume) for calls}, {strike: ...puts}

It returns the events produced by that evaluation (dicts shaped like sr_events rows) and keeps the
current snapshot for the API. All times are epoch milliseconds.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .sr_states import ROLES, bias, state_info

SIDES = ("S", "R")          # S = support (puts), R = resistance (calls)
FLAG_RECONSTRUCTED = 1
FLAG_WINDOW_EXIT = 2
FLAG_FIRST_LIVE = 4


@dataclass
class SRConfig:
    depth: int = 0          # 0 = scan all strikes from ATM-1 up (calls) / ATM+1 down (puts)
    lean_metric: str = "leader_metric"       # leader_metric | oi | volume | either
    threshold: float = 75.0
    tie_margin: float = 5.0
    shift_margin_pct: float = 2.0
    min_hold_s: float = 10.0
    settle_s: float = 60.0
    trend_minutes: float = 5.0
    confusion_mode: str = "metric_diff"      # metric_diff | strike_gap
    confusion_min_minutes: float = 60.0
    confusion_diff_pct: float = 20.0
    confusion_gap_strikes: int = 4

    @classmethod
    def from_dict(cls, d: dict | None) -> "SRConfig":
        d = d or {}
        keymap = {"sr_depth": "depth", "lean_threshold": "threshold", "lean_tie_margin": "tie_margin",
                  "min_hold_seconds": "min_hold_s", "settle_seconds": "settle_s"}
        kw = {}
        for k, v in d.items():
            k2 = keymap.get(k, k)
            if k2 in cls.__dataclass_fields__:
                kw[k2] = v
        return cls(**kw)


# ----------------------------------------------------------------- pure helpers
def nearest_index(ks: list[float], price: float) -> int:
    return min(range(len(ks)), key=lambda i: (abs(ks[i] - price), ks[i]))


def window(strikes, atm: float, side: str, depth: int = 0) -> list[float]:
    """Resistance (calls): from ATM-1 upward. Support (puts): from ATM+1 downward.
    depth = 0 (default, docs/SR_SPEC.md) scans ALL strikes in that direction; depth > 0 limits the
    scan to ATM+depth / ATM-depth."""
    ks = sorted(strikes)
    if not ks:
        return []
    i = ks.index(atm) if atm in ks else nearest_index(ks, atm)
    if side == "R":
        return ks[max(0, i - 1): (i + depth + 1) if depth > 0 else len(ks)]
    return ks[(max(0, i - depth) if depth > 0 else 0): i + 2]


def pct_table(vals: dict[float, tuple[float, float]], win: list[float]) -> dict[float, tuple[float, float]]:
    """strike -> (pct_oi, pct_vol) relative to the window maxima."""
    mo = max((vals[k][0] for k in win), default=0) or 0
    mv = max((vals[k][1] for k in win), default=0) or 0
    return {k: (vals[k][0] / mo * 100 if mo else 0.0, vals[k][1] / mv * 100 if mv else 0.0) for k in win}


def argmax_nearest(win: list[float], val, price: float) -> float | None:
    cands = [k for k in win if val(k) > 0]
    if not cands:
        return None
    return max(cands, key=lambda k: (val(k), -abs(k - price)))


# metric codes -> display labels (docs/SR_SPEC.md section 1)
METRIC_LABEL = {"oi": "OI", "volume": "VOL", "oi+vol": "OI+VOL"}


def metric_index(metric: str) -> int:
    """Index into (oi, volume) for a metric code; OI+VOL is valued by OI."""
    return 1 if metric == "volume" else 0


def pick_candidate(vals: dict, win: list[float], price: float) -> tuple[float, str] | None:
    """docs/SR_SPEC.md section 1: the highest-OI strike and the highest-volume strike in the window;
    the one nearer to price is the level, labelled with that metric. Same strike -> "oi+vol".
    Equidistant -> the OI leader."""
    ko = argmax_nearest(win, lambda k: vals[k][0], price)
    kv = argmax_nearest(win, lambda k: vals[k][1], price)
    if ko is None and kv is None:
        return None
    if ko is None:
        return kv, "volume"
    if kv is None:
        return ko, "oi"
    if ko == kv:
        return ko, "oi+vol"
    return (kv, "volume") if abs(kv - price) < abs(ko - price) else (ko, "oi")


def _lean_one(pcts: dict, leader: float, metric: str, cfg: "SRConfig", prev_lean: str) -> dict:
    """docs/SR_SPEC.md section 2 - lean on ONE metric (oi | volume | either)."""
    def p(k):
        po, pv = pcts[k]
        return po if metric == "oi" else pv if metric == "volume" else max(po, pv)
    above = [k for k in pcts if k > leader]
    below = [k for k in pcts if k < leader]
    up = max(above, key=lambda k: (p(k), -abs(k - leader)), default=None)
    dn = max(below, key=lambda k: (p(k), -abs(k - leader)), default=None)
    up_pct = p(up) if up is not None else 0.0
    dn_pct = p(dn) if dn is not None else 0.0
    t = cfg.threshold
    if up_pct >= t and dn_pct >= t:
        if abs(up_pct - dn_pct) <= cfg.tie_margin:      # too close to call: keep the previous lean
            lean = prev_lean if prev_lean in ("WTT", "WTB", "STRONG") else "STRONG"
        else:
            lean = "WTT" if up_pct > dn_pct else "WTB"
    elif up_pct >= t:
        lean = "WTT"
    elif dn_pct >= t:
        lean = "WTB"
    else:
        lean = "STRONG"
    return {"lean": lean, "metric": metric, "up_strike": up, "up_pct": up_pct, "down_strike": dn,
            "down_pct": dn_pct, "challengers": {k: p(k) for k in pcts if k != leader and p(k) >= t}}


def lean_of(pcts: dict, leader: float, metric: str, cfg: "SRConfig", prev_lean: str = "STRONG") -> dict:
    """WTT / WTB / STRONG (docs/SR_SPEC.md section 2).

    A challenger >= threshold ABOVE the level -> WTT, BELOW -> WTB. Both: the larger % wins; within
    tie_margin points -> keep the previous lean. None -> STRONG.
    metric "oi+vol" (level picked by both): use whichever metric has the higher challenger %."""
    if metric != "oi+vol":
        return _lean_one(pcts, leader, metric, cfg, prev_lean)
    a = _lean_one(pcts, leader, "oi", cfg, prev_lean)
    b = _lean_one(pcts, leader, "volume", cfg, prev_lean)
    top = lambda r: max(r["up_pct"], r["down_pct"])
    return a if top(a) >= top(b) else b


def confusion_tier(minutes: float) -> str | None:
    if minutes >= 180:
        return "3h+"
    if minutes >= 120:
        return "2h"
    if minutes >= 60:
        return "1h"
    return None


# ----------------------------------------------------------------- one side
@dataclass
class SideState:
    side: str
    leader: float | None = None
    metric: str = "oi"
    prev_leader: float | None = None       # replaced by the last shift (for RETAKE)
    state: str | None = None
    level: int = 0
    lean: str = "STRONG"
    lean_info: dict = field(default_factory=dict)
    settle_until: int = 0
    last_shift_ts: int = 0
    pending: tuple[float, str, int] | None = None   # (strike, metric, since_ts)
    challengers: dict = field(default_factory=dict)
    history: dict = field(default_factory=dict)      # strike -> deque[(ts, pct)] for trends
    snapshot: dict = field(default_factory=dict)
    shown: tuple | None = None                       # last row given out by changes()


class SREngine:
    def __init__(self, symbol: str, expiry: str, basis: str, env: str, cfg: SRConfig | None = None):
        self.symbol, self.expiry, self.basis, self.env = symbol, expiry, basis, env
        self.cfg = cfg or SRConfig()
        self.sides = {s: SideState(s) for s in SIDES}
        self.trade_date = ""
        self.confusion_since: int | None = None
        self.confusion_active = False
        self.last_eval = 0
        self.price: float | None = None
        self.atm: float | None = None
        self.baseline_done = False

    # ------------------------------------------------------------- helpers
    def _role(self, s: SideState, role: str) -> str:
        return ROLES[s.side][role]

    def _row(self, s: SideState, ts: int, kind: str, vals, pcts, reason: str = "", flags: int = 0) -> dict:
        k = s.leader
        oi, vol = vals.get(k, (0, 0)) if k is not None else (0, 0)
        po, pv = pcts.get(k, (0, 0)) if k is not None else (0, 0)
        info = state_info(s.state) if s.state else {"score": 0}
        li = s.lean_info or {}
        return {"trade_date": self.trade_date, "env": self.env, "symbol": self.symbol, "expiry": self.expiry,
                "side": s.side, "ts": int(ts), "kind": kind, "strike": k, "metric_used": s.metric,
                "oi": oi, "volume": vol, "pct_oi": po, "pct_vol": pv, "state_code": s.state or "",
                "score": info["score"], "lean": s.lean, "up_strike": li.get("up_strike"), "up_pct": li.get("up_pct"),
                "down_strike": li.get("down_strike"), "down_pct": li.get("down_pct"), "level": s.level,
                "price": self.price, "reason": reason, "flags": flags}

    def _lean_metric(self, s: SideState) -> str:
        m = self.cfg.lean_metric
        return s.metric if m == "leader_metric" else m      # "oi+vol" is resolved inside lean_of

    def _next_state(self, s: SideState, lean: str) -> str:
        """docs/SR_SPEC.md section 2 - a shift state stays until the lean changes or another shift.
        After a shift up:   STRONG -> stays SHIFT_UP, WTT -> SHIFT_UP_WTT (G3), WTB -> plain WTB.
        After a shift down: STRONG -> stays SHIFT_DOWN, WTB -> SHIFT_DOWN_WTB (R2), WTT -> plain WTT.
        SHIFT_UP_WTT stays while WTT; SHIFT_DOWN_WTB stays while WTB; otherwise the plain state."""
        r = lambda role: self._role(s, role)
        cur = s.state
        plain = {"WTT": r("wtt"), "WTB": r("wtb"), "STRONG": r("strong")}[lean]
        if cur == r("shift_up"):
            return {"STRONG": cur, "WTT": r("shift_up_lean"), "WTB": r("wtb")}[lean]
        if cur == r("shift_up_lean"):
            return cur if lean == "WTT" else plain
        if cur == r("shift_down"):
            return {"STRONG": cur, "WTB": r("shift_down_lean"), "WTT": r("wtt")}[lean]
        if cur == r("shift_down_lean"):
            return cur if lean == "WTB" else plain
        return plain

    def _trend(self, s: SideState, strike: float, pct: float, ts: int) -> str:
        h = s.history.setdefault(strike, deque())
        h.append((ts, pct))
        cut = ts - self.cfg.trend_minutes * 60_000
        while len(h) > 1 and h[1][0] <= cut:
            h.popleft()
        d = pct - h[0][1]
        return "rising" if d > 1 else "falling" if d < -1 else "flat"

    # ------------------------------------------------------------- baseline / restore
    def seed_baseline(self, calls: dict, puts: dict, price: float, ts: int, trade_date: str,
                      reconstructed: bool = False) -> list[dict]:
        """Baseline from the previous close (prev_close anchors): leader + lean, plain states."""
        self.trade_date = trade_date
        self.price = price
        events = []
        for s, vals in ((self.sides["S"], puts), (self.sides["R"], calls)):
            if not vals:
                continue
            ks = sorted(vals)
            atm = ks[nearest_index(ks, price)]
            win = window(ks, atm, s.side, self.cfg.depth)
            pcts = pct_table(vals, win)
            cand = pick_candidate(vals, win, price)
            if cand is None:
                continue
            s.leader, s.metric = cand
            li = lean_of(pcts, s.leader, self._lean_metric(s), self.cfg)
            s.lean, s.lean_info, s.challengers = li["lean"], li, dict(li["challengers"])
            s.level = 0
            s.state = self._role(s, {"WTT": "wtt", "WTB": "wtb", "STRONG": "strong"}[s.lean])
            events.append(self._row(s, ts, "BASELINE", vals, pcts, "prev_close",
                                    FLAG_RECONSTRUCTED if reconstructed else 0))
        self.baseline_done = bool(events)
        return events

    def restore(self, events: list[dict]) -> None:
        """Rebuild the live state from today's sr_events (restart recovery)."""
        for e in sorted(events, key=lambda e: e["ts"]):
            if e["kind"] in ("CONFUSION_START", "CONFUSION_END"):
                self.confusion_active = e["kind"] == "CONFUSION_START"
                self.confusion_since = int(e.get("down_strike") or e["ts"]) if self.confusion_active else None
                continue
            s = self.sides.get(e["side"])
            if s is None:
                continue
            if e["kind"] in ("LEADER_CHANGE", "RETAKE"):
                s.prev_leader = s.leader
                s.last_shift_ts = e["ts"]
                s.settle_until = e["ts"] + int(self.cfg.settle_s * 1000)
            s.leader = e["strike"]
            s.metric = e.get("metric_used") or s.metric
            s.state = e.get("state_code") or s.state
            s.level = int(e.get("level") or 0)
            s.lean = e.get("lean") or s.lean
            self.trade_date = e.get("trade_date") or self.trade_date
            self.baseline_done = True

    # ------------------------------------------------------------- main step
    def evaluate(self, calls: dict, puts: dict, price: float, ts: int, trade_date: str) -> list[dict]:
        """calls / puts: {strike: (oi, volume)}. Returns sr_events rows produced by this step."""
        if ts - self.last_eval < 1000 and self.last_eval:
            return []
        self.last_eval = ts
        if trade_date != self.trade_date and self.trade_date:
            for s in self.sides.values():   # level counters reset each trading day (D5)
                s.level = 0
        self.trade_date = trade_date
        self.price = price
        events: list[dict] = []
        shifted_any = False
        for s, vals in ((self.sides["S"], puts), (self.sides["R"], calls)):
            if not vals:
                continue
            ks = sorted(vals)
            atm = ks[nearest_index(ks, price)]
            self.atm = atm
            win = window(ks, atm, s.side, self.cfg.depth)
            pcts = pct_table(vals, win)
            cand = pick_candidate(vals, win, price)
            if cand is None:
                continue
            first = s.leader is None
            if first:   # no baseline (e.g. anchors missing): first live evaluation is the baseline
                s.leader, s.metric = cand
                li = lean_of(pcts, s.leader, self._lean_metric(s), self.cfg)
                s.lean, s.lean_info, s.challengers = li["lean"], li, dict(li["challengers"])
                s.state = self._role(s, {"WTT": "wtt", "WTB": "wtb", "STRONG": "strong"}[s.lean])
                events.append(self._row(s, ts, "BASELINE", vals, pcts, "first live update", FLAG_FIRST_LIVE))
                self._snapshot(s, vals, pcts, ts)
                continue

            # ---- shift detection with guard
            shift = None
            if s.leader not in win:
                shift = (cand[0], cand[1], "window_exit", FLAG_WINDOW_EXIT)
                s.pending = None
            elif cand[0] != s.leader:
                m = cand[1]
                idx = metric_index(m)
                old_v = vals.get(s.leader, (0, 0))[idx]
                new_v = vals[cand[0]][idx]
                # the challenger must beat the current leader by shift_margin_pct on its own metric
                beats = new_v > 0 and new_v >= old_v * (1 + self.cfg.shift_margin_pct / 100)
                if beats:
                    if s.pending and s.pending[0] == cand[0]:
                        if ts - s.pending[2] >= self.cfg.min_hold_s * 1000:
                            shift = (cand[0], m, "", 0)
                    else:
                        s.pending = (cand[0], m, ts)
                        if self.cfg.min_hold_s <= 0:
                            shift = (cand[0], m, "", 0)
                else:
                    s.pending = None
            else:
                s.pending = None
                s.metric = cand[1]

            if shift:
                new, metric, reason, flags = shift
                up = new > s.leader
                kind = "RETAKE" if s.prev_leader == new else "LEADER_CHANGE"
                s.prev_leader, s.leader, s.metric, s.pending = s.leader, new, metric, None
                s.last_shift_ts = ts
                s.settle_until = ts + int(self.cfg.settle_s * 1000)
                s.level = 0
                s.state = self._role(s, "shift_up" if up else "shift_down")
                shifted_any = True
                s.lean_info = {}
                events.append(self._row(s, ts, kind, vals, pcts,
                                        reason or ("shift up (bottom to top)" if up else "shift down (top to bottom)"), flags))

            # ---- lean (not during the settle window)
            li = lean_of(pcts, s.leader, self._lean_metric(s), self.cfg, prev_lean=s.lean)
            settling = ts < s.settle_until
            # challengers enter / exit (logged even while settling: they show the decay of the old leader)
            for k, p in li["challengers"].items():
                if k not in s.challengers:
                    events.append({**self._row(s, ts, "CHALLENGER_ENTER", vals, pcts, f"{k} reached {p:.1f}%"),
                                   "up_strike": k if k > s.leader else None, "up_pct": p if k > s.leader else None,
                                   "down_strike": k if k < s.leader else None, "down_pct": p if k < s.leader else None})
            for k in list(s.challengers):
                if k not in li["challengers"]:
                    events.append(self._row(s, ts, "CHALLENGER_EXIT", vals, pcts, f"{k} fell below {self.cfg.threshold:.0f}%"))
            s.challengers = dict(li["challengers"])
            if not settling:
                new_state = self._next_state(s, li["lean"])
                changed = li["lean"] != s.lean or new_state != s.state
                s.lean, s.lean_info = li["lean"], li
                if changed:
                    s.state = new_state
                    events.append(self._row(s, ts, "LEAN_CHANGE", vals, pcts, f"lean {li['lean']}"))
            self._snapshot(s, vals, pcts, ts, li)

        events += self._confusion(ts, shifted_any)
        return events

    # ------------------------------------------------------------- confusion
    def _confusion(self, ts: int, shifted: bool) -> list[dict]:
        S, R = self.sides["S"], self.sides["R"]
        if S.leader is None or R.leader is None:
            return []
        calm = not shifted and S.lean == "STRONG" and R.lean == "STRONG" \
            and ts >= S.settle_until and ts >= R.settle_until
        if calm:
            if self.cfg.confusion_mode == "strike_gap":
                step = self._step or 1
                close = abs(R.leader - S.leader) / step <= self.cfg.confusion_gap_strikes
            else:   # metric_diff on OI (decision D3)
                so, ro = S.snapshot.get("oi") or 0, R.snapshot.get("oi") or 0
                close = max(so, ro) > 0 and abs(so - ro) / max(so, ro) * 100 <= self.cfg.confusion_diff_pct
            calm = close
        out = []
        if calm:
            if self.confusion_since is None:
                self.confusion_since = ts
            if not self.confusion_active and ts - self.confusion_since >= self.cfg.confusion_min_minutes * 60_000:
                self.confusion_active = True
                out.append(self._conf_row(ts, "CONFUSION_START"))
        else:
            if self.confusion_active:
                out.append(self._conf_row(ts, "CONFUSION_END"))
            self.confusion_active = False
            self.confusion_since = None
        return out

    _step: float | None = None

    def set_step(self, strikes) -> None:
        ks = sorted(strikes)
        diffs = [b - a for a, b in zip(ks, ks[1:]) if b > a]
        self._step = min(diffs) if diffs else None

    def _conf_row(self, ts: int, kind: str) -> dict:
        S = self.sides["S"]
        # down_strike carries the confusion start ts so a restart can resume the timer
        return {"trade_date": self.trade_date, "env": self.env, "symbol": self.symbol, "expiry": self.expiry,
                "side": "B", "ts": int(ts), "kind": kind, "strike": S.leader, "metric_used": "oi", "oi": 0,
                "volume": 0, "pct_oi": 0, "pct_vol": 0, "state_code": "CONFUSION", "score": 0, "lean": "",
                "up_strike": self.sides["R"].leader, "up_pct": None, "down_strike": self.confusion_since,
                "down_pct": None, "level": 0, "price": self.price,
                "reason": f"{self.confusion_minutes(ts):.0f} min range-bound", "flags": 0}

    def confusion_minutes(self, ts: int) -> float:
        return (ts - self.confusion_since) / 60_000 if self.confusion_since is not None else 0.0

    # ------------------------------------------------------------- snapshot / changes / bias
    def _snapshot(self, s: SideState, vals, pcts, ts: int, li: dict | None = None) -> None:
        li = li or s.lean_info or {}
        k = s.leader
        info = state_info(s.state)
        chall = []
        for ck, cp in sorted(s.challengers.items(), key=lambda kv: -kv[1])[:3]:
            chall.append({"strike": ck, "pct": cp, "trend": self._trend(s, ck, cp, ts),
                          "side": "up" if ck > k else "down"})
        idx = metric_index(s.metric)
        lead_pct = pcts.get(k, (0, 0))[idx]
        lv = vals.get(k, (0, 0))
        # one level, one metric (SR_SPEC section 1): `value` is the chosen metric only; `other` is for tooltips
        other_metric = "volume" if idx == 0 else "oi"
        level_view = {"label": METRIC_LABEL[s.metric], "value": lv[idx],
                      "other": {"label": METRIC_LABEL[other_metric], "value": lv[1 - idx]}}
        s.snapshot = {"side": s.side, "strike": k, "leader_metric": s.metric, **level_view, "oi": vals.get(k, (0, 0))[0],
                      "volume": vals.get(k, (0, 0))[1], "pct_oi": pcts.get(k, (0, 0))[0], "pct_vol": pcts.get(k, (0, 0))[1],
                      "leader_pct": lead_pct, "state": info, "level": s.level, "lean": s.lean,
                      "lean_now": li.get("lean") or s.lean,          # without the settle time after a shift
                      "up_strike": li.get("up_strike"), "up_pct": li.get("up_pct") or 0.0,
                      "down_strike": li.get("down_strike"), "down_pct": li.get("down_pct") or 0.0,
                      "challengers": chall, "settling": ts < s.settle_until,
                      "pending": s.pending[0] if s.pending else None,
                      "distance": (k - self.price) if self.price is not None and k is not None else None}

    def changes(self, ts: int) -> list[dict]:
        """Rows of the events table: one per side whenever the level strike, its state (STRONG / WTT / WTB) or the
        WTT / WTB strike has changed since the last call. STRONG rows carry the closest strike for information."""
        out = []
        for s in self.sides.values():
            if s.leader is None or not s.snapshot:
                continue
            up, dn = ((s.snapshot[f"{d}_strike"], s.snapshot[f"{d}_pct"]) for d in ("up", "down"))
            state = s.snapshot["lean_now"]
            if state == "STRONG" and max(up[1], dn[1]) >= self.cfg.threshold:
                # strikes on both sides are above the threshold and about equal: the engine keeps its old state, but a
                # level with a challenger is not strong. Name the larger one and stay with it while the tie lasts.
                was = s.shown[1] if s.shown and s.shown[0] == s.leader else "STRONG"
                state = was if was != "STRONG" else "WTT" if up[1] >= dn[1] else "WTB"
            strike, pct = up if state == "WTT" else dn if state == "WTB" else max(up, dn, key=lambda x: x[1])
            key = (s.leader, state, strike if state != "STRONG" else None)
            if key != s.shown:
                s.shown = key
                out.append({"ts": int(ts), "side": s.side, "strike": s.leader, "state": state, "challenger": strike,
                            "pct": round(pct, 1) if strike is not None else None})
        return out

    def overall_bias(self, ts: int) -> dict:
        S, R = self.sides["S"], self.sides["R"]
        if not S.state or not R.state:
            return {"total": 0, "label": "Waiting for data", "override": None}
        total = state_info(S.state)["score"] + state_info(R.state)["score"]
        b = bias(total)
        if self.confusion_active and abs(total) <= 2:
            b.update(label="Confusion", override="confusion")
        return b

    def current(self, ts: int) -> dict:
        mins = self.confusion_minutes(ts) if self.confusion_active else 0.0
        return {"symbol": self.symbol, "expiry": self.expiry, "basis": self.basis, "price": self.price, "atm": self.atm,
                "support": self.sides["S"].snapshot or None, "resistance": self.sides["R"].snapshot or None,
                "overall_bias": self.overall_bias(ts),
                "confusion": {"active": self.confusion_active, "minutes": round(mins, 1), "tier": confusion_tier(mins),
                              "mode": self.cfg.confusion_mode},
                "config": {"threshold": self.cfg.threshold, "depth": self.cfg.depth, "settle_s": self.cfg.settle_s}}

    def signature(self) -> tuple:
        """Changes only when something the WS 'sr' channel should push changes."""
        S, R = self.sides["S"], self.sides["R"]
        return (S.leader, S.state, S.lean, S.level, tuple(sorted(S.challengers)),
                R.leader, R.state, R.lean, R.level, tuple(sorted(R.challengers)),
                self.overall_bias(0)["label"], self.confusion_active)
