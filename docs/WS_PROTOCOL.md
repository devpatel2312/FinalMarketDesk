# Order-Flow Chart: API and WebSocket protocol

Served by the Market Desk app under `/api/orderflow`. It can also run standalone:
`python -m app.orderflow --source nubra|binance|all|replay [--market india|crypto] [--date YYYY-MM-DD] [--speed N] --serve --port 8010`.

All JSON. WebSocket frames are **binary JSON** (UTF-8 orjson bytes, the same as the app's `/live` socket).

Conventions:
- Times are epoch **milliseconds** UTC.
- Prices are index points (INR) or USDT.
- `dq` = delta-weighted quantity, in underlying units: `qty × |delta|`.
- Symbols are upper-case underlying names (`NIFTY`, `RELIANCE`, `CRUDEOIL`, `BTC`). Each symbol belongs to exactly one market, so the server finds the market from the symbol.
- `mode=live` (default) or `mode=replay` selects the live pipeline or the running replay.

## REST

| Method & path | Returns |
|---|---|
| `GET /config` | UI settings: `ui` (colours, theme, thresholds), `timeframes`, `buckets`, `mapping_mode`, `footprint_price_source`, `imbalance_ratio`, `favourites`, `max_expiries`, `historical_approx` |
| `GET /indices` | `{favourites, markets: {india\|crypto\|replay: {mode, state, error, segments: {INDEX: [...], STOCK: [...], COMMODITY: [...], CRYPTO: [...], METAL: [...]}}}}`. `state` is starting, ready, disabled (e.g. `USE_MOCK=1`) or error. |
| `GET /status` | Per market: source state, connection, subscriptions, open charts, clients, `msg_rate`, `latency_ms`, recorder counters, replay position |
| `GET /expiries/{symbol}` | The expiry selection. Opens the chart if it isn't open yet. `{underlying, selected: [YYYY-MM-DD], nearest, monthly, computed_at_ms, scores: [{expiry, score, vol_share, oi_share, doi_share, event_bonus, events, reasons, selected, pinned, excluded}]}` |
| `POST /expiries/{symbol}/pin` `{"expiry": "YYYY-MM-DD"}` | Forces the expiry in, recomputes and returns the new selection |
| `POST /expiries/{symbol}/unpin` `{"expiry": ...}` | Removes a pin. If the expiry wasn't pinned, excludes it, even if it is the nearest or monthly expiry. |
| `POST /expiries/{symbol}/reset` | Clears pins and exclusions |
| `GET /candles/{symbol}?tf=1m&from=&to=&cells=false&approx=false&expiries=a,b` | Chart candles: venue history merged with the footprint. Default range: the last 3 days. See [Candles](#candles). |
| `GET /profile/{symbol}?tf=1m&from=&to=&expiries=a,b` | Candle profiles (docs/SPEC.md "CANDLE PROFILE"), oldest first, each with the session-cumulative `cum_delta`. `{symbol, tf, unit, profiles: [profile]}` (see "profile" below). |
| `GET /breakdown/{symbol}?price=<bucket>&expiries=a,b&limit=50` | Tooltip rows for one ladder bucket: `{expiry, strike, type CE/PE, book bid/ask, side RESISTANCE/SUPPORT, price, qty, lots, orders, dq, implied, delta, iv}`, largest `dq` first |
| `POST /mapping/{symbol}` `{"mode": "implied"\|"strike"}` | Switches the mapping mode for that chart. Every client gets a fresh snapshot. |
| `POST /approx/{symbol}?date=YYYY-MM-DD` | Queues the approximate historical footprint for one day (India only). Returns `{state, done, total, error}`. |
| `GET /approx/{symbol}?date=` | Job progress |
| `GET /replay/dates` | `{india: [YYYY-MM-DD], crypto: [...]}`: recorded days |
| `POST /replay/start` `{"market", "date", "speed"}` | Starts a replay (replaces any running replay). `speed` 1/5/20/…, `0` = max. |
| `POST /replay/control` `{"op": "pause"\|"resume"\|"speed"\|"seek", "speed"?, "to_ms"?}` | Controls the replay. Returns `replay_info`. |
| `POST /replay/stop` | Stops the replay |

### Candles
`{symbol, tf, candles: [...], approx_jobs: {date: state}}`.

Each candle is `{t, o, h, l, c, v, status, volume?, delta?, poc?, cells?}`:
- `status` is `captured` (we recorded the order flow), `approx` (backfilled from Nubra's 1-second history) or `no_orderflow` (draw a plain candle with the subtle marker).
- `cells` is included only with `cells=true`. It's the same object as the footprint cells below.
- `approx=true` queues backfill jobs for past India days with no captured data (within `historical_approx.max_days_back`).

## WebSocket `/api/orderflow/stream/{symbol}?mode=live&tf=1m`

At most **one message per 100 ms tick per client** (≤ 10/s). Status messages come once a second. If a client falls behind (more than 64 queued messages), the oldest message is dropped and the next message is a full snapshot.

### Server → client

```jsonc
// on connect, after tf/expiry/mapping changes, after a replay seek, after a resync
{"type": "snapshot", "symbol": "NIFTY", "market": "india", "mode": "live",
 "state": "LIVE" | "MARKET_CLOSED" | "STALE" | "REPLAY",
 "snapshot_ts": 1796984099999,          // MARKET_CLOSED: time of the last-session data (badge); REPLAY: position
 "t": 1797000000000, "tf": "1m", "bucket": 5.0,
 "filter": null | ["2026-12-15"],       // per-expiry filter of THIS client
 "selection": {...},                    // same shape as GET /expiries
 "ladder": [[price, res_dq, sup_dq, res_qty, sup_qty, res_orders, sup_orders], ...],   // ascending price
 "stats": {...},                        // see "stats"
 "footprint": [candle, ...],            // last 300 footprint candles of tf
 "status": {...}}

// changes since the last message to this client
{"type": "diff", "t": 1797000000100,            // + "profile": [profile, ...] when candle profiles changed,
                                                //   + "profile_now": {...} when the resting book / OI changed
 "ladder": {"u": [[price, res_dq, sup_dq, res_qty, sup_qty, res_orders, sup_orders], ...],   // changed/new buckets
            "d": [price, ...]},                                                              // removed buckets
 "fp": [candle, ...],                   // footprint candles of tf that changed (usually the current one)
 "stats": {...}}                        // only when changed; every key is optional except type/t

{"type": "status", "state": "LIVE", "snapshot_ts": null, "connected": true, "feed_last_ms": 1797000000050,
 "latency_ms": 42.0, "msg_rate": 61.1, "subscriptions": 756, "errors": [], "mode": "live",
 "replay": {"date", "market", "speed", "paused", "position_ms", "first_ms", "last_ms", "done", "emitted"}}   // replay only
{"type": "status", "state": "REPLAY_DONE" | "REPLAY_STOPPED", ...}
{"type": "selection", "selection": {...}}   // the 15-minute recompute or a pin changed the selected expiries
{"type": "pong", "t": <client t>, "server_t": 1797000000000}
{"type": "error", "error": "..."}            // then the socket closes with code 4404 (unknown symbol / no replay)
```

**candle**
```jsonc
{"t": 1797000000000, "tf": "1m", "status": "captured" | "approx",
 "o": 25921.8, "h": 25930.1, "l": 25915.2, "c": 25925.0,     // underlying OHLC from captured ticks
 "volume": 1234.5, "delta": -210.3, "poc": 25920.0,         // dq totals; POC = bucket with the most dq
 "cells": {"25920.0": {"bear": 600.1, "bull": 389.8,        // dq: left column RED (bearish) | right GREEN (bullish)
                       "bear_qty": 1300, "bull_qty": 845,   // raw units
                       "trades": 14, "unknown": 0.0,        // dq that came from 50/50 splits (flag)
                       "ask_orders": 3.0, "bid_orders": 1.0, // orders consumed on the option ask / bid side (Nubra)
                       "cancel_qty": 650, "cancel_dq": 210.2,
                       "imb": "bull" | "bear" | null,       // one side >= imbalance_ratio x the other
                       "ce": {"bull": 210.0, "bear": 80.2}, "pe": {"bull": 179.8, "bear": 519.9},   // CE vs PE split
                       "top": [["2026-12-15 25900 CE", 120.4], ...]}}}  // top 5 contributing options (lots x |delta|)
```

**Expiry filter.** A client's filter (`{"op": "expiries"}`) applies to the ladder, the footprint cells (`fp`, snapshot
`footprint`) and the profiles alike. A footprint candle whose per-expiry cells are unknown (approx caches written
before v2) is sent unfiltered with `"expiry_filter": "unavailable"`.

**profile_now** (snapshot and diffs): the resting book and OI right now, per section. When the market is closed
this is the last-session snapshot. All zeros (never missing) before any book/OI arrives.
```jsonc
{"CE" | "PE" | "TOTAL": {"bid_lots", "bid_orders", "ask_lots", "ask_orders", "oi_lots"}}
```

**profile** (snapshot `profile`: the last 30 candles of `tf`; diff `profile`: candles whose profile changed, in the client's `tf` and expiry filter). Quantities are in lots. "×|Δ|" values are lots × |delta| at trade time. Money is in Rs / USDT and delta-weighted unless the field name ends in `_raw`.
```jsonc
{"t": 1797000000000, "tf": "1m", "underlying": "NIFTY",
 "price": {"o": 25921.8, "h": 25930.1, "l": 25915.2, "c": 25925.0, "vwap": 25922.4, "forwards": {"2026-12-15": 25948.8}},
 "CE" | "PE" | "TOTAL": {
   "volume": {"lots", "dq", "trades"},
   "ask": {"lots", "dq", "orders", "trades"}, "bid": {"lots", "dq", "orders", "trades"},      // ASK / BID traded
   "inside": {"lots", "dq", "resolved": {"near", "tick", "index", "split"}},                  // lots by resolution
   "aggression": {"bull_dq", "bear_dq", "delta"}, "confirmation": {"agree", "total", "pct"},
   "book": {"open": [bid_lots, bid_orders, ask_lots, ask_orders], "close": [...], "change": [...]},
   "cancelled": {"ask_lots", "bid_lots"},
   "oi": {"start", "end", "change_lots", "change_dq", "opening", "closing", "transfer", "unallocated", "buildup", "buildup_counts"},
   "money": {"bull", "bear", "net", "bull_raw", "bear_raw", "bull_share_pct", "added", "released",
             "bull_added", "bull_released", "bear_added", "bear_released", "passive_bull", "passive_bear", "margin_estimated_lots"},
   "pnl": {"bull", "bear"}},
 "delta": -17.2, "cum_delta": -120.4, "poc": 25920.0, "trade_count_approx": true,   // Nubra: volume-increase events
 "verdict": {"label": "BUYERS PUSH" | "SELLERS PUSH" | "ABSORPTION" | "BALANCED", "move": 3.2,
             "aggressor"?: "bull" | "bear", "absorbed_at"?: 25920.0, "absorbed_by"?: "bear" | "bull"},
 "top_bull": [{"expiry", "strike", "type", "flow"}], "top_bear": [...]}
```

**stats**: `{underlying, spot, bucket, quantity_unit, forwards: {expiry: {F, method, basis}}, support_dq, resistance_dq, session_net_delta, mapping_mode}`.

**Ladder colours**: `res_*` = RESISTANCE = CE ask + PE bid (red). `sup_*` = SUPPORT = CE bid + PE ask (green).

### Client → server (text JSON)

| Message | Effect |
|---|---|
| `{"op": "tf", "tf": "5m"}` | Footprint timeframe for this client. A snapshot follows. |
| `{"op": "expiries", "list": ["2026-12-15"]}` / `{"op": "expiries", "list": null}` | Per-expiry ladder filter for this client. A snapshot follows. |
| `{"op": "mapping", "mode": "implied"\|"strike"}` | Mapping mode for the chart (all clients get a snapshot) |
| `{"op": "snapshot"}` | Asks for a full snapshot (e.g. after the tab was hidden) |
| `{"op": "ping", "t": <ms>}` | `pong` with the server time (to measure latency) |

The UI applies diffs into its own maps or typed arrays and redraws in `requestAnimationFrame`. It never re-renders per message.
