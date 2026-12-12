"""Smoke test: real Nubra and Binance captures parse into the normalised models with sane values."""
from __future__ import annotations

from app.orderflow import config
from app.orderflow.models import Aggressor, OptType, Venue
from app.orderflow.normalize import binance as bn
from app.orderflow.normalize import nubra as nb


# ------------------------------------------------------------------------------------------- config
def test_config_files_validate():
    s = config.load_settings()
    ev = config.load_events()
    assert 1 <= s.expiry_selection.max_expiries <= 5
    assert s.orderflow.bucket_for("NIFTY") == 5 and s.orderflow.bucket_for("BANKNIFTY") == 10
    assert s.orderflow.bucket_for("RELIANCE", 1284.7) in (0.2, 0.25, 0.5)   # auto bucket for an unlisted stock
    assert ev.events and all(e.verify for e in ev.events)               # nothing verified yet


# -------------------------------------------------------------------------------------------- Nubra
def test_nubra_instruments(nubra_fx):
    rows = nubra_fx.load("instruments_NIFTY")
    inst = nb.instruments(rows)
    assert inst, "no NIFTY options parsed"
    i = next(iter(inst.values()))
    assert i.venue is Venue.NUBRA and i.underlying == "NIFTY" and i.exchange == "NSE"
    assert {x.lot_size for x in inst.values()} == {65.0}          # from the master, not hardcoded
    assert all(x.strike > 1000 for x in inst.values())            # rupees, not paise
    assert len({x.expiry for x in inst.values()}) >= 2
    assert {x.opt for x in inst.values()} == {OptType.CE, OptType.PE}


def test_nubra_chain_every_expiry(nubra_fx):
    master = nb.instruments(nubra_fx.load("instruments_NIFTY"))
    n = 0
    for name, body in nubra_fx.load_all("chain_NIFTY_*"):
        snap = nb.chain(body, master)
        n += 1
        assert snap.underlying == "NIFTY" and snap.underlying_price and 10_000 < snap.underlying_price < 100_000, name
        assert snap.all_expiries and snap.expiry in snap.all_expiries
        assert all(q.source == "chain" and not q.bids and not q.asks for q in snap.quotes.values())  # chain has no book
        if snap.expiry == snap.all_expiries[0]:
            assert snap.with_ltp(), "nearest expiry should have traded strikes"
    assert n >= 3


def test_nubra_depth_books(nubra_fx):
    books = [nb.orderbook(b) for _, b in nubra_fx.load_all("depth_*")]
    assert books
    full = [q for q in books if q.bids and q.asks]
    assert full, "no two-sided books captured"
    for q in full:
        assert all(a.price > b.price for a, b in zip(q.bids, q.bids[1:])), "bids must be best (highest) first"
        assert all(a.price < b.price for a, b in zip(q.asks, q.asks[1:])), "asks must be best (lowest) first"
        assert q.best_bid.price < q.best_ask.price and q.mid is not None
        assert q.volume and q.volume > 0                                   # cumulative volume present
        assert all(l.orders is not None and l.orders >= 1 for l in q.bids + q.asks)  # order counts
        assert q.ts_ms > 1_700_000_000_000                                  # ms, not ns
    assert max(len(q.bids) for q in full) == 20


def test_nubra_quantities_are_units_not_lots(nubra_fx):
    """NIFTY lot = 65: every NIFTY depth quantity must be a multiple of 65 (units, not lots)."""
    for _, b in nubra_fx.load_all("depth_NIFTY_*"):
        q = nb.orderbook(b)
        for l in q.bids + q.asks:
            assert l.qty % 65 == 0, l


def test_nubra_candles(nubra_fx):
    c = nb.candles(nubra_fx.load("candles_NIFTY_1m"), "NIFTY")
    assert len(c) > 300
    assert all(x.low <= min(x.open, x.close) and x.high >= max(x.open, x.close) for x in c)
    assert all(b.ts_ms > a.ts_ms for a, b in zip(c, c[1:]))
    s = nb.candles(nubra_fx.load("candles_RELIANCE_1m"), "RELIANCE")
    assert any(x.volume for x in s), "stock candles should carry per-bar volume"


def test_nubra_closed_snapshot_flag(nubra_fx):
    assert nubra_fx.manifest["market_state"] in ("MARKET_CLOSED", "LIVE_OR_TODAY")


def test_nubra_mcx_and_bse_parse(nubra_fx):
    for asset, ex in (("CRUDEOIL", "MCX"), ("SENSEX", "BSE")):
        files = nubra_fx.files(f"chain_{asset}_*")
        if not files:
            continue
        snap = nb.chain(nubra_fx.load(f"chain_{asset}_*"), nb.instruments(nubra_fx.load(f"instruments_{asset}")))
        assert snap.exchange == ex and snap.quotes


# ------------------------------------------------------------------------------------------ Binance
def test_binance_instruments(binance_fx):
    inst = bn.instruments(binance_fx.load("exchangeInfo"), ["BTC", "ETH"])
    assert {i.underlying for i in inst.values()} == {"BTC", "ETH"}
    i = next(iter(inst.values()))
    assert i.venue is Venue.BINANCE and i.unit == 1.0 and i.strike > 0
    assert all(i.expiry_ts_ms % 86_400_000 == 8 * 3_600_000 for i in inst.values())   # 08:00 UTC expiries


def test_binance_depth_and_ws_depth(binance_fx):
    two_sided = 0
    for name, body in binance_fx.load_all("depth_*"):
        q = bn.depth(name.split("_", 1)[1].split(".")[0], body)
        assert all(l.orders is None for l in q.bids + q.asks)            # no order counts on Binance
        if q.bids and q.asks:
            two_sided += 1
            assert q.best_bid.price < q.best_ask.price
    assert two_sided
    ws = binance_fx.load("ws_depth20")
    if ws:
        stream, data = bn.ws_unwrap(ws[0]["msg"])
        q = bn.depth(data["s"], data)
        assert q.key.startswith("binance:") and (q.bids or q.asks)


def test_binance_trades_have_exchange_aggressor(binance_fx):
    rest = [bn.trade_rest(t) for _, rows in binance_fx.load_all("trades_*") for t in rows]
    assert rest and all(t.aggressor in (Aggressor.BUY, Aggressor.SELL) for t in rest)
    ws = [bn.trade_ws(bn.ws_unwrap(m["msg"])[1]) for m in binance_fx.load("ws_optionTrade")]
    for t, m in zip(ws, binance_fx.load("ws_optionTrade")):
        d = m["msg"]["data"]
        # taker side S must agree with "is the buyer the maker" m
        assert (t.aggressor is Aggressor.SELL) == bool(d["m"])


def test_binance_mark_top_index_klines(binance_fx):
    msg = binance_fx.load("ws_optionMarkPrice")[0]["msg"]
    tops = [bn.mark_top(d) for d in bn.ws_unwrap(msg)[1]]
    assert len(tops) > 100 and any(q.bids and q.asks for q in tops)
    idx = bn.index_ws(bn.ws_unwrap(binance_fx.load("ws_index")[0]["msg"])[1])
    assert {"BTC", "ETH"} <= {t.underlying for t in idx}
    k = bn.spot_klines(binance_fx.load("spot_klines_BTCUSDT_1m"))
    assert len(k) == 1000 and all(x.low <= x.close <= x.high for x in k)
