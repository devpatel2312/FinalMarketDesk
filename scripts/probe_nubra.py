"""Probe the Nubra API: log in from .env, print one option chain and one depth snapshot per underlying.

Run from the repo root:   .venv\\Scripts\\python.exe scripts\\probe_nubra.py [--levels 20] [--extra RELIANCE:NSE CRUDEOIL:MCX]

* Logs in through the app's NubraSession (same token store and automatic TOTP as the running app),
  so it never starts a second, different login flow.
* When the market is closed, Nubra serves the last tick of the last session; the probe prints the
  timestamps it got and says "MARKET CLOSED - last session snapshot" when they are not from today.
* Prints raw field names and units so docs/NUBRA_API_NOTES.md can be checked against real data.
  It never prints credentials or tokens.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

IST = ZoneInfo("Asia/Kolkata")
DEFAULT = ["NIFTY:NSE", "BANKNIFTY:NSE", "SENSEX:BSE"]


def ts_ist(v) -> str:
    """Nubra timestamps are epoch nanoseconds on most payloads; handle ns/ms/s defensively."""
    if not v:
        return "-"
    v = int(v)
    sec = v / 1e9 if v > 1e17 else v / 1e3 if v > 1e11 else v
    return datetime.fromtimestamp(sec, timezone.utc).astimezone(IST).strftime("%Y-%m-%d %H:%M:%S.%f IST")[:-7] + " IST"


def ts_date(v):
    if not v:
        return None
    v = int(v)
    sec = v / 1e9 if v > 1e17 else v / 1e3 if v > 1e11 else v
    return datetime.fromtimestamp(sec, timezone.utc).astimezone(IST).date()


def login():
    from app.auth import NubraSession
    from app.settings import load
    s = load()
    if s.use_mock:
        print("NOTE: USE_MOCK=1 in .env is ignored by this probe - it always talks to real Nubra.")
    return NubraSession(s).login("probe")


def instrument_summary(sdk) -> None:
    from nubra_python_sdk.refdata.instruments import InstrumentData
    df = InstrumentData(sdk).client.DF_REF_DATA
    print(f"\n=== Instrument master: {len(df)} rows; columns: {list(df.columns)}")
    for ex, g in df.groupby("exchange"):
        print(f"  {ex}: rows={len(g)}  derivative_type={g['derivative_type'].value_counts().to_dict()}  "
              f"asset_type={g['asset_type'].value_counts().to_dict()}")
        opt = g[g["derivative_type"].astype(str).str.upper() == "OPT"]
        if len(opt):
            print(f"    optionable underlyings: {opt['asset'].nunique()}  e.g. {sorted(opt['asset'].unique())[:15]}")


def probe(sdk, asset: str, exchange: str, levels: int) -> None:
    from nubra_python_sdk.marketdata.market_data import MarketData
    from nubra_python_sdk.marketdata.validation import ExchangeEnum
    md = MarketData(sdk)
    ex = ExchangeEnum(exchange)
    print(f"\n==================== {asset} ({exchange}) ====================")
    try:
        cp = md.current_price(asset, exchange=ex)
        print(f"current_price: price={cp.price} prev_close={cp.prev_close} change={cp.change} (paise)")
    except Exception as e:
        print(f"current_price failed: {type(e).__name__}: {str(e)[:200]}")

    try:
        w = md.option_chain(asset, exchange=ex)
    except Exception as e:
        print(f"option_chain failed: {type(e).__name__}: {str(e)[:200]}")
        return
    ch = w.chain
    print(f"option_chain: expiry={ch.expiry} atm={ch.at_the_money_strike} cp={ch.current_price} "
          f"ce={len(ch.ce)} pe={len(ch.pe)} all_expiries={ch.all_expiries}")
    with_ltp = sum(1 for o in ch.ce + ch.pe if o.last_traded_price)
    print(f"  options with LTP>0 in this expiry: {with_ltp}/{len(ch.ce) + len(ch.pe)}")
    if ch.ce:
        atm = ch.at_the_money_strike or ch.ce[len(ch.ce) // 2].strike_price
        ce = min(ch.ce, key=lambda o: abs((o.strike_price or 0) - atm))
        print(f"  ATM CE raw: {ce.model_dump(by_alias=True)}")
        print(f"  ATM CE ts: {ts_ist(ce.timestamp)}  strike={ce.strike_price / 100:g}  ltp=Rs {((ce.last_traded_price or 0) / 100):.2f}"
              f"  lot={ce.lot_size}  iv={ce.iv}  delta={ce.delta}  volume={ce.volume}  oi={ce.open_interest}")
        try:
            q = md.quote(ce.ref_id, levels=levels)
            ob = q.orderBook
            print(f"  depth ref_id={ob.ref_id} ts={ts_ist(ob.timestamp)} ltp={ob.last_traded_price} ltq={ob.last_traded_quantity}"
                  f" volume={ob.volume}  bid_levels={len(ob.bid or [])} ask_levels={len(ob.ask or [])}")
            for side, lv in (("bid", ob.bid or []), ("ask", ob.ask or [])):
                for l in lv[:5]:
                    print(f"    {side}: price={l.price} (Rs {((l.price or 0) / 100):.2f}) qty={l.quantity} orders={l.num_orders}")
            d = ts_date(ob.timestamp) or ts_date(ce.timestamp)
            today = datetime.now(IST).date()
            if d and d != today:
                print(f"  >>> MARKET CLOSED - last session snapshot from {ts_ist(ob.timestamp or ce.timestamp)}")
            elif d:
                print("  >>> data is from today (session live or just closed)")
        except Exception as e:
            print(f"  quote failed: {type(e).__name__}: {str(e)[:200]}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--levels", type=int, default=20)
    ap.add_argument("--extra", nargs="*", default=[], help="more ASSET:EXCHANGE pairs, e.g. RELIANCE:NSE CRUDEOIL:MCX")
    ap.add_argument("--no-master", action="store_true", help="skip the instrument master summary")
    a = ap.parse_args()
    sdk = login()
    if not a.no_master:
        instrument_summary(sdk)
    for pair in DEFAULT + a.extra:
        asset, _, ex = pair.partition(":")
        probe(sdk, asset.upper(), (ex or "NSE").upper(), a.levels)


if __name__ == "__main__":
    main()
