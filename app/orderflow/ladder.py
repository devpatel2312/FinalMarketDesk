"""Liquidity ladder: resting delta-weighted quantity per price bucket and side (docs/SPEC.md).

Built from the pricing engine's per-level output (S* or strike per mapping mode, side tag, dq).
Kept per expiry so the per-expiry filter is a cheap merge; the tooltip breakdown (expiry / strike /
CE-PE / raw qty / lots / orders) is computed on demand from the stored pricing arrays.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Iterable

import numpy as np

from .pricing import ExpiryPricing


def bucket_floor(px, size: float):
    """Lower edge of the bucket containing px (float-safe)."""
    return np.round(np.floor(np.asarray(px, float) / size + 1e-9) * size, 6)


@dataclass(slots=True)
class LadderRow:
    price: float               # bucket lower edge, index points
    res_dq: float = 0.0        # RESISTANCE (red): CE ask + PE bid
    sup_dq: float = 0.0        # SUPPORT (green): CE bid + PE ask
    res_qty: float = 0.0       # raw quantity in Ladder.unit (lots by default)
    sup_qty: float = 0.0
    res_orders: float = 0.0    # order count (0 where the venue has none)
    sup_orders: float = 0.0
    levels: int = 0

    def key(self) -> tuple:
        return (round(self.res_dq, 3), round(self.sup_dq, 3), round(self.res_qty, 3), round(self.sup_qty, 3),
                self.res_orders, self.sup_orders)


@dataclass
class _ExpiryTable:
    bucket: np.ndarray          # bucket lower edges (unique, per side)
    res: np.ndarray             # bool
    dq: np.ndarray
    qty: np.ndarray
    orders: np.ndarray
    levels: np.ndarray


@dataclass
class Ladder:
    bucket_size: float
    tables: dict[date, _ExpiryTable] = field(default_factory=dict)
    pricing: dict[date, ExpiryPricing] = field(default_factory=dict)
    lot_size: float = 1.0
    unit: str = "lots"                         # res_qty / sup_qty in lots (default) or units

    def update(self, pricings: Iterable[ExpiryPricing], replace: bool = True) -> None:
        if replace:
            self.tables.clear()
            self.pricing.clear()
        for p in pricings:
            self.pricing[p.expiry] = p
            v = p.lv_valid
            if not v.any():
                self.tables[p.expiry] = _ExpiryTable(*(np.empty(0) for _ in range(6)))
                continue
            b = bucket_floor(p.lv_px[v], self.bucket_size)
            res = p.lv_resistance[v]
            key = np.stack([b, res.astype(float)], axis=1)
            uniq, inv = np.unique(key, axis=0, return_inverse=True)
            inv = inv.ravel()
            agg = lambda w: np.bincount(inv, weights=w, minlength=len(uniq))
            orders = np.nan_to_num(p.lv_orders[v], nan=0.0)
            qty = p.lv_lots if (self.unit == "lots" and p.lv_lots is not None) else p.lv_qty
            self.tables[p.expiry] = _ExpiryTable(uniq[:, 0], uniq[:, 1].astype(bool), agg(p.lv_dq[v]),
                                                 agg(qty[v]), agg(orders), agg(np.ones(v.sum())))

    def view(self, expiries: Iterable[date] | None = None) -> dict[float, LadderRow]:
        """Merged ladder for the given expiries (all when None), keyed by bucket lower edge."""
        rows: dict[float, LadderRow] = {}
        for e, t in self.tables.items():
            if expiries is not None and e not in set(expiries):
                continue
            for i in range(t.bucket.size):
                px = float(t.bucket[i])
                r = rows.get(px) or rows.setdefault(px, LadderRow(px))
                dq, qty, od = float(t.dq[i]), float(t.qty[i]), float(t.orders[i])
                if t.res[i]:
                    r.res_dq += dq; r.res_qty += qty; r.res_orders += od
                else:
                    r.sup_dq += dq; r.sup_qty += qty; r.sup_orders += od
                r.levels += int(t.levels[i])
        return dict(sorted(rows.items()))

    @staticmethod
    def totals(view: dict[float, LadderRow]) -> tuple[float, float]:
        """(total support dq, total resistance dq)."""
        return float(sum(r.sup_dq for r in view.values())), float(sum(r.res_dq for r in view.values()))

    def breakdown(self, bucket_px: float, expiries: Iterable[date] | None = None, limit: int = 50) -> list[dict]:
        """Tooltip: the levels inside one bucket, largest dq first."""
        out = []
        for e, p in self.pricing.items():
            if expiries is not None and e not in set(expiries):
                continue
            v = p.lv_valid & (bucket_floor(p.lv_px, self.bucket_size) == round(bucket_px, 6))
            for j in np.nonzero(v)[0]:
                i = p.lv_opt[j]
                out.append({"expiry": e.isoformat(), "strike": float(p.strike[i]), "type": "CE" if p.is_call[i] else "PE",
                            "book": "ask" if p.lv_ask[j] else "bid",
                            "side": "RESISTANCE" if p.lv_resistance[j] else "SUPPORT",
                            "price": float(p.lv_price[j]), "qty": float(p.lv_qty[j]),
                            "lots": float(p.lv_lots[j]) if p.lv_lots is not None else
                                    (float(p.lv_qty[j] / self.lot_size) if self.lot_size else None),
                            "orders": None if np.isnan(p.lv_orders[j]) else int(p.lv_orders[j]),
                            "dq": float(p.lv_dq[j]), "implied": float(p.lv_implied[j]),
                            "delta": float(p.delta[i]), "iv": float(p.iv[i])})
        out.sort(key=lambda r: -r["dq"])
        return out[:limit]


def diff(old: dict[float, LadderRow], new: dict[float, LadderRow]) -> tuple[list[LadderRow], list[float]]:
    """(changed or added rows, removed bucket prices) - for throttled WS diffs."""
    changed = [r for px, r in new.items() if px not in old or old[px].key() != r.key()]
    removed = [px for px in old if px not in new]
    return changed, removed
