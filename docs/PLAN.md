# Options Order-Flow Chart — Build Plan

Spec: [SPEC.md](SPEC.md). Build steps follow Prompts 1–8.

## Placement in this repo
Built **inside the existing Market Desk app** (FastAPI `app/` + React `web/`), because:
- the option chain page ([web/src/pages/OptionChain.tsx](../web/src/pages/OptionChain.tsx)) needs a button that opens the chart with the same symbol and expiry;
- the app already holds the single Nubra login ([app/auth.py](../app/auth.py), nubra-sdk 0.5.5 TOTP hook) and the Binance options client ([app/feeds/binance.py](../app/feeds/binance.py)), and a second Nubra session could conflict with the first.

New code lives in its own package `app/orderflow/` and its own `web/src/orderflow/` folder. Existing modules only get small hooks: router mount, chain-page button, nav link.
The order-flow engine never reads from [app/feeds/mock.py](../app/feeds/mock.py). Prompt 8's "no mock data" check covers `app/orderflow/` and `web/src/orderflow/`.

Mapping prompt paths to this repo: `backend/` → `app/orderflow/`, `frontend/` → `web/src/orderflow/` + new pages, `python -m backend.main` → `run.py` flags.

## Modules

| # | Module | Purpose | Prompt |
|---|---|---|---|
| 1 | `docs/NUBRA_API_NOTES.md`, `docs/BINANCE_API_NOTES.md`, `scripts/probe_nubra.py`, `scripts/probe_binance.py`, `scripts/capture_fixtures.py` | Verified API surface for both venues (segments incl. stocks/MCX, depth, order counts, volume, aggressor side, limits); real fixtures | 1 |
| 2 | `app/orderflow/config.py` | Load and validate `settings.yaml` / `events.yaml` (per-venue model, buckets incl. `auto`) | 2 |
| 3 | `app/orderflow/models.py` | Instrument, OptionQuote, TradeTick (with optional exchange aggressor), ChainSnapshot, UnderlyingTick, Candle | 2 |
| 4 | `app/orderflow/sources/base.py` | Abstract `MarketDataSource` | 2 |
| 5 | `app/orderflow/sources/nubra.py` | Reuses the app's Nubra session; option-chain + depth + ticker; ATM re-centring; subscribes only to open charts; market-closed snapshot | 3 |
| 6 | `app/orderflow/sources/binance.py` | exchangeInfo, depth (WS or REST fallback), trades with aggressor side, index price, spot klines, weight-limit throttling | 3 |
| 7 | `app/orderflow/instruments.py` | Underlyings by segment (NSE/BSE index, stocks, MCX?, crypto), lots, strike steps, expiries | 3 |
| 8 | `app/orderflow/expiry_selector.py` | Scoring, nearest + monthly (India / crypto rules), market-tagged events, pin/unpin | 3 |
| 9 | `app/orderflow/pricing/core.py` | Vectorised Black-76 core; `black76()` and `bsm()` entry points; IV solver | 4 |
| 10 | `app/orderflow/pricing/forward.py` | Parity forward, fallbacks, basis / carry q, T (15:30 IST or 08:00 UTC) | 4 |
| 11 | `app/orderflow/pricing/implied.py` | S* per level, side tagging, implied/strike mapping, delta-weighted qty | 4 |
| 12 | `app/orderflow/ladder.py` | Bucketed resting support/resistance with breakdowns | 5 |
| 13 | `app/orderflow/trades.py` | Exchange aggressor (crypto) or volume-delta + quote/tick/50-50 rule (India) | 5 |
| 14 | `app/orderflow/consumption.py` | Consumed vs cancelled, consumed order counts | 5 |
| 15 | `app/orderflow/footprint.py` | Per-candle per-bucket cells, imbalance, POC, delta, `no_orderflow` | 5 |
| 15b | `app/orderflow/history_approx.py` | Approximate historical footprint from Nubra 1s option L1 + tick_volume (rate-limited background job, disk cache, "approx." flag) | 5–6 |
| 16 | `app/orderflow/recorder.py` | Async writer queue, daily rotation (check first whether the existing ClickHouse recorder already captures what replay needs) | 6 |
| 17 | `app/orderflow/sources/replay.py` | Replay a date per venue at 1x/5x/20x/max | 6 |
| 18 | `app/orderflow/api.py` | REST + `WS /api/orderflow/stream/{venue}/{symbol}`, mounted in `app/main.py` | 6 |
| 19 | `docs/WS_PROTOCOL.md` | Stream message types | 6 |
| 20 | `web/src/orderflow/` + `web/src/pages/OrderFlow.tsx` | Chart, footprint and ladder primitives, controls, symbol picker, top bar, replay bar | 7 |
| 21 | Hooks in `OptionChain.tsx`, chain strike sheet, `main.tsx` routes, nav | "Order-Flow Chart" button and per-strike link | 7 |
| 22 | `docs/VERIFICATION.md`, README | Spec checklist, perf numbers, run docs | 8 |

## Open decisions (made in later prompts)
- Whether Nubra serves MCX options (Prompt 1). If not, commodities are out of scope.
- Whether Nubra gives order count per depth level and cumulative volume on the option-chain feed (Prompt 1).
- Nubra depth subscription limit, which sets how many ATM strikes get full depth (Prompt 1).
- Whether Binance's options depth/trade WS streams are reachable or REST polling is required, and the resulting update rate (Prompt 1).
- Storage: reuse ClickHouse vs SQLite WAL / Parquet for order-flow replay (Prompt 6).
