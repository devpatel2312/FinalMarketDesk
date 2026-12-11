# Options Order-Flow Chart — Build Plan

Spec: [SPEC.md](SPEC.md). Build steps follow Prompts 1–8.

## Placement in this repo
This repo already contains the "Market Recorder + Trading Terminal" (`app/`, `web/`, ClickHouse, `config/recorder.toml`).
The order-flow chart is built **alongside it** in new top-level folders, so existing code is not touched:

- `backend/` — new Python package (does not import from `app/`)
- `frontend/` — new Vite + TypeScript app (separate from `web/`)
- `config/settings.yaml`, `config/events.yaml` — new files; existing `config/*` left as is
- `tests/orderflow/` + `tests/fixtures/` — new tests, real Nubra captures only

Reference only (read, don't import): `app/feeds/nubra.py` and `app/auth.py`. They show how this repo
already uses nubra-sdk 0.5.5 (including the TOTP login hook). Prompt 1 still checks every call against the SDK source.
`app/feeds/mock.py` exists in the old app; the new project has **no** mock source (SPEC: "NO MOCK DATA").

## Modules

| # | Module | Purpose | Prompt |
|---|---|---|---|
| 1 | `docs/NUBRA_API_NOTES.md`, `scripts/probe_nubra.py`, `scripts/capture_fixtures.py` | Verified SDK surface, live/last-session probe, real fixtures | 1 |
| 2 | `backend/config.py` | Load and validate `settings.yaml` / `events.yaml` | 2 |
| 3 | `backend/models.py` | Instrument, OptionQuote (levels: price/qty/orders), TradeTick, ChainSnapshot, IndexTick, Candle | 2 |
| 4 | `backend/sources/base.py` | Abstract `MarketDataSource` | 2 |
| 5 | `backend/sources/nubra.py` | Login, instrument master, option-chain + depth + ticker WS, ATM re-centring, backoff, rate limits, stale detection, market-closed snapshot | 3 |
| 6 | `backend/instruments.py` | Lot sizes, strike steps, expiries per index (NSE + BSE) from the API | 3 |
| 7 | `backend/expiry_selector.py` | Score expiries (vol/OI/ΔOI/event), always nearest + monthly, pin/unpin, 15-min refresh | 3 |
| 8 | `backend/pricing/black76.py` | Vectorised price, delta, IV solver (Newton + bisection, mid→LTP→smile, clamp) | 4 |
| 9 | `backend/pricing/forward.py` | Put-call-parity forward (spread-weighted), futures/spot fallbacks, basis, T to 15:30 IST | 4 |
| 10 | `backend/pricing/implied.py` | S* per bid/ask level, basis shift, no-root diagnostics, side tagging, strike/implied mapping, delta-weighted qty | 4 |
| 11 | `backend/orderflow/ladder.py` | Bucketed resting support/resistance with breakdowns, per-expiry filter | 5 |
| 12 | `backend/orderflow/trades.py` | Volume-delta trade detection, quote/tick/50-50 aggressor rule, bullish/bearish mapping | 5 |
| 13 | `backend/orderflow/consumption.py` | Consumed vs cancelled, consumed order counts per side | 5 |
| 14 | `backend/orderflow/footprint.py` | Per-candle per-bucket bearish/bullish delta-qty, imbalance, POC, delta, `no_orderflow` flag | 5 |
| 15 | `backend/recorder.py` | Async writer queue, daily-rotated storage of raw messages + per-second snapshots | 6 |
| 16 | `backend/sources/replay.py` | Replay a date through the same pipeline at 1x/5x/20x/max, pause/seek | 6 |
| 17 | `backend/server.py`, `backend/main.py` | FastAPI REST + `WS /stream/{index}` (snapshot then diffs at ≤10/s), CLI `--source nubra\|replay --date` | 6 |
| 18 | `docs/WS_PROTOCOL.md` | Message types for the stream | 6 |
| 19 | `frontend/` | Lightweight Charts candles, footprint and ladder canvas primitives, controls, top bar, replay bar, themes, WS store with typed-array diffs | 7 |
| 20 | `docs/VERIFICATION.md`, README | Spec checklist, perf numbers (CPU, msg rate, fps), run docs | 8 |

## Open decisions (made in later prompts)
- Storage: SQLite WAL vs Parquet (Prompt 6, justified in README).
- Whether the SDK provides order count per depth level and cumulative volume on the option-chain feed (Prompt 1). Trade detection and consumed-order counts depend on this.
- Depth subscription limit, which sets how many ATM strikes get full depth (Prompt 1 → `settings.yaml`).
