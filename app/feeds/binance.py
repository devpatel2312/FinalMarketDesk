"""Binance public market data (no API key).

  Spot     wss://stream.binance.com:9443/stream   <sym>@aggTrade, <sym>@depth20@100ms
  USD-M    wss://fstream.binance.com/stream       <sym>@aggTrade, <sym>@depth20@100ms; OI via REST
  Options  wss://nbstream.binance.com/eoptions/stream  <UND>@ticker@<YYMMDD>  (+ /eapi REST:
           exchangeInfo for contracts, mark for greeks/IV fallback, openInterest)

Connections are closed by Binance after 24 h; we reconnect proactively at 23 h with overlap.
HTTP 451/403 on the REST ping means a region/IP block - surfaced as a clear status + alert.
Aggregate trades carry per-trade qty; the feed keeps cumulative UTC-day volume so candles
use the same "increase of cumulative volume" rule as India.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timezone

import httpx
import orjson

from ..models import Event, Instrument
from .base import GapTracker, now_ms

log = logging.getLogger("binance")
SPOT_REST, FUT_REST, OPT_REST = "https://api.binance.com", "https://fapi.binance.com", "https://eapi.binance.com"
SPOT_WS = "wss://stream.binance.com:9443/stream?streams="
FUT_WS = "wss://fstream.binance.com/stream?streams="
OPT_WS = "wss://nbstream.binance.com/eoptions/stream?streams="
ROTATE_S = 23 * 3600


class RegionBlocked(RuntimeError):
    pass


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


async def check_access(client: httpx.AsyncClient) -> None:
    r = await client.get(f"{SPOT_REST}/api/v3/ping")
    if r.status_code in (451, 403):
        raise RegionBlocked(f"Binance returned HTTP {r.status_code}: this server's region/IP is blocked "
                            "by Binance. Run the recorder from an allowed region or disable crypto.")
    r.raise_for_status()


async def load_instruments(client: httpx.AsyncClient, symbols: list[str], option_unds: list[str],
                           n_expiries: int) -> list[Instrument]:
    out = []
    for s in symbols:
        base = s.removesuffix("USDT")
        out.append(Instrument(f"BINANCE:SPOT:{s}", "binance", "BINANCE", "spot", base, s, tick_size=0.01, depth_levels=20))
        out.append(Instrument(f"BINANCE:PERP:{s}", "binance", "BINANCE", "perp", base, s, tick_size=0.1, depth_levels=20))
    if option_unds:
        r = await client.get(f"{OPT_REST}/eapi/v1/exchangeInfo")
        r.raise_for_status()
        by_und: dict[str, list[dict]] = {}
        for o in r.json().get("optionSymbols", []):
            und = o.get("underlying", "").removesuffix("USDT")
            if und in option_unds:
                by_und.setdefault(und, []).append(o)
        for und, lst in by_und.items():
            exps = sorted({o["expiryDate"] for o in lst})[:n_expiries]
            for o in lst:
                if o["expiryDate"] not in exps:
                    continue
                e = datetime.fromtimestamp(o["expiryDate"] / 1000, timezone.utc).date()
                ot = "CE" if o.get("side") == "CALL" else "PE"
                out.append(Instrument(f"BINANCE:OPT:{o['symbol']}", "binance", "BINANCE", "option", und, o["symbol"],
                                      expiry=e, strike=float(o["strikePrice"]), option_type=ot,
                                      lot_size=int(float(o.get("unit", 1)) or 1),
                                      tick_size=float(next((f.get("tickSize") for f in o.get("filters", [])
                                                            if f.get("filterType") == "PRICE_FILTER"), 0.1) or 0.1)))
    return out


class _Stream:
    """One combined-stream websocket with proactive rotation and overlap."""

    def __init__(self, feed: "BinanceFeed", name: str, url: str, handler):
        self.feed, self.name, self.url, self.handler = feed, name, url, handler
        self.last_msg = 0.0
        self.connected = False
        self.task: asyncio.Task | None = None
        self.error: str | None = None

    async def _consume(self, ws, active: dict) -> None:
        async for raw in ws:
            self.last_msg = time.time()
            if active["on"]:
                msg = orjson.loads(raw)
                try:
                    self.handler(msg.get("stream", ""), msg.get("data", msg))
                except Exception as e:
                    log.debug("%s handler: %s", self.name, e)

    async def run(self) -> None:
        import websockets
        delay = 1.0
        while True:
            try:
                async with websockets.connect(self.url, max_size=2**23, ping_interval=20) as ws:
                    self.connected, self.error, delay = True, None, 1.0
                    self.feed.gaps.close(self.name, now_ms())
                    active = {"on": True}
                    consumer = asyncio.create_task(self._consume(ws, active))
                    done, _ = await asyncio.wait({consumer}, timeout=ROTATE_S)
                    if consumer in done:
                        consumer.result()
                        raise ConnectionError("stream ended")
                    # proactive rotation: open the new connection, wait for data, then drop the old
                    async with websockets.connect(self.url, max_size=2**23, ping_interval=20) as ws2:
                        first = await asyncio.wait_for(ws2.recv(), timeout=30)
                        active["on"] = False
                        consumer.cancel()
                        await ws.close()
                        msg = orjson.loads(first)
                        self.handler(msg.get("stream", ""), msg.get("data", msg))
                        active2 = {"on": True}
                        await self._consume(ws2, active2)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.connected = False
                self.error = f"{type(e).__name__}: {e}"[:200]
                self.feed.gaps.open(self.name, int((self.last_msg or time.time()) * 1000), self.error)
                if "451" in self.error or "403" in self.error:
                    self.feed.blocked(self.error)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)


class BinanceFeed:
    name = "binance"

    def __init__(self, env: str, emit, cfg: dict, alerter=None):
        self.env, self.emit, self.cfg, self.alerter = env, emit, cfg, alerter
        self.instruments: list[Instrument] = []
        self.by_opt_symbol: dict[str, Instrument] = {}
        self.cum_vol: dict[str, tuple[date, float]] = {}
        self.gaps = GapTracker(env, "binance")
        self.streams: list[_Stream] = []
        self.tasks: list[asyncio.Task] = []
        self.status = {"state": "stopped", "error": None, "streams": []}

    def blocked(self, msg: str) -> None:
        self.status.update(state="blocked", error=msg)
        if self.alerter:
            self.alerter.alert("binance-blocked", msg)

    def _vol(self, iid: str, ts: int, qty: float) -> float:
        d = datetime.fromtimestamp(ts / 1000, timezone.utc).date()
        day, v = self.cum_vol.get(iid, (d, 0.0))
        if day != d:
            v = 0.0
        v += qty
        self.cum_vol[iid] = (d, v)
        return v

    def _ev(self, iid, ts, kind, fields):
        self.emit(Event(iid, self.env, "binance", int(ts or now_ms()), now_ms(), kind, fields))

    def _handle_spotfut(self, prefix: str):
        def h(stream: str, d: dict):
            sym = (d.get("s") or stream.split("@")[0]).upper()
            iid = f"BINANCE:{prefix}:{sym}"
            if "@aggTrade" in stream:
                q = _f(d.get("q")) or 0.0
                self._ev(iid, d.get("T"), "tick", {"ltp": _f(d.get("p")), "ltq": q, "volume": self._vol(iid, d.get("T") or now_ms(), q)})
            elif "@depth" in stream:
                bids = [(float(p), float(q), 0) for p, q in (d.get("bids") or d.get("b") or [])]
                asks = [(float(p), float(q), 0) for p, q in (d.get("asks") or d.get("a") or [])]
                self._ev(iid, d.get("T") or d.get("E"), "depth", {"bids": bids, "asks": asks})
        return h

    def _handle_options(self, stream: str, d):
        for t in (d if isinstance(d, list) else [d]):
            inst = self.by_opt_symbol.get(t.get("s"))
            if inst is None:
                continue
            self._ev(inst.instrument_id, t.get("E"), "greeks",
                     {"ltp": _f(t.get("c")), "bid": _f(t.get("bo")), "ask": _f(t.get("ao")), "bq": _f(t.get("bq")),
                      "aq": _f(t.get("aq")), "iv": (_f(t.get("vo")) or 0) * 100 or None, "delta": _f(t.get("d")),
                      "gamma": _f(t.get("g")), "theta": _f(t.get("t")), "vega": _f(t.get("v")),
                      "volume": _f(t.get("V"))})

    async def _poll_rest(self, client: httpx.AsyncClient) -> None:
        """Perp OI every 30 s; option mark/greeks every 5 s (fallback if the WS ticker is quiet);
        option OI every 30 s."""
        n = 0
        perps = [i for i in self.instruments if i.kind == "perp"]
        opt_keys = sorted({(i.underlying, i.expiry.strftime("%y%m%d")) for i in self.instruments if i.kind == "option"})
        while True:
            try:
                if self.by_opt_symbol:
                    r = await client.get(f"{OPT_REST}/eapi/v1/mark")
                    if r.status_code == 200:
                        for m in r.json():
                            inst = self.by_opt_symbol.get(m.get("symbol"))
                            if inst:
                                self._ev(inst.instrument_id, now_ms(), "greeks",
                                         {"iv": (_f(m.get("markIV")) or 0) * 100 or None, "delta": _f(m.get("delta")),
                                          "gamma": _f(m.get("gamma")), "theta": _f(m.get("theta")),
                                          "vega": _f(m.get("vega"))})
                    # LTP / bid / ask / volume (the eoptions WS endpoint may be unavailable - HTTP 404 seen 2026-11)
                    r = await client.get(f"{OPT_REST}/eapi/v1/ticker")
                    if r.status_code == 200:
                        for t in r.json():
                            inst = self.by_opt_symbol.get(t.get("symbol"))
                            if inst:
                                self._ev(inst.instrument_id, t.get("closeTime") or now_ms(), "greeks",
                                         {"ltp": _f(t.get("lastPrice")) or None, "bid": _f(t.get("bidPrice")) or None,
                                          "ask": _f(t.get("askPrice")) or None, "volume": _f(t.get("volume"))})
                if n % 6 == 0:
                    for p in perps:
                        r = await client.get(f"{FUT_REST}/fapi/v1/openInterest", params={"symbol": p.symbol})
                        if r.status_code == 200:
                            self._ev(p.instrument_id, r.json().get("time"), "greeks", {"oi": _f(r.json().get("openInterest"))})
                    for und, exp in opt_keys:
                        r = await client.get(f"{OPT_REST}/eapi/v1/openInterest",
                                             params={"underlyingAsset": und, "expiration": exp})
                        if r.status_code == 200:
                            for o in r.json():
                                inst = self.by_opt_symbol.get(o.get("symbol"))
                                if inst:
                                    self._ev(inst.instrument_id, o.get("timestamp"), "greeks",
                                             {"oi": _f(o.get("sumOpenInterest"))})
            except httpx.HTTPError as e:
                self.status["error"] = f"REST {type(e).__name__}"
            n += 1
            await asyncio.sleep(5)

    async def start(self, instruments: list[Instrument]) -> None:
        self.instruments = instruments
        self.by_opt_symbol = {i.symbol: i for i in instruments if i.kind == "option"}
        spot = [i.symbol.lower() for i in instruments if i.kind == "spot"]
        perp = [i.symbol.lower() for i in instruments if i.kind == "perp"]
        if spot:
            self.streams.append(_Stream(self, "spot", SPOT_WS + "/".join(
                f"{s}@aggTrade/{s}@depth20@100ms" for s in spot), self._handle_spotfut("SPOT")))
        if perp:
            self.streams.append(_Stream(self, "perp", FUT_WS + "/".join(
                f"{s}@aggTrade/{s}@depth20@100ms" for s in perp), self._handle_spotfut("PERP")))
        keys = sorted({f"{i.underlying}@ticker@{i.expiry:%y%m%d}" for i in instruments if i.kind == "option"})
        if keys:
            self.streams.append(_Stream(self, "options", OPT_WS + "/".join(keys), self._handle_options))
        self.tasks = [asyncio.create_task(s.run(), name=f"binance-{s.name}") for s in self.streams]
        self._client = httpx.AsyncClient(timeout=10)
        await self._prev_closes(instruments)
        self.tasks.append(asyncio.create_task(self._poll_rest(self._client), name="binance-rest"))
        self.status["state"] = "streaming"

    async def _prev_closes(self, instruments: list[Instrument]) -> None:
        """Previous UTC-day close for spot/perp (crypto 'change %' is measured from 00:00 UTC)."""
        for i in instruments:
            if i.kind not in ("spot", "perp"):
                continue
            url = f"{SPOT_REST}/api/v3/klines" if i.kind == "spot" else f"{FUT_REST}/fapi/v1/klines"
            try:
                r = await self._client.get(url, params={"symbol": i.symbol, "interval": "1d", "limit": 2})
                if r.status_code == 200 and len(r.json()) == 2:
                    self._ev(i.instrument_id, now_ms(), "greeks", {"prev_close": float(r.json()[0][4])})
            except httpx.HTTPError:
                pass

    def refresh_status(self) -> dict:
        now = time.time()
        self.status["streams"] = [{"name": s.name, "connected": s.connected, "silent_s": round(now - s.last_msg, 1)
                                   if s.last_msg else None, "error": s.error} for s in self.streams]
        return self.status

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if getattr(self, "_client", None):
            await self._client.aclose()
        self.status["state"] = "stopped"
