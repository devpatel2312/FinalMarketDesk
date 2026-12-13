# Market Desk

A live options desk for **NSE, BSE and MCX**, fed by **Nubra**. One FastAPI process serves the API, the
WebSockets and the React app. Live data only: nothing is recorded to a database.

| Screen | What it does |
|---|---|
| **Option Chain** | NSE / BSE indices (NIFTY, BANKNIFTY, FINNIFTY, SENSEX) and MCX commodities (CRUDEOIL, NATURALGAS, GOLD, SILVER). Columns are only fields Nubra sends. Live **support / resistance** detector with Strong / WTT / WTB states and shift alerts. |
| **Compare** | An index or stock against its futures (or any two series): Nubra history on demand, absolute / % / rebased, difference or ratio pane. |
| **Order Flow** | Index-equivalent liquidity ladder, footprint, volume profile and delta for any NSE / BSE / MCX underlying with options. Past days via "Backfill approx." (Nubra 1-second history). |
| Home, Settings | Index quotes and feed status; theme, highlights, column presets. |

## Support / resistance rules

- **Resistance (CE side):** scan CALL strikes from one strike below ATM upward; of the highest-OI and the
  highest-volume strike, the one closest to the price is the resistance.
- **Support (PE side):** scan PUT strikes from one strike above ATM downward; same rule.
- **Type:** **Strong** (no challenger), **WTT** – weak towards top (a strike above at ≥ 75 % of the level),
  **WTB** – weak towards bottom (a strike below at ≥ 75 %), plus shift-up / shift-down states.
- Details: [docs/SR_SPEC.md](docs/SR_SPEC.md) (rules, states, colours) and
  [docs/sr-engine-spec.md](docs/sr-engine-spec.md) (engine). Tunables: `config/app.toml` → `[sr]`.
- The history drawer shows today's changes since the app started (kept in memory).

## Run

```powershell
copy .env.example .env          # fill PHONE_NO, MPIN, NUBRA_TOTP_SECRET
.\scripts\run-local.ps1          # installs missing packages, builds the web app, starts on http://127.0.0.1:8000
```

or by hand: `pip install -r requirements.txt`, `cd web && npm ci && npm run build`, then `python run.py`.
Nubra data appears about a minute after start (login). When the market is closed the screens show the
last session (Nubra REST snapshot, refreshed every 5 minutes).

Deploy to a VPS (Docker + Caddy, HTTPS): `.\scripts\deploy.ps1 -Server user@host -Key key.pem [-Domain d]`.

## Configuration

| File | Contents |
|---|---|
| `.env` | Nubra credentials, `HOST` / `PORT`, optional `API_KEY` (site password), alert tokens |
| `config/app.toml` | indices, Nifty 50 / Bank Nifty stocks, MCX commodities, depth, S/R engine |
| `config/settings.yaml`, `config/events.yaml` | order-flow chart (pricing, buckets, expiry scoring, UI), event calendar |
| `web/src/lib/fields.json` | option-chain columns: every Nubra field and its label / unit |

## Layout

```
app/            core.py (Nubra login -> instruments -> universe -> feed -> live state), main.py (API),
                chain.py, sr_engine.py / sr_manager.py (S/R), compare.py, futures.py, feeds/nubra.py
app/orderflow/  order-flow chart: pricing, ladder, footprint, candle profile, approximate history
web/src/        React app: pages/ (OptionChain, Compare, OrderFlow, Desktop, Settings), components/, lib/
docs/           SR_SPEC.md, sr-engine-spec.md, SPEC.md (order flow), WS_PROTOCOL.md, NUBRA_API_NOTES.md
```

## Tests

```bash
python -m pytest -q          # backend (real captured Nubra fixtures in tests/fixtures/nubra)
cd web && npx vitest run     # frontend
```
