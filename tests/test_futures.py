"""Futures summary (app/futures.py) and GET /api/futures/summary - TASK 4."""
import time
from datetime import date

import pytest
from fastapi.testclient import TestClient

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
    (95210.5, 95000.0, 210.5, 0.222),        # crypto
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
    assert F.days_to_expiry(None, TODAY) is None                # perpetual


def test_labels():
    assert F.label(F1) == "DEC FUT" and F.label(F2) == "JAN FUT"
    assert F.label(Instrument("BINANCE:PERP:BTCUSDT", "binance", "BINANCE", "perp", "BTC", "BTCUSDT")) == "PERP"


def test_active_futures_order_limit_and_expired():
    assert F.active_futures([F3, OLD, F1, F4, F2, IDX], "NIFTY", TODAY, 3) == [F1, F2, F3]
    perp = Instrument("BINANCE:PERP:BTCUSDT", "binance", "BINANCE", "perp", "BTC", "BTCUSDT")
    q1 = Instrument("BINANCE:FUT:BTCUSDT_261225", "binance", "BINANCE", "future", "BTC", "BTCUSDT_261225", expiry=date(2026, 12, 25))
    assert F.active_futures([q1, perp], "BTC", TODAY) == [perp, q1]     # perpetual first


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
@pytest.fixture
def client(mock_settings):
    from app.main import create_app
    with TestClient(create_app(mock_settings)) as c:
        yield c


def _wait_prices(client, sym, n):
    for _ in range(60):
        r = client.get(f"/api/futures/summary?symbol={sym}").json()
        if r["spot"]["price"] is not None and sum(f["price"] is not None for f in r["futures"]) >= n:
            return r
        time.sleep(0.25)
    raise AssertionError(r)


@pytest.mark.parametrize("sym", ["NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"])
def test_api_three_futures_per_index(client, sym):
    r = _wait_prices(client, sym, 3)
    assert len(r["futures"]) == 3
    exps = [f["expiry"] for f in r["futures"]]
    assert exps == sorted(exps) and len(set(exps)) == 3
    spot = r["spot"]["price"]
    for f in r["futures"]:
        assert f["missing"] is None
        # the difference is exactly future - index (prices are read in the same request)
        assert f["basis_points"] == pytest.approx(f["price"] - spot, abs=0.011)
        assert f["basis_pct"] == pytest.approx((f["price"] - spot) / spot * 100, abs=0.001)
        assert f["basis_points"] > 0                     # mock futures trade at carry (premium)
        assert f["days_to_expiry"] >= 0 and f["last_tick_ts"]
        assert {"price", "change", "change_pct", "basis_points", "basis_pct", "days_to_expiry", "last_tick_ts"} <= f.keys()


def test_api_crypto_perp_and_quarterlies(client):
    r = _wait_prices(client, "BTC", 2)
    kinds = [f["kind"] for f in r["futures"]]
    assert kinds[0] == "perp" and kinds.count("future") == 2
    assert client.get("/api/futures/summary?symbol=BTCUSDT").json()["symbol"] == "BTC"


def test_api_stock_futures_and_debug(client):
    r = client.get("/api/futures/summary?symbol=RELIANCE").json()
    assert len(r["futures"]) == 3
    d = client.get("/api/futures/debug").json()
    groups = {(g["group"], g["symbol"]): g for g in d["groups"]}
    for sym in ("NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"):
        assert len(groups[("index", sym)]["futures"]) == 3
        assert all(f["subscribed"] for f in groups[("index", sym)]["futures"])
    assert ("stock", "HDFCBANK") in groups and ("crypto", "BTC") in groups
    assert client.get("/api/futures/summary?symbol=NOPE").status_code == 404


def test_master_cache_never_freezes_crypto(tmp_path):
    """The day's instrument cache holds Nubra only; the fresh Binance list (e.g. new quarterlies) is
    merged on every load, also over an older cache that still contained crypto."""
    import types
    from app.instruments import InstrumentMaster
    s = types.SimpleNamespace(data_dir=str(tmp_path), env="TEST")
    old_crypto = Instrument("BINANCE:PERP:BTCUSDT", "binance", "BINANCE", "perp", "BTC", "BTCUSDT")
    q = Instrument("BINANCE:FUT:BTCUSDT_261225", "binance", "BINANCE", "future", "BTC", "BTCUSDT_261225", expiry=date(2026, 12, 25))
    opt = Instrument("NSE:NIFTY:2026-12-01:25000.0:CE", "nubra", "NSE", "option", "NIFTY", "X", ref_id=7,
                     expiry=date(2026, 12, 1), strike=25000.0, option_type="CE")
    InstrumentMaster(s, lambda: [IDX, F1, opt, old_crypto]).load()              # cache written with crypto inside
    fresh = [old_crypto, q]
    m = InstrumentMaster(s, lambda: (_ for _ in ()).throw(AssertionError("cache should be used")), extra=lambda: fresh)
    m.load()
    assert set(m.items) == {IDX.instrument_id, F1.instrument_id, opt.instrument_id, old_crypto.instrument_id, q.instrument_id}
    m2 = InstrumentMaster(s, lambda: [IDX, opt], extra=lambda: [])              # mock / Binance down: keep as loaded
    m2.load(force=True)
    assert set(m2.items) == {IDX.instrument_id, opt.instrument_id}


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
