"""WS /live fan-out.

Client -> server:  {"op": "sub" | "unsub", "channel": "tick"|"candle"|"depth"|"chain"|"sr", "keys": [...]}
  sr     key = "<symbol>|<expiry YYYY-MM-DD>|<spot|future>"  (pushed only when the S/R signature changes)
  tick   key = instrument_id
  candle key = "<instrument_id>|<tf>"
  depth  key = instrument_id
  chain  key = "<symbol>|<expiry YYYY-MM-DD>|<spot|future>"
Server -> client (batched, at most every `interval` s):
  {"t": ms, "tick": {iid: {changed fields}}, "candle": {key: candle}, "depth": {iid: book},
   "chain": {key: {"full": chain} | {"diff": {"rows": {strike: {"ce": {..}, "pe": {..}}}, "head": {..}}}}}
Each client has a bounded queue; when it is full the oldest message is dropped.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import date

log = logging.getLogger("hub")
QUEUE_MAX = 32
FLAT_LEG = ("ltp", "chg", "chg_pct", "volume", "oi", "oi_chg", "oi_chg_pct", "bid", "ask", "bq", "aq", "iv",
            "delta", "gamma", "theta", "vega", "intrinsic", "time_value")


class Client:
    def __init__(self):
        self.q: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_MAX)
        self.subs: dict[str, set[str]] = {"tick": set(), "candle": set(), "depth": set(), "chain": set(), "sr": set()}
        self.sent_sr: dict[str, object] = {}
        self.sent_tick: dict[str, dict] = {}
        self.sent_chain: dict[str, dict] = {}
        self.dropped = 0

    def push(self, msg: dict) -> None:
        if self.q.full():
            try:
                self.q.get_nowait()
                self.dropped += 1
            except asyncio.QueueEmpty:
                pass
        self.q.put_nowait(msg)


def _flat_chain(chain: dict) -> dict:
    """{strike: {"ce": {...}, "pe": {...}}} with only display fields, for diffing."""
    out = {}
    for r in chain["rows"]:
        k = str(r["strike"])
        out[k] = {}
        for side in ("ce", "pe"):
            leg = r.get(side)
            if leg:
                # every scalar field of the leg (the Columns panel can show any of them), FLAT_LEG always present
                d = {f: leg.get(f) for f in FLAT_LEG}
                d.update({f: v for f, v in leg.items() if f not in d and f != "id"
                          and (v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)))})
                for base in ("chg_from_open", "chg_from_prev"):
                    for g, v in (leg.get(base) or {}).items():
                        d[f"{base}.{g}"] = v
                out[k][side] = d
    return out


def diff_chain(prev: dict, cur: dict) -> dict:
    rows = {}
    for k, sides in cur.items():
        p = prev.get(k, {})
        for side, vals in sides.items():
            ps = p.get(side, {})
            ch = {f: v for f, v in vals.items() if ps.get(f) != v}
            if ch:
                rows.setdefault(k, {})[side] = ch
    return rows


class Hub:
    def __init__(self, live, chain_builder, interval: float = 1.0, sr_payload=None):
        self.sr_payload = sr_payload       # key -> (signature, payload) | None
        """chain_builder(symbol, expiry_date, basis) -> chain dict"""
        self.live = live
        self.build = chain_builder
        self.interval = interval
        self.clients: set[Client] = set()
        self._task = None

    def add(self) -> Client:
        c = Client()
        self.clients.add(c)
        return c

    def remove(self, c: Client) -> None:
        self.clients.discard(c)
        self._sync_candle_watch()

    def handle(self, c: Client, msg: dict) -> None:
        ch, keys = msg.get("channel"), [str(k) for k in (msg.get("keys") or [])][:500]
        if ch not in c.subs:
            return
        if msg.get("op") == "unsub":
            c.subs[ch] -= set(keys)
            for k in keys:
                c.sent_chain.pop(k, None)
                c.sent_tick.pop(k, None)
                c.sent_sr.pop(k, None)
        else:
            c.subs[ch] |= set(keys)
            if ch == "chain":     # send a full frame right away
                for k in keys:
                    c.sent_chain.pop(k, None)
            if ch == "sr":
                for k in keys:
                    c.sent_sr.pop(k, None)
        if ch == "candle":
            self._sync_candle_watch()

    def _sync_candle_watch(self) -> None:
        keys = set()
        for c in self.clients:
            for k in c.subs["candle"]:
                if "|" in k:
                    iid, tf = k.rsplit("|", 1)
                    keys.add((iid, tf))
        for iid, tf in keys:
            self.live.watch_candles(iid, tf)
        self.live.unwatch_candles(keys)

    def frame(self, c: Client, chains: dict[str, dict]) -> dict | None:
        msg: dict = {}
        ticks = {}
        for iid in c.subs["tick"]:
            st = self.live.snapshot(iid)
            if not st:
                continue
            last = c.sent_tick.get(iid, {})
            ch = {k: v for k, v in st.items() if last.get(k) != v}
            if ch:
                ticks[iid] = ch
                c.sent_tick[iid] = dict(st)
        if ticks:
            msg["tick"] = ticks
        cand = {}
        for k in c.subs["candle"]:
            iid, _, tf = k.rpartition("|")
            if (iid, tf) in self.live.dirty_candle:
                cv = self.live.candle(iid, tf)
                if cv:
                    cand[k] = cv
        if cand:
            msg["candle"] = cand
        dep = {}
        for iid in c.subs["depth"]:
            if iid in self.live.dirty_depth:
                b = self.live.depth_snapshot(iid)
                if b:
                    dep[iid] = b
        if dep:
            msg["depth"] = dep
        chs = {}
        for k in c.subs["chain"]:
            cur = chains.get(k)
            if cur is None:
                continue
            flat = _flat_chain(cur)
            head = {h: cur.get(h) for h in ("spot", "future", "basis_price", "atm", "data_ts")}
            if k not in c.sent_chain:
                chs[k] = {"full": cur}
            else:
                d = diff_chain(c.sent_chain[k]["flat"], flat)
                hd = {h: v for h, v in head.items() if c.sent_chain[k]["head"].get(h) != v}
                if d or hd:
                    chs[k] = {"diff": {"rows": d, "head": hd, "totals": cur["totals"],
                                       "analytics": cur["analytics"], "oi_weighted": cur["oi_weighted"]}}
            c.sent_chain[k] = {"flat": flat, "head": head}
        if chs:
            msg["chain"] = chs
        srs = {}
        if self.sr_payload is not None:
            for k in c.subs["sr"]:
                got = self.sr_payload(k)
                if got is None:
                    continue
                sig, payload = got
                if c.sent_sr.get(k) != sig:      # only on state / strike / lean / challenger / bias change
                    srs[k] = payload
                    c.sent_sr[k] = sig
        if srs:
            msg["sr"] = srs
        if not msg:
            return None
        msg["t"] = int(time.time() * 1000)
        return msg

    def tick(self) -> None:
        needed = {k for c in self.clients for k in c.subs["chain"]}
        chains = {}
        for k in needed:
            try:
                sym, exp, basis = (k.split("|") + ["spot"])[:3]
                chains[k] = self.build(sym, date.fromisoformat(exp), basis)
            except Exception as e:
                log.debug("chain %s: %s", k, e)
        for c in list(self.clients):
            m = self.frame(c, chains)
            if m:
                c.push(m)
        self.live.dirty_candle.clear()
        self.live.dirty_depth.clear()
        self.live.dirty_tick.clear()

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            if self.clients:
                try:
                    self.tick()
                except Exception:
                    log.exception("hub tick failed")
            else:
                self.live.dirty_candle.clear()
                self.live.dirty_depth.clear()
                self.live.dirty_tick.clear()

    def start(self):
        self._task = asyncio.create_task(self.run(), name="hub")
