"""The last expiry's closing price: found from an older contract list, asked for once."""
from __future__ import annotations

import asyncio
import types
from datetime import date, datetime

import numpy as np
import pytest
from fastapi import HTTPException

from app import last_expiry
from app.last_expiry import LastExpiry
from app.orderflow.config import load_settings
from app.orderflow.instruments import Segment
from app.settings import IST

S = load_settings()
WEEKLY, MONTHLY = [date(2026, 12, d) for d in (1, 8, 15, 22)], [date(2026, 11, 24), date(2026, 12, 29)]


def ms(d, h, m):
    return int(datetime(d.year, d.month, d.day, h, m, tzinfo=IST).timestamp() * 1000)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    asked = types.SimpleNamespace(lists=[], prices=[])
    expiries = {"NIFTY": WEEKLY, "BANKNIFTY": MONTHLY, "CRUDEOIL": [date(2026, 12, 16)]}

    async def contracts(rt, u, info, day):
        asked.lists.append((u, day))
        return [types.SimpleNamespace(expiry=e) for e in expiries[u] if e >= day], []

    async def fetch(ex, typ, syms, fields, a, b, interval):
        asked.prices.append((typ, syms[0], b))
        # last trade at 15:29, the official close from 15:39 on
        t = np.array([ms(datetime.fromtimestamp(b / 1000, IST).date(), 15, m) for m in (29, 38, 39, 44)]) if typ == "INDEX" else np.array([b - 120_000, b - 60_000])
        p = np.array([2571055.0, 2571055.0, 2568000.0, 2568000.0]) if typ == "INDEX" else np.array([700000.0, 701000.0])
        return {syms[0]: {"close": (t[t <= b], p[t <= b])}}

    info = lambda u: types.SimpleNamespace(exchange="MCX" if u == "CRUDEOIL" else "NSE", segment=Segment.COMMODITY if u == "CRUDEOIL" else Segment.INDEX)
    source = types.SimpleNamespace(store=types.SimpleNamespace(info=info), futures={"CRUDEOIL": [(date(2026, 12, 18), "CRUDEDEC", 1), (date(2027, 1, 19), "CRUDEJAN", 2)]})
    rt = types.SimpleNamespace(source=source, backfill=types.SimpleNamespace(_fetch=fetch))
    replay = types.SimpleNamespace(dir=tmp_path / "replay", _rt=lambda u: rt, _contracts=contracts, sets={}, of=types.SimpleNamespace(s=S))
    clock = {"ms": ms(date(2026, 12, 19), 11, 0)}
    monkeypatch.setattr(last_expiry.time, "time", lambda: clock["ms"] / 1000)
    return replay, asked, clock


def test_weekly_is_found_once_and_kept_on_disk(rig):
    replay, asked, _ = rig
    get = lambda le, u="NIFTY", d=None: asyncio.run(le.get(u, d))
    assert get(LastExpiry(replay)) == {"symbol": "NIFTY", "expiry": "2026-12-15", "close": 25680}                  # official, not the last trade (25,710.55)
    assert len(asked.lists) == 1 and asked.prices == [("INDEX", "NIFTY", ms(date(2026, 12, 15), 16, 0))]
    assert get(LastExpiry(replay))["close"] == 25680 and len(asked.prices) == 1        # after a restart: nothing asked


def test_monthly_needs_an_older_list(rig):
    replay, asked, _ = rig
    assert asyncio.run(LastExpiry(replay).get("BANKNIFTY", None))["expiry"] == "2026-11-24" and len(asked.lists) == 2


def test_expiry_day_counts_after_its_close_and_a_past_day_looks_back_from_itself(rig):
    replay, _, clock = rig
    le = LastExpiry(replay)
    at = lambda h, m, d=None: (clock.update(ms=ms(date(2026, 12, 15), h, m)), asyncio.run(le.get("NIFTY", d))["expiry"])[1]
    assert [at(11, 0), at(15, 30), at(15, 59), at(16, 0)] == ["2026-12-08"] * 3 + ["2026-12-15"]       # not before the official close is out
    assert [at(16, 0, "2026-12-15"), at(16, 0, "2026-12-11")] == ["2026-12-08", "2026-12-08"]


def test_mcx_uses_the_future_of_the_chart(rig):
    replay, asked, _ = rig
    asyncio.run(LastExpiry(replay).get("CRUDEOIL", None))
    assert asked.prices[0] == ("FUT", "CRUDEJAN", ms(date(2026, 12, 16), 23, 55))
    with pytest.raises(HTTPException):
        asyncio.run(LastExpiry(replay).get("CRUDEOIL", "2026-12-17"))                    # that day is not open in the historical view


def test_unknown_expiry_is_an_error_and_not_saved(rig):
    replay, *_ = rig
    le = LastExpiry(replay)
    with pytest.raises(HTTPException):
        asyncio.run(le.get("BANKNIFTY", "2026-11-20"))
    assert le.known == {}


def test_prices_saved_by_an_older_version_are_asked_again(rig):
    replay, asked, _ = rig
    (replay.dir.parent / "last_expiry.json").write_text('{"NIFTY|2026-12-19": {"expiry": "2026-12-15", "close": 25710.55}}', "utf-8")
    assert asyncio.run(LastExpiry(replay).get("NIFTY", "2026-12-19"))["close"] == 25680 and len(asked.prices) == 1
