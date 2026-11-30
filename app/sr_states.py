"""Support / resistance state codes (docs/SR_SPEC.md section 2).

The backend only names the states and gives each a score (used by the overall bias). Colours,
badges and arrows live in ONE place for the UI: web/src/lib/states.ts.
"""
from __future__ import annotations

# code: (score, label)
STATES: dict[str, tuple[int, str]] = {
    # ---------------- support (puts)
    "S_STRONG":         (+1, "Strong support"),
    "S_WTT":            (+2, "Support WTT"),
    "S_SHIFT_UP":       (+3, "Support shift up (bottom to top)"),
    "S_SHIFT_UP_WTT":   (+4, "Support shift up + WTT"),
    "S_WTB":            (-2, "Support WTB"),
    "S_SHIFT_DOWN":     (-3, "Support shift down (top to bottom)"),
    "S_SHIFT_DOWN_WTB": (-4, "Support shift down + WTB"),
    # ---------------- resistance (calls) - same meaning, only STRONG differs (a holding cap is bearish)
    "R_STRONG":         (-1, "Strong resistance"),
    "R_WTT":            (+2, "Resistance WTT"),
    "R_SHIFT_UP":       (+3, "Resistance shift up (bottom to top)"),
    "R_SHIFT_UP_WTT":   (+4, "Resistance shift up + WTT"),
    "R_WTB":            (-2, "Resistance WTB"),
    "R_SHIFT_DOWN":     (-3, "Resistance shift down (top to bottom)"),
    "R_SHIFT_DOWN_WTB": (-4, "Resistance shift down + WTB"),
}

# role -> state code, per side (the engine works with roles)
ROLES: dict[str, dict[str, str]] = {
    side: {"strong": f"{side}_STRONG", "wtt": f"{side}_WTT", "wtb": f"{side}_WTB",
           "shift_up": f"{side}_SHIFT_UP", "shift_up_lean": f"{side}_SHIFT_UP_WTT",
           "shift_down": f"{side}_SHIFT_DOWN", "shift_down_lean": f"{side}_SHIFT_DOWN_WTB"}
    for side in ("S", "R")
}

# overall bias bands: (minimum total, label) - first match from the top wins
BIAS_BANDS: list[tuple[int, str]] = [
    (6, "Extreme bullish"), (3, "Bullish"), (1, "Slightly bullish"), (0, "Neutral"),
    (-2, "Slightly bearish"), (-5, "Bearish"), (-10**9, "Extreme bearish"),
]

# states that raise an alert (browser + Telegram) when entered: code -> alert kind
ALERT_STATES = {"S_SHIFT_DOWN": "support_shift_down", "S_SHIFT_DOWN_WTB": "support_shift_down",
                "S_SHIFT_UP": "support_shift_up", "S_SHIFT_UP_WTT": "support_shift_up",
                "R_SHIFT_UP": "resistance_shift_up", "R_SHIFT_UP_WTT": "resistance_shift_up",
                "R_SHIFT_DOWN": "resistance_shift_down", "R_SHIFT_DOWN_WTB": "resistance_shift_down"}


def state_info(code: str) -> dict:
    score, label = STATES[code]
    return {"code": code, "score": score, "label": label}


def bias(total: int) -> dict:
    for lo, label in BIAS_BANDS:
        if total >= lo:
            return {"total": total, "label": label, "override": None}
    raise AssertionError("unreachable")
