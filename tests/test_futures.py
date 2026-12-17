"""Futures summary (app/futures.py) and GET /api/futures/summary - TASK 4."""
from datetime import date

import pytest

from app import futures as F
from app.models import Instrument, future_id

TODAY = date(2026, 11, 29)


def fut(und, e, ex="NSE"):
    return Instrument(future_id(ex, und, e), "nubra", ex, "future", und, f"{und}FUT", expiry=e, lot_size=75)


IDX = Instrument("NSE:NIFTY", "nubra", "NSE", "index", "NIFTY", "NIFTY")
F1, F2, F3 = fut("NIFTY", date(2026, 12, 29)), fut("NIFTY", date(2027, 1, 26)), fut("NIFTY", date(2027, 2, 23))
OLD = fut("NIFTY", date(2026, 11, 24))
F4 = fut("NIFTY", date(2027, 3, 30))


# ------------------------------------------------------------------ basis math
@pytest.mark.parametrize("future,spot,pts,pct", [
    (24580.0, 24450.0, 130.0, 0.532),        # premium
    (24400.0, 24450.0, -50.0, -0.204),       # discount
    (24450.0, 24450.0, 0.0, 0.0),
])
def test_basis_is_future_minus_index(future, spot, pts, pct):
    assert F.basis(future, spot) == (pts, pct)


@pytest.mark.parametrize("future,spot", [(None, 24450.0), (24500.0, None), (24500.0, 0.0), (None, None)])
def test_basis_missing_inputs(future, spot):
    assert F.basis(future, spot) == (None, None)


def test_day_change_and_days_to_expiry():
    assert F.day_change(24580.0, 24480.0) == (100.0, 0.408)
    assert F.day_change(24580.0, None) == (None, None)
    assert F.day_change(None, 24480.0) == (None, None)
    assert F.days_to_expiry(date(2026, 12, 29), TODAY) == 30
    assert F.days_to_expiry(TODAY, TODAY) == 0                  # expiry day
    assert F.days_to_expiry(None, TODAY) is None                # no expiry


def test_labels():
    assert F.label(F1) == "DEC FUT" and F.label(F2) == "JAN FUT"


def test_active_futures_order_limit_and_expired():
    assert F.active_futures([F3, OLD, F1, F4, F2, IDX], "NIFTY", TODAY, 3) == [F1, F2, F3]


def test_missing_reasons():
    assert F.missing_reason(subscribed=False, has_price=False, market_open=True) == F.MISSING_NOT_SUBSCRIBED
    assert F.missing_reason(subscribed=True, has_price=False, market_open=False) == F.MISSING_MARKET_CLOSED
    assert F.missing_reason(subscribed=True, has_price=False, market_open=True) == F.MISSING_NO_TICK
    assert F.missing_reason(subscribed=True, has_price=True, market_open=False) is None


def test_summary_never_hides_a_future():
    states = {"NSE:NIFTY": {"ltp": 24450.0, "prev_close": 24400.0, "ts": 1},
              F1.instrument_id: {"ltp": 24580.0, "prev_close": 24480.0, "ts": 2},
              F2.instrument_id: {"ltp": 24720.0, "ts": 3}}
    subs = {IDX.instrument_id, F1.instrument_id, F2.instrument_id}            # F3 not subscribed
    out = F.summary("NIFTY", [IDX, F1, F2, F3], states.get, lambda i: 24600.0 if i == F2.instrument_id else None,
                    subs, TODAY, market_open=True)
    assert out["spot"]["price"] == 24450.0 and out["spot"]["change"] == 50.0
    r1, r2, r3 = out["futures"]
    assert (r1["label"], r1["basis_points"], r1["basis_pct"], r1["change"], r1["days_to_expiry"]) == ("DEC FUT", 130.0, 0.532, 100.0, 30)
    assert r2["change"] == 120.0                               # prev close from the anchor book
    assert r3["price"] is None and r3["missing"] == "not subscribed" and r3["basis_missing"] == "not subscribed"
    assert r3["label"] == "FEB FUT"                            # still listed


def test_summary_without_index_price():
    states = {F1.instrument_id: {"ltp": 24580.0, "ts": 2}}
    out = F.summary("NIFTY", [IDX, F1], states.get, lambda i: None, {IDX.instrument_id, F1.instrument_id}, TODAY, False)
    assert out["spot"]["missing"] == "market closed"
    assert out["futures"][0]["price"] == 24580.0 and out["futures"][0]["basis_points"] is None
    assert out["futures"][0]["basis_missing"] == "market closed"


# ------------------------------------------------------------------ API (USE_MOCK)
def test_master_drops_binance_rows_from_an_old_cache(tmp_path):
    """Caches written while crypto was part of the app may still hold Binance rows: they are dropped."""
    import types
    from app.instruments import InstrumentMaster
    s = types.SimpleNamespace(data_dir=str(tmp_path), env="TEST")
    old_crypto = Instrument("BINANCE:PERP:BTCUSDT", "binance", "BINANCE", "perp", "BTC", "BTCUSDT")
    opt = Instrument("NSE:NIFTY:2026-12-01:25000.0:CE", "nubra", "NSE", "option", "NIFTY", "X", ref_id=7,
                     expiry=date(2026, 12, 1), strike=25000.0, option_type="CE")
    InstrumentMaster(s, lambda: [IDX, F1, opt, old_crypto]).load()              # cache written with crypto inside
    m = InstrumentMaster(s, lambda: (_ for _ in ()).throw(AssertionError("cache should be used")))
    m.load()
    assert set(m.items) == {IDX.instrument_id, F1.instrument_id, opt.instrument_id}


def test_master_never_accepts_a_list_without_options(tmp_path):
    """2026-11-30 00:34: Nubra's instrument download returned only the indices. It must not be cached as
    today's list (that emptied every option chain for the day); the last complete list stays in use."""
    import types
    from app.instruments import InstrumentMaster, load_cache, save_cache
    s = types.SimpleNamespace(data_dir=str(tmp_path), env="TEST")
    opt = Instrument("NSE:NIFTY:2026-12-01:25000.0:CE", "nubra", "NSE", "option", "NIFTY", "X", ref_id=7,
                     expiry=date(2026, 12, 1), strike=25000.0, option_type="CE")
    good = [IDX, F1, opt]
    save_cache(tmp_path / "instruments.json", "TEST", good)              # yesterday's / an earlier complete list
    m = InstrumentMaster(s, lambda: [IDX])                                 # Nubra: indices only
    m.load(force=True)
    assert m.incomplete and "no option contracts" in m.note
    assert opt.instrument_id in m.items                                    # the complete list stays in use
    assert len(load_cache(tmp_path / "instruments.json", "TEST")[0]) == 3   # the bad list was not saved
    m.loader = lambda: good + [F2]                                         # retry: Nubra has published
    m.load(force=True)
    assert not m.incomplete and F2.instrument_id in m.items
    # a bad same-day cache (written by an older version) is not trusted
    save_cache(tmp_path / "instruments.json", "TEST", [IDX])
    m2 = InstrumentMaster(s, lambda: good)
    m2.load()
    assert not m2.incomplete and opt.instrument_id in m2.items


def test_master_uses_an_earlier_days_list_until_todays_is_published(tmp_path):
    """2026-11-30 02:15: Nubra's list for Monday was empty, Sunday's had 84,244 contracts. The loader falls
    back to the earlier list and marks it provisional: used now, not cached as today's, retried."""
    import types
    from app.instruments import InstrumentMaster, load_cache
    s = types.SimpleNamespace(data_dir=str(tmp_path), env="TEST")
    opt = Instrument("NSE:NIFTY:2026-12-01:25000.0:CE", "nubra", "NSE", "option", "NIFTY", "X", ref_id=7,
                     expiry=date(2026, 12, 1), strike=25000.0, option_type="CE")
    m = InstrumentMaster(s, None)

    def earlier():
        m.provisional = "using the list of 2026-11-29"
        return [IDX, F1, opt]
    m.loader = earlier
    m.load(force=True)
    assert opt.instrument_id in m.items and m.incomplete and "2026-11-29" in m.note
    assert load_cache(tmp_path / "instruments.json", "TEST") is None        # not saved as today's list
    m.loader = lambda: [IDX, F1, F2, opt]                                   # today's list is out
    m.load(force=True)
    assert not m.incomplete and F2.instrument_id in m.items
    assert load_cache(tmp_path / "instruments.json", "TEST") is not None


# ------------------------------------------------------------------ on demand only
def test_stock_futures_use_one_exchange():
    """Stocks list futures on NSE (29 Dec) and BSE (31 Dec): the row must not show December twice."""
    nse, bse = fut("ADANIENT", date(2026, 12, 29)), fut("ADANIENT", date(2026, 12, 31), "BSE")
    jan = fut("ADANIENT", date(2027, 1, 25))
    assert F.active_futures([bse, jan, nse], "ADANIENT", TODAY) == [nse, jan]
    only_bse = fut("SENSEX", date(2026, 12, 31), "BSE")
    assert F.active_futures([only_bse], "SENSEX", TODAY) == [only_bse]


def test_futures_are_fetched_on_click_and_not_streamed(monkeypatch, tmp_path):
    import asyncio
    import types
    from fastapi.testclient import TestClient
    from app import settings
    from app.main import create_app
    from app.settings import IST
    from datetime import datetime, timedelta
    monkeypatch.setenv("ORDERFLOW_MARKETS", "")
    s = settings.load()
    monkeypatch.setattr(type(s), "data_dir", property(lambda self: tmp_path))
    app = create_app(s)
    core = app.state.core
    e = datetime.now(IST).date() + timedelta(days=10)
    f, g = fut("NIFTY", e), fut("CRUDEOIL", e, "MCX")
    opt = Instrument("NSE:NIFTY:O", "nubra", "NSE", "option", "NIFTY", "X", ref_id=7, expiry=e, strike=25000.0, option_type="CE")
    core.master.items = {i.instrument_id: i for i in (IDX, f, g, opt)}
    core.loaded_symbols = {"NIFTY", "CRUDEOIL"}
    kinds = lambda: {i.instrument_id for i in core.universe.instruments if i.kind == "future"}
    asyncio.run(core.rebuild_universe("test"))
    assert kinds() == {g.instrument_id}                                  # MCX needs its future as the price
    core.nubra_ready = True
    asyncio.run(core.load_future_basis("NIFTY"))
    assert kinds() == {f.instrument_id, g.instrument_id}

    calls = []

    def call(fn, *a, **kw):
        calls.append(a[0])
        return types.SimpleNamespace(price=2458000 if a[0] == f.symbol else 2445000, prev_close=2440000)
    core.session = types.SimpleNamespace(sdk=types.SimpleNamespace(), call=call)
    monkeypatch.setattr("nubra_python_sdk.marketdata.market_data.MarketData",
                        lambda sdk: types.SimpleNamespace(current_price=None, quote=None))
    key = {"x-api-key": s.admin_key or s.api_key or ""}
    c = TestClient(app)                                                   # no lifespan: no login, no feed
    r = c.get("/api/futures/summary?symbol=NIFTY", headers=key).json()
    assert r["futures"][0]["price"] == 24580.0 and r["futures"][0]["basis_points"] == 130.0
    assert sorted(calls) == sorted([f.symbol, IDX.symbol])
    c.get("/api/futures/summary?symbol=NIFTY", headers=key)
    assert len(calls) == 2                                                # a double click is one request


def test_calculated_chain_columns():
    """Delta Wtd OI = OI x |delta|; Custom Delta = option change / index change, both since the previous close."""
    from types import SimpleNamespace
    from app.chain import build_chain
    from app.livestate import LiveState
    from app.models import Event
    e = date(2026, 12, 29)
    legs = {t: Instrument(f"NSE:NIFTY:{t}", "nubra", "NSE", "option", "NIFTY", t, expiry=e, strike=25650.0, option_type=t, lot_size=65) for t in ("CE", "PE")}
    items = {"NSE:NIFTY": IDX, **{i.instrument_id: i for i in legs.values()}}
    m = SimpleNamespace(items=items, get=items.get)
    live = LiveState(m)
    ev = lambda iid, kind, **f: live.on_event(Event(iid, "PROD", "nubra", 1, 1, kind, f))
    ev("NSE:NIFTY", "snapshot", ltp=25700.0, prev_close=25600.0)
    ev("NSE:NIFTY:CE", "greeks", ltp=220.0, chg_feed=10.0, delta=0.55, oi=1000)                 # previous close 200
    ev("NSE:NIFTY:PE", "greeks", ltp=90.0, chg_feed=-25.0, delta=-0.45, oi=2000)                # previous close 120
    ev("NSE:NIFTY:CE", "depth", ltp=250.0, bids=[], asks=[])                                    # newer price, older change %
    row = build_chain(m, live.snapshot, "NIFTY", e, today=TODAY)["rows"][0]
    assert (row["ce"]["dw_oi"], row["pe"]["dw_oi"]) == (550, 900)
    assert row["ce"]["prev_close"] == 200 and row["ce"]["custom_delta"] == 0.5                  # (250 - 200) / 100
    assert row["pe"]["custom_delta"] == -0.3
    ev("NSE:NIFTY", "snapshot", ltp=25600.0)                                                    # no index change: no value
    assert "custom_delta" not in build_chain(m, live.snapshot, "NIFTY", e, today=TODAY)["rows"][0]["ce"]
