# Verification checklist: docs/SPEC.md, line by line

Status after the Prompt 8 pass (2026-12-12, Saturday, so the Indian market was closed):

- **DONE**: implemented and verified by a test or a run.
- **PARTIAL**: works, with a stated limitation.
- **MISSING**: none left.
- **LIVE-ONLY**: correct by test, but it can only be seen live once the Nubra market is open (from Monday 09:15 IST).

All paths are relative to the repo root.

## Goal and data sources

| # | Spec item | Status | Where / evidence |
|---|---|---|---|
| 1 | NSE + BSE index options, NSE stock options, MCX commodity options | DONE | `app/orderflow/sources/nubra.py` `NubraSource._load_master` (segments from `settings.underlyings.include_segments`). `/indices` lists 9 index, 218 stock and 11 commodity underlyings. The closed-market run covered NIFTY, BANKNIFTY, SENSEX, RELIANCE and CRUDEOIL. |
| 2 | Every Binance option underlying, priced with BSM | DONE | `sources/binance.py` `BinanceSource.start` (exchangeInfo: BTC, ETH, BNB, SOL, XRP, DOGE + XAU/XAG as METAL). `pricing.model.crypto = bsm`. |
| 3 | Index-equivalent price + delta-weighted qty for every LTP>0 strike of the selected expiries | DONE | `pricing/engine.py` `PricingEngine._prepare` (LTP>0 universe) and `price_many` |
| 4 | Ladder between the current candle and the price axis | DONE | `web/src/orderflow/primitives.ts` `LadderPrimitive`. `OrderFlowChart.tsx` `reserve()` keeps that room right of the last candle. Screenshots: candles stop before the band. |
| 5 | Footprint per candle | DONE | `app/orderflow/footprint.py` `FootprintStore`; `primitives.ts` `FootprintPrimitive.cellGrid` |
| 6 | Binance: instruments/unit/strikes/expiries from exchangeInfo, never hardcoded | DONE | `normalize/binance.py` `instrument()`; `instruments.py` `InstrumentStore` |
| 7 | Binance book: depth (WS) **with REST polling fallback** | DONE *(fixed in this pass)* | `BinanceSource._switch_depth` (WS `@depth20@100ms`). **New:** `_public_dead` + `_rest_fallback` poll `/eapi/v1/depth` + `/eapi/v1/trades` round-robin at about 200 weight/min while the public WS is unreachable, and stop when it returns. Test: `test_verification.py::test_binance_rest_fallback_on_real_responses` |
| 8 | Binance trades with the exchange's aggressor side; quote/tick rule only as fallback | DONE | `normalize/binance.py` `trade_ws` / `trade_rest`; `flow.py` `UnderlyingFlow._on_trade`. Test: `test_binance_trade_uses_exchange_side` |
| 9 | Underlying = options index price, falling back to spot | DONE *(fixed)* | `!index@arr` stream. **New:** `BinanceSource._price` falls back to `/api/v3/ticker/price`. |
| 10 | Binance candles: spot klines (1m–15m) | DONE | `BinanceSource.candles` (spot, then USD-M for XAU/XAG) |
| 11 | Crypto: no MARKET_CLOSED, but stale detection | DONE | `BinanceSource.market_state` (STALE after 10 s of silence); watchdog force-reconnects |
| 12 | Nubra SDK facts inspected and written down, never guessed | DONE | `docs/NUBRA_API_NOTES.md`, `docs/BINANCE_API_NOTES.md`; `scripts/probe_nubra.py`, `scripts/probe_binance.py` |
| 13 | Credentials only in `.env`, which is git-ignored | DONE | `.gitignore` (`.env`, `.env.*`, `!.env.example`); `.env.example` |
| 14 | Ladder / exact footprint only where we captured live data | DONE | `FootprintStore.status` → `no_orderflow`; `service.py` `OrderFlowService.candles` |
| 15 | Approximate footprint labelled "approx." and never mixed with captured data | DONE | `service.candles` uses approx only when a candle has no captured cells; tooltip shows "approx." |
| 16 | Every snapshot and trade recorded for replay | DONE | `recorder.py` `OrderFlowRecorder` (all events + instruments + selections + per-second snapshots) |
| 17 | Plain candles with a subtle "no order-flow data" marker | DONE | `FootprintPrimitive.draw` (batched 2 px markers) |
| 18 | Nubra option chain has no bid/ask → orderbook feed per ref_id | DONE | `NubraSource._open_sock` (orderbook 20 levels for every LTP>0 option) |
| 19 | Paise → rupees, ns → ms, qty already in units | DONE | `normalize/nubra.py` (`px`, `ns_to_ms`). Test: `test_nubra_quantities_are_units_not_lots` |
| 20 | Closed market: REST snapshot, cached to disk | DONE | `NubraSource._closed_snapshot` (nearest expiry → ATM outward, saved every 25 books, also on cancel). A cached restart loads 306 books instantly. |
| 21 | Binance qty × unit; no order counts | DONE | `normalize/binance.py` `_levels` (`unit`), `BookLevel.orders=None` |

## Underlyings and expiries

| # | Spec item | Status | Where / evidence |
|---|---|---|---|
| 22 | Chart per underlying; symbol picker grouped by segment; favourite tabs | DONE | `web/src/pages/OrderFlow.tsx` `SymbolPicker` (datalist labelled by segment) + favourites |
| 23 | Live depth only for open charts (+ `always_on`) | DONE | `service.open_chart` / `close_chart_later` (unwatch 60 s after the last client) |
| 24 | Lots / strike steps / expiries from the master | DONE | `InstrumentStore.strike_step`, `.info().lot_size`. Test: `test_nubra_nearest_monthly_lots_steps` |
| 25 | Monthly = last expiry of the month (India) / last Friday (crypto) | DONE | `InstrumentStore.monthly_expiry`. Tests: `test_binance_monthly_is_last_friday` and the NIFTY/BANKNIFTY checks |
| 26 | Events tagged by market (+ segment) | DONE | `config/events.yaml`; `config.Event.applies_to(market, underlying, segment)`. **All dates still `verify: true`; check them.** |
| 27 | Score = w_vol·vol + w_oi·oi + w_doi·\|ΔOI\| + w_evt·event_bonus | DONE | `expiry_selector.py` `score_expiries`. Test: `test_scores_are_shares` |
| 28 | Event bonus to the first expiry on/after the event (holding ≥ 1% OI) | DONE | `score_expiries` (`event_min_oi_share`). Tests: `test_budget_event_lifts_the_covering_expiry`, `test_event_skips_expiries_without_open_interest` |
| 29 | Nearest + monthly always; fill to `max_expiries` (≤ 5) | DONE | `select()`. Tests: `test_nearest_and_monthly_always_included`, `test_no_duplicates_when_nearest_is_monthly` |
| 30 | Recompute every 15 min and on startup | DONE | `ExpiryService.add` (startup) + `_loop` (`recompute_minutes`) |
| 31 | Selected expiries + scores in the UI; pin/unpin | DONE | `OrderFlow.tsx` `ExpiryBar`; REST `/expiries/{s}/pin\|unpin\|reset`. Test: `test_pin_and_unpin` |
| 32 | Closed market uses the last session's volume/OI | DONE | `NubraSource.expiry_stats` → REST chains (last-session values) |

## Strike universe and limits

| # | Spec item | Status | Where / evidence |
|---|---|---|---|
| 33 | Nubra: orderbook for all LTP>0 strikes; nearest-ATM first when over budget | DONE | `NubraSource.watch` (`_budget`, sorted by distance). NIFTY 756 / 3 underlyings 1,800 subscriptions; budget 5,000 = 50% of 10,000. |
| 34 | Binance: markPrice top for all, depth for N nearest ATM | DONE | `BinanceSource._on_mark`, `_depth_symbols` |
| 35 | Re-centre as spot moves | DONE (Nubra: LIVE-ONLY) | `NubraSource._watchdog` (budget-limited sets), `BinanceSource._watchdog` (every 30 s; seen live) |
| 36 | Batch, throttle, back off | DONE | Batches of 500 ref_ids; `ratelimit.TokenBucket` (REST 4/s), `SlidingWindow` (history), `Backoff`; Binance weight soft cap 300/400 |
| 37 | **Shared** Nubra history limit with the recorder's backfill | DONE *(fixed)* | **New:** `NubraSource(history_limiter=…)`; `service._start_live` passes `rec.backfill.nubra_rl` (the app's 60/min limiter). Test: `test_nubra_source_uses_the_shared_history_limiter` |
| 38 | Reconnects | DONE | Nubra: SDK reconnect + `_watchdog` recreates dead/stale sockets with an overlap switch. Binance: `_run` loop with backoff, plus a planned reconnect before 24 h. |
| 39 | Stale-data warning | DONE | `market_state` → `STALE`; UI badge "Stale data" (`TopBar`) |

## Pricing engine

| # | Spec item | Status | Where / evidence |
|---|---|---|---|
| 40 | One numpy-vectorised engine for both markets, whole chain | DONE | `pricing/engine.py` `price_many` (one batched IV / delta / S* solve across all expiries) |
| 41 | Parity forward at the 3–5 strikes nearest ATM, spread-weighted; futures → spot fallback | DONE | `pricing/forward.py` `parity_forward`, `choose_forward` |
| 42 | BSM ≡ Black-76; one core, two entry points; test | DONE | `pricing/core.py` `black76_price`, `bsm_price`. Test: `test_bsm_equals_black76_on_the_forward` |
| 43 | T to 15:30 IST / 08:00 UTC; calendar or trading time | DONE | `forward.time_to_expiry`. Test: `test_time_to_expiry` |
| 44 | IV from mid → LTP → smile; Newton + bisection; clamp 1–300% | DONE | `core.implied_vol` (safeguarded Newton), `engine._smile_fill`. Tests: grid / clamp / real-chain round-trips |
| 45 | Delta CE (0,1), PE (−1,0) | DONE | `core.black76_delta`. Test: `test_delta_bounds` |
| 46 | Implied index price S*: IV fixed, bracket F ± 10 sd, back to index space by basis, no-root dropped and counted | DONE | `core.implied_forward`; `engine` (`no_root` diagnostic). Mid anchoring (`implied_price.anchor_mid`, default on) equals the spec formula for mid-IV options and fixes the side for LTP/smile-IV options. |
| 47 | Geometry test (index, stock **and BTC**) | DONE *(BTC added)* | `test_pricing.py::test_engine_geometry_on_real_books` (NIFTY, BANKNIFTY, SENSEX, RELIANCE, CRUDEOIL) + **new** `test_verification.py::test_btc_implied_price_geometry_bsm` |
| 48 | Mapping mode implied / strike (ladder and footprint) | DONE | `engine` (`lv_px`), `flow.set_mapping_mode`, `flow._map_prices`; UI toggle → WS `mapping`. Footprint follows the mode when `footprint_price_source = implied`. |
| 49 | Delta-weighted qty = qty_units × \|delta\| (never × lot again); lots in tooltips | DONE | `engine` (`lv_dq`), `flow.flush`, `ladder.breakdown` (`lots`). Test asserts `lv_dq == qty × \|delta\|`. |
| 50 | Benchmark: full recompute for 3 indices × 3 expiries < 100 ms | DONE (load-dependent) | `scripts/bench_pricing.py`; `test_benchmark_full_recompute_under_100ms`. 18–28 ms on a quiet machine; 40–100 ms during this pass while other apps held the machine at 99% CPU. |

## Side / colour logic

| # | Spec item | Status | Where / evidence |
|---|---|---|---|
| 51 | CE ask & PE bid = RESISTANCE (red); CE bid & PE ask = SUPPORT (green) | DONE | `engine` (`resistance = is_call == is_ask`). Test asserts the table. |
| 52 | CE buy / PE sell = BULLISH; CE sell / PE buy = BEARISH | DONE | `aggressor.index_direction`. Test: `test_aggressor_table_all_four_cases` |
| 53 | Footprint left = bearish red, right = bullish green; consumed support → red, consumed resistance → green | DONE | `primitives.cellGrid`; test `test_flow_trade_consumption_and_footprint` (CE bought at ask → bullish, PE bought at ask → bearish) |
| 54 | All colours configurable | DONE | `settings.yaml` `ui.colors` → `/config` → canvas layers |

## Trade / consumption detection

| # | Spec item | Status | Where / evidence |
|---|---|---|---|
| 55 | Executed qty = rise in cumulative volume; depth shrink alone is never a trade | DONE (Nubra live: LIVE-ONLY) | `flow._on_quote` (per-source baselines). Tests: no-volume shrink = all cancels; snapshot→live gives no fake trade |
| 56 | Quote rule vs the PREVIOUS book → inside → tick at mid → 50/50 flagged | DONE | `aggressor.classify`; `test_aggressor_inside_and_mid_spread`, `test_unknown_aggressor_split_5050` |
| 57 | Footprint price: index_at_trade (default) / implied | DONE | `flow.flush`. Test: `test_flow_implied_footprint_source` |
| 58 | Consumed ask/bid orders + cancelled qty per bucket per candle, in the tooltip | DONE | `consumption.book_changes`, `Cell.ask/bid_orders_consumed`, `cancelled_*`; cell tooltip in `OrderFlowChart.tsx`. Test: `test_consumed_vs_cancelled` |
| 59 | Imbalance ≥ 3× (configurable) | DONE | `Cell.imbalance`; yellow outline in `cellGrid`. Test: `test_imbalance_flags` |

## Historical approximate footprint

| # | Spec item | Status | Where / evidence |
|---|---|---|---|
| 60 | 1 s option series, first tick_volume dropped | DONE | `history_approx.option_flow`. Test on real 1 s NIFTY data |
| 61 | Quote rule vs the previous second's L1, tick rule, 50/50 | DONE | `option_flow` (vectorised) |
| 62 | Delta from our Black-76 with historical iv_mid; index-at-second / implied price | DONE | `option_flow` |
| 63 | Coverage: ATM ± approx_strikes in the expiries the selector would have picked that day | PARTIAL | `HistoryApprox.plan` uses nearest + monthly + next listed expiries and ATM at the open. That day's volume ranking isn't available, and Nubra lists only unexpired contracts, so expired expiries can't be backfilled. |
| 64 | Rate: background, shared limiter, disk cache, never starves live | DONE *(sharing fixed)* | Own 30/min `SlidingWindow` **plus** the shared app limiter (#37). Cache in `data/<ENV>/orderflow/approx/`. Real run: 127 requests in 4.3 min. |
| 65 | Trigger on demand, progress shown in the UI | DONE *(UI added)* | **New:** `OrderFlow.tsx` "Backfill approx." button + `ApproxControl` progress chips (`done/total`), candles reload when a day finishes. Not automatic on scroll: one NIFTY day costs ~4 min of Nubra history budget, so it only runs on request. |
| 66 | Display: faded cells, "approx." tag, "1-second data; several trades … merged", order/cancel fields "n/a" | DONE *(text fixed)* | `primitives` (approx opacity, "≈" volume tag), cell tooltip text |
| 67 | Never mixed with captured data | DONE | `service.candles` |
| 68 | Config keys | DONE | `historical_approx.*` |

## Buckets, recording, replay, sources

| # | Spec item | Status | Where / evidence |
|---|---|---|---|
| 69 | Buckets per underlying + `auto` | DONE | `config.OrderFlow.bucket_for`. Test: `test_config_files_validate` (RELIANCE auto) |
| 70 | Record every feed message + computed snapshots, SQLite WAL, writer queue, never blocks | DONE | `recorder.py`: bounded queue → writer thread, daily files. Live: 10.5k rows/min, 0 dropped. Stores normalised events (lossless for the pipeline) with receive time and event time; day files use IST (India) / UTC (crypto). |
| 71 | Replay through the SAME pipeline, 1x/5x/20x/max, UI replay bar | DONE *(fixed)* | `sources/replay.py`; `ReplayBar`. Seek rebuilds identical state (`test_replay_seek_rebuilds_identical_state`). **Fixed:** max speed starved the event loop (WS handshake timed out); it now yields every 5 ms (`YIELD_EVERY_S`). |
| 72 | Historical OHLC from Nubra for the chart | DONE | `NubraSource.candles` (1m history, resampled to 3/5/15m) |
| 73 | No mock data | DONE | No mock or simulated source anywhere in `app/orderflow`, `web/src/orderflow`, `scripts`. With `USE_MOCK=1` order flow is disabled. Fixtures are real captures (Nubra/Binance REST + WS, a live Binance recording, Nubra 1 s history, WS messages from a replay). |
| 74 | Closed market: last chain/depth/quotes → full pipeline → static ladder + badge; trade detection idle | DONE | Run below: `MARKET_CLOSED`, badge "11/12/2026 15:44:59", 220-bucket ladder, no trades |
| 75 | Source switch per venue (`nubra\|replay`, `binance\|replay`) via config / CLI on `run.py` | DONE *(fixed)* | **New:** `OrderFlowService.source_for` / `replay_day` honour `settings.sources` and the env vars `ORDERFLOW_SOURCE_INDIA\|CRYPTO`, `ORDERFLOW_REPLAY_DATE`; `run.py --orderflow-india/--orderflow-crypto/--orderflow-date`. A replaying market answers live chart requests. Test: `test_configured_replay_source_serves_live_requests`. Only one market can replay at a time. |
| 76 | Fixtures are real, from a capture script | DONE | `scripts/capture_fixtures.py` → `tests/fixtures/` |

## Architecture and entry point

| # | Spec item | Status | Where / evidence |
|---|---|---|---|
| 77 | Inside the Market Desk app, `/api/orderflow`, one Nubra session | DONE | `app/main.py` mounts `make_router` before the SPA catch-all; `service._session` waits for the app's `NubraSession` |
| 78 | WS path | DONE (deviation) | `/api/orderflow/stream/{symbol}`: the market follows from the symbol (symbols are unique across venues). Documented in `docs/WS_PROTOCOL.md`. |
| 79 | Never reads the mock feed | DONE | The order-flow service has its own sources; it is disabled in mock mode |
| 80 | Diffs only, ≤ 10/s, snapshot on connect | DONE | `service._tick` (100 ms) / `_client_update`. Measured: ≤ 9 msgs/s per chart (8.1 BTC, 6.8 ETH, 0.9 NIFTY closed) |
| 81 | Vite/React page, LWC v5, canvas primitives, rAF, no React render per tick | DONE | `web/src/orderflow/*` (plain TS); React reads a summary at most every 250 ms |
| 82 | settings.yaml + events.yaml | DONE | `config/` (strict validation, unknown keys rejected) |
| 83 | Chain-page button (/chain + /crypto/chain) with symbol + expiry, expiry pinned | DONE | `OptionChain.tsx` "Order-Flow Chart"; `OrderFlow.tsx` pins `e` on arrival |
| 84 | Strike panel "Show on order-flow chart" highlighting the strike | DONE | `Sheets.tsx` `StrikePanel` link (`k=`); dashed K line + highlighted breakdown rows |
| 85 | Back-to-chain link; main navigation | DONE | `OrderFlow.tsx` (keeps `s`, `e`); `Shell.tsx` `APPS` |

## UI

| # | Spec item | Status | Where / evidence |
|---|---|---|---|
| 86 | Controls: picker, timeframes, implied/strike, ladder/footprint toggles, expiry chips, per-expiry filter, live/replay | DONE | `OrderFlow.tsx` |
| 87 | Ladder: bars by side, scaled to the visible max, value inside, flash, fade, tooltip | DONE | `LadderPrimitive.draw`; `OrderFlowState.flashAt/fading`; tooltip with `/breakdown` (verified in the browser) |
| 88 | Footprint grid zoomed in; delta bar zoomed out; font scaling; hide small text | DONE | `FootprintPrimitive` (cells at ≥ 44 px bar spacing, text at ≥ 9 px cells) |
| 89 | Top bar: LTP, forwards, support vs resistance, net delta, feed status, latency | DONE | `TopBar` (negative latency shown as clock skew) |
| 90 | 60 fps pan/zoom with ~1,000 candles | PARTIAL | Headless Chromium (software rendering, machine at 99% CPU from other apps): NIFTY 830 candles 58–60 fps; BTC 2,880 candles pan/zoom 60 fps (worst frame 36 ms). Live BTC idle 53–59 fps with occasional 45–78 ms frames while diffs stream. This pass cut main-thread load 46% → 30%. |
| 91 | No layout shift | DONE *(fixed)* | Fixed-height top bar (2 rows), single-line controls, fixed 42 px expiry/replay row, notices as overlays. Browser check: chart top unchanged while data loads (0 shifts in 60 samples). |
| 92 | Dark by default, light toggle | DONE *(fixed)* | `OrderFlow.tsx`: with the app theme on "system", the page uses `ui.theme` (dark); the theme button toggles light/dark |

## Quality

| # | Spec item | Status | Where / evidence |
|---|---|---|---|
| 93 | Typed code, docstrings, logging | DONE | Type hints + pydantic config; TS strict build; module docstrings; `orderflow.*` loggers |
| 94 | Tests: pricing (known values, equivalence, IV, geometry index/stock/BTC), aggressor, expiry scoring, buckets | DONE | `tests/orderflow/`: 67 tests; `web/src/orderflow/state.test.ts`: 7 tests |
| 95 | README: setup, .env, live/replay, market-closed behaviour | DONE | README "Options Order-Flow Chart" section (updated in this pass) |

## Runs in this pass

- **Tests:** `python -m pytest tests`: 172 passed (67 order-flow). `cd web && npx vitest run`: 35 passed. `npm run build`: OK.
- **`--source nubra` (market closed) + `binance`, 60 s, three charts (NIFTY, BTC, ETH):**
  - server **28% of one core** on average (p95 45%), 81 MB;
  - crypto source 27–99 events/s; WS to the browser ≤ 8.1 msgs/s per chart (64 KB/s BTC);
  - India `MARKET_CLOSED`, 1,800 order-book subscriptions waiting, last-session ladder;
  - recorder 0 dropped.
- **Replay of a recorded day at max speed** (crypto 2026-12-11, 46 min of live data, 90.9k events): **4.1 s = 22k events/s, 686× real time**, 100% of one core during the burst. The API and WebSocket stay responsive after the yield fix.
- **Render (headless Chromium):**
  - NIFTY pan/zoom 58–60 fps;
  - BTC pan/zoom 60 fps;
  - BTC live idle 53–59 fps;
  - browser main thread 30% busy (scripting 11%), JS heap 18–30 MB;
  - no page errors.
- **Pricing benchmark** (9 expiries, 19.9k real levels): 18–28 ms median on a quiet machine; 40–100 ms during this pass under the 99% external load.

## Still open (needs a live session or your input)

1. **Live Nubra ticks (LIVE-ONLY):** trade detection, consumed orders, Nubra re-centring and stale handling on a real live feed are unit-tested on real books but have not seen live NSE/BSE ticks. Run `python -m app.orderflow --source nubra --underlying NIFTY --seconds 600` after 09:15 IST on Monday.
2. **`config/events.yaml`:** every date is an estimate marked `verify: true`.
3. **Approx coverage (#63)** and **fps under live load (#90)**, as described above.
4. **The repo's `.git` folder is empty;** the original repository appears to be in `.git.derivatives-analyzer-backup`. Commit nothing until that is sorted out.

## Prompt 9: Candle profile (2026-12-12)

| # | Spec item (docs/SPEC.md "CANDLE PROFILE") | Status | Where / evidence |
|---|---|---|---|
| P1 | API facts checked first (OI field/units/frequency, cumulative volume, order counts, margin API) | DONE | `docs/NUBRA_API_NOTES.md` §9. OI units: NSE/BSE units, **MCX lots** (checked on the fixtures). Margin API exists (`funds_required`) but is an order pre-check: off until you verify it. |
| P2 | Tick-by-tick comparison per option: traded lots, ΔOI lots, Δpremium, book before/after, index_prev/now | DONE | `flow.py` `_on_quote`/`_chain_quote`/`_on_trade` (each option vs its own previous update; `idx_prev`) → ordered queue → `flush()` |
| P3 | Classification on the option's own book; inside → nearer side → tick → index tie-breaker → 50/50; confirmation % | DONE | `aggressor.classify`, `agrees_with_index`. Tests: `test_aggressor_inside_and_mid_spread` (incl. "index only a tie-breaker"), `test_inside_spread_resolution_order`, `test_confirmation_stat` |
| P4 | Orders consumed per side; depth reduction beyond traded = cancelled | DONE | `consumption.book_changes` → profile `ask/bid.orders`, `cancelled`. Test: `test_cancel_vs_consume_and_footprint_equals_profile` |
| P5 | Index-side mapping; footprint qty = traded lots × \|Δ\| (raw lots in the tooltip) | DONE | `flow.flush` (`quantity_unit: lots`, also used for the ladder). The test asserts footprint bull/bear/volume == profile totals. |
| P6 | OI classification per interval: opening/closing/transfer, ask/bid split by volume share, clipping | DONE | `profile.allocate`, `ProfileEngine.on_oi`. Tests: `test_allocate_cases`, `test_oi_allocated_across_ask_and_bid_by_volume_share`, `test_oi_change_beyond_volume_is_clipped`. "Unallocated" is shown until OI changes. |
| P7 | Build-up labels per option and per candle | DONE | `profile.buildup`; option counts + candle label (ΔOI × premium direction). Test: `test_buildup_labels` |
| P8 | Bull/bear money flow: all 12 cases, raw + delta-weighted, passive counterparty, MTM Bull/Bear P&L | DONE | `profile.FLOW`/`PASSIVE`/`_book_flow`/`on_premium`. Test: `test_money_flow_table` (12 cases checked against the table copied from the spec text) |
| P9 | Margin per lot: Nubra API when available, else `margin_pct × index × lot`, flagged "estimated" | PARTIAL | Estimate active and flagged (`margin_estimated_lots`). Crypto uses Binance `initialMargin`. The Nubra `funds_required` call is **not enabled**: it is an order endpoint with undocumented `requestType` values. Needs your approval to verify once. |
| P10 | Candle profile output (price/VWAP/forwards, volume, ask/bid/inside, book open→close, cancels, OI, money, delta/cum delta/POC, verdict + absorbing bucket, top 5 strikes) | DONE | `ProfileEngine.candle`/`section_dict`, `flow.profile_series` (cum delta); REST `/profile`, WS `profile`; UI `web/src/orderflow/ProfilePanel.tsx` (click a candle) |
| P11 | Verdict BUYERS/SELLERS PUSH, ABSORPTION (ratio + min move, configurable), BALANCED | DONE | `ProfileEngine.verdict`. Test: `test_absorption_vs_push` |
| P12 | Vectorised, incremental accumulators | DONE | One vectorised price/\|Δ\| mapping per flush; per-minute additive accumulators, larger timeframes summed on read |
| P13 | Persist through the recorder; replay rebuilds identical numbers | DONE | Pricing on a fixed receive-time grid (`UnderlyingFlow.advance`). The recorder stores each event's receive time, and `prof` rows are written for changed minutes. Test: `test_replay_rebuilds_identical_profiles` (live vs record→replay: identical profiles and footprints) |
| P14 | Binance OI for the crypto profile | DONE | `<pair>@optionOpenInterest@<YYMMDD>` stream → chain quotes (`BinanceSource._on_oi`); chain quotes now merge, so OI-only updates keep the LTP |

Live check (crypto open, 2.5 min, headless Chromium): ETH 26 trades and BTC 7 trades reached the candle profiles. Example ETH minute: PE 80 lots ask-traded (bearish 19.7 ×\|Δ\|), 161 lots bid-traded (bullish 2.5), PE OI +51 lots "SHORT BUILD-UP". No page errors. The Nubra profile has not seen live ticks yet (market closed): the first session on Monday 09:15 is also the first real check of OI update cadence.

Tests after Prompt 9: backend 194 passed (89 order-flow), frontend 36 passed, build OK.

## Prompt 10: Candle profile UI and final check (2026-12-12)

| # | Item | Status | Where / evidence |
|---|---|---|---|
| U1 | Protocol extended with profile messages | DONE | `docs/WS_PROTOCOL.md`: `profile` (snapshot + diffs), `profile_now`, cell `ce`/`pe`/`top`, `expiries` on `/candles`, filter semantics |
| U2 | Click **or hover** a candle opens the side PROFILE PANEL | DONE | `OrderFlowChart.tsx` (`subscribeClick` pins, crosshair hover previews, throttled to ≤ 5/s); `pages/OrderFlow.tsx` |
| U3 | Large BUY vs SELL delta-weighted bars, then the verdict | DONE | `ProfilePanel.tsx` `BigBars` (TOTAL: bullish vs bearish aggression; CE/PE tab: ask- vs bid-traded) + verdict chip with the absorbed price |
| U4 | CE \| PE \| TOTAL tabs with every CANDLE PROFILE field, grouped (Price, Volume, Ask, Bid, Inside spread, Book change, OI & build-up, Money flow with Bull ₹ vs Bear ₹ bars / added-released / P&L, Delta, Top strikes) | DONE | `ProfilePanel.tsx` (`Group`/`Line`, `MoneyBars`) |
| U5 | "approx" / "estimated" badges | DONE | Volume "approx" (Nubra: volume-increase events), money "estimated" (writer margin), OI "pending OI" (unallocated lots) |
| U6 | Live candle updates in place ≤ 5/s, changed values flash (up green, down red) | DONE | `useProfile` samples every 200 ms; `useFlash` + `.of-flash-up/down` keyframes (`index.css`) |
| U7 | Footprint cells: green = bullish consumed (CE ask / PE bid traded), red = bearish (CE bid / PE ask traded), value = lots × \|Δ\| | DONE | `primitives.ts` `cellGrid`; `flow.flush` (lots × \|Δ\|) |
| U8 | Cell tooltip: raw lots, CE vs PE split, orders consumed, top contributing strikes/expiries | DONE | `footprint.Cell` (`ce_*`, `pe_*`, `contrib`) → `to_dict` `ce`/`pe`/`top`; tooltip in `OrderFlowChart.tsx`. Test: `test_footprint_cell_split_contributors_and_expiry_filter`; seen live: "CE bull 0.05 / PE bear 0.05 · 12-13 1460 PE, 12-13 1470 CE" |
| U9 | Under each candle: delta, volume, thin bull-vs-bear money bar; "A" tag at the absorbed bucket | DONE | `FootprintPrimitive.draw`: text from 30 px bar spacing (and in cell mode), 2 px money bar from the profile's capital added (bull vs bear), amber "A" at `verdict.absorbed_at`. Seen live on ETH. |
| U10 | One expiry filter for panel, footprint and ladder | DONE | Per-expiry footprint cells (`CandleFlow.by_exp`/`view`), `flow.fp_candle`/`profile_candle`/`profile_now` and the ladder all take the client's filter; REST `/candles` + `/profile` take `expiries`. Browser: "15 Dec" → OI 8.56M → 6.15M lots together with the ladder. Old approx caches (no per-expiry cells) are flagged `expiry_filter: unavailable`. |
| U11 | Market closed: last-session snapshot shows the book and OI; tick numbers are zero, not errors | DONE | `profile_now` (zeros before data); the first sight of a book is a baseline (no fake +107k "change"); a reprice no longer creates an empty "now" candle. Tests: `test_profile_now_zero_then_book_and_oi_on_closed_snapshot`. Browser (`--source nubra`, closed): book 107k bid / 66k ask lots, 9.1k / 7.5k orders, OI 8.6M lots, all execution rows 0.00, no errors. |
| U12 | Market start survives a venue outage | DONE *(found in this pass)* | Nubra's API timed out during the final check (login read timeouts; `api.nubra.io` unreachable from this machine). The India runtime used to stay in "error" until a restart; `service._start_live` now retries with backoff (1 → 10 min) and says so in `/status`. Test: `test_live_market_retries_after_a_start_failure` |
| U13 | Quantities in lots everywhere (incl. cached approx data) | DONE | Approx cache v2 (lots, per-expiry, contributors); v1 caches converted on load with the lot size |

Still open:
- **P9: margin API.** Nubra `funds_required` is not enabled (order endpoint, undocumented `requestType`); the writer margin is estimated and badged.
- **Final Nubra re-check after the last two fixes (U11 baseline, no phantom candle) could not be repeated in the browser**, because Nubra's API was unreachable at that moment. Both fixes are covered by tests on real fixture data, and the earlier browser run in this pass already showed the closed snapshot end to end.
- **Live Nubra ticks:** never seen yet (market closed all session).

Tests after Prompt 10: backend 197 passed (92 order-flow), frontend 36 passed, build OK.
