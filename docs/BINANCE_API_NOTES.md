# Binance European Options API notes

Verified 2026-12-12 against the live public API (no API key needed for market data) and the official docs.

Sources:
- https://developers.binance.com/docs/derivatives/options-trading/websocket-market-streams
- https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-options/api/ws-streams/public
- https://developers.binance.com/docs/derivatives/options-trading/general-info
- https://developers.binance.com/docs/derivatives/options-trading/change-log

Real responses are in `tests/fixtures/binance/<stamp>/`. Re-check with [scripts/probe_binance.py](../scripts/probe_binance.py).

## 1. Endpoints

| Use | URL |
|---|---|
| REST | `https://eapi.binance.com/eapi/v1/...` |
| WS: depth, bookTicker, trades, 24h ticker | `wss://fstream.binance.com/public/stream?streams=a/b/c` (raw: `/public/ws/<stream>`) |
| WS: mark price + greeks, index, klines, OI, new symbols | `wss://fstream.binance.com/market/stream?streams=...` |
| ~~old options WS~~ | `wss://nbstream.binance.com/eoptions/...` → **HTTP 404** (observed again 2026-12-12). [app/feeds/binance.py](../app/feeds/binance.py) still uses it and falls back to REST polling. |
| Spot candles for the chart | `https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1m` |

## 2. Instruments (`GET /eapi/v1/exchangeInfo`)

- Keys: `timezone, serverTime, optionContracts, optionAssets, optionSymbols, rateLimits`.
- **Underlyings (observed):** BTCUSDT, ETHUSDT, BNBUSDT, SOLUSDT, XRPUSDT, DOGEUSDT, XAUUSDT, XAGUSDT. That's 1,868 symbols. BTC: 11 expiries, ETH: 11 expiries, 598 symbols. XAU/XAG are gold/silver (`nakedSell: false`), and the order-flow chart can include them like crypto.
- Symbol row:
  - `symbol` is `BTC-261225-85000-C` (base-YYMMDD-strike-C|P).
  - Other fields: `side` CALL/PUT, `strikePrice`, `underlying`, `expiryDate` (epoch ms, **08:00 UTC**), `unit` (contract multiplier: **1 for every symbol observed**), `minQty`, `priceScale`, `quantityScale`, `filters` (`PRICE_FILTER.tickSize`, `LOT_SIZE.stepSize`), `status`.
- Lot size for delta-weighting = `unit` (1). Quantities are in contracts = units of the underlying, and can be fractional (0.01 step).
- Expiries: daily (next 3 days), weekly Fridays, monthly last Friday, quarterly. "Monthly" = the last Friday of the month.

## 3. REST market data

| Endpoint | Returns (observed) | Weight (observed header delta*) |
|---|---|---|
| `GET /eapi/v1/depth?symbol=&limit=` (10–1000) | `{bids:[[p,q]], asks:[[p,q]], T, lastUpdateId}`. **No order count per level.** | ~5 |
| `GET /eapi/v1/trades?symbol=&limit=` | `[{id, tradeId, symbol, price, qty, quoteQty, side, time}]`. **`side`: 1 = taker buy, -1 = taker sell.** | ~5 |
| `GET /eapi/v1/index?underlying=BTCUSDT` | `{indexPrice, time}` | 1 |
| `GET /eapi/v1/mark[?symbol=]` | `markPrice, bidIV, askIV, markIV, delta, theta, gamma, vega, highPriceLimit, lowPriceLimit, riskFreeInterest` | ~5 (one symbol) |
| `GET /eapi/v1/ticker[?symbol=]` | `lastPrice, lastQty, volume, amount, bidPrice, askPrice, tradeCount, strikePrice, exercisePrice (=index)` | ~1 |
| `GET /eapi/v1/klines?symbol=&interval=` | option klines | ~1 |
| `GET /eapi/v1/openInterest?underlyingAsset=BTC&expiration=YYMMDD` | `[{symbol, sumOpenInterest, sumOpenInterestUsd, timestamp}]` | small |
| `GET /eapi/v1/historicalTrades` | **HTTP 404**, not available | |

\*Weights are not published on the reachable doc pages. These are increments of `x-mbx-used-weight-1m` between calls. That counter is per IP, so it is shared with the recorder.

- **Rate limit: `REQUEST_WEIGHT` 400 / minute per IP** (from `exchangeInfo.rateLimits`; a generic docs page says 2400, but the live value is 400).
  - The counter was already at ~180 before the first probe call, because the recorder polls `/eapi/v1/mark` and `/ticker` on the same IP.
  - **REST polling of depth for many symbols is impossible:** 400/5 = 80 depth calls/min in total. Use WebSockets.
  - On 429 back off with `Retry-After`. On 418 (IP ban) stop.

## 4. WebSocket streams (observed working)

| Stream | Path | Payload |
|---|---|---|
| `<underlying>@optionTrade`, e.g. `btcusdt@optionTrade` (**all trades of the underlying**) | public | `{e:"trade", E, T, s, t, p, q, X:"MARKET"\|"BLOCK", S:"BUY"\|"SELL", m}`. `S` = taker direction, `m` = buyer is maker. Seen consistent: `S=SELL, m=true`; `S=BUY, m=false`. 50 ms. |
| `<symbol>@depth{5\|10\|20}@{100ms\|500ms}`, e.g. `btc-261212-46500-c@depth20@100ms` | public | `{e:"depthUpdate", E, T, s, U, u, pu, b:[[p,q]], a:[[p,q]]}`. Partial book = full top-N snapshot each push. **Lowercase symbol.** |
| `<symbol>@depth@{100ms\|500ms}` | public | diff depth (U/u/pu sequence). Needs a REST snapshot to sync. |
| `<symbol>@bookTicker` | public | `{b, B, a, A}`. Sent only on change (silent for illiquid symbols). |
| `<underlying>@optionMarkPrice`, e.g. `btcusdt@optionMarkPrice` | market | 1 s. Array over **every symbol of the underlying**: `s, mp (mark), i (index), bo/ao (best bid/ask price), bq/aq (best bid/ask qty), b/a (bid/ask IV), vo (mark IV), rf (risk-free), d, t, g, v (greeks), hl/ll (price limits)`. |
| `!index@arr` | market | 1 s. `[{s:"BTCUSDT", p}]` for all underlyings. |
| `<underlying>@optionOpenInterest@<YYMMDD>` | market | 60 s. `[{s, o (contracts), h (USDT)}]` |
| `<symbol>@kline_<i>` | market | option klines |
| `!optionSymbol` | market | new listings |

- Ping: the server pings every 3 min and disconnects with no pong within 10 min (`websockets` answers automatically).
- Per-connection limits (max streams, client msgs/s, 24 h lifetime) are **not stated** on the options pages. Assume the usual Binance values: ≤ 200 streams per connection, ≤ 10 incoming msgs/s, and reconnect before 24 h. Shard connections accordingly.

## 5. Mapping to the spec

| Spec need | Binance source |
|---|---|
| Top of book for **all** strikes | `@optionMarkPrice` (`bo/bq/ao/aq`, 1 s) on 1 connection per underlying |
| Full depth near ATM | `<symbol>@depth20@100ms` for the N nearest strikes in the selected expiries, re-centred by reconnecting a shard |
| Trades + aggressor | `<underlying>@optionTrade` (`S` from the exchange). The quote rule is not needed. |
| Underlying | `!index@arr` (the settlement index). Spot klines for candles. |
| Volume / OI for expiry scoring | REST `/eapi/v1/ticker` (all symbols, 24 h `volume`) every 15 min. `@optionOpenInterest` per expiry. |
| Pricing | BSM on the index with `r` from config. Binance's own `rf` / `riskFreeInterest` per symbol is available for comparison. Prices are in USDT per 1 unit. T to `expiryDate` (08:00 UTC). |
| Order count per level | **Not provided.** "Consumed orders" stays empty for crypto, and the tooltip shows "n/a". |
| Cancelled vs consumed | Depth shrink at a level without a matching `@optionTrade` at that price → cancelled. |
| Market closed | Never closed (24/7). Stale detection only. |
