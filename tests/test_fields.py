"""TASK 5: the column registry (web/src/lib/fields.json) covers EVERY field of the Nubra option payloads,
and the feeds carry all of them through to the chain."""
import pytest

from app.fields import catalogue, field_keys, map_payload

KEYS = field_keys() | set(catalogue()["internal"])

# ---- sample payloads -----------------------------------------------------------------------------


def _nubra_samples():
    """One instance of every Nubra SDK payload model, every field set (taken from the SDK classes
    themselves, so a field added by a future SDK version shows up here)."""
    W = pytest.importorskip("nubra_python_sdk.ticker.validation")
    R = pytest.importorskip("nubra_python_sdk.marketdata.validation")
    ws_opt = W.OptionData(**{f: i + 1 for i, f in enumerate(W.OptionData.__struct_fields__)})
    rest_opt = R.OptionData.model_validate({f: i + 1 for i, f in enumerate(R.OptionData.model_fields)})
    book = W.OrderBookWrapper(ref_id=1, timestamp=1_795_975_980_000_000_000, last_traded_price=149500,
                              last_traded_quantity=75, volume=1000,
                              bids=[W.Orders(price=149400, quantity=150, num_orders=3)],
                              asks=[W.Orders(price=149600, quantity=75, num_orders=1)])
    index = W.IndexDataWrapper(**{f: (f"X{f}" if f in ("indexname", "exchange") else i + 1)
                                  for i, f in enumerate(W.IndexDataWrapper.__struct_fields__)})
    return {"nubra.option": [ws_opt, rest_opt], "nubra.orderbook": [book], "nubra.index": [index]}, W, R


# ---- the acceptance checks -----------------------------------------------------------------------
def test_registry_covers_every_nubra_option_field():
    samples, W, R = _nubra_samples()
    spec = catalogue()["sources"]["nubra.option"]
    # every field of both SDK option models is listed - no silent drops
    assert set(W.OptionData.__struct_fields__) <= set(spec), set(W.OptionData.__struct_fields__) - set(spec)
    assert set(R.OptionData.model_fields) <= set(spec), set(R.OptionData.model_fields) - set(spec)
    for p in samples["nubra.option"]:
        out = map_payload("nubra.option", p)
        assert not [k for k in out if k.startswith("nubra_")], out          # nothing fell through to 'Other'
        assert set(out) <= KEYS, set(out) - KEYS
        for want in ("ltp", "iv", "delta", "gamma", "theta", "vega", "oi", "prev_oi", "volume", "lot_size", "chg_feed"):
            assert want in out
    assert "price_pcp" in map_payload("nubra.option", samples["nubra.option"][0])   # WebSocket-only field


def test_registry_covers_every_nubra_orderbook_and_index_field():
    samples, W, _ = _nubra_samples()
    src = catalogue()["sources"]
    assert set(W.OrderBookWrapper.__struct_fields__) <= set(src["nubra.orderbook"])
    assert set(W.Orders.__struct_fields__) <= set(src["nubra.orders"])
    assert set(W.IndexDataWrapper.__struct_fields__) <= set(src["nubra.index"])
    for source in ("nubra.orderbook", "nubra.index"):
        out = map_payload(source, samples[source][0])
        assert set(out) <= KEYS and not [k for k in out if k.startswith("nubra_")], out


def test_every_mapped_key_is_a_registered_field():
    for source, spec in catalogue()["sources"].items():
        for raw, m in spec.items():
            if raw.startswith("$") or m in ("@id", "@depth"):
                continue
            key = m if isinstance(m, str) else m["key"]
            assert key in KEYS, (source, raw, key)


def test_registry_entries_are_complete():
    c = catalogue()
    assert set(c["groups"]) == {"Price", "Quantity", "Bid/Ask and depth", "OI", "Volume", "Greeks",
                                "Change from day open", "Change from previous close", "Analytics", "Other"}
    keys = [f["key"] for f in c["fields"]]
    assert len(keys) == len(set(keys))
    for f in c["fields"]:
        assert f["label"] and f["group"] in c["groups"] and f["type"] in ("price", "quantity", "percent", "greek", "time"), f


# ---- units and pass-through ----------------------------------------------------------------------
def test_units_are_converted():
    W = pytest.importorskip("nubra_python_sdk.ticker.validation")
    o = W.OptionData(ref_id=1, timestamp=1_795_975_980_123_000_000, last_traded_price=12345, iv=0.1555,
                     open_interest=500, price_pcp=12000)
    out = map_payload("nubra.option", o)
    assert out["ltp"] == 123.45 and out["price_pcp"] == 120.0                 # paise -> rupees
    assert out["iv"] == pytest.approx(15.55) and out["ts"] == 1_795_975_980_123   # fraction -> %, ns -> ms


def test_new_unknown_field_passes_through_to_other():
    out = map_payload("nubra.option", {"ref_id": 1, "last_traded_price": 12345, "newMetric": "0.25", "note": "text"})
    assert out["ltp"] == 123.45 and out["nubra_new_metric"] == 0.25 and "nubra_note" not in out


def test_feed_fields_reach_the_chain_leg():
    """LiveState merges every numeric field (and depth totals); the chain leg exposes them."""
    from datetime import date
    from app.chain import build_chain
    from app.livestate import LiveState
    from app.models import Event, Instrument, option_id

    e = date(2026, 12, 29)
    ce = Instrument(option_id("NSE", "NIFTY", e, 25000.0, "CE"), "nubra", "NSE", "option", "NIFTY", "X", expiry=e,
                    strike=25000.0, option_type="CE", lot_size=75)
    idx = Instrument("NSE:NIFTY", "nubra", "NSE", "index", "NIFTY", "NIFTY")

    class Master:
        items = {ce.instrument_id: ce, idx.instrument_id: idx}
        def get(self, k): return self.items.get(k)

    ls = LiveState(Master(), None)
    ls.on_event(Event(idx.instrument_id, "T", "nubra", 1, 1, "snapshot", {"ltp": 25010.0}))
    ls.on_event(Event(ce.instrument_id, "T", "nubra", 2, 2, "greeks",
                      {"ltp": 120.0, "oi": 1000, "price_pcp": 118.0, "lot_size": 75, "nubra_new_thing": 7}))
    ls.on_event(Event(ce.instrument_id, "T", "nubra", 3, 3, "depth",
                      {"bids": [(119.5, 150, 3), (119.0, 300, 5)], "asks": [(120.5, 75, 1)], "ltq": 75}))
    leg = build_chain(Master(), ls.snapshot, None, "NIFTY", e)["rows"][0]["ce"]
    assert (leg["price_pcp"], leg["lot_size"], leg["nubra_new_thing"], leg["ltq"]) == (118.0, 75, 7, 75)
    assert (leg["bid_orders"], leg["ask_orders"], leg["total_bid_qty"], leg["total_ask_qty"]) == (3, 1, 450, 75)
