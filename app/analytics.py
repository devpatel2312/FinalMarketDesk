"""Chain analytics shown with the option chain: max pain and put/call ratios.

Support / resistance is not here: it is the S/R engine (app/sr_engine.py, docs/SR_SPEC.md).
`rows` is chain["rows"]: [{"strike": float, "ce": leg | None, "pe": leg | None}].
"""
from __future__ import annotations


def _v(leg, field: str = "oi") -> float:
    return float((leg or {}).get(field) or 0)


def max_pain(rows: list[dict]) -> float | None:
    """Strike at which option writers pay out the least at expiry:
    argmin_K  sum_i CE_OI_i * max(0, K - K_i) + PE_OI_i * max(0, K_i - K)."""
    best_k, best = None, None
    for r in rows:
        k = r["strike"]
        pain = sum(_v(x.get("ce")) * max(0.0, k - x["strike"]) + _v(x.get("pe")) * max(0.0, x["strike"] - k) for x in rows)
        if best is None or pain < best:
            best_k, best = k, pain
    return best_k


def pcr(rows: list[dict], field: str = "oi") -> float | None:
    ce = sum(_v(r.get("ce"), field) for r in rows)
    pe = sum(_v(r.get("pe"), field) for r in rows)
    return pe / ce if ce else None


def pcr_by_strike(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        ce, pe = _v(r.get("ce")), _v(r.get("pe"))
        out.append({"strike": r["strike"], "pcr": (pe / ce) if ce else None})
    return out


def chain_analytics(rows: list[dict]) -> dict:
    return {"max_pain": max_pain(rows), "pcr": pcr(rows), "pcr_volume": pcr(rows, "volume"),
            "pcr_by_strike": pcr_by_strike(rows)}
