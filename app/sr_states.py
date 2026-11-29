"""THE editable table for the support/resistance engine (docs/sr-engine-spec.md sections 5 and 8).

Change a score, label, colour token or icon here - nothing else in the code hard-codes them.
Colour tokens map to colours in web/src/lib/srTokens.ts (light + dark, WCAG AA checked).
Icons: up, up2, up3, down, down2, down3, steady, both, recover, relapse, warn_down, warn_down2.
"""
from __future__ import annotations

# code: (score, label, colour token, icon)
STATES: dict[str, tuple[int, str, str, str]] = {
    # ---------------- support (puts)
    "S_STRONG":       (+1, "Strong support", "slightly_bullish", "steady"),
    "S_WTT":          (+2, "Support WTT", "bullish", "up"),
    "S_WTB":          (-2, "Support WTB", "bearish", "down"),
    "S_BOTH":         (0, "Support contested", "neutral", "both"),
    "S_SHIFT_UP":     (+3, "Rally", "bullish", "up2"),
    "S_RALLY_X":      (+4, "Extreme rally", "extreme_bullish", "up3"),
    "S_BLOOD_BATH":   (-3, "Blood bath", "blood_bath", "warn_down"),
    "S_BLOOD_BATH_X": (-4, "Extreme blood bath", "extreme_blood_bath", "warn_down2"),
    "S_RECOVERY":     (+2, "Recovery", "bullish", "recover"),
    "S_RELAPSE":      (-2, "Relapse", "bearish", "relapse"),
    # ---------------- resistance (calls) - market meaning kept: a weakening cap is bullish
    "R_STRONG":       (-1, "Strong resistance", "slightly_bearish", "steady"),
    "R_WTT":          (+2, "Resistance WTT", "bullish", "up"),
    "R_WTB":          (-2, "Resistance WTB", "bearish", "down"),
    "R_BOTH":         (0, "Resistance contested", "neutral", "both"),
    "R_SHIFT_UP":     (+3, "Breakout", "bullish", "up2"),
    "R_BREAKOUT_X":   (+4, "Extreme breakout", "extreme_bullish", "up3"),
    "R_SHIFT_DOWN":   (-3, "Cap down", "bearish", "down2"),
    "R_CAP_DOWN_X":   (-4, "Extreme cap down", "blood_bath", "warn_down2"),
    "R_RECOVERY":     (+2, "Cap lifting", "bullish", "recover"),
    "R_RELAPSE":      (-2, "Cap relapse", "bearish", "relapse"),
}

# role -> state code suffix, per side (the engine works with roles; this maps them to codes)
ROLES: dict[str, dict[str, str]] = {
    "S": {"strong": "S_STRONG", "wtt": "S_WTT", "wtb": "S_WTB", "both": "S_BOTH",
          "shift_up": "S_SHIFT_UP", "up_x": "S_RALLY_X", "shift_down": "S_BLOOD_BATH",
          "down_x": "S_BLOOD_BATH_X", "recovery": "S_RECOVERY", "relapse": "S_RELAPSE"},
    "R": {"strong": "R_STRONG", "wtt": "R_WTT", "wtb": "R_WTB", "both": "R_BOTH",
          "shift_up": "R_SHIFT_UP", "up_x": "R_BREAKOUT_X", "shift_down": "R_SHIFT_DOWN",
          "down_x": "R_CAP_DOWN_X", "recovery": "R_RECOVERY", "relapse": "R_RELAPSE"},
}

# overall bias bands: (minimum total, label, colour token, icon) - first match from the top wins
BIAS_BANDS: list[tuple[int, str, str, str]] = [
    (6, "Extreme bullish", "extreme_bullish", "up3"),
    (3, "Bullish", "bullish", "up2"),
    (1, "Slightly bullish", "slightly_bullish", "up"),
    (0, "Neutral", "neutral", "steady"),
    (-2, "Slightly bearish", "slightly_bearish", "down"),
    (-5, "Bearish", "bearish", "down2"),
    (-10**9, "Extreme bearish", "blood_bath", "down3"),
]

# events that raise an alert (browser + Telegram) when they produce these states / kinds
ALERT_STATES = {"S_BLOOD_BATH": "blood_bath", "S_BLOOD_BATH_X": "extreme_blood_bath",
                "S_RECOVERY": "recovery", "S_SHIFT_UP": "rally", "S_RALLY_X": "rally"}


def state_info(code: str) -> dict:
    score, label, token, icon = STATES[code]
    return {"code": code, "score": score, "label": label, "token": token, "icon": icon}


def bias(total: int) -> dict:
    for lo, label, token, icon in BIAS_BANDS:
        if total >= lo:
            return {"total": total, "label": label, "token": token, "icon": icon, "override": None}
    raise AssertionError("unreachable")
