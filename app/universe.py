"""Subscription universe (rebuilt daily at 08:30 IST) and the Nubra WebSocket plan. Pure functions.

  * NSE/BSE indices: index, futures (current + next + far), options of every active expiry, all strikes
  * Nifty 50 / Bank Nifty stocks: stock, futures, options of the nearest expiry - every strike (OI / volume for
    support / resistance); only ATM +/- N get an order book
  * With `option_strikes` = N (config [chain] strikes) only ATM +/- N strikes are subscribed, and with
    `current_expiry_only` only the nearest expiry plus the ones opened by the user (`extra_expiries`)
  * MCX commodities: futures and options of the nearest `option_expiries` expiries, all strikes
Every other contract except the index gets the full order book (`depth.max_levels`), within Nubra's limit.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .futures import one_exchange
from .models import Instrument
from .tradingcal import active_expiries


@dataclass
class Universe:
    instruments: list[Instrument]
    active_expiries: dict[str, list[str]]           # underlying -> subscribed expiries (iso dates)
    depth_count: int = 0
    warnings: list[str] = field(default_factory=list)
    no_depth: set[str] = field(default_factory=set)      # subscribed for OI / volume only
    listed_expiries: dict[str, list[str]] = field(default_factory=dict)      # what the expiry dropdown offers
    windows: dict[str, tuple[float | None, float]] = field(default_factory=dict)  # underlying -> (centre price, strike step)

    def off_centre(self, underlying: str, price: float | None, steps: float = 2) -> bool:
        """The price has moved more than `steps` strikes away from the middle of the subscribed strikes."""
        if not price or underlying not in self.windows:
            return False
        centre, step = self.windows[underlying]
        return centre is None or abs(price - centre) > steps * step

    def ids(self) -> set[str]:
        return {i.instrument_id for i in self.instruments}

    def subscription_key(self) -> tuple:
        """Changes only when the Nubra subscription set changes (the feed reconnects with an overlap)."""
        return tuple(sorted((i.instrument_id, i.depth_levels) for i in self.instruments))


def _nearest(strikes: list[float], price: float | None) -> int:
    if not strikes:
        return 0
    if price is None:
        return len(strikes) // 2
    return min(range(len(strikes)), key=lambda i: abs(strikes[i] - price))


def build_india(master: list[Instrument], cfg: dict, now: datetime, spot: dict[str, float], depth_cfg: dict) -> Universe:
    indices = list(cfg.get("indices", []))
    commodities = list(cfg.get("commodities", []))
    stocks = sorted(set(cfg.get("nifty50", [])) | set(cfg.get("banknifty", [])))
    n_fut = int(cfg.get("futures_expiries", 3))
    per_symbol = cfg.get("futures_by_symbol")        # {underlying: how many futures}; None = n_fut for all
    n_stock_exp = int(cfg.get("stock_option_expiries", 1))
    stock_k = int(cfg.get("stock_option_strikes", 10))
    n_mcx_exp = int(cfg.get("mcx_option_expiries", 2))
    roll_on = cfg.get("roll_on", "last_expiry_day")
    today = now.date()
    warnings: list[str] = []

    by_kind: dict[str, list[Instrument]] = {}
    for i in master:
        by_kind.setdefault(i.kind, []).append(i)
    have_stock = {i.underlying for i in by_kind.get("stock", [])}
    missing = [s for s in stocks if s not in have_stock]
    if missing:
        warnings.append(f"not in instrument master (skipped): {', '.join(missing)}")
    stock_set = set(stocks) - set(missing)

    chosen = [i for i in by_kind.get("index", []) if i.underlying in indices]
    chosen += [i for i in by_kind.get("stock", []) if i.underlying in stock_set]
    futs: dict[str, list[Instrument]] = {}
    for f in by_kind.get("future", []):
        if f.underlying in indices or f.underlying in stock_set or f.underlying in commodities:
            if f.expiry >= today and (f.exchange == "MCX") == (f.underlying in commodities):
                futs.setdefault(f.underlying, []).append(f)
    for u, lst in futs.items():
        n = n_fut if per_symbol is None else per_symbol.get(u, 0)
        chosen += sorted(one_exchange(lst), key=lambda x: x.expiry)[:n]

    opts: dict[str, list[Instrument]] = {}
    for o in by_kind.get("option", []):
        opts.setdefault(o.underlying, []).append(o)
    active: dict[str, list[str]] = {}
    listed: dict[str, list[str]] = {}
    windows: dict[str, tuple[float | None, float]] = {}
    near_n = int(cfg.get("option_strikes") or 0)                  # 0 = every strike
    current_only, extra = bool(cfg.get("current_expiry_only")), cfg.get("extra_expiries") or {}

    def follow(u: str, lst: list[Instrument], exps: list) -> tuple[list, list[Instrument]]:
        """(subscribed expiries, their options inside the strike window)"""
        listed[u] = [e.isoformat() for e in exps]
        if current_only:
            exps = [e for k, e in enumerate(exps) if k == 0 or e.isoformat() in extra.get(u, ())]
        out = [o for o in lst if o.expiry in set(exps)]
        if near_n and out and u not in (cfg.get("all_strikes") or ()):
            px = spot.get(u) or next((o.meta.get("underlying_prev_close") for o in out if o.meta.get("underlying_prev_close")), None)
            ks = [o.strike for o in out]
            if px and not min(ks) <= px <= max(ks):      # a previous close in another unit (MCX SILVER): not usable
                px = None                                # middle strike until the first real price re-centres it
            keep: set[tuple] = set()
            for e in exps:
                strikes = sorted({o.strike for o in out if o.expiry == e})
                c = _nearest(strikes, px)
                near = strikes[max(0, c - near_n): c + near_n + 1]
                keep |= {(e, k) for k in near}
                if u not in windows and len(near) > 1:
                    windows[u] = (px, (near[-1] - near[0]) / (len(near) - 1))
            out = [o for o in out if (o.expiry, o.strike) in keep]
        return exps, out

    no_depth: set[str] = set()
    for u, lst in opts.items():
        if u in indices:
            exps = active_expiries([o.expiry for o in lst], now, roll_on)
            exps, opts_u = follow(u, lst, exps)
            chosen += opts_u
        elif u in commodities:
            exps = sorted({o.expiry for o in lst if o.exchange == "MCX" and o.expiry >= today})[:n_mcx_exp]
            exps, opts_u = follow(u, [o for o in lst if o.exchange == "MCX"], exps)
            chosen += opts_u
        elif u in stock_set:
            exps = sorted({o.expiry for o in lst if o.expiry >= today})[:n_stock_exp]
            exps, lst = follow(u, lst, exps)
            px = spot.get(u) or next((o.meta.get("underlying_prev_close") for o in lst if o.meta.get("underlying_prev_close")), None)
            for e in exps:
                strikes = sorted({o.strike for o in lst if o.expiry == e})
                c = _nearest(strikes, px)
                book = set(strikes[max(0, c - stock_k): c + stock_k + 1])
                for o in lst:
                    if o.expiry == e:
                        chosen.append(o)
                        if o.strike not in book:
                            no_depth.add(o.instrument_id)
        else:
            continue
        active[u] = [e.isoformat() for e in exps]
    for c in commodities:
        if c not in active:
            warnings.append(f"MCX {c}: no options in the instrument master")

    u = Universe(chosen, active, warnings=warnings, no_depth=no_depth, listed_expiries=listed, windows=windows)
    assign_depth(u, depth_cfg)
    return u


def assign_depth(u: Universe, depth_cfg: dict) -> None:
    """Full book for every contract (index excluded), trimmed to Nubra's per-session limit: options are
    dropped farthest-expiry first when the limit is exceeded."""
    levels = int(depth_cfg.get("max_levels", 20))
    limit = int(depth_cfg.get("max_instruments", 10000))
    cands = []
    for i in u.instruments:
        i.depth_levels = 0 if i.kind == "index" or i.instrument_id in u.no_depth else levels
        if i.depth_levels:
            cands.append(i)
    if len(cands) > limit:
        cands.sort(key=lambda i: (i.kind == "option", i.expiry or datetime.min.date()))
        for i in cands[limit:]:
            i.depth_levels = 0
        u.warnings.append(f"depth subscriptions {len(cands)} exceed Nubra limit {limit}; dropped {len(cands) - limit} options")
        cands = cands[:limit]
    u.depth_count = len(cands)


@dataclass
class Shard:
    """One Nubra WebSocket connection (depth level is a per-connection setting)."""
    name: str
    index_symbols: list[tuple[str, str]] = field(default_factory=list)   # (symbol, exchange)
    option_chains: list[tuple[str, str, str]] = field(default_factory=list)  # (asset, YYYYMMDD, exchange)
    orderbook_ref_ids: list[int] = field(default_factory=list)
    greeks_ref_ids: list[int] = field(default_factory=list)
    depth_levels: int = 20


def plan_shards(u: Universe, per_shard: int = 2500) -> list[Shard]:
    meta = Shard("meta")
    seen = set()
    for i in u.instruments:
        if i.kind in ("index", "stock"):
            meta.index_symbols.append((i.symbol, i.exchange))
        if i.kind == "option":
            key = (i.underlying, i.expiry.strftime("%Y%m%d"), i.exchange)
            if key not in seen:
                seen.add(key)
                meta.option_chains.append(key)
        if i.kind in ("option", "future") and i.ref_id is not None:
            meta.greeks_ref_ids.append(i.ref_id)
    shards = [meta]
    by_levels: dict[int, list[int]] = {}
    for i in u.instruments:
        if i.depth_levels and i.ref_id is not None:
            by_levels.setdefault(i.depth_levels, []).append(i.ref_id)
    for lv, refs in sorted(by_levels.items(), reverse=True):
        for n, k in enumerate(range(0, len(refs), per_shard)):
            shards.append(Shard(f"depth{lv}-{n}", orderbook_ref_ids=refs[k:k + per_shard], depth_levels=lv))
    return shards
