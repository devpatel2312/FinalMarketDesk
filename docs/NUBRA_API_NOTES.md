# Nubra API notes (nubra-sdk 0.5.5)

Verified on 2026-12-12 (Saturday, market closed) by reading the installed SDK source
(`.venv/Lib/site-packages/nubra_python_sdk/`) and calling the PROD API with the account in `.env`.
"Observed" means seen in a real response. Real responses are saved under
`tests/fixtures/nubra/<stamp>/` by [scripts/capture_fixtures.py](../scripts/capture_fixtures.py).
Run [scripts/probe_nubra.py](../scripts/probe_nubra.py) to re-check.

> The project pins **0.5.5**. PyPI already offers 0.5.6. Do not upgrade until
> [app/auth.py](../app/auth.py)'s TOTP hook (`_InitNubraSdk__prompt_and_verify_totp`) has been
> re-checked against the new source.

## 1. Imports and login

```python
from nubra_python_sdk.start_sdk import InitNubraSdk, NubraEnv          # login / session
from nubra_python_sdk.marketdata.market_data import MarketData          # REST market data
from nubra_python_sdk.marketdata.validation import ExchangeEnum         # NSE | BSE | MCX
from nubra_python_sdk.refdata.instruments import InstrumentData         # instrument-master helpers
from nubra_python_sdk.ticker.websocketdata import NubraDataSocket       # WebSocket feeds
```

- `InitNubraSdk(env: NubraEnv, totp_login=False, env_creds=False, insti_login=False, trading_version=V3, api_key_login=False)`.
  With `env_creds=True` it reads `PHONE_NO` and `MPIN` from `./.env`. Tokens are stored in a `shelve` file (`TOKEN_STORE`, default `auth_data.db`).
  An existing token is reused if `_verify_existing_session()` passes. Otherwise it runs OTP/TOTP → MPIN.
- **One login per process.** A class-level `FLAG` skips the whole auth + refdata load on the second `InitNubraSdk(...)`. `HEADERS`, `BEARER_TOKEN` and the refdata maps are also class-level, shared by every instance.
- **Use the app's [`NubraSession`](../app/auth.py)** (`NubraSession(app.settings.load()).login(reason)`) and nothing else:
  - It subclasses the SDK so TOTP codes come from `NUBRA_TOTP_SECRET` (the SDK alone can only `input()` a code).
  - It stores tokens in `data/<ENV>/token/`.
  - It adds HTTP timeouts. The SDK uses `requests` with no timeout.
  - It retries 3× with backoff and has a re-login cooldown.
  - The order-flow engine must share the app's session and never call `InitNubraSdk` itself.
- PROD URLs: REST `https://api.nubra.io`. WebSocket (batch) `wss://api.nubra.io/apibatch/ws`.
- REST errors (`interceptor/htttpclient.py`): a 401/440 triggers `auth_flow()` and one retry, then `UnauthorizedError`. 4xx → `BadRequestError`, 5xx → `ServerError`, network → `RetryLimitExceeded`. **There is no built-in retry or backoff for 429.**
- Harmless startup noise: "New version available" and "WARNING: Could not validate IP address (HTTP 400: User not Found)".

## 2. Units (observed)

| Quantity | Unit | Example |
|---|---|---|
| Prices: option LTP, bid/ask, index value, `cp`, `prev_close` | **paise** (÷100) | `ltp=16350` → ₹163.50 |
| Strike `sp` / `strike_price` | **paise** | `2590000` → 25900 |
| `tick_size` | paise | `5` → ₹0.05 |
| Timestamps `ts` (REST and WS), timeseries `ts` | **epoch nanoseconds, UTC** | `1796986316059313776` |
| Order-book `q`, `ltq`, option `volume`, depth quantity | **units (shares/contracts), not lots** | NIFTY lot 65: bid `qty=260` = 4 lots; `ltq=65` |
| `iv` | fraction | `0.126` = 12.6 % |
| `ltpchg`, `change` | percent | |
| `expiry` | int / str `YYYYMMDD` | `20261215` |
| `oi`, `prev_oi` | units on NSE/BSE. On MCX, OI looks like lots (CRUDEOIL `oi=7269` vs `volume=18994000`). Verify. | |

**Consequence for the spec:** because quantities are already in units, delta-weighted quantity = `qty × |delta|`. It is **not** `qty × lot_size × |delta|`: multiplying by lot size again would overcount by 65× on NIFTY. Lots, if shown, are `qty / lot_size`.

## 3. Instrument master (expiries, lot sizes, strikes)

- Loaded once at login: `GET {base}/refdata/refdata/{YYYY-MM-DD}`, plus `?exchange=BSE` and `?exchange=MCX`.
- Available as pandas DataFrames: `sdk.DF_REF_DATA` (all), `DF_REF_DATA_NSE/BSE/MCX`. Dict maps: `REF_ID_MAP*`, `SYMBOL_MAP*`, `NUBRA_MAP*`.
- Helpers: `InstrumentData(sdk).get_instruments(exchange=, asset=, derivative_type=, asset_type=, expiry=, strike_price=, option_type=)` and `get_instrument_by_ref_id(ref_id, exchange)`.
- Columns: `ref_id, strike_price, option_type, token, stock_name, series, nubra_name, lot_size, asset, expiry, exchange, derivative_type, isin, asset_type, tick_size, underlying_prev_close, freeze_qty_limit, asset_code, auction_type, zanskar_id, prev_close`.
- Observed 2026-12-12: **157,459 rows**.

| Exchange | Option rows | Optionable underlyings | `asset_type` values |
|---|---|---|---|
| NSE | 85,805 | 223 | `INDEX_FO`, `STOCK_FO`, `STOCKS` |
| BSE | 42,273 | 222 | `INDEX_FO`, `STOCK_FO`, `STOCKS` |
| MCX | 17,648 | 11 | `COM_FO`, `COM_INDEX_FO` |

- Index options:
  - NSE: NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTYNXT50.
  - BSE: SENSEX, BANKEX, SENSEX50, FOCIT.
  - MCX: MCXBULLDEX.
- MCX commodity options: COPPER, CRUDEOIL, CRUDEOILM, GOLD, GOLDM, NATGASMINI, NATURALGAS, SILVER, SILVERM, ZINC.
- Stock options appear on both NSE and BSE. The order-flow app should default stocks to NSE.
- Select options with `derivative_type == "OPT"` and `option_type in {"CE","PE"}`.
  - Expiries: the distinct `expiry` values per `asset`.
  - Lot: `lot_size`.
  - Strike step: the smallest positive diff of sorted `strike_price` per expiry. NIFTY shows 5000 paise = 50 pts, but steps can differ between near and far strikes, so compute per expiry.
- `nubra_name` pattern: `OPT_NIFTY_20261215_CE_3110000`. `stock_name` is the exchange trading symbol (`NIFTY26D1531100CE`). The **timeseries API wants `stock_name`**: `nubra_name` returns "symbol not found".
- "Monthly" expiry = the last `expiry` of the calendar month for that asset. Observed monthly-only: BANKNIFTY, RELIANCE. Weekly: NIFTY (Tue) and SENSEX (Thu). Derive this from the data, never assume it.

## 4. REST market data (`MarketData(sdk)`)

| Method | HTTP | Response (aliases as on the wire) |
|---|---|---|
| `current_price(instrument, exchange=None)` | `GET optionchains/{X}/price[?exchange=BSE\|MCX]` | `price, prev_close` (paise), `change` (%), `indicative_close_price`. **MCX: HTTP 400 "Invalid asset name"**. Use the chain's `cp` instead. |
| `option_chain(instrument, expiry="YYYYMMDD", exchange=None)` | `GET optionchains/{X}?expiry=` (BSE/MCX add `exchange=`) | `chain.{asset, expiry, atm, cp, all_expiries, ce[], pe[], underlying_instrument}`. No expiry = nearest. Each option: `ref_id, ts, sp, ls, ltp, ltpchg, iv, delta, gamma, theta, vega, oi, prev_oi, volume`. **No bid/ask.** |
| `quote(ref_id, levels)` | `GET orderbooks/{ref_id}?levels=N` | `orderBook.{ref_id, ts, bid[], ask[], ltp, ltq, volume}`. Level = `{p, q, o}` = price (paise), qty (units), **order count**. 20 levels observed on all 5 tested underlyings. |
| `historical_data(req)` | `POST charts/timeseries {"query":[...]}` | see §6 |
| `multistrike_data(req, query_time)` | `POST charts/multistrike` | per-strike snapshot fields (`close, iv, oi, delta, ...`) at a time. Strikes ×100. |

- The chain is per expiry: one request per (asset, expiry).
- `volume` is the **cumulative day volume** (units). It is the same number in the chain and in the order book.
- **Greeks are included** (`iv`, `delta`, …). They are useful as a sanity check against our own Black-76, but the spec computes its own.
- Observed: in the default expiry, LTP>0 on 248–358 options per chain (SENSEX, BANKNIFTY), out of 500–520 listed.

## 5. WebSocket (`NubraDataSocket`)

```python
sock = NubraDataSocket(client=sdk, on_index_data=..., on_orderbook_data=..., on_option_data=...,
                       on_greeks_data=..., on_ohlcv_data=..., on_error=..., on_close=..., on_connect=...,
                       reconnect=True, persist_subscriptions=True)
sock.connect()                                    # starts its own thread + asyncio loop
sock.subscribe(["NIFTY"], data_type="index", exchange="NSE")              # index / stock ~1 s snapshots
sock.subscribe(["NIFTY:20261215"], data_type="option", exchange="NSE")    # option-chain stream ASSET:YYYYMMDD
sock.change_orderbook_depth(20)                   # per CONNECTION, max 20
sock.subscribe(["1885099", ...], data_type="orderbook")                   # depth by ref_id
sock.subscribe([...ref_ids], data_type="greeks")
sock.subscribe(["NIFTY"], data_type="ohlcv", interval="1m", exchange="NSE")  # index_bucket candles
sock.change_interval("orderbook", SubscribeIntervalEnum...)  # server push interval
```

- **Callbacks run on the SDK's thread.** Hop to the app's loop with `loop.call_soon_threadsafe`, as [app/feeds/nubra.py](../app/feeds/nubra.py) does.
- Messages are protobuf (`protos/nubrafrontend_pb2.py`). Decoded types (`ticker/validation.py`, msgspec structs):
  - **Orderbook** `OrderBookWrapper{ref_id, timestamp(ns), last_traded_price, last_traded_quantity, volume, bids[], asks[]}`, with `Orders{price, quantity, num_orders}`. This has **order count per level** and **cumulative volume**, both of which the spec needs.
  - **Option chain** `OptionChainWrapper{asset, expiry, exchange, at_the_money_strike, current_price, ce[], pe[]}`. `OptionData` has `ltp, iv, greeks, oi, prev_oi, volume, price_pcp` and **no bid/ask**. The SDK merges deltas into a cached chain and calls back with the whole chain every time.
  - **Index** `IndexDataWrapper{indexname, exchange, timestamp, index_value, high/low, volume, prev_close, …}`.
  - **OHLCV** `OhlcvDataWrapper{…, interval, open/high/low/close, bucket_volume, cumulative_volume, bucket_timestamp}`.
- Reconnect: the SDK uses exponential backoff 1→30 s, **max 20 attempts, then it gives up**, so the app must watch for that and recreate the socket. It pings every 20 s. `persist_subscriptions=True` replays subscriptions on reconnect. On the text frame `"Invalid Token"` it re-runs `auth_flow()`.
- Limits, from the existing app's README (operational experience, not in SDK source):
  - **depth max 20 levels**;
  - **10,000 depth (orderbook) instruments per login session** (scope per session vs per socket still to confirm);
  - subscriptions are effectively fixed per session (the app changes them by overlap reconnect);
  - subscribe in batches of ≤500 ref_ids;
  - index/stock streams are ~1 s snapshots, options/futures are per update.
- **Market closed (observed Saturday):** the socket connects, but **no messages at all** arrive for index, option-chain or orderbook subscriptions in 20 s. The closed-market snapshot must come from REST.

## 6. Historical data (`POST charts/timeseries`)

```json
{"query":[{"exchange":"NSE","type":"INDEX|STOCK|OPT|FUT|CHAIN","values":["NIFTY"],
           "fields":["open","high","low","close","cumulative_volume"],
           "startDate":"2026-12-08T00:00:00.000Z","endDate":"2026-12-12T00:00:00.000Z",
           "interval":"1m","intraDay":false,"realTime":false}]}
```

- Response: `result[0].values[0][<symbol>][<field>] = [{"ts": ns, "v": int}]`. Prices are in paise.
- Intervals: `1s, 1m, …, 1h, 1d, 1w, 1mth, 1y` (SDK docstring). **Intervals under 1 minute require start and end on the same date** (HTTP 400 otherwise).
- Observed: NIFTY 1m over 5 days = 1,642 bars; RELIANCE (`type=STOCK`) works. MCX underlyings: no INDEX/STOCK series. Commodity candles come from `type=FUT` (to verify) or the chain `cp`.
- **Options (`type=OPT`, value = `stock_name`) return historical top of book:**
  - `l1bid`, `l1ask` (prices, paise), `iv_bid`, `iv_ask`, `iv_mid`, `delta`, `close`, `tick_volume`, `cumulative_volume`, `cumulative_oi`.
  - Observed at **1m (5 days back) and 1s (one date)**: NIFTY 25900 CE, 10 min @1s = 600 closes, 544 L1 points, 601 tick_volume points.
  - **No L1 quantities and no deeper levels.** The first `tick_volume` point of a window holds everything before the window start, so drop it.
- Limit: **60 requests/minute** (existing app's backfill limiter). The SDK does not enforce this.

## 7. Last-session snapshot (market closed)

Observed Saturday 2026-12-12 01:54 IST:
- `optionchains`, `orderbooks` and `price` all return the **last session's final state**. Order-book `ts` ≈ 15:44:59 IST (NSE/BSE) or 23:54:59 IST (MCX) on 2026-12-11. Chain `ts` is a little later (post-close greeks refresh).
- **Rule:** `MARKET_CLOSED` when no order-book `ts` is from today (IST) **and** the time is outside the exchange session (NSE/BSE 09:15–15:30, MCX 09:00–23:30/23:55), using `config/holidays.json`. The badge shows the newest order-book `ts`.
- Getting the snapshot needs REST `quote()` per option. At ~4 req/s that's about 1–2 min for ~400 options per expiry, so cache it to disk after the first load. See gap G2.

## 8. What the spec needs that Nubra does not provide (and workarounds)

| # | Gap | Workaround |
|---|---|---|
| G1 | **The option-chain feed has no bid/ask** (REST and WS). The spec wanted it for "top-of-book on all strikes". | Subscribe the **orderbook** stream for every LTP>0 option in the selected expiries. NIFTY with 3 expiries ≈ 1,000–1,500 ref_ids, well within the 10,000/session limit even with several charts. Depth is per connection, so put chart strikes on a 20-level connection. Use the option-chain stream only for LTP/OI/volume/greeks of strikes outside that set. |
| G2 | No WS data when the market is closed, and REST has no per-request batch for depth. | Build the snapshot from REST `quote(ref_id, 20)` for chart strikes, throttled (~4/s) with backoff on 429 (the SDK has none). Cache per (asset, session date) in `data/<ENV>/orderflow/snapshots/`, so a restart on a closed market is instant. |
| G3 | **No explicit trade feed / aggressor side.** | Executed qty = rise in `volume` between order-book updates. Aggressor = quote rule against the previous book, per spec. `ltq` and `ltp` per update help with single trades. Several trades between updates are merged into one: flag them as "batched". |
| G4 | Quantities are in units, not lots. | Delta-weighted qty = `qty × |delta|`. Spec formula to be corrected in Prompt 2. |
| G5 | MCX `current_price` returns 400, and there are no MCX index/stock candles. | Underlying = chain `cp` / nearest future. Candles from `type=FUT` (verify in Prompt 3). |
| G6 | Historical bid/ask: **top-of-book prices exist (1s/1m), quantities do not.** | Ladder: live-captured only, as in the spec. Footprint: an *optional approximate backfill* is possible: 1s `tick_volume` classified against the previous second's `l1bid`/`l1ask`. Rate cost: 1 request per option per day at 60/min, so ATM±10 strikes × 3 expiries ≈ 60 requests ≈ 1 min per underlying-day. **Needs your decision** (it would show "approx." footprints on past candles). |
| G7 | The SDK gives up after 20 failed reconnects, and REST has no timeouts. | The app's watchdog recreates silent sockets (15 s stall). `install_http_timeout()` adds timeouts (already in `app/auth.py`). |
| G8 | Only one login per process, and the subscription set is fixed per connection. | The order-flow engine runs inside the app and shares `NubraSession`. When the user opens a new symbol, add a new socket for it (re-centring = new socket + overlap switch), rather than mutating existing sockets. |

## 9. Facts for the candle profile (checked 2026-12-12, Prompt 9)

| Question | Finding | Source |
|---|---|---|
| OI field | `oi` (and `prev_oi`, previous session close) on every option-chain entry, REST and WS. The `greeks` WS stream carries it too. **The orderbook stream has no OI.** | SDK `OptionData`, `ticker/validation.OptionData`; fixtures |
| OI units | **NSE/BSE: units** (BANKNIFTY 760/760, SENSEX 511/511, RELIANCE 208/208 values are multiples of the lot size; NIFTY 1,442/1,484. The 42 exceptions are positions from the older 75-unit lot, which also points to units). **MCX: lots** (CRUDEOIL 1/206 multiples of 100). | `tests/fixtures/nubra/*/chain_*` |
| OI update frequency | Not observable on a closed market (the WS is silent). OI arrives only as option-chain / greeks updates, **not with every book tick**. The engine therefore allocates each ΔOI across the trades since the previous OI change. Measure the real cadence on the first live session. | `ticker/websocketdata.py` (chain stream merges deltas) |
| Cumulative volume | `volume` = cumulative day volume in **units** on both the orderbook stream and the chain (every NIFTY/BANKNIFTY/SENSEX/RELIANCE/CRUDEOIL value is a multiple of the lot size). There is **no per-trade count**: a "trade" is one volume increase between two updates. | fixtures; `OrderBookWrapper.volume` |
| Order counts in depth | Yes: `o` / `num_orders` per level, 20 levels. | `OrderLevel`, fixtures |
| Margin / SPAN API | **Exists:** `NubraTrader(sdk).get_margin(request)` → `POST sentinel/orders/funds_required`. Request: `GetFundsRequiredRequest{orders: [IntentOrderStruct{refId, qty, side, deliveryType, priceType, ...}], requestType}`. Response: `FundsRequiredResp.marginInfo.totalMargin` (SPAN + exposure; paise assumed like every other Nubra price), plus `willDefaultBePlacedAsAmo` and `tradingSlot`. The docstring example is outdated, and the valid `requestType` values are not documented in the SDK. It is an **order-pre-check endpoint on the user's trading account**, so the engine calls it only when `profile.margin_source: api` is set (default `estimate` until it is verified with the account owner). | `trading/trading_data.py:267`, `trading/validation.py:207-410` |
| Binance margin | `exchangeInfo.optionSymbols[].initialMargin` / `minInitialMargin` (fraction of the index) for writers. Used for crypto margin per lot. | `tests/fixtures/binance/*/exchangeInfo` |
| Binance OI | `<pair>@optionOpenInterest@<YYMMDD>` every 60 s per expiry (`o` = contracts). | BINANCE_API_NOTES §4 |
