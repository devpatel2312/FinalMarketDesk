# Support / Resistance: specification (source of truth)

This file is the source of truth for support and resistance in Market Desk. Each task appends a
section. Where it differs from the earlier draft (`docs/sr-engine-spec.md`), this file wins.

---

## 1. Selection: one level, one metric (Task 1)

### Rules

- There is **one support** and **one resistance** per symbol and expiry.
- **Price** is the chosen basis, spot or future. **ATM** is the strike nearest to price.
- **Resistance** scans **CALL** strikes from the **first strike below the price** upward through **every** higher strike
  (no ±10 limit).
- **Support** scans **PUT** strikes from the **first strike above the price** downward through **every** lower strike (no ±10
  limit).
- In the window, find the highest-OI strike and the highest-volume strike.
  - The one **nearest to price** (`|strike - price|`) is the level. It is labelled with that
    metric: **"OI"** or **"VOL"**.
  - If both are on the **same strike**, the level is that strike, labelled **"OI+VOL"**.
  - If they are **equidistant** from price, the OI strike wins.
- **One metric on screen.** Only the chosen metric's value is shown everywhere a support or
  resistance level appears: summary strip, chips and tooltip headline. OI and volume are never shown
  side by side for a level. The other metric may appear only in a hover tooltip.
  - An "OI+VOL" level shows its OI value. Volume goes in the tooltip.
  - *Revision (after Task 2, owner's request): the card shows a **percentage** instead of the raw
    value. For WTT it is the challenger above as % of the level (e.g. "82% @ 25,900"), for WTB the
    challenger below, and for STRONG or a plain shift the closest any strike gets (how far from the
    75% line). The raw OI/volume numbers appear only in the hover tooltip.*
- **Noise guard.** A new level replaces the current one only if it beats it by **2%** on the new
  level's metric **and** stays the winner for **10 seconds**. A session begins with its own first values; nothing is taken over from the day before. Both values are config; 0 disables
  either check.

### Window example (strikes 24,500-26,500 in steps of 50, price 25,510, so ATM is 25,500)

| Side | Scan from | Scan to | Strikes |
|---|---|---|---|
| Resistance (calls) | 25,500 (first below) | 26,500 (highest strike listed) | 21 |
| Support (puts) | 25,550 (first above) | 24,500 (lowest strike listed) | 22 |

Only calls and puts further on the wrong side of the price are excluded, however large. Far out-of-the-money
strikes count.

*Revision (after Task 1): the original ATM±10 limit was removed at the owner's request. The limit
still exists as an option: `sr_depth = N` scans only to ATM+N / ATM-N.*

### Examples

| OI leader | Volume leader | Price | Level | Label | Value shown |
|---|---|---|---|---|---|
| 25,600 | 26,000 | 25,510 | 25,600 | OI | OI of 25,600 |
| 26,000 | 25,650 | 25,510 | 25,650 | VOL | Volume of 25,650 |
| 25,300 | 25,300 | 25,510 | 25,300 | OI+VOL | OI of 25,300 |
| 25,400 | 25,600 | 25,500 | 25,400 | OI (equidistant) | OI of 25,400 |

### Configuration (`config/app.toml`, `[sr]`)

| Key | Default | Meaning |
|---|---|---|
| `basis` | spot | Price used for ATM: `spot` or `future` (the chain page's basis setting overrides it per view) |
| `sr_depth` | 0 | 0 = scan all strikes in each direction; N > 0 limits the scan to ATM+N (calls) / ATM-N (puts) |
| `shift_margin_pct` | 2 | % a new level must beat the current one by (0 = off) |
| `min_hold_seconds` | 10 | Seconds the new level must hold before replacing (0 = off) |

### Data contract (`GET /api/sr/current`, per side)

| Field | Meaning |
|---|---|
| `strike` | The level |
| `leader_metric` | `oi`, `volume` or `oi+vol` |
| `label` | `OI`, `VOL` or `OI+VOL`: the only label to display |
| `value` | The chosen metric's value: the only number to display |
| `other` | `{label, value}` of the other metric, **for hover tooltips only** |
| `pending` | Strike waiting out the noise guard (`null` if none) |

### Implementation

- Selection rule: `app/sr_engine.py`, in `window()` and `pick_candidate()`. The noise guard is in
  `SREngine.evaluate()`.
- UI: the summary-strip cards on the option chain page (`web/src/components/sr/LevelCard.tsx`).
- Tests: `tests/test_sr_selection.py` covers acceptance checks 1-4, the noise guard and the
  one-value contract. `web/src/lib/srLevel.test.ts` covers the UI showing one label and one value.


---

## 2. States and colours (Task 2)

### Tracking

Each side starts from the **first live update** after the app starts (flag `first_live`); its state is
then tracked to now. Nothing is stored: every change is kept in memory for the day (the history drawer).

### Percent and lean

- **Percent** of the chosen metric for each window strike = value / window max × 100. The level is
  100%.
- **Lean:**
  - A challenger **above** the level at **75% or more** → **WTT**.
  - A challenger **below** the level at 75% or more → **WTB**.
  - Challengers on **both** sides: the larger % wins. If they are within **5 points** of each
    other, a level that already was WTT / WTB keeps it; otherwise the larger side is used. Never Strong.
  - No challenger → **STRONG**.
- **Only the level's own column counts:** an "OI" level looks at OI, a "VOL" level at volume.
- **"OI+VOL" levels** look at both. Support is **WTB** only when OI **and** volume each have a strike below at 75%; for **WTT** one
  of them is enough. Resistance is **WTT** only when both are weak above; for **WTB** one is enough.
- **OI is never compared with volume.** With strikes on both sides each column first decides for itself. Support is then **WTT** when
  OI or volume says WTT, and **WTB** only when both say WTB; resistance the other way round.

### Shift

A shift is a change of level strike, after the Task 1 noise guard.
- **Up** is "bottom to top"; **down** is "top to bottom".
- After a shift, the lean isn't evaluated for **60 s** (`settle_seconds`; 0 disables). During that
  time the state is the shift state.

### States

| Support | Resistance | Meaning | Colour |
|---|---|---|---|
| `S_STRONG` | | No challenger | **G0** green |
| | `R_STRONG` | No challenger (a holding cap) | **R0** red, the only difference from support |
| `S_WTT` | `R_WTT` | Lean WTT | **G1** dense green |
| `S_SHIFT_UP` | `R_SHIFT_UP` | Shift up (bottom to top) | **G2** 2x dense green, ↑, x2 |
| `S_SHIFT_UP_WTT` | `R_SHIFT_UP_WTT` | Shift up, then WTT again | **G3** 3x dense green, ↑, x3 |
| `S_WTB` | `R_WTB` | Lean WTB | **R0** red |
| `S_SHIFT_DOWN` | `R_SHIFT_DOWN` | Shift down (top to bottom) | **R1** dense red, ↓ |
| `S_SHIFT_DOWN_WTB` | `R_SHIFT_DOWN_WTB` | Shift down, then WTB again | **R2** 2x dense red, ↓, x2 |

### Transitions

A shift state stays until the lean changes or another shift happens. The lean is evaluated only
after the settle window.

| Current state | Lean STRONG | Lean WTT | Lean WTB |
|---|---|---|---|
| STRONG / WTT / WTB | STRONG | WTT | WTB |
| SHIFT_UP | stays SHIFT_UP | SHIFT_UP_WTT (G3) | plain WTB (R0) |
| SHIFT_UP_WTT | STRONG | stays SHIFT_UP_WTT | plain WTB |
| SHIFT_DOWN | stays SHIFT_DOWN | plain WTT (G1) | SHIFT_DOWN_WTB (R2) |
| SHIFT_DOWN_WTB | STRONG | plain WTT | stays SHIFT_DOWN_WTB |

A confirmed shift up from any state → SHIFT_UP, and a shift down → SHIFT_DOWN.

*Interpretation (not stated in the task):* once the lean is evaluated after a shift, SHIFT_UP_WTT
and SHIFT_DOWN_WTB go back to plain STRONG when the challenger fades. SHIFT_UP and SHIFT_DOWN
themselves persist while the lean is STRONG.

### Colour tokens

The fill and text are the same in both themes. All pairs pass WCAG AA; see the test in
`web/src/lib/states.test.ts`.

| Token | Fill | Text | Contrast |
|---|---|---|---|
| G0 | #BBF7D0 | #14532D | 7.5:1 |
| G1 | #22C55E | #052E16 | 6.5:1 |
| G2 | #15803D | #FFFFFF | 5.0:1 |
| G3 | #14532D | #FFFFFF | 9.1:1 |
| R0 | #FECACA | #7F1D1D | 6.9:1 |
| R1 | #DC2626 | #FFFFFF | 4.8:1 |
| R2 | #7F1D1D | #FFFFFF | 10.0:1 |

- **Dark mode** adds a 1px lighter border, the fill mixed 45% with white. G3 and R2 are close to the
  dark page colour, so this border keeps them visible.
- **Light mode:** the pale G0 and R0 get a 1px border in their text colour; otherwise they barely
  show on white.
- **Not colour alone:** every chip also shows its label. Shift states add an arrow (↑ / ↓) and the
  **x2 / x3** badge.
- **Where to edit:** state → colour, label, badge and arrow all live in `web/src/lib/states.ts`.
  The backend (`app/sr_states.py`) only names the states and scores them for the overall bias.

### Implementation

| Part | Where |
|---|---|
| Lean and transitions | `app/sr_engine.py`: `lean_of()`, `SREngine._next_state()` |
| State codes and scores | `app/sr_states.py` |
| Colours | `web/src/lib/states.ts` |
| Chip | `web/src/components/sr/LevelCard.tsx` (`StateChip`) |
| Tests | `tests/test_sr_states.py` (every transition, no change, flicker guard, baseline) and `web/src/lib/states.test.ts` (colour-table snapshot, AA, badges, dark border) |

## 3. History drawer (Task 3)

Clicking a level shows how its state changed over time, from the market open until now.

### Opening it

- The Support card, the Resistance card and the RES / SUP / WTT / WTB chips in the chain all open it.
- It responds to mouse, touch and keyboard: the cards are focusable buttons and open on Enter or Space.
- A chain chip opens the side it belongs to: calls give Resistance, puts give Support.
- On desktop it is a right-side drawer 720 px wide; below 768 px it is a bottom sheet.
- Escape, the X button or the backdrop closes it.
- It is portalled to `<body>`, so `position: fixed` always means the viewport.
- A Resistance / Support switch inside changes side without closing.

### Contents, top to bottom

1. **Now**: the state, level strike and metric label (OI / VOL / OI+VOL).
2. **Previous strike counts again after a rise of N %** (1-20, default 5, saved in the browser).
3. **Events**, newest first: Time, Event, Support / Resistance strike, Other strike (WTT / WTB strike with its %, or where a shift came from), Signal.

| Event (Sup or Res) | Signal |
|---|---|
| Strong | Sup: Slightly Bullish, Res: Slightly Bearish |
| WTT / WTB | Bullish / Bearish |
| Shifted from Top | 2x Bearish |
| (Strong) / (WTT) / (WTB) Shifted from Top | Blood Bath / Bullish / 2x Blood Bath |
| Shifted from Bottom | 2x Bullish |
| (Strong) / (WTT) / (WTB) Shifted from Bottom | Bull Run / 2x Bull Run / Bearish |

Rules (`app/sr_events.py`):

- WTT / WTB begins when a strike above / below reaches the threshold (75 %). It ends 2 points lower; another strike takes its place when it leads by 2 points.
- After a shift the previous strike is ignored while it fades. It counts again once its % has risen N points from its lowest value since the shift.
- "(Strong)" follows a shift when no strike, the previous one included, is at the threshold any more.
- "Shifted from" stays until the next shift.
- A state must last `min_hold_seconds` (10 s), a shift 30 s; a shift is listed at the time it began.

The cards, the RES / SUP / WTT / WTB tags in the chain (`withTags()` in `web/src/lib/levels.ts`) and the order-flow chart's lines (`srLines()`) show the same event and signal (`snapshot["events"]`, `EventSide.now()`), with the current %. A level that moved less than 30 s ago is shown as a shift with "settling…" before it is listed. The states of section 2 remain for the alerts and the overall bias.

It shows the time from the market open until now. Loading shows skeletons, an empty day shows an empty state, and an error shows a message with a **Retry** button.

Selection logic (section 1) and state colours (section 2) are unchanged. Every chip uses `StateChip` and the colour tokens in `web/src/lib/states.ts`.

### Live data (nothing is stored)

- Changes are kept in memory for the current day (reset at midnight and on restart): `SREngine.changes()`.
- `GET /api/sr/events?symbol&expiry` returns `{events: [{ts, side, strike, state, origin, prev, challenger, pct, metric, rises}], history: {state, error}}` from the market open until now. The part before the chain was opened comes from Nubra 1-minute history (`app/sr_history.py`), loaded when the drawer is first opened; `/api/replay/events` for a past day.
- WebSocket channel `sr` pushes the current levels to the cards. While the drawer is open, the events refresh every 5 s.

### Implementation

| Part | Where |
|---|---|
| Drawer | `web/src/components/sr/SRDrawer.tsx`; names, signals and `tableRows` in `web/src/lib/srEvents.ts` |
| Data hooks | `web/src/lib/sr.ts` (`useSREvents`) |
| Clickable card / chain chips | `web/src/components/sr/LevelCard.tsx`, `web/src/components/chain/ChainTable.tsx` (`onSR`) |
| Tests | `tests/test_sr_events.py` (rules), `web/src/lib/srDrawer.test.ts` (names, ordering) |
