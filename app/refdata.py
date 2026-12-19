"""Nubra's contract lists (NSE, BSE, MCX) for the SDK object.

The SDK downloads all three at every login, one after the other, and builds five objects per contract that nothing here uses:
more than a minute before the app is ready. Here a login only logs in. The lists are downloaded when today's are not saved yet,
all three at once, and kept in data/<ENV>/refdata.pkl for the rest of the day.
"""
from __future__ import annotations

import logging
import pickle
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

log = logging.getLogger("refdata")
EXCHANGES = ("NSE", "BSE", "MCX")
INTS = ["ref_id", "strike_price", "expiry", "tick_size", "lot_size"]
TIMEOUT = (10, 120)


def _frame(rows: list[dict]):
    """The same table as the SDK makes."""
    import pandas as pd
    df = pd.DataFrame(rows)
    if rows:
        cols = [c for c in INTS if c in df.columns]
        df[cols] = df[cols].astype("Int64")
        df = df.rename(columns={"zanskar_name": "nubra_name"})
    return df


def _options(df) -> bool:
    return "derivative_type" in df.columns and bool((df["derivative_type"] == "OPT").any())


def _one(sdk, ex: str, day: str):
    import requests
    url = f"{sdk.API_BASE_URL}/refdata/refdata/{day}" + ("" if ex == "NSE" else f"?exchange={ex}")
    for last in (False, True):
        try:
            r = requests.get(url, headers=dict(sdk.HEADERS), timeout=TIMEOUT)
            if r.status_code in (401, 440):
                raise PermissionError(f"HTTP {r.status_code}: unauthorized, invalid token")
            if r.status_code == 200:
                data = r.json().get("refdata")
                return _frame(data if isinstance(data, list) else [data] if data else [])
            log.warning("Nubra contract list %s: HTTP %s", ex, r.status_code)
        except PermissionError:
            raise
        except Exception as e:
            log.warning("Nubra contract list %s: %s", ex, str(e)[:200])
            if last:
                raise
    return _frame([])


def _use(sdk, day: str, frames: dict) -> None:
    import pandas as pd
    cls = type(sdk)
    for ex in EXCHANGES:
        setattr(cls, f"DF_REF_DATA_{ex}", frames[ex])
    cls.DF_REF_DATA = pd.concat([f for f in frames.values() if len(f)], ignore_index=True) if any(len(f) for f in frames.values()) else frames["NSE"]
    cls.REFDATA_DAY = day


def _path(sdk) -> Path:
    return Path(sdk.TOKEN_STORE).parent.parent / "refdata.pkl"


def download(sdk) -> int:
    """Today's lists from Nubra; takes the place of InitNubraSdk._get_instruments. Saved only when every list has options."""
    day = date.today().isoformat()
    with ThreadPoolExecutor(len(EXCHANGES)) as ex:
        frames = dict(zip(EXCHANGES, ex.map(lambda x: _one(sdk, x, day), EXCHANGES)))
    _use(sdk, day, frames)
    if all(_options(f) for f in frames.values()):
        path = _path(sdk)
        try:
            tmp = path.with_suffix(".tmp")
            with open(tmp, "wb") as f:
                pickle.dump((day, frames), f, protocol=pickle.HIGHEST_PROTOCOL)
            tmp.replace(path)
        except OSError as e:
            log.warning("could not save %s: %s", path.name, e)
    return 200


def today(sdk):
    """Today's lists as one table: from memory, from disk, else from Nubra."""
    day = date.today().isoformat()
    if getattr(type(sdk), "REFDATA_DAY", None) != day:
        try:
            with open(_path(sdk), "rb") as f:
                saved, frames = pickle.load(f)                    # written by this app only
        except FileNotFoundError:
            saved = None
        except Exception as e:
            log.warning("the saved contract lists are not readable (%s)", e)
            saved = None
        if saved == day:
            _use(sdk, day, frames)
        else:
            download(sdk)
    return sdk.DF_REF_DATA
