"""Binance public market data (no API key).

  Spot     wss://stream.binance.com:9443/stream   <sym>@aggTrade, <sym>@depth@100ms (full book, see orderbook.py)
  USD-M    wss://fstream.binance.com/market/stream <sym>@aggTrade  (perpetual + quarterlies)
           wss://fstream.binance.com/public/stream <sym>@depth@100ms (full book); OI via REST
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
import re
import time
from datetime import date, datetime, timezone

import httpx
import orjson

from ..fields import map_payload
from ..models import Event, Instrument
from .base import GapTracker, now_ms
from .orderbook import LocalBook

log = logging.getLogger("binance")
SPOT_REST, FUT_REST, OPT_REST = "https://api.binance.com", "https://fapi.binance.com", "https://eapi.binance.com"
SPOT_WS = "wss://stream.binance.com:9443/stream?streams="
# USD-M streams are split by Binance: trades/klines on /market, order books on /public. The legacy
# /stream URL still sends depth but silently drops aggTrade (seen 2026-11), leaving perps with no price.
FUT_WS_MARKET = "wss://fstream.binance.com/market/stream?streams="
FUT_WS_PUBLIC = "wss://fstream.binance.com/public/stream?streams="
OPT_WS = "wss://nbstream.binance.com/eoptions/stream?streams="
ROTATE_S = 23 * 3600
OPT_POLL_EVERY = 2          # x 5 s loop: options mark + ticker every 10 s
DEPTH_EMIT_MS = 250         # full books change every 100 ms; the live view needs at most 4 / s
SNAPSHOT_LIMIT = {"spot": 5000, "futures": 1000}     # Binance REST maxima (request weight 250 / 20)


def option_fields(source: str, payload: dict) -> dict:
    """Every field of a Binance options payload (fields.json sources[source]). A 0 price means
    'no trade / no quote yet' on Binance, so it is dropped rather than shown as 0."""
    f = map_payload(source, payload)
    for k in ("ltp", "bid", "ask", "mark_price"):
        if f.get(k) == 0:
            f.pop(k)
    f.pop("ts", None)
    return f


def ban_until(resp) -> float | None:
    """HTTP 418 (IP banned) / 429 (rate limited): epoch seconds to stay quiet until."""
    if resp.status_code not in (418, 429):
        return None
    try:
        ms = int(re.search(r"banned until (\d+)", resp.text).group(1))
        return ms / 1000
    except Exception:
        return time.time() + float(resp.headers.get("Retry-After") or 60)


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
    out += await load_quarterlies(client, symbols)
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


async def load_quarterlies(client: httpx.AsyncClient, symbols: list[str]) -> list[Instrument]:
    """USD-M delivery futures (CURRENT_QUARTER / NEXT_QUARTER, e.g. BTCUSDT_261225) for the configured
    pairs. A failure here only loses the quarterlies - spot and perpetuals keep working."""
    try:
        r = await client.get(f"{FUT_REST}/fapi/v1/exchangeInfo")
        r.raise_for_status()
    except httpx.HTTPError as e:
        log.warning("Binance quarterly futures not loaded: %s", e)
        return []
    out = []
    for c in r.json().get("symbols", []):
        if (c.get("pair") in symbols and c.get("contractType") in ("CURRENT_QUARTER", "NEXT_QUARTER")
                and c.get("status") == "TRADING"):
            e = datetime.fromtimestamp(c["deliveryDate"] / 1000, timezone.utc).date()
            out.append(Instrument(f"BINANCE:FUT:{c['symbol']}", "binance", "BINANCE", "future",
                                  c.get("baseAsset") or c["pair"].removesuffix("USDT"), c["symbol"], expiry=e,
                                  tick_size=0.1, depth_levels=20))
    return out


def usdm_iid(sym: str) -> str:
    """USD-M stream symbol -> instrument id: BTCUSDT is the perpetual, BTCUSDT_261225 a quarterly."""
    return f"BINANCE:FUT:{sym}" if "_" in sym else f"BINANCE:PERP:{sym}"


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
                    # on shutdown the socket closes under the reader: collect its error (no 'never retrieved')
                    consumer.add_done_callback(lambda t: t.cancelled() or t.exception())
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
        self.opt_quiet_until = 0.0
        self.books: dict[str, LocalBook] = {}
        self._book_sym: dict[str, tuple[str, bool]] = {}
        self._snap_pending: set[str] = set()
        self._snap_lock = asyncio.Lock()
        self._depth_emit: dict[str, int] = {}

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
            iid = usdm_iid(sym) if prefix == "PERP" else f"BINANCE:{prefix}:{sym}"
            if "@aggTrade" in stream:
                q = _f(d.get("q")) or 0.0
                self._ev(iid, d.get("T"), "tick", {"ltp": _f(d.get("p")), "ltq": q, "volume": self._vol(iid, d.get("T") or now_ms(), q)})
            elif "@depth" in stream:
                self._on_diff(iid, sym, prefix == "PERP", d)
        return h

    # ------------------------------------------------------------ full order books
    def _on_diff(self, iid: str, sym: str, futures: bool, d: dict) -> None:
        book = self.books.get(iid)
        if book is None:
            book = self.books[iid] = LocalBook(futures)
            self._book_sym[iid] = (sym, futures)
        r = book.apply(d)
        if r == "resync":
            book.reset()
            book.apply(d)                    # keep it buffered for the new snapshot
        if not book.synced:
            self._want_snapshot(iid)
            return
        if r == "ok":
            ts = int(d.get("T") or d.get("E") or now_ms())
            if ts - self._depth_emit.get(iid, 0) >= DEPTH_EMIT_MS:
                self._emit_book(iid, ts)

    def _emit_book(self, iid: str, ts: int) -> None:
        self._depth_emit[iid] = ts
        bids, asks = self.books[iid].top(0)
        self._ev(iid, ts, "depth", {"bids": bids, "asks": asks})

    def _want_snapshot(self, iid: str) -> None:
        if iid not in self._snap_pending and getattr(self, "_client", None) is not None:
            self._snap_pending.add(iid)
            asyncio.get_running_loop().create_task(self._snapshot(iid))

    async def _snapshot(self, iid: str) -> None:
        """REST snapshot for one book, one request at a time (spot weight 250 each)."""
        sym, futures = self._book_sym[iid]
        url = f"{FUT_REST}/fapi/v1/depth" if futures else f"{SPOT_REST}/api/v3/depth"
        limit = SNAPSHOT_LIMIT["futures" if futures else "spot"]
        try:
            async with self._snap_lock:
                for attempt in range(5):
                    try:
                        r = await self._client.get(url, params={"symbol": sym, "limit": limit})
                    except httpx.HTTPError as e:
                        log.debug("depth snapshot %s: %s", sym, e)
                        await asyncio.sleep(2 * (attempt + 1))
                        continue
                    until = ban_until(r)
                    if until:
                        log.warning("Binance depth snapshot %s: HTTP %s, waiting", sym, r.status_code)
                        await asyncio.sleep(max(5.0, min(until - time.time(), 600)))
                        continue
                    if r.status_code != 200:
                        await asyncio.sleep(2 * (attempt + 1))
                        continue
                    j = r.json()
                    book = self.books[iid]
                    if book.set_snapshot(j["lastUpdateId"], j.get("bids", []), j.get("asks", [])) == "resync":
                        book.reset()                 # the stream moved past the snapshot: try again
                        await asyncio.sleep(0.5)
                        continue
                    self._emit_book(iid, now_ms())
                    log.info("Binance %s order book synced: %d bids / %d asks", sym, len(book.bids), len(book.asks))
                    return
        finally:
            self._snap_pending.discard(iid)
            await asyncio.sleep(0.2)                 # spacing between snapshot requests

    def book_status(self) -> dict:
        return {iid: {"synced": b.synced, "bids": len(b.bids), "asks": len(b.asks), "resyncs": b.resyncs}
                for iid, b in self.books.items()}

    def _handle_options(self, stream: str, d):
        for t in (d if isinstance(d, list) else [d]):
            inst = self.by_opt_symbol.get(t.get("s"))
            if inst is None:
                continue
            self._ev(inst.instrument_id, t.get("E"), "greeks", option_fields("binance.option_ws", t))

    def _backoff(self, r) -> None:
        until = ban_until(r)
        if until and until > self.opt_quiet_until:
            self.opt_quiet_until = until
            msg = (f"Binance options REST HTTP {r.status_code}: paused until "
                   f"{datetime.fromtimestamp(until).strftime('%H:%M:%S')} (rate limit / IP ban)")
            self.status["error"] = msg
            log.warning(msg)

    async def _poll_rest(self, client: httpx.AsyncClient) -> None:
        """Perp OI every 30 s; option mark + ticker (full lists, heavy request weight) every
        OPT_POLL_EVERY x 5 s; option OI every 30 s. On HTTP 418/429 the options endpoints go quiet
        until Binance's ban / Retry-After ends - hammering them extends an IP ban."""
        n = 0
        perps = [i for i in self.instruments if i.kind in ("perp", "future")]
        opt_keys = sorted({(i.underlying, i.expiry.strftime("%y%m%d")) for i in self.instruments if i.kind == "option"})
        while True:
            try:
                opt_ok = time.time() >= self.opt_quiet_until
                if self.by_opt_symbol and opt_ok and n % OPT_POLL_EVERY == 0:
                    r = await client.get(f"{OPT_REST}/eapi/v1/mark")
                    self._backoff(r)
                    if r.status_code == 200:
                        for m in r.json():
                            inst = self.by_opt_symbol.get(m.get("symbol"))
                            if inst:
                                self._ev(inst.instrument_id, now_ms(), "greeks", option_fields("binance.option_mark", m))
                    # LTP / bid / ask / volume (the eoptions WS endpoint may be unavailable - HTTP 404 seen 2026-11)
                    r = await client.get(f"{OPT_REST}/eapi/v1/ticker")
                    self._backoff(r)
                    if r.status_code == 200:
                        for t in r.json():
                            inst = self.by_opt_symbol.get(t.get("symbol"))
                            if inst:
                                self._ev(inst.instrument_id, t.get("closeTime") or now_ms(), "greeks",
                                         option_fields("binance.option_ticker", t))
                if n % 6 == 0:
                    for p in perps:
                        r = await client.get(f"{FUT_REST}/fapi/v1/openInterest", params={"symbol": p.symbol})
                        if r.status_code == 200:
                            self._ev(p.instrument_id, r.json().get("time"), "greeks", {"oi": _f(r.json().get("openInterest"))})
                    for und, exp in (opt_keys if time.time() >= self.opt_quiet_until else []):
                        r = await client.get(f"{OPT_REST}/eapi/v1/openInterest",
                                             params={"underlyingAsset": und, "expiration": exp})
                        self._backoff(r)
                        if r.status_code == 200:
                            for o in r.json():
                                inst = self.by_opt_symbol.get(o.get("symbol"))
                                if inst:
                                    self._ev(inst.instrument_id, o.get("timestamp"), "greeks",
                                             option_fields("binance.option_oi", o))
            except httpx.HTTPError as e:
                self.status["error"] = f"REST {type(e).__name__}"
            n += 1
            await asyncio.sleep(5)

    async def start(self, instruments: list[Instrument]) -> None:
        self.instruments = instruments
        self.by_opt_symbol = {i.symbol: i for i in instruments if i.kind == "option"}
        spot = [i.symbol.lower() for i in instruments if i.kind == "spot"]
        # perpetuals and quarterly futures share the USD-M stream
        perp = [i.symbol.lower() for i in instruments if i.kind == "perp" or (i.kind == "future" and i.exchange == "BINANCE")]
        if spot:
            self.streams.append(_Stream(self, "spot", SPOT_WS + "/".join(
                f"{s}@aggTrade/{s}@depth@100ms" for s in spot), self._handle_spotfut("SPOT")))
        if perp:
            h = self._handle_spotfut("PERP")
            self.streams.append(_Stream(self, "usdm-trades", FUT_WS_MARKET + "/".join(f"{s}@aggTrade" for s in perp), h))
            self.streams.append(_Stream(self, "usdm-depth", FUT_WS_PUBLIC + "/".join(f"{s}@depth@100ms" for s in perp), h))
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
            if i.kind not in ("spot", "perp", "future"):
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
        self.status["books"] = self.book_status()
        return self.status

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if getattr(self, "_client", None):
            await self._client.aclose()
        self.status["state"] = "stopped"
