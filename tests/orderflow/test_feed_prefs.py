"""Expiry choice (current / smart / a date) and the strike window, on REAL captured chains (no network)."""
from __future__ import annotations

import asyncio
import re
from datetime import datetime

import pytest

from app.orderflow.config import load_settings
from app.orderflow.expiry_selector import ExpirySelector, ExpiryService
from app.orderflow.feed_prefs import FeedPrefs
from app.orderflow.flow import FlowRouter
from app.orderflow.normalize import nubra as nb
from app.orderflow.service import OrderFlowService, Runtime
from app.orderflow.sources.nubra import NubraSource, strike_window

S = load_settings()


def test_prefs_defaults_overrides_and_persistence(tmp_path):
    p = FeedPrefs(tmp_path / "feed.json")
    assert p.get("NIFTY") == {"expiry": "current", "strikes": 10}
    p.update("nifty", {"expiry": "2026-12-22"})
    p.update(None, {"strikes": "all"})
    q = FeedPrefs(tmp_path / "feed.json")
    assert q.get("NIFTY") == {"expiry": "2026-12-22", "strikes": "all"}
    assert q.get("SENSEX") == {"expiry": "current", "strikes": "all"}
    q.reset("NIFTY")
    assert q.get("NIFTY")["expiry"] == "current"
    for symbol, bad in ((None, {"expiry": "2026-12-22"}), ("NIFTY", {"expiry": "x"}), (None, {"strikes": 0}), (None, {"strikes": True})):
        with pytest.raises(ValueError):
            q.update(symbol, bad)
    (tmp_path / "feed.json").write_text("{broken", "utf-8")
    assert FeedPrefs(tmp_path / "feed.json").get("NIFTY") == {"expiry": "current", "strikes": 10}


def test_strike_window():
    ks = [100 + 50 * i for i in range(41)]
    assert sorted(strike_window(ks, 1110, 2)) == [1000, 1050, 1100, 1150, 1200]
    assert sorted(strike_window(ks, 90, 2)) == [100, 150, 200]                    # edge of the list
    assert strike_window([], 100, 2) == set()


@pytest.fixture
def rig(nubra_fx, tmp_path, monkeypatch):
    """Service + real NubraSource logic; REST answers from the fixtures and sockets stay closed."""
    svc = OrderFlowService(S, data_dir=tmp_path, markets=("india",))
    rt = svc.runtimes["india"] = Runtime("india")
    src = rt.source = NubraSource(S, data_dir=tmp_path)
    src.store.load(nb.instruments(nubra_fx.load("instruments_NIFTY")).values())
    now = int(datetime.fromisoformat(nubra_fx.manifest["captured_at_ist"]).timestamp() * 1000)
    monkeypatch.setattr(Runtime, "now_ms", lambda self: now)
    real_expiries = src.store.expiries
    monkeypatch.setattr(src.store, "expiries", lambda u, now_ms=None: real_expiries(u, None if now_ms is None else now))
    requests: list[str] = []

    async def rest(method, path, history=False, **kw):
        requests.append(path)
        return nubra_fx.load(f"chain_NIFTY_{re.search(r'expiry=(\d+)', path).group(1)}")
    monkeypatch.setattr(src, "_rest_json", rest)
    monkeypatch.setattr(src, "_open_sock", lambda g: None)

    async def closed(*a):
        return None
    monkeypatch.setattr(src, "_closed_snapshot", closed)
    src.window_fn, src.on_keys = svc._strike_window, lambda u, keys: svc._on_keys(rt, u, keys)
    rt.router = FlowRouter(S, "india", src.store)
    es = S.expiry_selection
    rt.selector = ExpirySelector(es.weights, es.max_expiries, [], tuple(es.always_include), es.event_min_oi_share)
    rt.expiry_svc = ExpiryService(rt.selector, "india", src.expiry_stats, src.bounds, lambda sel: svc._on_selection(rt, sel),
                                  segment_fn=lambda u: "INDEX", prefs_fn=svc.prefs.get, expiries_fn=src.store.expiries)
    rt.state = "ready"
    return svc, rt, src, requests


def _strikes(src):
    return sorted({src.store.by_key[k].strike for k in src.gens["NIFTY"].plan.keys})


def test_default_is_current_expiry_with_ten_strikes_each_side(rig):
    svc, rt, src, requests = rig

    async def go():
        flow = await svc.open_chart(rt, "NIFTY")
        first = src.store.expiries("NIFTY", 0)[0]
        assert flow.expiries == [first] and len(requests) == 1                   # one chain, no scoring
        ks = _strikes(src)
        assert len(ks) <= 21 and len(src.gens["NIFTY"].plan.keys) <= 42
        atm = min(ks, key=lambda k: abs(k - src.gens["NIFTY"].plan.atm))
        assert sum(k > atm for k in ks) <= 10 and sum(k < atm for k in ks) <= 10
        assert flow.keys and {src.store.by_key[k].strike for k in flow.keys} >= set(ks)
        d = rt.selector.last["NIFTY"].to_dict()
        assert d["choice"] == "current" and d["strikes"] == 10 and len(d["expiries"]) > 5 and d["scores"] == []
    asyncio.run(go())


def test_changing_the_choice_resubscribes_only_what_is_asked(rig):
    svc, rt, src, requests = rig

    async def go():
        flow = await svc.open_chart(rt, "NIFTY")
        small = len(src.gens["NIFTY"].plan.keys)
        second = src.store.expiries("NIFTY", 0)[1]
        await svc.set_feed("NIFTY", {"expiry": second.isoformat()})
        assert flow.expiries == [second] and len(requests) == 2
        await svc.set_feed("NIFTY", {"strikes": "all"})
        assert flow.keys is None and len(src.gens["NIFTY"].plan.keys) > 2 * small
        await svc.set_feed("BANKNIFTY", {"strikes": 5})                           # another symbol: nothing happens here
        assert len(requests) == 2
        await svc.set_feed("NIFTY", {"expiry": "smart", "strikes": 10})
        assert len(flow.expiries) == S.expiry_selection.max_expiries              # only now every chain is loaded
        assert len(requests) == len(src.store.expiries("NIFTY", 0))
        assert rt.selector.last["NIFTY"].scores
        await svc.set_feed("NIFTY", None)
        assert flow.expiries == [src.store.expiries("NIFTY", 0)[0]]
    asyncio.run(go())


def test_options_leaving_the_window_leave_no_stale_state(rig, nubra_fx):
    svc, rt, src, _ = rig

    async def go():
        flow = await svc.open_chart(rt, "NIFTY")
        book = next(q for _, b in nubra_fx.load_all("depth_NIFTY_*") if (q := nb.orderbook(b)).key in flow.keys)
        flow.on_event(book)
        keys = flow.keys
        assert book.key in flow.books and (book.key, "depth") in flow.vol
        flow.set_keys(keys - {book.key})
        flow.on_event(book)                                                       # late message: ignored
        assert book.key not in flow.books and (book.key, "depth") not in flow.vol
        flow.set_keys(keys)
        n = len([x for x in flow.q if x[0] == "trade"])
        book.volume += 65_000                                                     # traded while it was not followed
        flow.on_event(book)
        assert len([x for x in flow.q if x[0] == "trade"]) == n                   # a new baseline, not one huge trade
    asyncio.run(go())


def test_order_flow_streams_only_while_a_chart_is_open(rig, monkeypatch):
    from app.orderflow.service import Client
    svc, rt, src, requests = rig
    assert list(svc.s.underlyings.always_on) == [] and not requests and not src.gens      # nothing before a chart opens
    real = svc.close_chart_later
    monkeypatch.setattr(svc, "close_chart_later", lambda rt, u, delay_s=60: real(rt, u, 0.01))

    async def go():
        await svc.open_chart(rt, "NIFTY")
        c = Client("NIFTY")
        rt.clients.setdefault("NIFTY", set()).add(c)
        await asyncio.sleep(0.05)
        assert "NIFTY" in src.gens                                                # a connected chart keeps it running
        rt.clients["NIFTY"].discard(c)
        svc.close_chart_later(rt, "NIFTY")
        await asyncio.sleep(0.05)
        assert not src.gens and not rt.router.flows and not rt.expiry_svc.underlyings
        await svc.open_chart(rt, "NIFTY")                                         # a request without a chart stops too
        await asyncio.sleep(0.05)
        assert not src.gens
    asyncio.run(go())
