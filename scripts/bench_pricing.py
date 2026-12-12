"""Benchmark: full pricing recompute for 3 indices x 3 expiries x all strikes, on REAL data only.

    .venv\\Scripts\\python.exe scripts\\bench_pricing.py [--repeat 30]

Inputs:
  * chains (every strike, LTP/OI): tests/fixtures/nubra/LATEST/chain_<INDEX>_<EXPIRY>.json.gz
  * books (20 levels): the market-closed snapshot cache data/<ENV>/orderflow/snapshots/<INDEX>_<date>.json.gz
    written by NubraSource (ATM +/- 25 strikes x 3 expiries), plus the fixture depth captures.
Every LTP>0 strike is priced (IV + delta); every captured book level gets S*, side and delta-qty.
"""
from __future__ import annotations

import argparse
import gzip
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.orderflow.config import load_settings  # noqa: E402
from app.orderflow.normalize import nubra as nb  # noqa: E402
from app.orderflow.pricing import ExpiryInput, PricingEngine  # noqa: E402

INDICES = ["NIFTY", "BANKNIFTY", "SENSEX"]


def load_inputs() -> tuple[list[ExpiryInput], int]:
    fx = ROOT / "tests" / "fixtures" / "nubra"
    cap = fx / (fx / "LATEST").read_text().strip()
    snaps = sorted((ROOT / "data").glob("*/orderflow/snapshots/*.json.gz"))
    inputs, now_ms = [], 0
    for idx in INDICES:
        master = nb.instruments(json.load(gzip.open(cap / f"instruments_{idx}.json.gz", "rt")))
        books = {}
        for p in [s for s in snaps if s.name.startswith(idx + "_")]:
            for body in json.load(gzip.open(p, "rt")).values():
                q = nb.orderbook(body)
                books[q.key] = q
        for p in cap.glob(f"depth_{idx}_*.json.gz"):
            q = nb.orderbook(json.load(gzip.open(p, "rt")))
            books.setdefault(q.key, q)
        now_ms = max([now_ms] + [q.ts_ms for q in books.values()])
        exps = sorted({master[k].expiry for k in books if k in master})[:3]
        for e in exps:
            f = cap / f"chain_{idx}_{e:%Y%m%d}.json.gz"
            if f.exists():
                snap = nb.chain(json.load(gzip.open(f, "rt")), master)
                inputs.append(ExpiryInput.from_chain(snap, books, "india"))
    return inputs, now_ms


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=30)
    a = ap.parse_args()
    inputs, now_ms = load_inputs()
    eng = PricingEngine(load_settings())
    outs = eng.price_many(inputs, now_ms)                       # warm-up
    times = []
    for _ in range(a.repeat):
        t0 = time.perf_counter()
        outs = eng.price_many(inputs, now_ms)                   # one batched recompute
        times.append((time.perf_counter() - t0) * 1000)
    opts = sum(o.diagnostics["options"] for o in outs)
    lv = sum(o.diagnostics["levels"] for o in outs)
    print(f"{len(inputs)} expiries ({', '.join(f'{o.underlying} {o.expiry}' for o in outs)})")
    print(f"options priced (LTP>0): {opts}   book levels: {lv}   valid levels: {sum(o.diagnostics['valid_levels'] for o in outs)}")
    for o in outs:
        d = o.diagnostics
        print(f"  {o.underlying:<9} {o.expiry}  F={o.forward.F:,.2f} ({o.forward.method}, {o.forward.n_strikes} strikes, basis {o.forward.basis:+.2f})"
              f"  opts={d['options']:4d} levels={d['levels']:5d} iv mid/ltp/smile={d['iv_mid']}/{d['iv_ltp']}/{d['iv_smile']}"
              f" no_root={d['no_root']}")
    print(f"FULL RECOMPUTE: median {statistics.median(times):.1f} ms, p95 {sorted(times)[int(0.95 * len(times)) - 1]:.1f} ms,"
          f" min {min(times):.1f} ms over {a.repeat} runs")


if __name__ == "__main__":
    main()
