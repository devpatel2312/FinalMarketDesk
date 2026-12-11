"""Command-line Black-Scholes calculator for a European option."""
# Updated by Codex
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.black_scholes import price_option


def main() -> int:
    parser = argparse.ArgumentParser(description="Estimate a European option price and Greeks.")
    parser.add_argument("--type", choices=("call", "put"), required=True, dest="option_type")
    parser.add_argument("--spot", type=float, required=True, help="underlying price")
    parser.add_argument("--strike", type=float, required=True)
    parser.add_argument("--days", type=float, required=True, help="calendar days to expiry")
    parser.add_argument("--volatility", type=float, required=True, help="annual volatility in percent, e.g. 20")
    parser.add_argument("--rate", type=float, default=0.0, help="annual risk-free rate in percent (default: 0)")
    parser.add_argument("--dividend", type=float, default=0.0, help="annual dividend yield in percent (default: 0)")
    args = parser.parse_args()

    try:
        result = price_option(
            spot=args.spot,
            strike=args.strike,
            years=args.days / 365.0,
            volatility=args.volatility / 100.0,
            rate=args.rate / 100.0,
            dividend_yield=args.dividend / 100.0,
            option_type=args.option_type,
        )
    except ValueError as exc:
        parser.error(str(exc))

    print(f"European {args.option_type} theoretical price: {result['price']:.4f}")
    print(f"Delta: {result['delta']:.6f}")
    print(f"Gamma: {result['gamma']:.8f}")
    print(f"Theta: {result['theta_per_day']:.6f} per day ({result['theta_per_year']:.4f} per year)")
    print(f"Vega:  {result['vega_per_1pct']:.6f} per 1 volatility point")
    print(f"Rho:   {result['rho_per_1pct']:.6f} per 1 rate point")
    print("Model estimate only; actual market prices can differ.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
