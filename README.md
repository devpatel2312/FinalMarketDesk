# Market Recorder + Trading Terminal

One process records Indian market data from **Nubra** (indices, Nifty 50 + Bank Nifty stocks,
futures, full index option chains with greeks, 20-level depth) and **Binance** public data
(spot, USD-M perpetuals, BTC/ETH options) into **ClickHouse**, and serves a React terminal
(option chain, charts, depth, history playback, recorder control) from the same FastAPI app.
All times are IST unless stated.

```
Nubra WS (SDK NubraDataSocket, sharded)  ─┐
Binance WS + REST                        ─┼─> LiveState (merged state, change-only depth, anchors)
Mock generator (USE_MOCK=1)              ─┘        │                     │
                                                   │ recorder gate        └─> Hub ── WS /live (per-second diffs)
                                                   v (schedules)
                                    Pipeline: bounded buffer ─> WAL (zstd) ─> ClickHouse async insert
                                                                       └─ segment deleted only after insert ack
```

## Quick start (no credentials): mock mode

> **On the Windows development PC** use [docs/run-locally-windows.md](docs/run-locally-windows.md)
> (one command: `.\scripts\run-local.ps1`). The virtual-environment steps below are for
> Linux/macOS; on that PC Windows Smart App Control blocks packages inside `.venv`.

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cd web && npm ci && npm run build && cd ..
cp .env.example .env            # set USE_MOCK=1
python run.py                   # http://127.0.0.1:8000
```

Mock mode runs a deterministic synthetic market: 4 indices, all configured stocks, futures, full
option chains with Black-Scholes greeks, 20-level books, crypto spot/perp/options. Live stream,
charts and history all come from the same price function, so any past day can be played back.
Mock rows are tagged `env=MOCK` and go only to an in-memory store; the ClickHouse store refuses
to start in mock mode (`MockIsolationError`).

Frontend dev with hot reload: `python run.py` in one terminal, `cd web && npm run dev` in another
(Vite proxies `/api` and `/live` to port 8000).

## Configuration

`.env` holds secrets only (never logged or returned by the API):

| key | meaning |
|---|---|
| `PHONE_NO` | 10-digit mobile registered with Nubra |
| `MPIN` | 4-digit MPIN |
| `NUBRA_TOTP_SECRET` | optional Base32 secret from enabling authenticator TOTP (not a 6-digit code) |
| `NUBRA_ENV` | `PROD` or `UAT` (different ref_ids; never mixed) |
| `USE_MOCK` | `1` = synthetic data, no login, no Binance |
| `HOST`, `PORT` | bind address for local dev |

Optional: `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` and/or `ALERT_WEBHOOK_URL` (alerts on login
failure, feed silent > 30 s, storage errors), `API_KEY` (protects API + UI), `CLICKHOUSE_URL`.

Everything else is in `config/recorder.toml`: universe (constituent lists, expiries, roll rule),
depth levels, crypto symbols, pipeline sizes, retention, backup time, rate limit.
`config/holidays.json` lists NSE/BSE holidays. **Update it every December from the official NSE
circular.** It currently contains only dates confirmed for the rest of 2026.

Startup validation fails fast with a readable message: missing phone, MPIN not 4 digits, a TOTP
value that is not Base32, a bad `NUBRA_ENV`.

## Login and TOTP

`InitNubraSdk(NubraEnv[NUBRA_ENV], env_creds=True)` reads `PHONE_NO`/`MPIN`. I read the SDK
source (nubra-sdk 0.5.5, `start_sdk.py`): it has **no way to accept a TOTP secret**; its
`__prompt_and_verify_totp` hook calls `input()`. `app/auth.py` subclasses the SDK, overrides
that hook, and answers with pyotp codes. The `/totp/login` request and the MPIN step remain the
SDK's own. Code rules: a code is never reused, and never submitted with less than 5 s left in its
30 s window (it waits for the next window instead).

Login runs at startup, daily at 08:15 on trading days, and whenever a REST call or the WebSocket
reports an auth error. Each login tries 3 times with backoff (2 s, 6 s), then alerts. Tokens live in
`data/<ENV>/token/auth_data.db*`, chmod 0600 (directory 0700).

**Troubleshooting**
- *"TOTP login failed after 3 fresh codes"*: the secret is wrong, or TOTP is not enabled on the
  account. Check that the server clock is NTP-synced (codes depend on time).
- *Login works, then "Invalid Token" on the socket*: handled automatically (forced re-login and a
  new socket generation). Repeats mean another device or session is logging in with the same account.
- *Without `NUBRA_TOTP_SECRET`*, the SDK asks for the SMS OTP in the terminal on first login.
- *Pinned SDK version*: `requirements.txt` pins `nubra-sdk==0.5.5` because the override targets a
  private hook. After upgrading, run `pytest tests/test_auth.py`; the app refuses to start if the
  hook disappears.

## Nubra session rules the recorder is built around

- **Depth: 20 levels per side documented**, and **10,000 depth instruments per session**. At startup
  the app asks Nubra once for a deeper book (`depth.probe_levels`) and uses whatever Nubra returns if
  it is more than 20. The universe
  counts depth subscriptions. Above 90% it warns. Above the limit it trims the lowest-priority
  contracts (far OTM, far expiry) and alerts, or refuses if `depth.on_overflow = "refuse"`.
- **Subscriptions are fixed per session.** The full set is computed first. When it changes (08:30
  rebuild, a new expiry), the recorder makes an **overlap reconnect**: it opens a new generation of
  sockets, waits until every shard delivers data, switches, then closes the old generation. Only
  one generation's events pass at a time, so there are no duplicates.
- Depth level is per connection, so shards are grouped by level and split at 2,500 instruments.
- Index and stock data are **~1 s snapshots** (`kind=snapshot`). Futures and options are per update
  (`kind=tick`). The UI labels this; stock data is never described as tick-by-tick.
- Pre-open and post-market are not streamed. Recording follows the schedule window (default 09:15-15:30).
- Historical API: max 60 requests/minute. The backfill queue uses a sliding-window limiter.
- Watchdog: a shard silent for 15 s during market hours is reopened. Every gap goes to the `gaps`
  table and is queued for backfill. An outage over 30 s raises an alert.

## Universe (rebuilt 08:30 on trading days)

Indices NIFTY, SENSEX (BSE), BANKNIFTY, FINNIFTY; every Nifty 50 ∪ Bank Nifty stock; current, next
and far futures (`futures_expiries = 3`; the resolved keys are logged at every universe rebuild as
`futures NIFTY: NSE:NIFTY:FUT:… ref=…`, and listed with last tick times at `/debug/futures`); **all** index option strikes for active expiries; stock options at the nearest expiry,
ATM ±10. **Active expiries** are every expiry in the current month not yet finished (expiry ends
15:30). On the month's last expiry day, next month's are added too (`roll_on = last_expiry_day`;
`after_last_expiry` waits a day). Crypto: spot, perp and the USD-M quarterly futures (current + next quarter) for BTC/ETH/BNB/SOL, plus Binance options for
BTC/ETH (nearest 3 expiries). Constituent names missing from the instrument master are logged and skipped.

**Depth levels.** Nubra (`[depth]`): every subscribed contract gets the full depth Nubra provides
(`all_levels = true`; `max_levels` = 20, raised automatically by the startup probe). Set
`all_levels = false` for the old tiers (20 near the money, 5 elsewhere) to save bandwidth and storage.
Binance (`[crypto]`): the **full order book** is kept live from a REST snapshot plus the diff-depth
stream (`app/feeds/orderbook.py`; thousands of levels for BTC/ETH spot); storage keeps the top
`record_depth_levels` (1,000) per side at most every `record_depth_every_ms` (1 s). Depth quantities
are stored as `Float64` (crypto sizes are fractional).

## Storage (ClickHouse)

| table | engine | notes |
|---|---|---|
| `ticks` | MergeTree, `PARTITION BY toYYYYMMDD(ts)`, `ORDER BY (env, instrument_id, ts)` | merged state per update (ltp, volume, oi, bid/ask, iv, greeks), `kind` = tick/snapshot/greeks, DoubleDelta/Gorilla+ZSTD codecs |
| `depth` | MergeTree | **only when the book changed**; arrays `Array(Float32)` prices, `Array(UInt32)` qty, `Array(UInt16)` orders |
| `candles_{1s,5s,15s,30s,1m,3m,5m,15m,30m,1h,1d}` | AggregatingMergeTree via materialized views | OHLC, cumulative volume (candle volume = increase), OI; 1d = IST day for India, UTC day for crypto |
| `candles_backfill` | ReplacingMergeTree | Nubra historical / Binance klines, returned with `bf=1` |
| `anchors` | ReplacingMergeTree | prev_close / day_open per instrument and day, kept forever |
| `spot_1s`, `gaps`, `instruments`, `recording_days` | | |

Every row carries `env`. The WAL (`data/<ENV>/wal`, zstd segments) is written **before** each
insert and a segment is deleted only after ClickHouse acknowledges (`async_insert=1,
wait_for_async_insert=1`). Segments left over are replayed on boot. A segment from another env stops
the boot. Under backpressure, the in-memory buffer (cap `buffer_mb`, default 512) spills straight to
the WAL, so socket handlers never block.

Retention (`[retention]`, days, 0 = forever): ticks 365, depth 30, candles and anchors forever.
These are applied as TTLs on every start.

## Day-start anchors

`trade_date` is the day an anchor **serves**. prev_close(T) is the last in-session state (≤ 15:30)
of the previous trading day. It is captured at 15:30:30 and written with trade_date = next trading
day. day_open(T) is the first update at or after 09:15. Flags: `late_open` (first update after
09:16:00), `partial_day` (recorder started after 09:15), `reconstructed` (rebuilt at startup from the
last stored row of the previous day), `from_feed` (feed's previous close / previous OI). Anchors are
loaded into memory at startup, so live enrichment never reads the DB. Every chain row carries
`prev_close`, `day_open`, `chg_from_open` and `chg_from_prev` (LTP, OI, IV, delta, gamma, theta, vega,
absolute and %), plus OI-weighted totals (Σ change × OI, per side and net = PE − CE).

## Formulas to supply

These are **stubs** in `app/analytics.py`. They return placeholders and the UI shows "—" or
"formula to supply". Replace each function body; keep the signatures.

| function | returns | shown as |
|---|---|---|
| `scenario_banner(chain)` | text, e.g. "NIFTY IS BOTH SIDE RISKY - Scenario 9" | centre banner |
| `wtt_wtb(chain)` | `(wtt_pct, wtb_pct)` | pills on the spot line |
| `weak_towards(chain)` | `"top"` / `"bottom"` | "weak towards …" pills |

Implemented and tested: max pain, PCR (OI and volume, by strike, over time), support (max put
OI) and resistance (max call OI). The frontend formatter is `web/src/lib/analytics.ts`.

## Chain columns

Every field the feeds deliver can be shown as a chain column: **Columns** in the chain toolbar
(India and crypto). The catalogue `web/src/lib/fields.json` is shared by the backend (`app/fields.py`
maps every raw Nubra `OptionData` / `OrderBookWrapper` / `IndexDataWrapper` and Binance options
ticker / mark / open-interest / WebSocket field onto it) and the web app (column registry: label, type,
formatter, footer total, highlight). A field a feed adds later reaches the chain as `nubra_*` /
`binance_*` and appears under **Other** without code changes; add it to `fields.json` to give it a
proper name and group. Selection, order and named presets are stored in the browser (localStorage).

## Compare chart

`/compare` (also from a futures chip on the option chain, the **Compare** button on Charts, or the
nav): up to 6 series - any future expiry, a continuous future (`CONT:NSE:NIFTY:FUT`, back-adjusted at
each expiry so a roll never shows as a jump), index, stock, option, crypto spot / perpetual / quarterly.
Lines or candles (first series); absolute, % change from start, or rebased to 100; difference A − B
(points or %) or ratio A ÷ B in a pane below with a zero (or 1.0) line. Range presets (Today, 2D, 5D,
1W, 1M, 3M) or custom dates, an optional intraday window (IST), timeframes 1m-1w. Series are aligned on
one time grid; a missing bar is carried forward for at most one bar and marked "filled". Panning left
loads older data; the last candle follows the live feed. Presets are stored in the browser.

Data is fetched **on demand** (`GET /api/compare/candles`) and never stored: Nubra historical (shares
the backfill's 60 requests / minute limiter), Binance klines, or the mock; a short in-memory LRU cache
avoids repeat calls. `GET /api/compare/limits` lists the limits below. A timeframe a source lacks is
built from a smaller one (Binance has no 2m); a range a source cannot serve is refused with the reason.

| Source | Intervals | History | Rate / size |
|---|---|---|---|
| Nubra historical | 1s 1m 2m 3m 5m 15m 30m 1h 1d 1w 1mth | intraday about 3 months; 1d+ up to 10 years (stocks, indices); 1s a short recent window; expired options 3 months; expired futures not documented | 60 requests / min; 5 symbols / request; UTC dates, ns timestamps, paise |
| Binance spot klines | 1s 1m 3m 5m 15m 30m 1h 2h 4h 6h 8h 12h 1d 3d 1w 1M | since listing | max 1000 / request |
| Binance USD-M klines | as spot, without 1s | since listing | max 1500 / request (weight 5 at ≤ 1000) |

## API

`GET /api/universe · /api/expiries?symbol=&date= · /api/dates?symbol= · /api/search?q=`
`GET /api/chain/live?symbol=&expiry=&basis=spot|future · /api/crypto/chain/live?underlying=&expiry=`
`GET /api/analytics/chain?symbol=&expiry=`
`GET /api/futures/summary?symbol=` every active future of an index / stock / crypto base: `price`, `change`, `change_pct`, `basis_points` (future − index), `basis_pct`, `days_to_expiry`, `last_tick_ts`, and `missing` (`not subscribed` / `no tick yet` / `market closed`) when there is no price · `GET /api/futures/debug` (page: `/debug/futures`)
`GET /api/candles?instrument=&tf=&from=&to=` (≤ 5,000 candles, columnar, brotli)
`GET /api/depth/snapshot?instrument= · /api/depth/history?instrument=&from=&to=` (≤ 10 min, NDJSON chunks)
`GET /api/history/chain?symbol=&expiry=&date=&from=&to=&res=60|1[&strikes=N]` (1 s: ≤ 10 min all strikes, ≤ 30 min with `strikes`)
`GET|POST /api/schedules · PUT|DELETE /api/schedules/{id} · GET /api/stats · /api/status · /api/gaps · /api/recording-days · /api/health · /metrics`
`WS /live`: send `{"op":"sub","channel":"tick|candle|depth|chain","keys":[…]}`. The server sends batched changed cells at most once per second. Each client has its own queue that drops the oldest message when full.

With `API_KEY` set, every endpoint except health requires `X-API-Key`, `?key=`, or the cookie
set by `POST /api/login`. A per-IP rate limit applies. Responses for completed days carry an
immutable `Cache-Control` plus an `ETag` (`If-None-Match` returns 304).

## Deploy to a server (go live)

**1. Rent a server.** Ubuntu 24.04, 4 vCPU / 8 GB RAM / 80 GB SSD, **Mumbai region** (close to NSE
and Nubra; Binance is blocked from some regions, e.g. the US). DigitalOcean, Hetzner, AWS Lightsail
or Linode all work. Make sure ports **80 and 443** are open (some providers need a firewall rule).
Add your SSH key when creating it.

**2. Deploy from this PC** (PowerShell, in the project folder):

```powershell
.\scripts\deploy.ps1 -Server ubuntu@<server-ip> -Key <key.pem>                    # https://<server-ip>.sslip.io
.\scripts\deploy.ps1 -Server ubuntu@<server-ip> -Key <key.pem> -Domain markets.example.com   # own domain (DNS A record -> IP)
```

The first run installs Docker, copies the code over SSH (nothing is pushed to GitHub), creates the
server `.env` from your local one plus `DOMAIN`, a generated `ADMIN_KEY` and a generated
`CLICKHOUSE_PASSWORD`, builds, starts app + ClickHouse + Caddy (automatic HTTPS), and prints the URL
and the admin password once. Run the same command again to ship updates; the server `.env` is kept.

**Access:** anyone with the link can view everything. Changing recording schedules asks for the
admin password (`ADMIN_KEY`), remembered on that device for 30 days. To make viewing private too,
add `API_KEY=...` to the server `.env` and run the deploy again.

**On the server** (`ssh -i <key.pem> ubuntu@<server-ip>`, then `cd ~/market-terminal`):

```bash
sudo docker compose ps                   # status
sudo docker compose logs -f --tail 100 app   # app log (login, feeds, inserts)
sudo docker compose restart app          # restart only the app
./scripts/backup.sh                      # ClickHouse BACKUP + app data volume
./scripts/restore.sh market-YYYYmmdd-HHMM.zip [backups/app-<stamp>.tgz]
./scripts/archive.sh 2026-01-15          # one day of ticks/depth -> Parquet on S3/R2 (S3_URL, S3_KEY, S3_SECRET)
```
A nightly ClickHouse backup also runs inside the app at `[backup].time` (02:00 IST).
If ClickHouse ever misbehaves, `STORAGE=memory` in the server `.env` keeps the site live without
saving data while you investigate.

## Sizing assumptions (estimates, not measurements)

These numbers are **assumptions to replace** with real figures from `GET /api/stats` (rows/day,
bytes/day per table) after the first week:

- ~4,500-6,000 Nubra instruments (index chains dominate). If liquid strikes average ~0.5 updates/s
  over the 22,500 s session, ticks are ~50-70 M rows/day. At ~25-40 B/row compressed that is
  ~1.5-3 GB/day, so ~0.5-1 TB/year at 365-day retention.
- Change-only depth: 5-level rows ~60-100 B and 20-level rows ~200-300 B compressed. Expect
  several GB/day; 30-day retention bounds it.
- Host: 4 vCPU / 16 GB RAM / NVMe is a sensible start. If decoding plus inserts exceed ~60% of one
  core, run more shards or move ClickHouse to its own host.

## Things to verify with a live account

These could not be exercised without credentials and market hours. Check them on the first
trading day:

1. **Price units on the WebSocket.** `feeds/nubra.py` divides prices by 100 (paise), as the REST API
   does. Compare one LTP with the broker terminal.
2. **Stocks on the `index` channel.** Stock 1 s snapshots are subscribed by symbol through the
   `index` data type (the SDK decodes `msg.instruments` there). Confirm stocks stream.
3. **Futures OI** comes from the `greeks` stream keyed by ref_id. If it is empty for futures, take OI from
   the chain stream or REST quotes.
4. **10,000 limit scope.** The code treats it as per login session across all sockets. If Nubra
   counts per socket, raise the limit in config accordingly.
5. **Binance options WebSocket fields** (`<UND>@ticker@<YYMMDD>`). REST `/eapi/v1/mark` polling every 5 s
   fills greeks even if the stream format differs.
6. **Constituent lists** in `config/recorder.toml` (indices are rebalanced twice a year), and the
   holiday list.

## Tests

```bash
pytest -q                 # 69 backend tests
cd web && npm test        # 22 frontend tests
```
Backend: auto login (TOTP timing, no reuse, retry/backoff, alert, re-login on auth error), env
validation, env tagging (cache, WAL, pipeline, store), mock isolation, active-expiry rule, universe
building, depth levels, the 10,000 cap (trim/refuse), shard plan, overlap-reconnect gate, schedules
(start-now via API, holidays, window end), WAL replay/torn writes/retry/spill, candle aggregation
and view DDL, depth change-only, anchors (capture, reconstruction, flags, fill, day boundary,
OI-weighted totals), analytics, totals, API endpoints, ETag, WS diffs, API key.
Frontend: highlight logic, totals, Indian number formatting, live-tick and server-candle merge,
5,000 cap, indicators, depth chart math, chain diff, history frames.

## Layout

```
app/            settings, auth, tradingcal, universe, instruments, models
app/feeds/      nubra (SDK sockets), binance, mock, base (overlap gate, gaps)
app/storage/    clickhouse, memory, schema (DDL)
app/            livestate, anchors, chain, analytics, pipeline, wal, schedules, hub, backfill, core, main, security
web/src/        pages/ (Desktop, OptionChain, Charts, Depth, History, Recorder, Settings), components/, lib/
config/         recorder.toml, holidays.json
deploy/ scripts/ Dockerfile docker-compose.yml
```

## Options Order-Flow Chart

Turns the option order books of NSE/BSE/MCX (Nubra) and Binance options into an index-equivalent
**liquidity ladder** and per-candle **footprint**. Spec: [docs/SPEC.md](docs/SPEC.md). API:
[docs/WS_PROTOCOL.md](docs/WS_PROTOCOL.md). Venue facts: [docs/NUBRA_API_NOTES.md](docs/NUBRA_API_NOTES.md),
[docs/BINANCE_API_NOTES.md](docs/BINANCE_API_NOTES.md). Code: `app/orderflow/`. Settings:
`config/settings.yaml`, events (check the dates!): `config/events.yaml`.

**Run.** It starts with the app (`python run.py`) under `/api/orderflow`. It shares the app's Nubra login
and never logs in a second time. `ORDERFLOW_MARKETS=india,crypto` (default) picks the markets. With
`USE_MOCK=1` it starts no markets, because order flow runs on real data only. Standalone:

```bash
python -m app.orderflow --source nubra --underlying NIFTY BANKNIFTY      # console: expiry scores, ladder, footprint
python -m app.orderflow --source all --serve --port 8010                 # API + WebSocket, both markets
python -m app.orderflow --source replay --market india --date 2026-12-15 --speed 20 --serve
python scripts/bench_pricing.py                                          # pricing benchmark on real data
python scripts/capture_fixtures.py                                       # refresh real test fixtures
```

**Market closed.** Nubra's WebSocket is silent outside market hours. The app then loads the last
session's books over REST (ATM ± 25 strikes per selected expiry, about 4 requests/s) and caches them in
`data/<ENV>/orderflow/snapshots/`, so restarts are instant. It shows a static ladder with the
"Market closed – last session snapshot" state (`MARKET_CLOSED` + time). Trade detection idles until ticks move.

**Recording and replay.** Every normalised event, the instrument lists, the expiry selections and a
per-second ladder/stats snapshot are written to `data/<ENV>/orderflow/rec/<india|crypto>/<YYYY-MM-DD>.sqlite`.
- Storage is **SQLite in WAL mode**. It's built into Python (Parquet would need pyarrow), allows one
  writer plus concurrent readers (the API can read a day while it's still recording), and makes
  replay and seek simple indexed range scans.
- A bounded queue feeds a writer thread, so recording never blocks the live path. Overflow drops
  the oldest rows and counts them in `/api/orderflow/status`.
- Replay sends a day through the same pipeline at 1x/5x/20x/max, with pause, speed and seek. A seek
  rebuilds the state exactly.

**Historical approximation (India).** For past days with no recording, `POST /api/orderflow/approx/{symbol}?date=`
rebuilds an *approximate* footprint from Nubra's 1-second option history: per-second volume against the
previous second's bid/ask. It runs at 30 requests/min, so a NIFTY day (127 requests) takes about 4 min,
and is cached in `data/<ENV>/orderflow/approx/`. Candles are marked `approx` and are never mixed with
recorded ones. Only expiries still listed in Nubra's instrument master can be backfilled.

**Per-venue source switch.** `config/settings.yaml` → `sources.india: nubra|replay`, `sources.crypto: binance|replay`,
`sources.replay_date`. You can override these per run:

```bash
python run.py --orderflow-india replay --orderflow-date 2026-12-15     # India charts show the recorded day
```

**UI.** Open **Order Flow** in the side navigation, or use the **Order-Flow Chart** button on the option
chain. The page has:
- tabs and a symbol search; the 1m/3m/5m/15m timeframes; Implied/Strike mapping; ladder and footprint
  toggles;
- expiry chips showing scores (click a chip to pin or unpin), and a per-expiry filter;
- "Backfill approx." with progress (India); and Live/Replay with a replay bar.

**Resilience.** If Binance's public options WebSocket is unreachable for 30 s, depth and trades are polled
over REST (about 200 weight/min, under the 400/min IP limit) until the socket is back. Inside the app, Nubra
history calls share the recorder's 60/min limiter.

**Candle profile.** Click any candle (or keep the panel on "live") to see CE / PE / TOTAL:
- ask-, bid- and inside-spread-traded lots, with orders consumed and cancels;
- the resting book at open vs close;
- OI opening / closing / transfer and the build-up label;
- bull vs bear money flow (premium vs margin) and MTM P&L;
- delta / cumulative delta / POC, the BUYERS PUSH / SELLERS PUSH / ABSORPTION / BALANCED verdict, and the
  top strikes.

History: `GET /api/orderflow/profile/{symbol}`. Writer margin is estimated (`profile.margin_pct`) until
`profile.margin_source: api` is enabled; see docs/NUBRA_API_NOTES.md §9. Quantities on the chart are now
in lots × |delta| (`orderflow.quantity_unit`).

**Verification.** [docs/VERIFICATION.md](docs/VERIFICATION.md) lists every spec item with its status, the
code that implements it, and the measured numbers (server CPU, message rates, replay speed, render fps).

Tests: `python -m pytest tests/orderflow` (backend) and `cd web && npx vitest run` (frontend). Both use
real captured Nubra/Binance responses, a real Binance recording and WebSocket messages from its replay.
There's no generated data anywhere.
