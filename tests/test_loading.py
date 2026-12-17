"""Nothing is subscribed until a page needs it: prices while a price list is shown, one option chain while it is open."""
from __future__ import annotations

import asyncio
import time
import types
from datetime import datetime, timedelta

import pytest

from app import core as core_mod, settings
from app.core import ARBITRAGE, LiveCore
from app.models import Instrument, future_id, option_id
from app.settings import IST


class Feed:
    """Stands in for NubraFeed: remembers what was subscribed."""
    made: list = []

    def __init__(self, *a, **kw):
        self.ids, self.stopped, self.status = [], False, {"state": "streaming"}
        Feed.made.append(self)

    async def apply(self, universe, shards):
        self.ids = sorted(i.instrument_id for i in universe.instruments)
        self.depth = {i.instrument_id: i.depth_levels for i in universe.instruments}

    async def stop(self):
        self.stopped = True


@pytest.fixture
def core(tmp_path, monkeypatch):
    s = settings.load()
    monkeypatch.setattr(type(s), "data_dir", property(lambda self: tmp_path))
    monkeypatch.setattr("app.feeds.nubra.NubraFeed", Feed)
    monkeypatch.setattr(LiveCore, "market_open_for_symbol", lambda self, sym, now=None: True)
    Feed.made = []
    c = LiveCore(s)
    e = datetime.now(IST).date() + timedelta(days=3)
    items, ref = {}, 1
    for u in c.group_symbols("NSE"):
        ex = "BSE" if u == "SENSEX" else "NSE"
        items[f"{ex}:{u}"] = Instrument(f"{ex}:{u}", "nubra", ex, "index", u, u)
    for u in c.stocks():
        items[f"NSE:{u}"] = Instrument(f"NSE:{u}", "nubra", "NSE", "stock", u, u, ref_id=(ref := ref + 1))
    for u, ex in [*((u, "NSE") for u in c.stocks()), *((u, "BSE") for u in c.stocks()), *((u, "MCX") for u in c.group_symbols("MCX"))]:
        for d in (e + timedelta(days=30), e):
            items[future_id(ex, u, d)] = Instrument(future_id(ex, u, d), "nubra", ex, "future", u, f"{u}F", ref_id=(ref := ref + 1), expiry=d)
    for u in ("NIFTY", "BANKNIFTY"):
        for k in range(60):
            for t in ("CE", "PE"):
                i = option_id("NSE", u, e, 24000 + 50 * k, t)
                items[i] = Instrument(i, "nubra", "NSE", "option", u, "O", ref_id=(ref := ref + 1), expiry=e, strike=24000 + 50 * k,
                                      option_type=t, meta={"underlying_prev_close": 25500})
    c.master.items = items
    c.session = types.SimpleNamespace(sdk=object())
    c.nubra_ready = True
    return c


def test_there_is_no_clock_schedule_and_nothing_loads_by_itself(core):
    assert not [x for x in dir(core) if "schedul" in x or "startup" in x]

    async def go():
        await core._sync_prices()
        await core._drop_idle_chains()
    asyncio.run(go())
    assert Feed.made == [] and core.loaded_symbols == set()


def test_prices_stream_only_while_a_list_is_shown(core, monkeypatch):
    now = [time.time()]
    monkeypatch.setattr(core_mod.time, "time", lambda: now[0])

    async def go():
        core.watch_prices("NSE")
        await core._sync_prices()
        f = core.price_feed
        assert f.ids == sorted(["NSE:NIFTY", "BSE:SENSEX", "NSE:BANKNIFTY", "NSE:FINNIFTY"]) and set(f.depth.values()) == {0}
        core.price_watch.clear()
        core.watch_prices("MCX")                                              # the nearest future is the price
        await core._sync_prices()
        assert len(f.ids) == 4 and all(i.startswith("MCX:") for i in f.ids) and len(set(i[-10:] for i in f.ids)) == 1
        core.price_watch.clear()
        core.watch_prices(ARBITRAGE)
        await core._sync_prices()
        assert len(f.ids) == 2 * len(core.stocks()) and not any("BSE" in i for i in f.ids)
        assert core.loaded_symbols == set() and len(Feed.made) == 1           # no option chain was touched
        now[0] += core_mod.PRICE_IDLE_S + 1                                   # the page was left
        await core._sync_prices()
        assert f.stopped and core.price_feed is None and not core.price_items
    asyncio.run(go())


def test_only_the_opened_chain_is_loaded_and_dropped_after_leaving(core, monkeypatch):
    now = [time.time()]
    monkeypatch.setattr(core_mod.time, "time", lambda: now[0])

    async def go():
        assert await core.load_symbol("NIFTY")
        feed = core.feed
        assert core.loaded_symbols == {"NIFTY"} and len(feed.ids) == 1 + 42     # index + 21 strikes x CE, PE
        page = core.hub.add()
        core.hub.handle(page, {"op": "sub", "channel": "chain", "keys": ["NIFTY|2026-12-22|spot"]})
        now[0] += core_mod.CHAIN_IDLE_S * 5
        await core._drop_idle_chains()
        assert core.loaded_symbols == {"NIFTY"}                                 # still on screen
        core.hub.remove(page)
        await core.load_symbol("BANKNIFTY")
        await core._drop_idle_chains()
        assert core.loaded_symbols == {"BANKNIFTY"} and not any("NSE:NIFTY" in i for i in feed.ids)
        now[0] += core_mod.CHAIN_IDLE_S + 1
        await core._drop_idle_chains()
        assert core.loaded_symbols == set() and feed.stopped and core.feed is None
    asyncio.run(go())


def test_closed_market_prices_come_once_from_rest(core, monkeypatch):
    monkeypatch.setattr(LiveCore, "market_open_for_symbol", lambda self, sym, now=None: False)
    asked = []

    async def fetch(key, insts, age=3):
        asked.extend(i.instrument_id for i in insts)
        return {i.instrument_id: {"ltp": 110.0, "prev_close": 100.0, "ts": 1} for i in insts}
    monkeypatch.setattr(core, "fetch_prices", fetch)

    async def go():
        core.watch_prices("NSE")
        await core._sync_prices()
        for _ in range(3):
            await core._rest_prices()
        assert len(asked) == 4
    asyncio.run(go())
    from fastapi.testclient import TestClient
    from app.main import create_app
    monkeypatch.setenv("ORDERFLOW_MARKETS", "")
    app = create_app(core.s)
    c2 = app.state.core
    c2.master.items, c2.live.state = core.master.items, core.live.state
    r = TestClient(app).get("/api/quotes?group=NSE", headers={"x-api-key": core.s.admin_key or core.s.api_key or ""}).json()
    assert [x["symbol"] for x in r["rows"]] == core.group_symbols("NSE")
    assert r["rows"][0] == {"symbol": "NIFTY", "segment": "INDEX", "ltp": 110.0, "chg": 10.0, "chg_pct": 10.0}


def test_all_strikes_only_for_the_chain_that_asks(core, monkeypatch):
    now = [time.time()]
    monkeypatch.setattr(core_mod.time, "time", lambda: now[0])
    count = lambda u: sum(u in i and i.endswith(("CE", "PE")) for i in core.feed.ids)

    async def go():
        await core.load_symbol("NIFTY", None, True)
        await core.load_symbol("BANKNIFTY")
        assert count("NSE:NIFTY") == 120 and count("BANKNIFTY") == 42
        assert "NIFTY" not in core.universe.windows                             # nothing to re-centre
        await core.load_symbol("NIFTY")                                         # S/R polling leaves the choice alone
        assert count("NSE:NIFTY") == 120
        await core.load_symbol("NIFTY", None, False)
        assert count("NSE:NIFTY") == 42
        await core.load_symbol("NIFTY", None, True)
        now[0] += core_mod.CHAIN_IDLE_S + 1
        await core._drop_idle_chains()
        assert core.all_strikes == set()                                        # back to the default next time
    asyncio.run(go())
