# Support / Resistance Engine v2: Specification

Status: **draft for owner approval**. Nothing here is built yet. After approval it replaces the
current WTT/WTB highlight rule (see section 14).

## 1. Purpose

For every index, expiry and basis (spot or future) the engine keeps exactly **one support** (put
side) and **one resistance** (call side). It also tracks how strong each level is and how it moves
during the day, turns that into a market-bias reading, and records every change so that any recorded
day can be replayed from the previous close.

Terms:

| Term | Meaning |
|---|---|
| Price | Chosen basis: spot or near-month future. |
| ATM | Strike nearest to price. |
| Window | Strikes scanned for one side (section 3). |
| Leader | The support or resistance strike: 100% on its metric. |
| Challenger | Any other strike in the window at 75% or more of the leader on the lean metric. |
| Lean | Where the strongest challenger sits relative to the leader: above (WTT), below (WTB), both, or none. |
| Shift | A confirmed change of leader strike. |
| State | The side's current scenario (section 6), which carries a score. |
| Bias | Support score + resistance score, mapped to a label (section 8). |

## 2. Configuration

All values live in `config/recorder.toml` under `[sr]`. They can be changed without code changes.

| Key | Default | Meaning |
|---|---|---|
| `sr_depth` | 10 | Strikes scanned beyond ATM on each side. |
| `basis` | spot | `spot` or `future`; the user can switch it in the UI. |
| `lean_metric` | leader_metric | `leader_metric`, `oi`, `volume` or `either` (the higher of the two). |
| `lean_threshold` | 75 | Percent of the leader at which a strike becomes a challenger. |
| `lean_tie_margin` | 5 | Percentage-point gap below which up and down count as tied (BOTH). |
| `shift_margin_pct` | 2 | A new leader must beat the old one by this much. 0 disables the check. |
| `min_hold_seconds` | 10 | A new leader must hold this long before the shift is confirmed. 0 disables the check. |
| `settle_seconds` | 60 | After a shift, the lean is not judged for this long. 0 disables the delay. |
| `eval_throttle_ms` | 1000 | At most one evaluation per second. |
| `trend_minutes` | 5 | Look-back used for a challenger's rising/falling trend. |
| `sr_sample_seconds` | 30 | Interval for `sr_samples` rows. |
| `confusion_mode` | metric_diff | `metric_diff` or `strike_gap`. |
| `confusion_min_minutes` | 60 | Stall time before confusion starts. |
| `confusion_diff_pct` | 20 | Allowed range 10-20. Strength gap for `metric_diff`. |
| `confusion_gap_strikes` | 4 | Maximum gap between support and resistance strikes for `strike_gap`. |
| `alerts` | blood_bath, extreme_blood_bath, recovery, rally, confusion | Events that notify (browser and Telegram). |

## 3. Selection: one support, one resistance

| Side | Option type | Window (strikes) |
|---|---|---|
| Resistance | Calls | From **ATM-1** up to **ATM+sr_depth** |
| Support | Puts | From **ATM+1** down to **ATM-sr_depth** |

Steps, per side, run on every update but at most once per second:

1. Within the window, find the strike with the highest OI (`oi_leader`) and the strike with the
   highest volume (`vol_leader`).
2. The **candidate leader** is whichever of the two is nearer to price (`|strike - price|`). On a
   tie, the strike with the higher OI wins. Record which metric picked it as `leader_metric`.
3. For every window strike, compute `pct_oi = OI / max OI x 100` and
   `pct_vol = volume / max volume x 100`. These are the same numbers as the second line of each chain
   cell.
4. **Shift guard.** The candidate replaces the current leader only if it beats the current leader by
   `shift_margin_pct` on `leader_metric` **and** stays the candidate for `min_hold_seconds`. Until
   then the old leader stands.
5. When the ATM moves, the windows move with it. The current leader stays leader while it is still
   inside the new window. If it falls outside, the best strike in the new window takes over
   immediately as a shift (reason `window_exit`).

## 4. Lean: WTT, WTB, BOTH, STRONG

For leader `L` on metric `m` (from `lean_metric`):

- `up_pct` is the highest `pct_m` among window strikes **above** L, and `up_strike` is that strike.
- `down_pct` is the highest `pct_m` among window strikes **below** L, and `down_strike` is that
  strike.

| Lean | Condition |
|---|---|
| **WTT**: weak towards top | `up_pct >= lean_threshold` and `up_pct > down_pct + lean_tie_margin` |
| **WTB**: weak towards bottom | `down_pct >= lean_threshold` and `down_pct > up_pct + lean_tie_margin` |
| **BOTH**: contested | both are `>= lean_threshold` and within `lean_tie_margin` of each other |
| **STRONG** | neither reaches `lean_threshold` |

**Settle rule.** For `settle_seconds` after a shift, the lean is not evaluated, because the old
leader sits right next to the new one at about 99.99%. The side's state during that time is the
shift state itself.

**Challenger dynamics.** Each challenger is tracked with its percentage and a trend (rising,
falling or flat over `trend_minutes`). These transitions are logged:

| Transition | Logged as |
|---|---|
| A strike crosses up through 75% | `CHALLENGER_ENTER` |
| A challenger reaches 100% and passes the shift guard | `LEADER_CHANGE` (the old leader becomes a challenger at about 99.99%) |
| The old leader decays below 75% | `CHALLENGER_EXIT` |
| The old leader stays at 75-99% | no event; visible in `sr_samples` and the decay chart |
| The old leader returns to 100% | `RETAKE`, which is also a `LEADER_CHANGE` back |

## 5. Scenario table

Each row is one scenario: what must be true, the state it produces, its score and how it looks.
Arrows: ↑ rising, ↓ falling, → steady, ⚠ warning. Each state is always shown with its colour, its
icon and its text together, never colour alone.

### 5.1 Support (puts)

| # | Scenario | Condition | State | Score | Label | Colour | Icon | Market meaning |
|---|---|---|---|---|---|---|---|---|
| S1 | Strong floor | No challenger ≥ 75%, and the leader is unchanged since the baseline or the last event | `S_STRONG` | +1 | Strong support | Slightly bullish | → | Buyers defend the level |
| S2 | Floor leaning up | Lean is WTT | `S_WTT` | +2 | Support WTT | Bullish | ↑ | Put writers are moving up, so the floor is rising |
| S3 | Floor leaning down | Lean is WTB | `S_WTB` | -2 | Support WTB | Bearish | ↓ | The floor is weakening downward |
| S4 | Contested floor | Lean is BOTH | `S_BOTH` | 0 | Support contested | Neutral | ↕ | No clear direction |
| S5 | Floor moved up | Confirmed shift to a higher strike | `S_SHIFT_UP` | +3 | Rally | Bullish | ↑↑ | Support stepped up |
| S6 | Extreme rally | After S5 (once settled), the lean is WTT again at the new level | `S_RALLY_X` | +4 | Extreme rally (level n) | Extreme bullish | ↑↑↑ | Support keeps climbing; the level counts each repeat |
| S7 | Blood bath | The support was WTB and then shifted down, or any confirmed shift down | `S_BLOOD_BATH` | -3 | Blood bath | Blood bath | ⚠↓ | The floor broke |
| S8 | Extreme blood bath | After a shift down (once settled), the lean is WTB again at the new strike | `S_BLOOD_BATH_X` | -4 | Extreme blood bath (level n) | Extreme blood bath | ⚠↓↓ | Repeated breakdowns; the level counts each shift down followed by WTB |
| S9 | Recovery | After a shift down or a blood bath, the lean returns to WTT (same or different strike) | `S_RECOVERY` | +2 | Recovery | Bullish | ↗ | Buyers return after the breakdown |
| S10 | Relapse | After a shift up, the lean returns to WTB | `S_RELAPSE` | -2 | Relapse | Bearish | ↘ | The rally is fading |

### 5.2 Resistance (calls)

The meaning is kept from the market's point of view: a weakening cap is bullish.

| # | Scenario | Condition | State | Score | Label | Colour | Icon | Market meaning |
|---|---|---|---|---|---|---|---|---|
| R1 | Strong cap | No challenger ≥ 75%, and the leader is unchanged | `R_STRONG` | -1 | Strong resistance | Slightly bearish | → | Sellers hold the cap |
| R2 | Cap leaning up | Lean is WTT (a higher strike is at 75% or more) | `R_WTT` | +2 | Resistance WTT | Bullish | ↑ | Call writers are moving up, so the cap may lift |
| R3 | Cap leaning down | Lean is WTB (a lower strike is at 75% or more) | `R_WTB` | -2 | Resistance WTB | Bearish | ↓ | The cap is coming closer |
| R4 | Contested cap | Lean is BOTH | `R_BOTH` | 0 | Resistance contested | Neutral | ↕ | No clear direction |
| R5 | Breakout | Confirmed shift up | `R_SHIFT_UP` | +3 | Breakout | Bullish | ↑↑ | The cap moved higher |
| R6 | Extreme breakout | After R5 (once settled), the lean is WTT again | `R_BREAKOUT_X` | +4 | Extreme breakout (level n) | Extreme bullish | ↑↑↑ | Repeated breakouts |
| R7 | Cap coming down | Confirmed shift down | `R_SHIFT_DOWN` | -3 | Cap down | Bearish | ↓↓ | Sellers pressed lower |
| R8 | Extreme cap down | After R7 (once settled), the lean is WTB again | `R_CAP_DOWN_X` | -4 | Extreme cap down (level n) | Blood bath | ⚠↓↓ | Repeated pressing lower |
| R9 | Cap recovery | After a shift down, the lean returns to WTT | `R_RECOVERY` | +2 | Cap lifting | Bullish | ↗ | |
| R10 | Cap relapse | After a shift up, the lean returns to WTB | `R_RELAPSE` | -2 | Cap relapse | Bearish | ↘ | |

State colours follow the update's wording (±2 = bullish/bearish). The *overall bias* bands in section 8 are
separate and call ±1…±2 "slightly". The scenario rows above are stored as **one data table** in code (`app/sr_states.py`), together with
the bias bands. Changing a score, label, colour token or icon is a one-line edit.

## 6. State transitions

Evaluated once per second per side. The first matching rule wins.

| From | Trigger | To |
|---|---|---|
| any | Confirmed shift **down** after a WTB lean, or any shift down (support) | `S_BLOOD_BATH` (level stays the same) |
| `S_BLOOD_BATH` / `S_BLOOD_BATH_X` / `S_RELAPSE` | Settled, lean WTB at the new lower strike | `S_BLOOD_BATH_X` (level + 1) |
| `S_BLOOD_BATH` / `S_BLOOD_BATH_X` | Lean WTT (same or different strike) | `S_RECOVERY` (level resets) |
| any | Confirmed shift **up** (support) | `S_SHIFT_UP` |
| `S_SHIFT_UP` / `S_RALLY_X` | Settled, lean WTT again | `S_RALLY_X` (level + 1) |
| `S_SHIFT_UP` / `S_RALLY_X` | Lean WTB | `S_RELAPSE` |
| any other | Lean WTT / WTB / BOTH | `S_WTT` / `S_WTB` / `S_BOTH` |
| any other | Lean STRONG | `S_STRONG` |

Resistance uses the same table, mirrored (`R_SHIFT_UP`/`R_BREAKOUT_X`, `R_SHIFT_DOWN`/`R_CAP_DOWN_X`).
Level counters reset at the start of each trading day. The scenario rows above keep each level as
its own state until a trigger in this table moves it on, so S1/R1 only apply when nothing else does.

## 7. Worked example (one support, one day)

| Time | What happened | Support state | Score |
|---|---|---|---|
| 09:15 | Baseline from prev_close anchors: leader 24,000, no challenger | `S_STRONG` | +1 |
| 10:05 | 23,950 put reaches 82% | `S_WTB` | -2 |
| 10:40 | 23,900 overtakes and holds 10 s; leader shifts down 2 strikes | `S_BLOOD_BATH` | -3 |
| 10:41-10:41:59 | Settle window | `S_BLOOD_BATH` | -3 |
| 10:55 | At 23,900 the 23,850 put reaches 79%, lean WTB again | `S_BLOOD_BATH_X` (level 2) | -4 |
| 12:30 | 23,950 climbs back to 88%, lean WTT | `S_RECOVERY` | +2 |

Generated verdict sentence: *"Support WTB at 10:05, moved down 2 strikes at 10:40 (blood bath), WTB
again at 23,850 at 10:55 (extreme blood bath, level 2), recovered at 12:30."*

## 8. Overall bias

`total = support_score + resistance_score`

| Total | Label | Colour token |
|---|---|---|
| ≥ +6 | Extreme bullish | extreme_bullish |
| +3 … +5 | Bullish | bullish |
| +1 … +2 | Slightly bullish | slightly_bullish |
| 0 | Neutral | neutral |
| -1 … -2 | Slightly bearish | slightly_bearish |
| -3 … -5 | Bearish | bearish |
| ≤ -6 | Extreme bearish | blood_bath |

Overrides, applied in this order:

1. If support is `S_BLOOD_BATH` or `S_BLOOD_BATH_X`, the bias is **"Blood bath (level n)"**, whatever
   the resistance says.
2. If confusion is active and `|total| <= 2`, the bias is **"Confusion"**.

Note: the strongest single-side scores are ±4, so ±6 or beyond needs both sides to agree strongly
(for example a support rally plus a resistance breakout).

## 9. Confusion (range-bound stall)

Confusion **starts** when all of the following hold continuously for `confusion_min_minutes`:

- No confirmed shift on either side.
- Both leans are STRONG or BOTH.
- `metric_diff` mode (default): `|S - R| / max(S, R) x 100 <= confusion_diff_pct`, where S and R are
  the support and resistance leaders' values on **the same metric** (see decision D3).
- `strike_gap` mode: the gap between the support and resistance strikes is at most
  `confusion_gap_strikes`.

Confusion **ends** on any confirmed shift, or when either lean reaches the threshold (WTT, WTB or
BOTH).

Duration badge tiers: **1h**, **2h**, **3h+**.

## 10. Colours

Every chip shows colour, icon and text together. Contrast was checked against WCAG 2.1 AA for text
(minimum 4.5:1):

| Token | Light fill / text | Contrast | Dark fill / text | Contrast |
|---|---|---|---|---|
| extreme_bullish | #14532D / #FFFFFF | 9.1:1 | #166534 / #FFFFFF, border #22C55E | 7.1:1 |
| bullish | #15803D / #FFFFFF | 5.0:1 | #15803D / #FFFFFF | 5.0:1 |
| slightly_bullish | #DCFCE7 / #166534 | 6.5:1 | #0F2A1A / #4ADE80 | 8.8:1 |
| neutral | #E5E7EB / #374151 | 8.3:1 | #1F2937 / #E5E7EB *(proposed: no dark value was given)* | 11.9:1 |
| confusion | #FEF3C7 / #92400E + diagonal hatch | 6.4:1 | #3A2E0A / #FCD34D | 9.3:1 |
| slightly_bearish | #FEE2E2 / #991B1B | 6.8:1 | #2A1212 / #FCA5A5 | 9.3:1 |
| bearish | #B91C1C / #FFFFFF | 6.5:1 | #B91C1C / #FFFFFF | 6.5:1 |
| blood_bath | #7F1D1D / #FFFFFF | 10.0:1 | #7F1D1D / #FFFFFF | 10.0:1 |
| extreme_blood_bath | #450A0A / #FFFFFF, border #EF4444 | 16.1:1 | #450A0A / #FFFFFF, border #F87171 | 16.1:1 |

All text pairs pass AA. The pale fills (slightly bullish, slightly bearish, neutral) are almost the
same as the page background (about 1.1-1.2:1), so those chips also get a 1px border in their text
colour. Without the border they would not read as chips.

## 11. Event log and storage (ClickHouse)

`sr_events` stores one row per change and is kept forever:

| Column | Type | Notes |
|---|---|---|
| trade_date, env, symbol, expiry, side | Date, LowCardinality… | side = S / R |
| ts | DateTime64(3) | |
| kind | Enum8 | BASELINE, LEADER_CHANGE, LEAN_CHANGE, CHALLENGER_ENTER, CHALLENGER_EXIT, RETAKE, CONFUSION_START, CONFUSION_END |
| strike, metric_used | Float64, Enum8(oi, volume) | |
| oi, volume, pct_oi, pct_vol | Float64 | Values for the leader |
| state_code, score, level | LowCardinality, Int8, UInt8 | |
| lean, up_strike, up_pct, down_strike, down_pct | | |
| price, reason, flags | Float64, String, UInt16 | flags: reconstructed, window_exit, … |

`sr_samples` stores one row every `sr_sample_seconds` per side and is kept forever: trade_date,
symbol, expiry, side, ts, leader_strike, leader_pct, three challengers as (strike, pct), and price.
That is about 750 rows per side per day.

**Startup.** The live state is rebuilt from the baseline plus today's `sr_events`:

1. Compute the baseline from the prev_close anchors (OI and volume per strike at the previous
   close). If the anchors were reconstructed, the BASELINE row is flagged `reconstructed`.
2. Replay today's events in order to restore the state, the levels and the confusion timer.
3. Continue live.

Any recorded day's state path can be rebuilt the same way from its baseline and events.

## 12. API

| Endpoint | Returns |
|---|---|
| `GET /api/sr/current?symbol=&expiry=&basis=` | For each side: leader strike, leader_metric, pct_oi and pct_vol, state_code, label, score, level, lean, challenger (strike, pct, trend), up/down micro-bars, and distance from price. At the top level: price, ATM, overall_bias {total, label, token, override}, and confusion {active, minutes, tier}. |
| `GET /api/sr/story?symbol=&expiry=&date=` | `state_path[]` (state, start, duration), `events[]`, `samples[]`, `strike_steps[]` with price, counters (blood bath level, rally level, shifts, flips, time per state, confusion minutes) and the verdict sentence. |
| WS `/live` channel `sr` | Pushed only on a change of state, strike, lean, challenger crossing or bias. |

## 13. UI

**Summary strip (compact).** Each side's card shows:

- the strike;
- the state label in its colour, with its icon;
- the challenger, for example "WTB 82% @ 23,750";
- two micro-bars (up % and down %);
- the distance from price.

The centre card shows price, ATM, the overall bias chip, a confusion timer chip when active, and the
futures ladder.

**Option chain.** The support and resistance rows get:

- a 4px left-edge bar in the side's current state colour;
- an "S" or "R" chip on the strike.

The leader cell stays blue (100%) and challengers at 75% or more stay yellow, as today.

**S/R Story drawer.** Opened from the summary strip, it contains:

- (a) a state-path ribbon from the previous close, with chips such as STRONG → WTB → BLOOD BATH →
  RECOVERY, each with its start time and duration;
- (b) a percentage-decay chart of the leader and its top two challengers, with lines at 75% and
  100%;
- (c) a strike step chart with the price overlaid;
- (d) the event list;
- (e) counters;
- (f) the verdict sentence.

**Alerts.** Browser notifications and Telegram messages on blood bath, extreme blood bath, recovery,
rally and confusion start/end. These are optional, configured in `alerts`.

## 14. Relation to what exists today

The chain page currently marks one level per metric, OI and volume separately (blue, plus dark
yellow for WTT/WTB). This spec replaces that with:

- one combined leader per side, whichever of the OI and volume leaders is nearer to price;
- a window limited to `sr_depth`;
- the tie margin, shift guard and settle rules.

The cell colouring rule stays as it is: blue for the leader, yellow for 75% or more.

The "S/R Story", the futures chart and the `/api/sr/*` endpoints did not exist before. They are new
work under this spec.

## 15. Tests

| Area | Cases |
|---|---|
| Window | Resistance starts at ATM-1 and support at ATM+1; `sr_depth` cut-off; ATM moves and the leader leaves the window |
| Leader | Nearest-to-price wins between the OI and volume leaders; a tie goes to the higher OI |
| Guards | shift_margin_pct; min_hold_seconds; both set to 0 disables them; settle window |
| Challengers | Rises to 100% → old leader at 99.99%, then decays below 75% (EXIT); stays at 75-99%; retakes 100% (RETAKE) |
| Scenarios | Every row of section 5, including S1 (+1), R1 (-1), S3, S2, S7, S8 (level 2), S9 at the same and at a different strike |
| Confusion | Starts after 60 min; badge tiers 1h, 2h, 3h; ends on a shift or a lean; both modes |
| Bias | Each band; blood-bath override; confusion override |
| Persistence | Baseline from prev_close (with the reconstructed flag); restart recovers the state from sr_events; replay of a past day |
| UI | Contrast of every colour token in both themes (automated); icon + text present on every chip |

## 16. Decisions for the owner

These points are not settled by the update text. Proposed defaults are shown and will be built unless
you change them.

| # | Question | Proposed default |
|---|---|---|
| D1 | S_STRONG requires "leader unchanged since baseline or last event". If, after a shift, the lean goes STRONG, does the shift state continue or does the side become STRONG? | It stays in the shift state (rally or blood bath) until another trigger fires |
| D2 | `lean_metric = either`: which value is used? | The higher of pct_oi and pct_vol per strike |
| D3 | Confusion compares S and R leader values. If one leader was picked by OI and the other by volume, they are not comparable. | Always compare OI |
| D4 | Does a resistance shift down while the support is WTT count as anything special? | No, scores simply add |
| D5 | Does the level counter reset at 09:15 each day, or carry over from the previous session? | Reset daily; the state path still starts from the previous close |
| D6 | Neutral colour in dark mode was not specified | #1F2937 fill / #E5E7EB text |
| D7 | Should the dark-yellow "WTT/WTB" cell on the chain (today's rule) remain? | Yes: it marks the challenger that sets the lean |
