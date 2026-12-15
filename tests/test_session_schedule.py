"""Session load schedule: NSE indices from midnight to 16:00, MCX commodities after that."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime

import pytest

from app import settings
from app.core import LiveCore
from app.settings import IST


@pytest.fixture
def core(tmp_path, monkeypatch):
    s = settings.load()
    monkeypatch.setattr(type(s), "data_dir", property(lambda self: tmp_path))
    return LiveCore(s)


def at(h, m=0, day=16):
    return datetime(2026, 12, day, h, m, tzinfo=IST)


def test_auto_switches_by_the_clock(core):
    nse, mcx = set(core.s.c("india", "indices")), set(core.s.c("mcx", "commodities"))
    assert core.startup_mode == "auto"
    for now in (at(0), at(9, 15), at(15, 59), at(11, day=19)):                  # the 19th is a Saturday
        assert core._scheduled_symbols(now) == ("NSE", nse)
    for now in (at(16), at(23, 59)):
        assert core._scheduled_symbols(now) == ("MCX", mcx)


def test_old_file_without_a_mode_is_auto_and_custom_is_saved(core):
    core.startup_symbols_path.write_text(json.dumps({"nse_symbols": [], "mcx_symbols": ["GOLD"]}), "utf-8")
    again = LiveCore(core.s)
    assert again.startup_mode == "auto" and "NIFTY" in again._scheduled_symbols(at(10))[1]
    again.save_startup_symbols(["NIFTY", "RELIANCE"], ["GOLD"], "custom")
    third = LiveCore(core.s)
    assert third._scheduled_symbols(at(10)) == ("NSE", {"NIFTY", "RELIANCE"})
    assert third._scheduled_symbols(at(20)) == ("MCX", {"GOLD"})
    with pytest.raises(ValueError):
        third.save_startup_symbols([], [], "x")


def test_home_groups_load_until_the_next_switch(core, monkeypatch):
    async def rebuild(reason):
        return None

    monkeypatch.setattr(core, "rebuild_universe", rebuild)
    clock = {"now": at(10)}
    real = core._scheduled_symbols
    monkeypatch.setattr(core, "_scheduled_symbols", lambda now: real(clock["now"]))
    indices, mcx = set(core.s.c("india", "indices")), set(core.s.c("mcx", "commodities"))

    async def pick(g):
        core.set_group(g)
        await core._sync_scheduled_symbols(clock["now"])

    async def go():
        await core._sync_scheduled_symbols(clock["now"])
        assert core.loaded_symbols == indices and core.startup_options()["group"] == "NSE"
        core.loaded_symbols.add("RELIANCE")
        core.on_demand_symbols.add("RELIANCE")
        await pick("BANKNIFTY")
        assert core.loaded_symbols == set(core.s.c("india", "banknifty"))
        await pick("NIFTY50")
        assert core.loaded_symbols == set(core.s.c("india", "nifty50"))
        await pick("MCX")
        assert core.loaded_symbols == mcx
        await pick("ALL")
        assert core.loaded_symbols == set(core.chain_symbols())
        await pick("NSE")
        assert core.group_override is None and core.loaded_symbols == indices
        await pick("NIFTY50")
        clock["now"] = at(16)
        await core._sync_scheduled_symbols(clock["now"])
        assert core.group_override is None and core.loaded_symbols == mcx
    asyncio.run(go())
    with pytest.raises(ValueError):
        core.set_group("x")
