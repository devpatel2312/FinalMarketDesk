"""Instrument master: loaded from Nubra (or mock), cached per env with an env tag.

PROD and UAT use different ref_ids. The cache lives under data/<ENV>/ and carries the env inside;
loading a cache whose env disagrees with the running env raises EnvMismatch.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import date
from pathlib import Path

from .models import Instrument, future_id, option_id

log = logging.getLogger("instruments")
PAISE = 100.0


class EnvMismatch(RuntimeError):
    pass


def save_cache(path: Path, env: str, instruments: list[Instrument]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"env": env, "built_at": time.time(), "date": date.today().isoformat(),
                               "instruments": [i.to_dict() for i in instruments]}), "utf-8")
    tmp.replace(path)


def load_cache(path: Path, env: str) -> tuple[list[Instrument], str] | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text("utf-8"))
    if data.get("env") != env:
        raise EnvMismatch(f"Instrument cache {path} is tagged env={data.get('env')!r} but the app runs "
                          f"env={env!r}. ref_ids differ between PROD and UAT - delete the file or fix NUBRA_ENV.")
    return [Instrument.from_dict(d) for d in data["instruments"]], data.get("date", "")


def _int_date(v) -> date | None:
    if v in (None, "", 0) or v != v:  # NaN check
        return None
    s = str(int(v))
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def from_nubra_rows(rows: list[dict], indices: dict[str, str]) -> list[Instrument]:
    """Convert rows of InstrumentData.get_instruments_dataframe() (prices in paise)."""
    out: list[Instrument] = []
    for ix, ex in indices.items():
        out.append(Instrument(f"{ex}:{ix}", "nubra", ex, "index", ix, ix))
    for r in rows:
        dt = str(r.get("derivative_type") or "").upper()
        ex = str(r.get("exchange") or "NSE").upper()
        asset = str(r.get("asset") or "")
        common = dict(source="nubra", exchange=ex, underlying=asset, symbol=str(r.get("stock_name")),
                      ref_id=int(r["ref_id"]), lot_size=int(r.get("lot_size") or 1),
                      tick_size=(r.get("tick_size") or 5) / PAISE)
        pc = r.get("underlying_prev_close")
        prev = pc / PAISE if pc and pc == pc else None
        if dt == "OPT":
            exp, k = _int_date(r.get("expiry")), (r.get("strike_price") or 0) / PAISE
            ot = str(r.get("option_type") or "").upper()
            if not exp or ot not in ("CE", "PE"):
                continue
            out.append(Instrument(option_id(ex, asset, exp, k, ot), kind="option", expiry=exp, strike=k,
                                  option_type=ot, meta={"underlying_prev_close": prev}, **common))
        elif dt == "FUT":
            exp = _int_date(r.get("expiry"))
            if exp:
                out.append(Instrument(future_id(ex, asset, exp), kind="future", expiry=exp,
                                      meta={"underlying_prev_close": prev}, **common))
        elif dt in ("STOCK", "EQ", "EQUITY") or str(r.get("asset_type", "")).upper() == "STOCKS":
            common["underlying"] = common["symbol"]
            out.append(Instrument(f"{ex}:{common['symbol']}", kind="stock", prev_close=prev, **common))
    return out


def complete(items: list[Instrument]) -> bool:
    """A usable India master has option contracts. Nubra returned only the (config) indices for a
    download just after midnight (2026-11-30 00:34): saved as "today's list", that emptied every option
    chain for the whole day."""
    return any(i.kind == "option" and i.exchange != "BINANCE" for i in items)


class InstrumentMaster:
    def __init__(self, settings, loader, extra=None):
        """loader() -> list[Instrument] (network call; Nubra or mock) - cached for the day.
        extra() -> list[Instrument] merged in on every load and never cached (Binance: its contract
        list is fetched fresh at startup, so a same-day cache must not freeze an older one)."""
        self.s = settings
        self.loader = loader
        self.extra = extra or (lambda: [])
        self.path = Path(settings.data_dir) / "instruments.json"
        self.items: dict[str, Instrument] = {}
        self.by_ref: dict[int, Instrument] = {}
        self.built_date = ""
        self.incomplete = False         # True: the last download had no option contracts (retry later)
        self.note = ""
        self.provisional = ""           # set by the loader: the list is an earlier day's (do not cache, retry)

    def load(self, force: bool = False) -> None:
        """Today's cached list, else a fresh download. A download without option contracts is never
        cached and never replaces a complete list: the last complete one (in memory, else the file on
        disk, even from an earlier day - expired contracts are filtered by expiry everywhere) stays in
        use and `incomplete` is set so the recorder retries."""
        cached = load_cache(self.path, self.s.env)
        today = date.today().isoformat()
        if not force and cached and cached[1] == today and complete(cached[0]):
            items, self.incomplete, self.note = cached[0], False, ""
        else:
            self.provisional = ""
            fresh = self.loader()
            prov, self.provisional = self.provisional, ""
            if complete(fresh) and prov:
                # an earlier day's list: usable now, but not cached as today's - keep checking for today's
                items, self.incomplete, self.note = fresh, True, prov
                log.warning(prov)
            elif complete(fresh):
                items, self.incomplete, self.note = fresh, False, ""
                save_cache(self.path, self.s.env, fresh)
            else:
                n = sum(1 for i in fresh if i.ref_id is not None)
                current = [i for i in self.items.values() if i.exchange != "BINANCE"]
                if complete(current):
                    items, src = current, "the list already loaded"
                elif cached and complete(cached[0]):
                    items, src = cached[0], f"the saved list from {cached[1]}"
                else:
                    items, src = fresh, "nothing (no complete list saved yet)"
                self.incomplete = True
                self.note = (f"Nubra instrument download had no option contracts ({n} rows); using {src}. "
                             "Retrying every 10 minutes.")
                log.warning(self.note)
        extra = list(self.extra())
        if extra:   # the fresh crypto list wins over any crypto in an older same-day cache
            items = [i for i in items if i.exchange != "BINANCE"] + extra
        self.set(items)

    def set(self, items: list[Instrument]) -> None:
        self.items = {i.instrument_id: i for i in items}
        self.by_ref = {i.ref_id: i for i in items if i.ref_id is not None}
        self.built_date = date.today().isoformat()

    def get(self, iid: str) -> Instrument | None:
        return self.items.get(iid)

    def search(self, q: str, limit: int = 30) -> list[Instrument]:
        q = q.upper().strip()
        hits = [i for i in self.items.values() if q in i.instrument_id.upper() or q in i.symbol.upper()]
        rank = {"index": 0, "stock": 1, "spot": 1, "perp": 2, "future": 2, "option": 3}
        hits.sort(key=lambda i: (rank.get(i.kind, 9), not i.instrument_id.upper().endswith(q), i.instrument_id))
        return hits[:limit]
