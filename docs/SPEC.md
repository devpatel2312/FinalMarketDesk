# Options Order-Flow Chart — Master Spec

This is the reference spec for the project. Every build step reads this file first.

## GOAL
A live tool for NIFTY, BANKNIFTY and SENSEX. It takes the option order book (bid/ask price and quantity) of every strike that has an LTP in the option chain, across the selected expiries, and converts it into:
  (a) an index-equivalent price level, using Black-Scholes / Black-76, and
  (b) delta-weighted quantity = quantity × lot size × |delta|.

It then draws this on the index's candle chart as:
  1. a LIVE LIQUIDITY LADDER (resting bid/ask quantity per price level), placed between the current candle and the price axis, and
  2. a FOOTPRINT on each candle (executed buy-aggressor vs sell-aggressor delta-weighted volume per price level), like a Bid x Ask footprint chart.

## DATA SOURCE
Nubra Python SDK (`pip install nubra-sdk`). It has a REST option chain (with Greeks, OI, prices), quotes with depth levels, and WebSocket feeds: ticker, market depth, option chain. NEVER guess method names, field names or limits. Inspect the installed SDK source and docs and write down what you find before you use anything. Credentials go only in a `.env` file, which must be in `.gitignore`.

NUBRA HAS NO HISTORICAL BID/ASK. So:
- Ladder and footprint exist only for candles where we captured live data ourselves.
- Every snapshot and trade we capture must be recorded to local storage so it can be replayed later.
- Candles with no captured data show as plain candles with a subtle "no order-flow data" marker.

## UNDERLYINGS AND EXPIRIES
- Indices: NIFTY, BANKNIFTY (NSE), SENSEX (BSE). Each one gets its own chart/tab. Only that index's options are drawn on its chart.
- Lot sizes, strike steps and expiry dates come from the instrument master/API. Never hardcode them.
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
Include every CE and PE strike, in every selected expiry, whose LTP is available (non-null, > 0) in the option chain. Use the option-chain feed for top-of-book on all of them. Use the full market-depth feed (all available levels) for as many strikes nearest ATM as the subscription limit allows, and re-centre as spot moves. Respect Nubra's rate and subscription limits: batch, throttle, back off.

## PRICING ENGINE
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
- **Delta-weighted quantity** = `qty × lot_size × |delta|`. Also keep raw qty and order count (if the feed gives order count per level) for tooltips.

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
- Executed qty per option = increase in its cumulative traded volume between updates. Never count depth shrinkage alone as a trade, because orders get cancelled and spoofed.
- Aggressor side: quote rule against the book just BEFORE the trade (LTP ≥ prev best ask → buy, LTP ≤ prev best bid → sell). Inside the spread: closer side. Exactly at mid: tick rule. Still unknown: split 50/50 and flag it.
- Footprint price: config `footprint_price_source`: `"index_at_trade"` (default: index/futures price at the trade moment, so the footprint lines up with candle high/low) or `"implied"` (S* of the trade price).
- Also track, per price bucket per candle: number of ask-side and bid-side orders consumed (from order-count changes, when depth provides order counts) and cancelled quantity (depth reduction without volume), shown in the tooltip.
- Imbalance highlight: mark a footprint cell when one side is ≥ 3× the other (configurable), like a stacked-imbalance highlight.

## PRICE BUCKETS
Configurable bucket size per index: NIFTY 5, BANKNIFTY 10, SENSEX 10 points. Ladder and footprint both aggregate into buckets.

## RECORDING AND REPLAY
- Record every raw feed message (timestamped, IST) plus computed snapshots to local storage: SQLite with WAL, or Parquet partitioned by date/index. Use a writer queue so recording never blocks the live path.
- Replay mode: pick a date, stream the recorded data through the SAME pipeline at 1x/5x/20x/max speed. The UI gets a replay bar.
- Candles: fetch historical OHLC from Nubra for the chart background (1m/3m/5m/15m timeframes). Order-flow overlays only where recorded data exists.

## NO MOCK DATA
Use real Nubra data only.

When the market is closed (weekends, holidays, after hours), Nubra still serves the last tick of the last trading session. In that case the app must start normally from Nubra: load that last option chain, depth and quotes, run the full pricing and ladder pipeline on it, and render a static ladder on the last candle. Show a "Market closed – last session snapshot (date/time)" badge. Live trade detection simply sits idle until ticks start changing. Switch sources with `--source=nubra|replay`. Test fixtures must be REAL Nubra responses saved to `tests/fixtures/` by a capture script, never generated data.

## ARCHITECTURE
- `backend/` (Python 3.11+, asyncio): adapters (nubra, replay) → normalizer → instruments & expiry selector → pricing engine (numpy-vectorised, whole chain per tick) → orderflow engine → recorder → FastAPI + WebSocket server.
- Push to the UI with diffs only (changed buckets), throttled to ≤ 10 updates/sec per index. Full snapshot on connect.
- `frontend/` (Vite + TypeScript): TradingView Lightweight Charts for candles. Custom canvas layer (series primitives / plugins) for the footprint and ladder. requestAnimationFrame rendering. No React re-render per tick.
- `config/settings.yaml` (weights, buckets, colours, limits, r, max_expiries, modes) and `config/events.yaml`.

## UI REQUIREMENTS (smooth and responsive)
- Tabs: NIFTY | BANKNIFTY | SENSEX. Timeframe buttons. Toggles: Implied/Strike mapping, Ladder on/off, Footprint on/off, Expiry chips (with scores, pin/unpin), Per-expiry filter, Live/Replay.
- **LIQUIDITY LADDER:** a vertical band between the last candle and the price scale. Each price bucket shows a horizontal bar. Red bar = resistance delta-qty, green bar = support delta-qty. Bar length is proportional to the max on screen. The number is shown inside the bar. Levels that change flash briefly. Consumed levels fade out. Tooltip: breakdown by expiry/strike/CE-PE, raw qty, order count.
- **FOOTPRINT:** on zoom-in, each candle becomes a two-column cell grid (red sell | green buy), with imbalance highlights and candle delta and volume under the candle. On zoom-out, fall back to normal candles with a small delta bar. Readable font scaling. Text is hidden when cells are too small.
- **Top bar:** index LTP, forward per expiry, total resting support vs resistance delta-qty, net aggressor delta for the session, feed status, latency.
- 60 fps pan/zoom with ~1,000 candles. No layout shift. Dark theme by default, light theme toggle.

## QUALITY
Typed code, docstrings, logging. pytest unit tests for pricing (Black-76 vs known values, IV round-trip, implied-price geometry), aggressor classification, expiry scoring, bucket aggregation. A README with setup, `.env` template and run commands for live/replay (and the market-closed snapshot behaviour).
