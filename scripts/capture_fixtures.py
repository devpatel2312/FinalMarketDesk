"""Save REAL Nubra and Binance responses to tests/fixtures/ for unit tests. Never generates data.

Run from the repo root:
    .venv\\Scripts\\python.exe scripts\\capture_fixtures.py                      # both venues
    .venv\\Scripts\\python.exe scripts\\capture_fixtures.py --venue nubra --underlyings NIFTY:NSE RELIANCE:NSE
    .venv\\Scripts\\python.exe scripts\\capture_fixtures.py --venue binance --ws-seconds 30

Layout (gzip JSON, one folder per capture):
    tests/fixtures/<venue>/<YYYYMMDD_HHMMSS>/
        manifest.json                 what was captured, when, market state, request list
        instruments_<ASSET>.json.gz   instrument-master rows for that underlying (Nubra) / exchangeInfo rows (Binance)
        chain_<ASSET>_<EXPIRY>.json.gz
        depth_<ASSET>_<ref|symbol>.json.gz
        price_<ASSET>.json.gz, candles_<ASSET>_1m.json.gz, trades_..., ws_<stream>.json.gz
    tests/fixtures/<venue>/LATEST     name of the newest capture folder

Nubra responses are the raw JSON bodies of the same REST paths the SDK calls (optionchains, orderbooks,
charts/timeseries), fetched through the SDK's authenticated HTTP client, so they keep Nubra's own field
names and units (paise, epoch ns). Requests are throttled (--delay) and back off on HTTP 429.
"""
from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FIX = ROOT / "tests" / "fixtures"
IST = ZoneInfo("Asia/Kolkata")

NUBRA_DEFAULT = ["NIFTY:NSE", "BANKNIFTY:NSE", "SENSEX:BSE", "RELIANCE:NSE", "CRUDEOIL:MCX"]
BINANCE_DEFAULT = ["BTC", "ETH"]


class Writer:
    def __init__(self, venue: str):
        self.stamp = datetime.now(IST).strftime("%Y%m%d_%H%M%S")
        self.dir = FIX / venue / self.stamp
        self.dir.mkdir(parents=True, exist_ok=True)
        self.venue = venue
        self.files: list[dict] = []

    def save(self, name: str, data, request: str) -> None:
        path = self.dir / f"{name}.json.gz"
        with gzip.open(path, "wt", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"), default=str)
        self.files.append({"file": path.name, "request": request})
        print(f"  saved {path.relative_to(ROOT)}  ({path.stat().st_size / 1024:.0f} KB)")

    def finish(self, meta: dict) -> None:
        meta.update(venue=self.venue, captured_at_ist=datetime.now(IST).isoformat(), files=self.files)
        (self.dir / "manifest.json").write_text(json.dumps(meta, indent=2, default=str), "utf-8")
        (FIX / self.venue / "LATEST").write_text(self.stamp, "utf-8")
        print(f"manifest: {(self.dir / 'manifest.json').relative_to(ROOT)}")


# ------------------------------------------------------------------------------------------- Nubra
def capture_nubra(pairs: list[str], depth_strikes: int, depth_expiries: int, delay: float, levels: int) -> None:
    from app.auth import NubraSession
    from app.settings import load
    from nubra_python_sdk.marketdata.market_data import MarketData

    sdk = NubraSession(load()).login("capture_fixtures")
    md = MarketData(sdk)
    w = Writer("nubra")
    df = sdk.DF_REF_DATA

    def raw(method: str, path: str, **kw):
        for attempt in range(5):
            try:
                time.sleep(delay)
                return md.client.request(method, md._url(path), **kw).json()
            except Exception as e:
                if "429" in str(e) and attempt < 4:
                    wait = 2 ** attempt * 2
                    print(f"  429 on {path}; backing off {wait}s")
                    time.sleep(wait)
                    continue
                raise

    newest_ts = 0
    for pair in pairs:
        asset, _, ex = pair.partition(":")
        asset, ex = asset.upper(), (ex or "NSE").upper()
        q = "" if ex == "NSE" else f"exchange={ex}"
        print(f"\n== {asset} ({ex})")
        rows = df[(df.asset == asset) & (df.exchange == ex)]
        w.save(f"instruments_{asset}", json.loads(rows.to_json(orient="records")), "SDK refdata (DF_REF_DATA), filtered")
        try:
            w.save(f"price_{asset}", raw("get", f"optionchains/{asset}/price" + (f"?{q}" if q else "")),
                   f"GET optionchains/{asset}/price")
        except Exception as e:
            print(f"  price unavailable: {str(e)[:120]}")  # MCX: 400 Invalid asset name; use chain cp

        first = raw("get", f"optionchains/{asset}" + (f"?{q}" if q else ""))
        expiries = first["chain"]["all_expiries"]
        for i, exp in enumerate(expiries):
            body = first if exp == first["chain"]["expiry"] else raw(
                "get", f"optionchains/{asset}?{q + '&' if q else ''}expiry={exp}")
            w.save(f"chain_{asset}_{exp}", body, f"GET optionchains/{asset}?{q}&expiry={exp}")
            if i >= depth_expiries:
                continue
            ch = body["chain"]
            atm = ch.get("atm") or ch.get("cp") or 0
            for side in ("ce", "pe"):
                opts = sorted((o for o in ch.get(side, []) if o.get("ltp")), key=lambda o: abs(o["sp"] - atm))
                for o in opts[:depth_strikes]:
                    ob = raw("get", f"orderbooks/{o['ref_id']}?levels={levels}")
                    w.save(f"depth_{asset}_{exp}_{side}_{o['sp']}_{o['ref_id']}", ob, f"GET orderbooks/{o['ref_id']}?levels={levels}")
                    newest_ts = max(newest_ts, (ob.get("orderBook") or {}).get("ts") or 0)

        end = datetime.now(timezone.utc)
        typ = "INDEX" if rows["asset_type"].astype(str).str.contains("INDEX").any() else "STOCK"
        if ex == "MCX":
            print("  candles: MCX underlying candles not captured (no INDEX/STOCK timeseries type for commodities)")
            continue
        req = {"exchange": ex, "type": typ, "values": [asset], "fields": ["open", "high", "low", "close", "cumulative_volume"],
               "startDate": (end - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
               "endDate": end.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "interval": "1m", "intraDay": False, "realTime": False}
        w.save(f"candles_{asset}_1m", raw("post", "charts/timeseries", json={"query": [req]}), f"POST charts/timeseries {json.dumps(req)}")

    last = datetime.fromtimestamp(newest_ts / 1e9, timezone.utc).astimezone(IST) if newest_ts else None
    closed = bool(last and last.date() != datetime.now(IST).date())
    w.finish({"underlyings": pairs, "depth_levels": levels, "depth_strikes_per_side": depth_strikes,
              "depth_expiries": depth_expiries, "newest_depth_ts_ist": last.isoformat() if last else None,
              "market_state": "MARKET_CLOSED" if closed else "LIVE_OR_TODAY",
              "units": "prices/strikes in paise; timestamps epoch ns; qty/volume in units (not lots)"})


# ----------------------------------------------------------------------------------------- Binance
def capture_binance(bases: list[str], depth_strikes: int, ws_seconds: float, delay: float) -> None:
    import httpx
    rest, pub, mkt = "https://eapi.binance.com", "wss://fstream.binance.com/public/stream?streams=", \
        "wss://fstream.binance.com/market/stream?streams="
    w = Writer("binance")
    c = httpx.Client(timeout=20)

    def get(path, **params):
        for attempt in range(5):
            time.sleep(delay)
            r = c.get(rest + path, params=params)
            used = int(r.headers.get("x-mbx-used-weight-1m") or 0)
            if r.status_code in (418, 429) or used > 320:          # stay well under the 400/min limit
                wait = int(r.headers.get("retry-after") or 0) or 2 ** attempt * 5
                print(f"  weight {used}/400 or HTTP {r.status_code}; pausing {wait}s")
                time.sleep(wait)
                if r.status_code in (418, 429):
                    continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"{path}: rate limited")

    info = get("/eapi/v1/exchangeInfo")
    unds = [f"{b.upper()}USDT" for b in bases]
    slim = {k: v for k, v in info.items() if k != "optionSymbols"}
    slim["optionSymbols"] = [s for s in info["optionSymbols"] if s["underlying"] in unds]
    w.save("exchangeInfo", slim, "GET /eapi/v1/exchangeInfo (optionSymbols filtered to captured underlyings)")
    for und in unds:
        print(f"\n== {und}")
        idx = get("/eapi/v1/index", underlying=und)
        w.save(f"index_{und}", idx, f"GET /eapi/v1/index?underlying={und}")
        w.save(f"mark_{und}", [m for m in get("/eapi/v1/mark") if m["symbol"].startswith(und[:-4] + "-")], "GET /eapi/v1/mark (filtered)")
        w.save(f"ticker_{und}", [t for t in get("/eapi/v1/ticker") if t["symbol"].startswith(und[:-4] + "-")], "GET /eapi/v1/ticker (filtered)")
        w.save(f"spot_klines_{und}_1m", httpx.get("https://api.binance.com/api/v3/klines",
                                                  params={"symbol": und, "interval": "1m", "limit": 1000}, timeout=20).json(),
               f"GET api.binance.com/api/v3/klines?symbol={und}&interval=1m&limit=1000")
        syms = [s for s in slim["optionSymbols"] if s["underlying"] == und]
        exps = sorted({s["expiryDate"] for s in syms})
        for exp in exps[:2]:
            near = sorted((s for s in syms if s["expiryDate"] == exp),
                          key=lambda s: abs(float(s["strikePrice"]) - float(idx["indexPrice"])))
            for s in near[:depth_strikes * 2]:
                w.save(f"depth_{s['symbol']}", get("/eapi/v1/depth", symbol=s["symbol"], limit=100), f"GET /eapi/v1/depth?symbol={s['symbol']}&limit=100")
                w.save(f"trades_{s['symbol']}", get("/eapi/v1/trades", symbol=s["symbol"], limit=100), f"GET /eapi/v1/trades?symbol={s['symbol']}&limit=100")
        exp_codes = sorted({s["symbol"].split("-")[1] for s in syms})[:2]
        for code in exp_codes:
            w.save(f"oi_{und}_{code}", get("/eapi/v1/openInterest", underlyingAsset=und[:-4], expiration=code),
                   f"GET /eapi/v1/openInterest?underlyingAsset={und[:-4]}&expiration={code}")

    if ws_seconds > 0:
        async def grab(url):
            import websockets
            out = []
            cap = 5 if "optionMarkPrice" in url else 2000   # mark stream: ~600 symbols/msg/s per underlying
            async with websockets.connect(url, open_timeout=10, max_size=2 ** 24) as ws:
                end = time.time() + ws_seconds
                while time.time() < end and len(out) < cap:
                    try:
                        m = await asyncio.wait_for(ws.recv(), max(0.1, end - time.time()))
                        out.append({"recv_ms": int(time.time() * 1000), "msg": json.loads(m)})
                    except asyncio.TimeoutError:
                        break
            return out
        low = [u.lower() for u in unds]
        near_syms = []
        for und in unds:
            syms = [s for s in slim["optionSymbols"] if s["underlying"] == und]
            e0 = min(s["expiryDate"] for s in syms)
            px = float(get("/eapi/v1/index", underlying=und)["indexPrice"])
            near_syms += [s["symbol"].lower() for s in sorted((s for s in syms if s["expiryDate"] == e0),
                          key=lambda s: abs(float(s["strikePrice"]) - px))[:4]]
        streams = {
            "ws_optionTrade": pub + "/".join(f"{u}@optionTrade" for u in low),
            "ws_depth20": pub + "/".join(f"{s}@depth20@100ms" for s in near_syms),
            "ws_optionMarkPrice": mkt + "/".join(f"{u}@optionMarkPrice" for u in low),
            "ws_index": mkt + "!index@arr",
        }
        print(f"\n== WebSocket capture ({ws_seconds:.0f}s per stream, run in parallel)")

        async def all_():
            return await asyncio.gather(*(grab(u) for u in streams.values()), return_exceptions=True)
        for (name, url), res in zip(streams.items(), asyncio.run(all_())):
            if isinstance(res, Exception):
                print(f"  {name}: failed {type(res).__name__}: {res}")
                continue
            w.save(name, res, url)
    w.finish({"underlyings": unds, "ws_seconds": ws_seconds, "market_state": "LIVE (24/7)",
              "units": "prices USDT per 1 unit of underlying; qty in contracts (unit from exchangeInfo); times epoch ms"})


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--venue", choices=["nubra", "binance", "both"], default="both")
    ap.add_argument("--underlyings", nargs="*", help="Nubra ASSET:EXCHANGE pairs or Binance bases (BTC ETH)")
    ap.add_argument("--depth-strikes", type=int, default=5, help="strikes nearest ATM per side to fetch depth for")
    ap.add_argument("--depth-expiries", type=int, default=2, help="nearest N expiries that get depth captures (Nubra)")
    ap.add_argument("--levels", type=int, default=20)
    ap.add_argument("--ws-seconds", type=float, default=20, help="Binance WebSocket capture length (0 = skip)")
    ap.add_argument("--delay", type=float, default=0.25, help="seconds between REST calls")
    a = ap.parse_args()
    if a.venue in ("nubra", "both"):
        pairs = a.underlyings if a.venue == "nubra" and a.underlyings else NUBRA_DEFAULT
        capture_nubra(pairs, a.depth_strikes, a.depth_expiries, a.delay, a.levels)
    if a.venue in ("binance", "both"):
        bases = a.underlyings if a.venue == "binance" and a.underlyings else BINANCE_DEFAULT
        capture_binance(bases, a.depth_strikes, a.ws_seconds, a.delay)


if __name__ == "__main__":
    main()
