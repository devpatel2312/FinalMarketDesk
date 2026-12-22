"""TrueData's live feed (wss://push.truedata.in:8086): ticks and best bid / ask of up to 50 symbols at once (the trial's limit).

Messages (JSON), as TrueData's own Python package reads them:
  {"success": true, "message": "TrueData Real Time Data Service", "maxsymbols": 50, ...}       connected
  {"method": "addsymbol" | "removesymbol", "symbols": [...]}                                    sent by us
  {"message": "symbols added", "symbollist": [[symbol, id, time, ltp, ltq, atp, total qty, open, high, low, prev close,
                                               oi, prev oi, turnover, bid, bid qty, ask, ask qty, ...], ...]}
  {"trade": [id, time, ltp, ltq, atp, total qty, open, high, low, prev close, oi, prev oi, turnover, tag, seq,
             bid, bid qty, ask, ask qty]}
  {"bidask": [id, time, bid, bid qty, ask, ask qty]}
Times are IST, to the second. Nothing here asks Nubra.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.parse
from datetime import datetime

from .settings import IST

log = logging.getLogger("td_live")
URL = "wss://push.truedata.in:8086"
MAX_SYMBOLS = 50


def ms(stamp: str) -> int:
    return int(datetime.fromisoformat(stamp[:19]).replace(tzinfo=IST).timestamp() * 1000)


def num(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return float("nan")


class Feed:
    """One connection for the whole app. want() sets the symbols; take() hands over what came in since the last call."""

    def __init__(self, user: str, password: str, url: str = URL, connect=None):
        self.user, self.password, self.url = user, password, url
        self._connect = connect                                         # tests give their own
        self.wanted: list[str] = []
        self.sent: set[str] = set()
        self.ids: dict[str, str] = {}                                   # TrueData's id -> symbol
        self.quote: dict[str, dict] = {}                                # symbol -> ltp, bid, ask, oi, volume (day total), prev close, prev oi
        self.trades: dict[str, list] = {}                               # symbol -> [(ms, price, qty, bid, ask, oi)] since take()
        self.ws = None
        self.task: asyncio.Task | None = None
        self.error: str | None = None
        self.last_msg = 0.0
        self.max = MAX_SYMBOLS

    # ------------------------------------------------------------------------------------- use
    async def want(self, symbols: list[str]) -> None:
        self.wanted = list(dict.fromkeys(symbols))[:self.max]
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._run(), name="truedata-live")
        await self._sync()

    def take(self) -> tuple[dict[str, list], dict[str, dict]]:
        got, self.trades = self.trades, {}
        return got, self.quote

    async def stop(self) -> None:
        self.wanted = []
        if self.task:
            self.task.cancel()
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:
                pass

    # ------------------------------------------------------------------------------------- connection
    async def _sync(self) -> None:
        ws = self.ws
        if ws is None:
            return
        drop, add = [s for s in self.sent if s not in self.wanted], [s for s in self.wanted if s not in self.sent]
        if drop:
            await ws.send(json.dumps({"method": "removesymbol", "symbols": drop}))
            self.sent -= set(drop)
            for s in drop:
                self.quote.pop(s, None)
        if add:
            await ws.send(json.dumps({"method": "addsymbol", "symbols": add}))
            self.sent |= set(add)

    async def _run(self) -> None:
        wait = 2
        while self.wanted:
            try:
                q = urllib.parse.urlencode({"user": self.user, "password": self.password})
                if self._connect is None:
                    from websockets.asyncio.client import connect
                    self._connect = lambda u: connect(u, open_timeout=20, max_size=2 ** 23, ping_interval=20)
                async with self._connect(f"{self.url}?{q}") as ws:
                    self.ws, self.sent, self.error = ws, set(), None
                    await self._sync()
                    wait = 2
                    async for raw in ws:
                        self.last_msg = time.time()
                        self._message(json.loads(raw))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.error = f"TrueData live feed: {type(e).__name__}"                     # never the address: it has the password
                log.warning("%s; connecting again in %d s", self.error, wait)
            finally:
                self.ws = None
            await asyncio.sleep(wait)
            wait = min(wait * 2, 60)

    def _message(self, m: dict) -> None:
        if "trade" in m:
            r = m["trade"]
            s = self.ids.get(str(r[0]))
            if s is None:
                return
            q = self.quote.setdefault(s, {})
            bid, ask = q.get("bid"), q.get("ask")                                         # the quote before the trade
            t, price, qty = ms(r[1]), num(r[2]), num(r[3])
            q.update(t=t, ltp=price, volume=num(r[5]), oi=num(r[10]), prev_close=num(r[9]), prev_oi=num(r[11]))
            if len(r) > 18:
                q.update(bid=num(r[15]), ask=num(r[17]))
            if qty > 0:
                self.trades.setdefault(s, []).append((t, price, qty, bid, ask, q["oi"]))
        elif "bidask" in m:
            r = m["bidask"]
            s = self.ids.get(str(r[0]))
            if s is not None:
                self.quote.setdefault(s, {}).update(t=ms(r[1]), bid=num(r[2]), ask=num(r[4]))
        elif m.get("message") in ("symbols added", "touchline"):
            for r in m.get("symbollist") or []:
                s = r[0]
                self.ids[str(r[1])] = s
                self.quote[s] = {"t": ms(r[2]), "ltp": num(r[3]), "volume": num(r[6]), "prev_close": num(r[10]), "oi": num(r[11]),
                                 "prev_oi": num(r[12]), "bid": num(r[14]) if len(r) > 16 else None, "ask": num(r[16]) if len(r) > 16 else None}
        elif m.get("message") == "TrueData Real Time Data Service":
            self.max = min(MAX_SYMBOLS, int(m.get("maxsymbols") or MAX_SYMBOLS))
        elif m.get("success") is False:
            self.error = f"TrueData live feed: {m.get('message')}"
            log.warning(self.error)
