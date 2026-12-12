"""Probe Binance European options (public data, no key): chain summary, one depth snapshot, trades, streams.

Run:  .venv\\Scripts\\python.exe scripts\\probe_binance.py [--underlyings BTC ETH] [--ws-seconds 10]

Facts this checks (see docs/BINANCE_API_NOTES.md):
  * REST base https://eapi.binance.com, REQUEST_WEIGHT limit read from exchangeInfo (400/min when written).
  * WebSocket: the old wss://nbstream.binance.com/eoptions host returns HTTP 404; streams live on
    wss://fstream.binance.com/public/stream (depth, bookTicker, optionTrade) and
    wss://fstream.binance.com/market/stream (optionMarkPrice, !index@arr, klines, open interest).
"""
from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter
from datetime import datetime, timezone

import httpx

REST = "https://eapi.binance.com"
WS_PUBLIC = "wss://fstream.binance.com/public/stream?streams="
WS_MARKET = "wss://fstream.binance.com/market/stream?streams="


def utc(ms) -> str:
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def get(c: httpx.Client, path: str, **params):
    r = c.get(REST + path, params=params)
    r.raise_for_status()
    return r.json(), r.headers.get("x-mbx-used-weight-1m")


async def ws_sample(url: str, seconds: float) -> list[dict]:
    import websockets
    out: list[dict] = []
    try:
        async with websockets.connect(url, open_timeout=10) as w:
            end = asyncio.get_event_loop().time() + seconds
            while (left := end - asyncio.get_event_loop().time()) > 0:
                try:
                    out.append(json.loads(await asyncio.wait_for(w.recv(), left)))
                except asyncio.TimeoutError:
                    break
    except Exception as e:
        print(f"  WS {url[:80]}... failed: {type(e).__name__}: {e}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--underlyings", nargs="*", default=["BTC", "ETH"])
    ap.add_argument("--ws-seconds", type=float, default=10)
    a = ap.parse_args()
    c = httpx.Client(timeout=15)
    info, w = get(c, "/eapi/v1/exchangeInfo")
    print(f"exchangeInfo: serverTime={utc(info['serverTime'])} symbols={len(info['optionSymbols'])} weight_used_1m={w}")
    print(f"  rateLimits={info['rateLimits']}")
    print(f"  underlyings={sorted({s['underlying'] for s in info['optionSymbols']})}")
    idx_all = {}
    for base in a.underlyings:
        und = f"{base.upper()}USDT"
        syms = [s for s in info["optionSymbols"] if s["underlying"] == und]
        if not syms:
            print(f"\n{und}: no options listed")
            continue
        exps = sorted({s["expiryDate"] for s in syms})
        idx, _ = get(c, "/eapi/v1/index", underlying=und)
        idx_all[und] = float(idx["indexPrice"])
        print(f"\n==================== {und} ====================")
        print(f"index={idx['indexPrice']} at {utc(idx['time'])}  contracts={len(syms)}  unit={Counter(s['unit'] for s in syms)}")
        print(f"expiries ({len(exps)}): {[utc(e)[:16] for e in exps]}")
        near = [s for s in syms if s["expiryDate"] == exps[0]]
        atm = min(near, key=lambda s: (abs(float(s["strikePrice"]) - float(idx["indexPrice"])), s["side"]))
        print(f"nearest-expiry ATM symbol: {atm['symbol']} (filters={atm['filters']})")
        depth, w = get(c, "/eapi/v1/depth", symbol=atm["symbol"], limit=100)
        print(f"depth T={utc(depth['T'])} bids={len(depth['bids'])} asks={len(depth['asks'])} weight_used_1m={w}")
        for side in ("bids", "asks"):
            for p, q in depth[side][:5]:
                print(f"  {side[:-1]}: price={p} qty={q}")
        trades, _ = get(c, "/eapi/v1/trades", symbol=atm["symbol"], limit=5)
        for t in trades:
            print(f"  trade {utc(t['time'])} price={t['price']} qty={t['qty']} side={t['side']} (1=taker buy, -1=taker sell)")
        mark, _ = get(c, "/eapi/v1/mark", symbol=atm["symbol"])
        print(f"  mark: {mark[0]}")
    if a.ws_seconds > 0 and idx_all:
        unds = [u.lower() for u in idx_all]
        print(f"\n=== WebSocket sample, {a.ws_seconds:.0f}s each ===")
        pub = asyncio.run(ws_sample(WS_PUBLIC + "/".join(f"{u}@optionTrade" for u in unds), a.ws_seconds))
        print(f"optionTrade messages: {len(pub)}  first: {json.dumps(pub[0])[:300] if pub else '-'}")
        mk = asyncio.run(ws_sample(WS_MARKET + "/".join(f"{u}@optionMarkPrice" for u in unds), min(a.ws_seconds, 3)))
        if mk:
            d = mk[0]["data"]
            print(f"optionMarkPrice: {len(mk)} msgs, {len(d)} symbols in first; sample {json.dumps(d[0])[:300]}")


if __name__ == "__main__":
    main()
