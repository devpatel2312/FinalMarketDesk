"""Load and validate config/settings.yaml and config/events.yaml (docs/SPEC.md).

Unknown keys are rejected (extra="forbid") so a typo in the YAML fails at startup, not silently.
"""
from __future__ import annotations

import logging
import math
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

log = logging.getLogger("orderflow.config")
ROOT = Path(__file__).resolve().parents[2]
SETTINGS_PATH = ROOT / "config" / "settings.yaml"
EVENTS_PATH = ROOT / "config" / "events.yaml"


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Sources(_M):
    india: Literal["nubra", "replay"] = "nubra"
    crypto: Literal["binance", "replay"] = "binance"
    replay_date: date | None = None


class Underlyings(_M):
    favourites: list[str]
    stock_exchange: Literal["NSE", "BSE"] = "NSE"
    always_on: list[str] = []
    include_segments: dict[Literal["india", "crypto"], list[str]]


class Weights(_M):
    vol: float = Field(ge=0)
    oi: float = Field(ge=0)
    doi: float = Field(ge=0)
    evt: float = Field(ge=0)


class ExpirySelection(_M):
    max_expiries: int = Field(3, ge=1, le=5)
    weights: Weights
    recompute_minutes: int = Field(15, ge=1)
    event_min_oi_share: float = Field(0.01, ge=0, le=1)
    always_include: list[Literal["nearest", "monthly"]] = ["nearest", "monthly"]


class Forward(_M):
    parity_strikes: int = Field(5, ge=3, le=5)
    weight: Literal["inverse_spread", "equal"] = "inverse_spread"
    fallback: list[Literal["futures", "spot"]] = ["futures", "spot"]


class IVCfg(_M):
    min: float = Field(0.01, gt=0)
    max: float = Field(3.0, gt=0)
    newton_max_iter: int = 20
    bisect_max_iter: int = 60
    tol: float = 1e-7
    sources: list[Literal["mid", "ltp", "smile"]] = ["mid", "ltp", "smile"]

    @model_validator(mode="after")
    def _range(self):
        if self.min >= self.max:
            raise ValueError("pricing.iv.min must be < pricing.iv.max")
        return self


class ImpliedPrice(_M):
    bracket_sd: float = Field(10, gt=0)
    max_iter: int = 60
    tol_points: float = Field(0.01, gt=0)
    anchor_mid: bool = True


class Pricing(_M):
    model: dict[Literal["india", "crypto"], Literal["black76", "bsm"]]
    r: dict[Literal["india", "crypto"], float]
    time_basis: Literal["calendar", "trading"] = "calendar"
    trading_days_per_year: int = 252
    expiry_close: dict[str, str]
    forward: Forward
    iv: IVCfg
    implied_price: ImpliedPrice


class Aggressor(_M):
    rule: Literal["quote_then_tick"] = "quote_then_tick"
    unknown: Literal["split_5050"] = "split_5050"


class OrderFlow(_M):
    mapping_mode: Literal["implied", "strike"] = "implied"
    footprint_price_source: Literal["index_at_trade", "implied"] = "index_at_trade"
    imbalance_ratio: float = Field(3.0, gt=1)
    imbalance_min_dq: float = Field(0, ge=0)
    recompute_ms: int = Field(250, ge=10)
    quantity_unit: Literal["lots", "units"] = "lots"
    timeframes: list[Literal["1m", "3m", "5m", "15m"]]
    aggressor: Aggressor
    buckets: dict[str, float | Literal["auto"]]
    auto_bucket_pct: float = Field(0.0002, gt=0)

    def bucket_for(self, underlying: str, price: float | None = None) -> float:
        """Bucket size for an underlying (see `buckets`); `auto` needs a price."""
        return self._bucket(underlying, price)

    def _bucket(self, underlying: str, price: float | None) -> float:
        """Bucket size in price points for an underlying; `auto` scales with price to a nice step."""
        b = self.buckets.get(underlying.upper(), self.buckets.get("default", "auto"))
        if b != "auto":
            return float(b)
        if not price or price <= 0:
            return 1.0
        raw = price * self.auto_bucket_pct
        mag = 10 ** math.floor(math.log10(raw))
        return min((m * mag for m in (1, 2, 2.5, 5, 10)), key=lambda s: abs(s - raw))


class ProfileCfg(_M):
    margin_source: Literal["estimate", "api"] = "estimate"
    margin_pct: dict[Literal["india", "crypto"], float]
    margin_refresh_min: int = Field(15, ge=1)
    absorption_ratio: float = Field(2.0, gt=1)
    absorption_min_move: dict[str, float]
    top_strikes: int = Field(5, ge=1)
    oi_units: dict[str, Literal["lots", "units"]]

    def min_move_points(self, underlying: str, bucket: float) -> float:
        """Points the index must move for a push; `default` is in buckets, named underlyings in points."""
        if underlying.upper() in self.absorption_min_move:
            return self.absorption_min_move[underlying.upper()]
        return self.absorption_min_move.get("default", 2) * bucket

    def oi_in_lots(self, exchange: str) -> bool:
        return self.oi_units.get(exchange.upper(), self.oi_units.get("default", "units")) == "lots"


class HistoricalApprox(_M):
    enabled: bool = True
    approx_strikes: int = Field(10, ge=1)
    max_days_back: int = Field(20, ge=1)
    requests_per_min: int = Field(30, ge=1, le=60)
    crypto_requests_per_min: int = Field(120, ge=1, le=300)   # Binance option klines (weight 1 each, 400/min IP budget)
    crypto_max_days_back: int = Field(30, ge=1)


class NubraLimits(_M):
    depth_levels: int = Field(20, ge=1, le=20)
    max_depth_instruments: int = 10000
    depth_budget_share: float = Field(0.5, gt=0, le=1)
    subscribe_batch: int = Field(500, ge=1)
    rest_requests_per_sec: float = Field(4, gt=0)
    closed_snapshot_strikes: int = Field(25, ge=1)
    recentre_every_s: float = Field(60, gt=0)
    switch_timeout_s: float = Field(10, gt=0)
    history_requests_per_min: int = Field(60, ge=1)


class BinanceLimits(_M):
    rest_weight_per_min: int = 400
    rest_weight_soft_cap: int = 300
    depth_strikes: int = Field(20, ge=1)
    max_streams_per_connection: int = Field(200, ge=1, le=1024)
    reconnect_before_hours: float = Field(23, gt=0, lt=24)
    recentre_every_s: float = Field(30, gt=0)
    ticker_cache_s: float = Field(10, gt=0)
    live_trades: bool = False      # @optionTrade executions -> live footprint / aggression (off: book + OI only)


class Reconnect(_M):
    initial_s: float = 1
    max_s: float = 30


class Limits(_M):
    nubra: NubraLimits
    binance: BinanceLimits
    reconnect: Reconnect
    stale_after_s: dict[Literal["india_live", "crypto"], float]


class Colors(_M):
    resistance: str
    support: str
    bearish: str
    bullish: str
    imbalance_outline: str
    approx_opacity: float = Field(0.45, ge=0, le=1)
    no_data_marker: str


class UI(_M):
    push_max_per_sec: float = Field(10, gt=0, le=10)
    ladder_flash_ms: int = 400
    ladder_fade_ms: int = 1500
    footprint_min_cell_px: int = 10
    footprint_min_text_px: int = 9
    theme: Literal["dark", "light"] = "dark"
    colors: Colors


class Recording(_M):
    enabled: bool = True
    dir: str = "data/{env}/orderflow"
    snapshot_every_s: float = 1
    rotate: Literal["daily"] = "daily"
    closed_snapshot_cache: bool = True


class Settings(_M):
    sources: Sources
    sessions: dict[str, tuple[str, str]]
    underlyings: Underlyings
    expiry_selection: ExpirySelection
    pricing: Pricing
    orderflow: OrderFlow
    profile: ProfileCfg
    historical_approx: HistoricalApprox
    limits: Limits
    ui: UI
    recording: Recording

    def recording_dir(self, env: str) -> Path:
        return ROOT / self.recording.dir.format(env=env)


class Event(_M):
    date: date
    name: str
    market: Literal["india", "crypto", "all"]
    underlyings: Literal["all"] | list[str] = "all"
    segments: Literal["all"] | list[Literal["INDEX", "STOCK", "COMMODITY", "CRYPTO", "METAL"]] = "all"
    bonus: float = Field(1.0, ge=0, le=1)
    verify: bool = True
    source: str = ""

    @field_validator("underlyings")
    @classmethod
    def _upper(cls, v):
        return v if v == "all" else [u.upper() for u in v]

    def applies_to(self, market: str, underlying: str, segment: str | None = None) -> bool:
        return (self.market in ("all", market)
                and (self.underlyings == "all" or underlying.upper() in self.underlyings)
                and (self.segments == "all" or segment is None or str(segment) in self.segments))


class Events(_M):
    events: list[Event] = []


def load_settings(path: str | Path | None = None) -> Settings:
    p = Path(path or SETTINGS_PATH)
    return Settings.model_validate(yaml.safe_load(p.read_text("utf-8")) or {})


def load_events(path: str | Path | None = None) -> Events:
    p = Path(path or EVENTS_PATH)
    ev = Events.model_validate(yaml.safe_load(p.read_text("utf-8")) or {})
    unverified = [e for e in ev.events if e.verify]
    if unverified:
        log.warning("%d event(s) in %s are still marked verify: true - check their dates: %s",
                    len(unverified), p.name, ", ".join(f"{e.date} {e.name}" for e in unverified))
    return ev
