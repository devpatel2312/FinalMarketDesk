"""Black-Scholes pricing and Greeks for European options."""
# Updated by Codex
from __future__ import annotations

import math


def _cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def price_option(
    spot: float,
    strike: float,
    years: float,
    volatility: float,
    rate: float = 0.0,
    dividend_yield: float = 0.0,
    option_type: str = "call",
) -> dict[str, float]:
    """Return theoretical price and Greeks for a European call or put.

    Volatility, rate, and dividend_yield are annual decimals (20% = 0.20).
    Theta is returned per year and per calendar day; vega and rho are per 1
    percentage-point change in volatility and rate, respectively.
    """
    kind = option_type.strip().lower()
    if kind not in {"call", "put"}:
        raise ValueError("option_type must be 'call' or 'put'")
    if not all(math.isfinite(x) for x in (spot, strike, years, volatility, rate, dividend_yield)):
        raise ValueError("all inputs must be finite numbers")
    if spot <= 0 or strike <= 0:
        raise ValueError("spot and strike must be greater than zero")
    if years < 0:
        raise ValueError("years cannot be negative")
    if volatility < 0:
        raise ValueError("volatility cannot be negative")

    call = kind == "call"
    if years == 0:
        intrinsic = max(spot - strike, 0.0) if call else max(strike - spot, 0.0)
        if spot == strike:
            delta = 0.5 if call else -0.5
        elif call:
            delta = 1.0 if spot > strike else 0.0
        else:
            delta = 0.0 if spot > strike else -1.0
        return {"price": intrinsic, "delta": delta, "gamma": 0.0,
                "theta_per_year": 0.0, "theta_per_day": 0.0,
                "vega_per_1pct": 0.0, "rho_per_1pct": 0.0}

    if volatility == 0:
        discounted_spot = spot * math.exp(-dividend_yield * years)
        discounted_strike = strike * math.exp(-rate * years)
        value = max(discounted_spot - discounted_strike, 0.0) if call else max(discounted_strike - discounted_spot, 0.0)
        return {"price": value, "delta": 0.0, "gamma": 0.0,
                "theta_per_year": 0.0, "theta_per_day": 0.0,
                "vega_per_1pct": 0.0, "rho_per_1pct": 0.0}

    root_t = math.sqrt(years)
    sigma_root_t = volatility * root_t
    discounted_spot = spot * math.exp(-dividend_yield * years)
    discounted_strike = strike * math.exp(-rate * years)
    d1 = (math.log(spot / strike) + (rate - dividend_yield + 0.5 * volatility**2) * years) / sigma_root_t
    d2 = d1 - sigma_root_t
    pdf_d1 = _pdf(d1)

    if call:
        price = discounted_spot * _cdf(d1) - discounted_strike * _cdf(d2)
        delta = math.exp(-dividend_yield * years) * _cdf(d1)
        theta = (-discounted_spot * pdf_d1 * volatility / (2 * root_t)
                 - rate * discounted_strike * _cdf(d2)
                 + dividend_yield * discounted_spot * _cdf(d1))
        rho = strike * years * math.exp(-rate * years) * _cdf(d2) / 100
    else:
        price = discounted_strike * _cdf(-d2) - discounted_spot * _cdf(-d1)
        delta = math.exp(-dividend_yield * years) * (_cdf(d1) - 1.0)
        theta = (-discounted_spot * pdf_d1 * volatility / (2 * root_t)
                 + rate * discounted_strike * _cdf(-d2)
                 - dividend_yield * discounted_spot * _cdf(-d1))
        rho = -strike * years * math.exp(-rate * years) * _cdf(-d2) / 100

    gamma = math.exp(-dividend_yield * years) * pdf_d1 / (spot * sigma_root_t)
    vega = discounted_spot * pdf_d1 * root_t / 100
    return {"price": max(price, 0.0), "delta": delta, "gamma": gamma,
            "theta_per_year": theta, "theta_per_day": theta / 365.0,
            "vega_per_1pct": vega, "rho_per_1pct": rho}
