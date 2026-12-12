# Options Order-Flow Chart — Master Spec

This is the reference spec for the project. Every build step reads this file first.

## GOAL
A live tool for **every optionable underlying the data sources provide**:
- **India (Nubra):** all segments with options. That means NSE and BSE index options (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX, BANKEX, …), NSE stock options (F&O stocks), and MCX commodity options if Nubra provides them (verify in Prompt 1; skip with a logged note if not).
- **Crypto (Binance European options, `eapi`):** every underlying Binance lists (BTC, ETH, BNB, SOL, …), priced with **Black-Scholes-Merton (BSM)**.

For any underlying, it takes the option order book (bid/ask price and quantity) of every strike that has an LTP in the option chain, across the selected expiries, and converts it into:
  (a) an index-equivalent price level, using Black-Scholes / Black-76, and
  (b) delta-weighted quantity = quantity in underlying units × |delta| (see PRICING ENGINE for units per venue).

It then draws this on the index's candle chart as:
  1. a LIVE LIQUIDITY LADDER (resting bid/ask quantity per price level), placed between the current candle and the price axis, and
  2. a FOOTPRINT on each candle (executed buy-aggressor vs sell-aggressor delta-weighted volume per price level), like a Bid x Ask footprint chart.

## DATA SOURCES

### Crypto: Binance options (`eapi`)
Public Binance endpoints only; no API key is needed for market data. Inspect the official docs and the existing [app/feeds/binance.py](../app/feeds/binance.py) before using anything. Never guess endpoints, fields, weights or limits. Write down what you find in `docs/BINANCE_API_NOTES.md` (Prompt 1).
- Instruments, contract `unit` (the lot size), strikes and expiries come from `/eapi/v1/exchangeInfo`. Never hardcode them.
- Book: `/eapi/v1/depth` (and the depth WS stream if it is reachable). Note: the existing app saw HTTP 404 on the `eoptions` WS endpoint in 2026-11, so REST polling within the weight limits must work as a fallback.
- Trades: `/eapi/v1/trades` (and the trade stream). Binance reports the aggressor side for each trade, so use it directly; the quote/tick rule is only a fallback.
- Underlying: the Binance options index price (`/eapi/v1/index`); fall back to spot (`BTCUSDT` …).
- Candles for the chart background: spot klines of the underlying's USDT pair (1m/3m/5m/15m). Order-flow overlays only where recorded data exists.
- Crypto trades 24/7: there is no MARKET_CLOSED state, but the stale-data detection still applies.

### India: Nubra
Nubra Python SDK (`pip install nubra-sdk`). It has a REST option chain (with Greeks, OI, prices), quotes with depth levels, and WebSocket feeds: ticker, market depth, option chain. NEVER guess method names, field names or limits. Inspect the installed SDK source and docs and write down what you find before you use anything. Credentials go only in a `.env` file, which must be in `.gitignore`.

NUBRA HAS NO HISTORICAL BID/ASK QUANTITIES OR DEPTH. It does have historical top-of-book PRICES per option (`l1bid`, `l1ask`) plus `tick_volume`, at 1s (same-date windows) and 1m resolution (see docs/NUBRA_API_NOTES.md §6). So:
- The ladder (resting quantity) exists only where we captured live data ourselves.
- The exact footprint exists only where we captured live data ourselves.
- An APPROXIMATE footprint can be backfilled for past candles (see "HISTORICAL APPROXIMATE FOOTPRINT" below). It is always labelled "approx." and is never mixed with live-captured cells in the same candle.
- Every snapshot and trade we capture must be recorded to local storage so it can be replayed later.
- Candles with neither captured nor approximate data show as plain candles with a subtle "no order-flow data" marker.

### Source facts that the rest of the spec relies on (verified in Prompt 1)
- Nubra's option-chain feed (REST and WS) carries LTP, IV, greeks, OI and volume, but **no bid/ask**. Bid/ask (20 levels, with order count per level, cumulative volume, LTQ) comes only from the **orderbook** feed, subscribed per `ref_id`.
- Nubra prices and strikes are in paise. Timestamps are epoch ns. **Quantities and volume are in units (shares/contracts), not lots.**
- The Nubra WS sends nothing while the market is closed, so the closed-market snapshot comes from REST `quote()` and is cached to disk.
- Binance quantities are in contracts × `unit` (1 for all observed symbols). Binance depth has no order count.

## UNDERLYINGS AND EXPIRIES
- Underlyings: every underlying in the GOAL list. Each one gets its own chart, chosen with a symbol picker grouped by segment (Index NSE/BSE, Stocks, Commodity, Crypto). Only that underlying's options are drawn on its chart. Favourites (default NIFTY, BANKNIFTY, SENSEX, BTC, ETH) show as quick tabs.
- Only the underlying that is open in a chart (plus any pinned ones in config) gets live depth subscriptions. Everything else stays idle, so the subscription limits hold even with hundreds of stock underlyings.
- Lot sizes, strike steps and expiry dates come from the instrument master/API (Nubra) or `exchangeInfo` (Binance). Never hardcode them.
- "Monthly" expiry: India = the last expiry of the calendar month. Crypto = Binance's last-Friday monthly expiry. Crypto daily expiries count as normal candidates in the scoring.
- Events (`config/events.yaml`) are tagged by market: India (Budget, RBI MPC, elections, plus company results for stock options) and crypto (FOMC, US CPI, ETF decisions, etc.).
- SMART EXPIRY SELECTION (per index). Score every available expiry:

  ```
  score = w_vol * (expiry's share of today's total option volume)
        + w_oi  * (share of total OI)
        + w_doi * (share of absolute OI change today)
        + w_evt * event_bonus
  ```

  `event_bonus` applies to the first expiry ON or AFTER an event date listed in `config/events.yaml` (Union Budget, RBI MPC decisions, election results, etc.). Example: Budget is on 1 Feb, so the expiry covering it gets the bonus, and January volume building in it is picked up through w_vol / w_doi.

  Always include: the nearest expiry, and the current monthly expiry. Fill the remaining slots (default `max_expiries = 3`, configurable up to 5) with the highest-scoring other expiries. Recompute every 15 minutes, and immediately on startup. Show the selected expiries and their scores in the UI. The user can override by pinning or unpinning expiries.

  Example: for strike 25000 CE, the system covers that strike in every selected expiry (current, next, monthly, or whichever expiries score highest).

## STRIKE UNIVERSE
Include every CE and PE strike, in every selected expiry, whose LTP is available (non-null, > 0) in the option chain.
- Nubra: subscribe the **orderbook** feed (20 levels) for all of them, because the option-chain feed has no bid/ask. That is about 1,000–1,500 ref_ids per index with 3 expiries, far below the 10,000-per-session limit. If the budget runs short (many charts open), keep full depth for the strikes nearest ATM and drop the farthest strikes first. The option-chain feed is still used for LTP/OI/volume/greeks of every strike.
- Binance: `@optionMarkPrice` gives top of book (`bo/bq/ao/aq`) for every symbol of the underlying. `@depth20@100ms` covers the N strikes nearest ATM.
- Re-centre the depth set as spot moves. Respect Nubra's rate and subscription limits: batch, throttle, back off.

## PRICING ENGINE
One numpy-vectorised engine for both markets. The model is set per venue in config:
- **India:** Black-76 on the parity forward (below).
- **Crypto:** **BSM** (`pricing_model: bsm`) on the Binance index price S, with `r` (default 0) and a carry/basis term `q` taken from the parity forward when one is available (`F = S·e^((r−q)T)`). That makes BSM and Black-76 agree, and the implied price lines up with the index. T is measured to Binance's expiry time (08:00 UTC) in 24/7 calendar time. Binance option prices are quoted in USDT per 1 unit of the underlying.
- Black-76 on F and BSM with q are the same formula. The code keeps one core and two entry points, and a test checks they match.

India details:
- **Underlying per expiry:** build the FORWARD from put-call parity at the 3-5 strikes nearest ATM, using mid prices: `F = K + e^(rT) * (C_mid - P_mid)`. Average them, weighted by tightness of spread. Fall back to the futures LTP, then spot. Use Black-76 on F. This avoids dividend and rate errors.
- **T** = time to expiry in years, measured to the 15:30 IST close on expiry day. Use trading-time or calendar-time T (config, default calendar). `r` from config (default 6.5%).
- **IV per option:** solve from the MID price (Newton with bisection fallback). If there is no valid mid, use LTP. If that fails, interpolate IV from neighbouring strikes of the same expiry (smile). Clamp IV to [1%, 300%].
- **Delta** from Black-76 with that IV. CE delta in (0,1), PE delta in (-1,0). Store |delta|.
- **IMPLIED INDEX PRICE of a quote:** holding that option's IV fixed, solve for the underlying level S* such that `BlackPrice(S*, K, T, IV) = quote price`. Bracket the root around F ± 10·sd and bisect. Convert from forward space back to index space by subtracting the basis (F − spot) so it lines up with the index chart. If there is no root (price below intrinsic, etc.), drop the quote and count it in diagnostics.
  - **Geometry check:** CE ask and PE bid must map ABOVE the current price. CE bid and PE ask must map BELOW it. Add a unit test for this.
- **MAPPING MODE** (UI toggle, applies to both ladder and footprint price):
  - `"implied"` (default) = use S* as above.
  - `"strike"` = place the quantity at the strike price K.
  - Note: in implied mode most quantity clusters near spot because spreads are small. The ladder must still render well (see UI).
- **Delta-weighted quantity** = `qty_units × |delta|`, where `qty_units` is the quantity in units of the underlying:
  - Nubra: `qty` as received. It is already in units: a NIFTY bid of 260 = 4 lots × 65.
  - Binance: `qty × unit` from `exchangeInfo`.
  - Never multiply Nubra quantities by `lot_size` again.
  - Tooltips also show raw qty, lots (`qty_units / lot_size`) and order count (when the feed has one).

## SIDE / COLOUR LOGIC (very important, get it exactly right)
Resting book, as seen by the index:

| Book side | Meaning | Role | Colour |
|---|---|---|---|
| CE ASK | call writers waiting | RESISTANCE (index supply above) | RED |
| PE BID | put buyers waiting | RESISTANCE | RED |
| CE BID | call buyers waiting | SUPPORT (index demand below) | GREEN |
| PE ASK | put writers waiting | SUPPORT | GREEN |

Executed trades (aggressor), as seen by the index:

| Trade | Index meaning |
|---|---|
| CE bought at/above ask | BULLISH aggression (consumed resistance) |
| PE sold at/below bid | BULLISH aggression (consumed resistance) |
| CE sold at/below bid | BEARISH aggression (consumed support) |
| PE bought at/above ask | BEARISH aggression (consumed support) |

Footprint columns per candle per price level: left = BEARISH (sell-aggressor) delta-qty in RED, right = BULLISH (buy-aggressor) delta-qty in GREEN. When a resting GREEN support level gets consumed, it disappears from the ladder and shows up as RED in the footprint. When a resting RED resistance level gets consumed, it shows up as GREEN in the footprint. All colours must be configurable.

## TRADE / CONSUMPTION DETECTION (live)
- Crypto: use the trade feed with the aggressor side Binance reports. That replaces the volume-delta and quote rule below, which stay as the fallback when the trade feed is unavailable.
- Executed qty per option = increase in its cumulative traded volume between updates. Never count depth shrinkage alone as a trade, because orders get cancelled and spoofed.
- Aggressor side: quote rule against the book just BEFORE the trade (LTP ≥ prev best ask → buy, LTP ≤ prev best bid → sell). Inside the spread: closer side. Exactly at mid: tick rule. Still unknown: split 50/50 and flag it.
- Footprint price: config `footprint_price_source`: `"index_at_trade"` (default: index/futures price at the trade moment, so the footprint lines up with candle high/low) or `"implied"` (S* of the trade price).
- Also track, per price bucket per candle: number of ask-side and bid-side orders consumed (from order-count changes, when depth provides order counts) and cancelled quantity (depth reduction without volume), shown in the tooltip.
- Imbalance highlight: mark a footprint cell when one side is ≥ 3× the other (configurable), like a stacked-imbalance highlight.

## HISTORICAL APPROXIMATE FOOTPRINT (India / Nubra only, optional)
For past candles that have no live-captured data, the footprint can be backfilled from Nubra's option timeseries (`POST charts/timeseries`, `type=OPT`, value = `stock_name`).
- **Inputs per option per second (1s interval, one request per option per date):** `tick_volume` (executed units in that second), `close` (last price), `l1bid`, `l1ask`. Drop the first `tick_volume` point of each window: it holds everything before the window start.
- **Aggressor:** the quote rule against the PREVIOUS second's `l1bid` / `l1ask` (close ≥ prev ask → buy, ≤ prev bid → sell, inside → closer side, at mid → tick rule, else 50/50 flagged). Then the same CE/PE × buy/sell → BULLISH/BEARISH table as live.
- **Delta and price:** delta from our Black-76 using the historical `iv_mid` (1m) or an IV solved from `close`. Footprint price = index at that second (index 1s timeseries) when `footprint_price_source = index_at_trade`, or S* of `close` when `implied`.
- **Coverage:** strikes ATM ± `approx_strikes` (config, default 10) per side in the expiries that the expiry selector would have picked on that date, from that day's chain.
- **Rate:** Nubra history is limited to 60 requests/min. Backfill runs as a low-priority background job with a sliding-window limiter, shared with the recorder's backfill. It must never starve live work. Results are cached on disk per (underlying, date), so each day is fetched once.
- **Trigger:** on demand. When the user scrolls to a past session, or presses "Backfill approx. footprint" for a date range, the job is queued. Progress is shown in the UI.
- **Display:** approximate cells use the same red/green columns but drawn hatched or at reduced opacity, with an "approx." tag on the candle and in the tooltip. Tooltips also say "1-second data; several trades in one second are merged". No order counts and no cancelled quantity: those fields show "n/a".
- **Never mixed:** if a candle has live-captured data, it shows only that. Approximate data fills only candles with none.
- Config: `historical_approx.enabled` (default true), `approx_strikes`, `max_days_back` (default 20), `requests_per_min` (default 30, half the Nubra limit).
- Not available for crypto. Binance has no historical book, and `/eapi/v1/historicalTrades` returns 404. Crypto history comes only from our own recording.

## PRICE BUCKETS
Configurable bucket size per underlying: NIFTY 5, BANKNIFTY 10, SENSEX 10 points, BTC 50, ETH 5 (USDT). Underlyings without an explicit setting use `auto`: about 0.02% of the underlying price, rounded to the tick size / a "nice" step (stock options, other crypto). Ladder and footprint both aggregate into buckets.

## RECORDING AND REPLAY
- Record every raw feed message (timestamped, IST) plus computed snapshots to local storage: SQLite with WAL, or Parquet partitioned by date/index. Use a writer queue so recording never blocks the live path.
- Replay mode: pick a date, stream the recorded data through the SAME pipeline at 1x/5x/20x/max speed. The UI gets a replay bar.
- Candles: fetch historical OHLC from Nubra for the chart background (1m/3m/5m/15m timeframes). Order-flow overlays only where recorded data exists.

## NO MOCK DATA
Use real Nubra data only.

When the market is closed (weekends, holidays, after hours), Nubra still serves the last tick of the last trading session. In that case the app must start normally from Nubra: load that last option chain, depth and quotes, run the full pricing and ladder pipeline on it, and render a static ladder on the last candle. Show a "Market closed – last session snapshot (date/time)" badge. Live trade detection simply sits idle until ticks start changing. Switch sources per venue: India `nubra|replay`, crypto `binance|replay` (config/CLI flags on the existing `run.py`). Test fixtures must be REAL Nubra and Binance responses saved to `tests/fixtures/` by a capture script, never generated data.

## ARCHITECTURE
Built **inside the existing Market Desk app**, not as a separate project, so the chain page can link to it and only one Nubra session is used.
- `app/orderflow/` (Python 3.11+, asyncio), a new package mounted on the existing FastAPI app under `/api/orderflow/...` and `WS /api/orderflow/stream/{venue}/{symbol}`: adapters (nubra, binance, replay) → normalizer → instruments & expiry selector → pricing engine (numpy-vectorised, whole chain per tick) → orderflow engine → recorder → API.
- The adapters reuse the app's existing Nubra login/session and Binance HTTP client where possible. They must never open a second Nubra login. The order-flow engine must never read from the app's mock feed.
- Push to the UI with diffs only (changed buckets), throttled to ≤ 10 updates/sec per chart. Full snapshot on connect.
- `web/` (the existing Vite + React + TypeScript app): new routes `/orderflow` and `/crypto/orderflow`. TradingView Lightweight Charts v5 (already a dependency) for candles. Custom canvas primitives for the footprint and ladder. requestAnimationFrame rendering. React renders only the controls: no React re-render per tick, and the chart code lives in plain TS modules.
- `config/settings.yaml` (weights, buckets, colours, limits, r, pricing model per venue, max_expiries, modes) and `config/events.yaml`.

## ENTRY POINT: OPTION CHAIN BUTTON
- The option chain page ([web/src/pages/OptionChain.tsx](../web/src/pages/OptionChain.tsx)) gets an **"Order-Flow Chart"** button in its header, on both `/chain` and `/crypto/chain`.
- It opens `/orderflow?s=<symbol>&e=<expiry>` (India) or `/crypto/orderflow?s=<underlying>&e=<expiry>` (crypto), with the current symbol and expiry preselected. The expiry starts pinned, and the smart selector fills the rest.
- A strike row's menu/sheet also gets "Show on order-flow chart". It opens the chart with that strike highlighted in the ladder tooltip/breakdown.
- The order-flow page has a "Back to chain" link that keeps the symbol and expiry. It is also added to the app's main navigation.

## UI REQUIREMENTS (smooth and responsive)
- Symbol picker (search, grouped by segment, India | Crypto) plus favourite tabs. Timeframe buttons. Toggles: Implied/Strike mapping, Ladder on/off, Footprint on/off, Expiry chips (with scores, pin/unpin), Per-expiry filter, Live/Replay.
- **LIQUIDITY LADDER:** a vertical band between the last candle and the price scale. Each price bucket shows a horizontal bar. Red bar = resistance delta-qty, green bar = support delta-qty. Bar length is proportional to the max on screen. The number is shown inside the bar. Levels that change flash briefly. Consumed levels fade out. Tooltip: breakdown by expiry/strike/CE-PE, raw qty, order count.
- **FOOTPRINT:** on zoom-in, each candle becomes a two-column cell grid (red sell | green buy), with imbalance highlights and candle delta and volume under the candle. On zoom-out, fall back to normal candles with a small delta bar. Readable font scaling. Text is hidden when cells are too small.
- **Top bar:** index LTP, forward per expiry, total resting support vs resistance delta-qty, net aggressor delta for the session, feed status, latency.
- 60 fps pan/zoom with ~1,000 candles. No layout shift. Dark theme by default, light theme toggle.

## QUALITY
Typed code, docstrings, logging. pytest unit tests for pricing (Black-76 and BSM vs known values, BSM ≡ Black-76 equivalence, IV round-trip, implied-price geometry for an index, a stock and BTC), aggressor classification, expiry scoring, bucket aggregation. A README with setup, `.env` template and run commands for live/replay (and the market-closed snapshot behaviour).

## CANDLE PROFILE (Prompt 9)
Per-option, tick-by-tick analysis aggregated per candle. Implemented in `app/orderflow/profile.py` (the prompt's `backend/orderflow/profile.py`; this repo's backend lives in `app/orderflow/`). Real data only. API facts it depends on: docs/NUBRA_API_NOTES.md §9.

### 1. Tick-by-tick comparison (live market)
For every option (all strikes with LTP > 0, all selected expiries, CE and PE), compare each update with the PREVIOUS update for that same option:
- `traded_lots = (cum_volume_now − cum_volume_prev) / lot_size`. This is VOLUME.
- `d_oi_lots = (oi_now − oi_prev) / lot_size` (when OI has updated). NSE/BSE OI is in units; MCX OI is already in lots.
- `d_premium = ltp_now − ltp_prev`.
- `book_before` = best bid/ask, depth levels and order counts from the previous tick. `book_after` = the same for the current tick.
- Store `index_prev` and `index_now`, the index price at both ticks.

### 2. Trade classification (per option, using the option's OWN book, not index direction)
- `LTP ≥ prev best ask` → ASK TRADED (buy aggressor: a market/marketable buy order consumed resting asks).
- `LTP ≤ prev best bid` → BID TRADED (sell aggressor: a market/marketable sell order consumed resting bids).
- `prev bid < LTP < prev ask` → INSIDE-SPREAD traded. Assign it to the nearer side. At the exact mid, use the tick rule on the option's LTP. If still unknown, use index direction (index up → buy for CE / sell for PE; index down → the opposite). Last resort: split 50/50 and flag it.
- Orders consumed per side = the drop in order count at the levels the trade price crossed (when order counts exist). Depth reduction beyond `traded_lots` = CANCELLED, not traded.
- Index direction is ONLY a tie-breaker. Do NOT assume every CE trade was at the ask just because the index went up.
- Record per tick whether the trade agreed with the index move (CE ask / PE bid on an up-move, CE bid / PE ask on a down-move). Show the agreement % as a "confirmation" stat.
- This classification order also replaces the order used for the footprint, so footprint and profile always agree.

### 3. Index-side mapping (same as the spec)
- CE ASK traded, PE BID traded → BULLISH aggression (consumed resistance) → GREEN in the footprint.
- CE BID traded, PE ASK traded → BEARISH aggression (consumed support) → RED in the footprint.
- Unexecuted resting CE ask / PE bid stay RED on the right-side ladder until consumed. Once consumed, they appear GREEN on the candle at the traded price bucket.
- Unexecuted resting CE bid / PE ask stay GREEN on the ladder. Once consumed, they appear RED on the candle.
- Footprint quantity = `traded_lots × |delta|` (delta at the moment of the trade). Raw lots are kept for the tooltip. Config `orderflow.quantity_unit: lots` (default) applies the same unit to the ladder. `units` restores the earlier `qty_units × |delta|`.

### 4. OI classification (per option, per interval between OI updates)
OI does not update on every tick. Allocate each ΔOI across the trades since the previous OI update, in proportion to their traded lots:
- `opening_lots = min(max(d_oi, 0), traded_lots)`
- `closing_lots = min(max(−d_oi, 0), traded_lots)`
- `transfer_lots = traded_lots − opening_lots − closing_lots` (positions changed hands, OI stable)
- Allocate opening/closing/transfer across ASK-traded / BID-traded lots in proportion to their share of that interval's volume.
- Build-up label per option and per candle:
  - premium up + OI up = LONG BUILD-UP
  - premium down + OI up = SHORT BUILD-UP
  - premium up + OI down = SHORT COVERING
  - premium down + OI down = LONG UNWINDING
- Trades whose OI interval has not closed yet are shown as "unallocated" until the next OI update.

### 5. Bull / bear money flow ("revenue"): per tick, per strike, per expiry, then aggregated
Bulls = CE buyers + PE writers. Bears = CE writers + PE buyers. Buyers deploy PREMIUM; writers deploy MARGIN. The aggressor is the initiator, so the flow goes to the aggressor's side.
- `margin_per_lot`: from Nubra's margin API when `profile.margin_source: api` (cached per expiry/type, refreshed every 15 min). Otherwise estimated as `margin_pct × index × lot_size` and flagged "estimated". Crypto uses Binance `initialMargin × index × unit`.
- `premium_per_lot = LTP × lot_size`.

| Option, side | opening | closing | transfer |
|---|---|---|---|
| CE, ASK traded | BULLS +open × \|Δ\| × premium (new long calls) | BEARS −close × \|Δ\| × margin (writers covering) | BULLS +transfer × \|Δ\| × premium |
| CE, BID traded | BEARS +open × \|Δ\| × margin (new call writing) | BULLS −close × \|Δ\| × premium (long unwinding) | BEARS +transfer × \|Δ\| × premium |
| PE, ASK traded | BEARS +open × \|Δ\| × premium (new long puts) | BULLS −close × \|Δ\| × margin (put writers covering) | BEARS +transfer × \|Δ\| × premium |
| PE, BID traded | BULLS +open × \|Δ\| × margin (new put writing) | BEARS −close × \|Δ\| × premium (put longs unwinding) | BULLS +transfer × \|Δ\| × premium |

- Keep both versions: ₹ raw (without |Δ|) and ₹ delta-weighted (with |Δ|). The default display is delta-weighted.
- The passive counterparty's capital is a separate, secondary stat. For opening trades: the counterparty's new premium or margin. For closing trades: the counterparty's released capital. Transfers: none.
- MTM TRANSFER per tick: `oi_lots × lot_size × d_premium`. For CE, a positive value is a bull gain and bear loss. For PE, a positive value is a bear gain and bull loss. Shown as "Bull P&L / Bear P&L".

### 6. Candle profile output (per candle, per timeframe; sections CE, PE and TOTAL; filterable by expiry)
- Market price: index O/H/L/C, VWAP of the index at trade times, forward per expiry.
- Volume: total traded lots, raw and × |Δ|.
- ASK traded: lots, lots × |Δ|, orders consumed, trade count.
- BID traded: the same as ASK traded.
- INSIDE-SPREAD traded: lots, lots × |Δ|, and how it was resolved (nearer side / tick rule / index / split).
- Total executed: lots, trade count. Flagged "approx" for Nubra, which has no per-trade count, so each volume-increase event counts as one trade.
- Resting book at candle close vs open: bid lots/orders, ask lots/orders, change.
- Cancelled lots per side.
- OI: start, end, change in lots and × |Δ|, opening / closing / transfer lots, build-up label.
- Money flow: bull ₹, bear ₹, net, and bull vs bear share % (of capital deployed); capital added vs released; Bull P&L / Bear P&L.
- Delta: candle delta = bullish × |Δ| − bearish × |Δ|; cumulative delta; max-volume level (POC).
- Verdict: BUYERS PUSH / SELLERS PUSH / ABSORPTION / BALANCED.
  - ABSORPTION = aggressive volume on one side is at least `absorption_ratio` (config) times the other, but the index failed to move at least `absorption_min_move` points (config) in that direction.
  - Record which price bucket absorbed it.
- Top 5 strikes by bull flow and by bear flow, with expiry.

### 7. Performance and determinism
- Vectorise per tick across the whole chain. Per-candle accumulators are incremental; nothing is recomputed from raw ticks.
- Pricing recomputes run on a fixed grid of receive times (`recompute_ms`), not on the wall clock. The recorder stores each event's receive time, so a replay feeds the same events through the same grid and rebuilds identical footprints and profiles.
- Profiles are also written to the recorder (kind `prof`) for inspection.
