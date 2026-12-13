"""Save REAL Nubra responses to tests/fixtures/ for unit tests. Never generates data.

Run from the repo root:
    .venv\\Scripts\\python.exe scripts\\capture_fixtures.py                      # both venues
    .venv\\Scripts\\python.exe scripts\\capture_fixtures.py --venue nubra --underlyings NIFTY:NSE RELIANCE:NSE

Layout (gzip JSON, one folder per capture):
    tests/fixtures/<venue>/<YYYYMMDD_HHMMSS>/
        manifest.json                 what was captured, when, market state, request list
        instruments_<ASSET>.json.gz   instrument-master rows for that underlying (Nubra)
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


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--venue", choices=["nubra"], default="nubra")
    ap.add_argument("--underlyings", nargs="*", help="Nubra ASSET:EXCHANGE pairs")
    ap.add_argument("--depth-strikes", type=int, default=5, help="strikes nearest ATM per side to fetch depth for")
    ap.add_argument("--depth-expiries", type=int, default=2, help="nearest N expiries that get depth captures (Nubra)")
    ap.add_argument("--levels", type=int, default=20)
    ap.add_argument("--delay", type=float, default=0.25, help="seconds between REST calls")
    a = ap.parse_args()
    if a.venue in ("nubra", "both"):
        pairs = a.underlyings if a.venue == "nubra" and a.underlyings else NUBRA_DEFAULT
        capture_nubra(pairs, a.depth_strikes, a.depth_expiries, a.delay, a.levels)


if __name__ == "__main__":
    main()
