"""Chain analytics.

STANDARD (implemented + tested): max_pain, pcr, pcr_by_strike.
DESK RULES (implemented + tested): find_level / support_resistance - support & resistance by OI and
by Volume with their type (WTT / WTB / Strong). Mirrors web/src/lib/levels.ts.

PROPRIETARY - FORMULAS TO SUPPLY. These are deliberately NOT invented. Each stub returns a
clearly-marked placeholder so the UI renders; replace the body with your formula. Keep the
signatures - the API (/api/analytics/chain) and the frontend formatter (web/src/lib/analytics.ts)
depend on them:
    scenario_banner(chain)            -> str
    wtt_wtb(chain)                    -> (wtt_pct, wtb_pct)

`chain` everywhere is the dict built by chain.build_chain():
    {"symbol", "expiry", "spot", "future", "basis_price", "atm", "lot_size",
     "rows": [{"strike": float, "ce": leg|None, "pe": leg|None}]}
    leg = {"ltp", "oi", "oi_chg", "volume", "iv", "delta", "gamma", "theta", "vega", "bid", "ask", ...}
"""
from __future__ import annotations

PLACEHOLDER = "formula to supply"


# ----------------------------------------------------------------- standard
def _oi(leg) -> float:
    return float((leg or {}).get("oi") or 0)


def max_pain(rows: list[dict]) -> float | None:
    """Strike at which option writers pay out the least at expiry:
    argmin_K  sum_i CE_OI_i * max(0, K - K_i) + PE_OI_i * max(0, K_i - K)."""
    strikes = [r["strike"] for r in rows]
    if not strikes:
        return None
    best, best_k = None, None
    for k in strikes:
        pain = 0.0
        for r in rows:
            ki = r["strike"]
            pain += _oi(r.get("ce")) * max(0.0, k - ki) + _oi(r.get("pe")) * max(0.0, ki - k)
        if best is None or pain < best:
            best, best_k = pain, k
    return best_k


def pcr(rows: list[dict], field: str = "oi") -> float | None:
    """Put-call ratio of total `field` (oi or volume)."""
    ce = sum(float((r.get("ce") or {}).get(field) or 0) for r in rows)
    pe = sum(float((r.get("pe") or {}).get(field) or 0) for r in rows)
    return pe / ce if ce else None


def pcr_by_strike(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        ce, pe = _oi(r.get("ce")), _oi(r.get("pe"))
        out.append({"strike": r["strike"], "pcr": (pe / ce) if ce else None})
    return out


def level_range(strikes: list[float], atm: float, side: str) -> list[float]:
    """Calls: from one strike BELOW the ATM up to the OTM end. Puts: from one strike ABOVE the ATM down."""
    ks = sorted(strikes)
    if not ks:
        return []
    i = ks.index(atm) if atm in ks else min(range(len(ks)), key=lambda j: abs(ks[j] - atm))
    return ks[max(0, i - 1):] if side == "ce" else ks[:i + 2]


def find_level(rows: list[dict], side: str, field: str, atm: float | None, threshold: float = 75.0) -> dict | None:
    """Resistance (side="ce") / support (side="pe") by `field` ("oi" or "volume").

    The level is the highest value in the range (ties -> the strike closest to the ATM). Type comes
    from the 2nd-highest value in the same range: >= threshold% of the level and above it -> "wtt"
    (weak towards top) on that strike; below it -> "wtb"; otherwise "strong"."""
    if atm is None:
        return None
    val = {r["strike"]: float(r[side][field]) for r in rows
           if r.get(side) and r[side].get(field) is not None}
    rng = level_range(list(val), atm, side)
    closer = lambda k: -abs(k - atm)
    cands = [k for k in rng if val[k] > 0]
    if not cands:
        return None
    best = max(cands, key=lambda k: (val[k], closer(k)))
    rest = [k for k in rng if k != best]
    second = max(rest, key=lambda k: (val[k], closer(k))) if rest else None
    pct = val[second] / val[best] * 100 if second is not None else None
    weak = pct is not None and pct >= threshold
    return {"strike": best, "value": val[best], "type": ("wtt" if second > best else "wtb") if weak else "strong",
            "weak_strike": second if weak else None, "weak_pct": pct if weak else None}


def support_resistance(rows: list[dict], atm: float | None = None, threshold: float = 75.0) -> dict:
    out = {"levels": {"resistance": {f: find_level(rows, "ce", f, atm, threshold) for f in ("oi", "volume")},
                      "support": {f: find_level(rows, "pe", f, atm, threshold) for f in ("oi", "volume")}}}
    r, s = out["levels"]["resistance"]["oi"], out["levels"]["support"]["oi"]
    out.update(resistance=r["strike"] if r else None, support=s["strike"] if s else None,
               resistance_oi=r["value"] if r else 0, support_oi=s["value"] if s else 0)
    return out


# ----------------------------------------------------------------- proprietary stubs
def scenario_banner(chain: dict) -> str:
    """FORMULA TO SUPPLY.
    Return the centred banner text, e.g. "NIFTY IS BOTH SIDE RISKY - Scenario 9".
    Placeholder: a neutral text that says the formula is missing."""
    return f"{chain.get('symbol', '')} - scenario {PLACEHOLDER}"


def wtt_wtb(chain: dict) -> tuple[float | None, float | None]:
    """FORMULA TO SUPPLY.
    Return (WTT %, WTB %) shown as pills at the ends of the spot divider. Placeholder: (None, None)."""
    return None, None


def weak_towards(chain: dict) -> str | None:
    """Resistance (by OI) weakness direction: "top" (WTT), "bottom" (WTB) or None (strong)."""
    lvl = find_level(chain.get("rows", []), "ce", "oi", chain.get("atm"))
    return {"wtt": "top", "wtb": "bottom"}.get(lvl["type"]) if lvl else None


# ----------------------------------------------------------------- bundle
def chain_analytics(chain: dict) -> dict:
    rows = chain.get("rows", [])
    sr = support_resistance(rows, chain.get("atm"))
    wtt, wtb = wtt_wtb(chain)
    return {
        "max_pain": max_pain(rows),
        "pcr": pcr(rows), "pcr_volume": pcr(rows, "volume"), "pcr_by_strike": pcr_by_strike(rows),
        **sr,
        "scenario": scenario_banner(chain), "wtt": wtt, "wtb": wtb, "weak_towards": weak_towards(chain),
        "stubs": ["scenario_banner", "wtt_wtb"],
    }
