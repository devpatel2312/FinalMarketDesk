"""What the order-flow feed subscribes to: which expiry and how many strikes around ATM (Settings page and the
chart's expiry bar). One default plus optional per-symbol overrides, saved as JSON so they survive a restart.

    expiry   "current" (nearest only, the default) | "smart" (scored selection) | "YYYY-MM-DD" (per symbol only)
    strikes  N = ATM plus N strikes above and N below, per expiry | "all"
"""
from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path

log = logging.getLogger("orderflow.feed")
CURRENT, SMART, ALL = "current", "smart", "all"
DEFAULTS = {"expiry": CURRENT, "strikes": 10}
MAX_STRIKES = 200


def check_expiry(v, allow_date: bool) -> str:
    if v in (CURRENT, SMART):
        return v
    if allow_date and isinstance(v, str):
        try:
            return date.fromisoformat(v).isoformat()
        except ValueError:
            pass
    raise ValueError("expiry must be current or smart" + (", or a date (YYYY-MM-DD)" if allow_date else ""))


def check_strikes(v) -> int | str:
    if v == ALL or (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= MAX_STRIKES):
        return v
    raise ValueError(f"strikes must be 1 to {MAX_STRIKES}, or all")


class FeedPrefs:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.default: dict = dict(DEFAULTS)
        self.symbols: dict[str, dict] = {}
        if self.path.exists():
            try:
                d = json.loads(self.path.read_text("utf-8"))
                default = self._clean(d.get("default") or {}, False)
                symbols = {str(u).upper(): self._clean(c, True) for u, c in (d.get("symbols") or {}).items()}
                self.default, self.symbols = DEFAULTS | default, symbols
            except (ValueError, AttributeError, OSError) as e:
                log.warning("%s is not readable (%s) - using the defaults", self.path, e)

    @staticmethod
    def _clean(c: dict, allow_date: bool) -> dict:
        out = {}
        if "expiry" in c:
            out["expiry"] = check_expiry(c["expiry"], allow_date)
        if "strikes" in c:
            out["strikes"] = check_strikes(c["strikes"])
        return out

    def get(self, underlying: str) -> dict:
        return self.default | self.symbols.get(underlying.upper(), {})

    def to_dict(self) -> dict:
        return {"default": self.default, "symbols": self.symbols}

    def update(self, symbol: str | None, change: dict) -> None:
        """Change the default (symbol None) or one symbol's override; ValueError on a bad value."""
        new = self._clean(change, symbol is not None)
        if symbol is None:
            self._save(self.default | new, self.symbols)
        else:
            u = symbol.upper()
            self._save(self.default, self.symbols | {u: self.symbols.get(u, {}) | new})

    def reset(self, symbol: str) -> None:
        self._save(self.default, {u: c for u, c in self.symbols.items() if u != symbol.upper()})

    def _save(self, default: dict, symbols: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"default": default, "symbols": symbols}, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)
        self.default, self.symbols = default, symbols
