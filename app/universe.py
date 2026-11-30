"""Universe building (rebuilt daily at 08:30 IST) and the Nubra subscription plan.

Pure functions: everything comes in as arguments so the rules are unit-tested.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from .models import Instrument
from .tradingcal import active_expiries

log = logging.getLogger("universe")


class DepthLimitExceeded(RuntimeError):
    pass


@dataclass
class Universe:
    instruments: list[Instrument]
    active_expiries: dict[str, list[str]]           # underlying -> iso dates
    depth_count: int = 0
    depth_limit: int = 10000
    trimmed: int = 0
    warnings: list[str] = field(default_factory=list)

    def ids(self) -> set[str]:
        return {i.instrument_id for i in self.instruments}

    def subscription_key(self) -> tuple:
        """Changes only when the Nubra subscription set changes -> triggers overlap reconnect."""
        return tuple(sorted((i.instrument_id, i.depth_levels) for i in self.instruments if i.source == "nubra"))


def _nearest(strikes: list[float], spot: float | None) -> int:
    if not strikes:
        return 0
    if spot is None:
        return len(strikes) // 2
    return min(range(len(strikes)), key=lambda i: abs(strikes[i] - spot))


def build_india(master: list[Instrument], cfg: dict, now: datetime, spot: dict[str, float],
                depth_cfg: dict) -> Universe:
    india = cfg
    indices = list(india.get("indices", []))
    stocks = sorted(set(india.get("nifty50", [])) | set(india.get("banknifty", [])))
    n_fut = int(india.get("futures_expiries", 3))
    n_stock_exp = int(india.get("stock_option_expiries", 1))
    stock_k = int(india.get("stock_option_strikes", 10))
    roll_on = india.get("roll_on", "last_expiry_day")
    warnings: list[str] = []

    by_kind: dict[str, list[Instrument]] = {}
    for i in master:
        by_kind.setdefault(i.kind, []).append(i)

    chosen: list[Instrument] = []
    have_stock = {i.underlying for i in by_kind.get("stock", [])}
    missing = [s for s in stocks if s not in have_stock]
    if missing:
        warnings.append(f"not in instrument master (skipped): {', '.join(missing)}")
    stock_set = set(stocks) - set(missing)

    chosen += [i for i in by_kind.get("index", []) if i.underlying in indices]
    chosen += [i for i in by_kind.get("stock", []) if i.underlying in stock_set]

    # futures: current + next + far for indices and stocks
    futs: dict[str, list[Instrument]] = {}
    for f in by_kind.get("future", []):
        if (f.underlying in indices or f.underlying in stock_set) and f.expiry >= now.date():
            futs.setdefault(f.underlying, []).append(f)
    for u, lst in futs.items():
        chosen += sorted(lst, key=lambda x: x.expiry)[:n_fut]

    # options
    opts: dict[str, list[Instrument]] = {}
    for o in by_kind.get("option", []):
        opts.setdefault(o.underlying, []).append(o)
    active: dict[str, list[str]] = {}
    for u, lst in opts.items():
        if u in indices:
            exps = active_expiries([o.expiry for o in lst], now, roll_on)
            active[u] = [e.isoformat() for e in exps]
            chosen += [o for o in lst if o.expiry in set(exps)]
        elif u in stock_set:
            exps = sorted({o.expiry for o in lst if o.expiry >= now.date()})[:n_stock_exp]
            active[u] = [e.isoformat() for e in exps]
            px = spot.get(u) or next((o.meta.get("underlying_prev_close") for o in lst
                                      if o.meta.get("underlying_prev_close")), None)
            for e in exps:
                strikes = sorted({o.strike for o in lst if o.expiry == e})
                c = _nearest(strikes, px)
                keep = set(strikes[max(0, c - stock_k): c + stock_k + 1])
                chosen += [o for o in lst if o.expiry == e and o.strike in keep]

    u = Universe(chosen, active, warnings=warnings)
    assign_depth(u, depth_cfg, spot)
    return u


def depth_priority(i: Instrument, atm_rank: int | None, exp_rank: int | None) -> int:
    """Lower = more important (kept first when the 10,000 limit forces a trim)."""
    if i.kind in ("future", "stock"):
        return 0
    if i.kind == "option":
        return 1 + (exp_rank or 0) * 100 + (atm_rank or 0)
    return 10_000


def assign_depth(u: Universe, depth_cfg: dict, spot: dict[str, float]) -> None:
    # all_levels (default): every subscribed contract gets the deepest book Nubra provides (`max_levels`,
    # 20 documented, raised automatically when the startup probe sees deeper books). all_levels = false
    # restores the old tiers: full_levels near the money, reduced_levels elsewhere.
    cap = int(depth_cfg.get("max_levels", 20))
    all20 = bool(depth_cfg.get("all_levels", depth_cfg.get("all_20", False)))
    full = cap if all20 else int(depth_cfg.get("full_levels", cap))
    reduced = int(depth_cfg.get("reduced_levels", 5))
    atm_n = int(depth_cfg.get("full_atm_strikes", 20))
    near_n = int(depth_cfg.get("full_nearest_expiries", 2))
    limit = int(depth_cfg.get("max_instruments", 10000))
    on_overflow = depth_cfg.get("on_overflow", "trim")
    full, reduced = min(full, cap), min(reduced, cap)

    # ranks for options: distance from ATM in strikes, and expiry order
    groups: dict[str, list[Instrument]] = {}
    for i in u.instruments:
        if i.kind == "option" and i.source == "nubra":
            groups.setdefault(i.underlying, []).append(i)
    index_names = {x.underlying for x in u.instruments if x.kind == "index"}
    ranks: dict[str, tuple[int, int]] = {}
    for und, lst in groups.items():
        exps = sorted({o.expiry for o in lst})
        for ei, e in enumerate(exps):
            strikes = sorted({o.strike for o in lst if o.expiry == e})
            px = spot.get(und) or next((o.meta.get("underlying_prev_close") for o in lst
                                        if o.meta.get("underlying_prev_close")), None)
            c = _nearest(strikes, px)
            pos = {k: abs(j - c) for j, k in enumerate(strikes)}
            for o in lst:
                if o.expiry == e:
                    ranks[o.instrument_id] = (pos[o.strike], ei)

    cands = []
    for i in u.instruments:
        if i.source != "nubra" or i.kind == "index":
            i.depth_levels = 0
            continue
        if i.kind in ("future", "stock"):
            i.depth_levels = full
        elif i.kind == "option":
            atm_r, exp_r = ranks.get(i.instrument_id, (999, 999))
            is_full = all20 or (i.underlying in index_names and exp_r < near_n and atm_r <= atm_n)
            i.depth_levels = full if is_full else reduced
        cands.append(i)

    u.depth_limit = limit
    if len(cands) > limit:
        msg = f"depth subscriptions {len(cands)} exceed Nubra limit {limit}"
        if on_overflow == "refuse":
            raise DepthLimitExceeded(msg + " (depth.on_overflow = refuse)")
        cands.sort(key=lambda i: depth_priority(i, *ranks.get(i.instrument_id, (999, 999))))
        for i in cands[limit:]:
            i.depth_levels = 0
        u.trimmed = len(cands) - limit
        u.warnings.append(msg + f"; trimmed {u.trimmed} lowest-priority (far OTM / far expiry) options")
        cands = cands[:limit]
    elif len(cands) > 0.9 * limit:
        u.warnings.append(f"depth subscriptions {len(cands)} are above 90% of the {limit} limit")
    u.depth_count = len(cands)


def check_depth_cap(n: int, limit: int = 10000) -> None:
    if n > limit:
        raise DepthLimitExceeded(f"{n} depth subscriptions > {limit} allowed per Nubra session")


@dataclass
class Shard:
    """One Nubra WebSocket connection. Depth level is a per-connection setting, so shards are
    grouped by levels; large groups are split to keep each connection's load bounded."""
    name: str
    index_symbols: list[tuple[str, str]] = field(default_factory=list)   # (symbol, exchange)
    option_chains: list[tuple[str, str, str]] = field(default_factory=list)  # (asset, YYYYMMDD, exchange)
    orderbook_ref_ids: list[int] = field(default_factory=list)
    greeks_ref_ids: list[int] = field(default_factory=list)
    depth_levels: int = 20


def plan_shards(u: Universe, per_shard: int = 2500) -> list[Shard]:
    nubra = [i for i in u.instruments if i.source == "nubra"]
    shards: list[Shard] = []
    meta = Shard("meta")
    for i in nubra:
        if i.kind in ("index", "stock"):
            meta.index_symbols.append((i.symbol, i.exchange))
    seen = set()
    for i in nubra:
        if i.kind == "option":
            key = (i.underlying, i.expiry.strftime("%Y%m%d"), i.exchange)
            if key not in seen:
                seen.add(key)
                meta.option_chains.append(key)
        if i.kind in ("option", "future") and i.ref_id is not None:
            meta.greeks_ref_ids.append(i.ref_id)
    shards.append(meta)
    by_levels: dict[int, list[int]] = {}
    for i in nubra:
        if i.depth_levels and i.ref_id is not None:
            by_levels.setdefault(i.depth_levels, []).append(i.ref_id)
    for lv, refs in sorted(by_levels.items(), reverse=True):
        for n, k in enumerate(range(0, len(refs), per_shard)):
            shards.append(Shard(f"depth{lv}-{n}", orderbook_ref_ids=refs[k:k + per_shard], depth_levels=lv))
    return shards
