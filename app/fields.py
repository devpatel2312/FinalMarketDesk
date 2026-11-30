"""Field catalogue (TASK 5): maps every raw Nubra / Binance payload field onto the chain's field keys.

The catalogue lives in web/src/lib/fields.json - the single source of truth shared with the web app's
column registry. `map_payload(source, payload)` converts one raw message (an SDK struct / pydantic model /
dict) into {field_key: number}:

  * fields listed under sources[source] are renamed and scaled (paise -> rupees, IV fraction -> %, ...)
  * '@id' / '@depth' fields are skipped here (identity, or handled by the depth code)
  * any OTHER numeric field - e.g. one a future SDK version adds - is passed through as
    '<source>_<name>' (nubra_xyz / binance_xyz) so it reaches the chain and appears in the
    'Other' group of the Columns panel without code changes.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

CATALOGUE = Path(__file__).resolve().parents[1] / "web" / "src" / "lib" / "fields.json"


@lru_cache(maxsize=1)
def catalogue() -> dict:
    return json.loads(CATALOGUE.read_text(encoding="utf-8"))


def field_keys() -> set[str]:
    """Every column key the registry knows (static fields + change-from-baseline fields)."""
    c = catalogue()
    keys = {f["key"] for f in c["fields"]}
    for b in c["changes"]["baselines"]:
        for f in c["changes"]["fields"]:
            keys |= {f"{b}_{f}", f"{b}_{f}_pct"}
    return keys


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def _scale(v: float, how: str | None) -> float:
    if how == "paise":
        return v / 100.0
    if how == "ns_ms":          # Nubra timestamps are nanoseconds (some feeds send ms already)
        return int(v / 1_000_000) if v > 1e14 else int(v)
    if how == "iv":             # Nubra IV: fraction (0.1555 = 15.55 %)
        return v * 100 if abs(v) < 5 else v
    if how == "frac_pct":       # Binance: 0.4512 = 45.12 %
        return v * 100
    return v


def _items(payload) -> list[tuple[str, object]]:
    if isinstance(payload, dict):
        return list(payload.items())
    names = getattr(payload, "__struct_fields__", None)          # msgspec.Struct (SDK WebSocket models)
    if names is None and hasattr(type(payload), "model_fields"):  # pydantic (SDK REST models)
        names = list(type(payload).model_fields)
    if names is None:
        names = [k for k in vars(payload) if not k.startswith("_")]
    return [(n, getattr(payload, n, None)) for n in names]


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def map_payload(source: str, payload) -> dict[str, float]:
    spec = catalogue()["sources"][source]
    prefix = source.split(".")[0]
    out: dict[str, float] = {}
    for raw, v in _items(payload):
        if raw.startswith("$"):
            continue
        m = spec.get(raw)
        if m in ("@id", "@depth"):
            continue
        n = _num(v)
        if n is None:
            continue
        if m is None:                                   # unknown field: pass through, shows under "Other"
            out[f"{prefix}_{_snake(raw)}"] = n
            continue
        key, how = (m, None) if isinstance(m, str) else (m["key"], m.get("scale"))
        out[key] = _scale(n, how)
    return out
