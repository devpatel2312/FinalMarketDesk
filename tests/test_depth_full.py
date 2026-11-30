"""Full-depth order books: Binance local book sync (snapshot + diff stream), live-vs-recorded depth,
Nubra contracts all at full depth (no 5-level tier, no fixed 20 cap)."""
from datetime import date

from app.depth import trim
from app.feeds.orderbook import LocalBook
from app.livestate import LiveState
from app.models import Event, Instrument


# ------------------------------------------------------------------ Binance local book
def test_spot_book_sync_buffer_apply_and_remove():
    b = LocalBook(futures=False)
    assert b.apply({"U": 95, "u": 99, "b": [["100", "1"]], "a": []}) == "buffered"    # before the snapshot
    assert b.apply({"U": 100, "u": 102, "b": [["101", "2"]], "a": [["103", "4"]]}) == "buffered"
    # snapshot lastUpdateId=100: the event ending at 99 is dropped, 100..102 straddles 101 -> applied
    assert b.set_snapshot(100, [["100", "5"], ["99", "1"]], [["102", "3"]]) == "ok"
    assert b.bids == {100.0: 5.0, 99.0: 1.0, 101.0: 2.0} and b.asks == {102.0: 3.0, 103.0: 4.0}
    assert b.apply({"U": 103, "u": 103, "b": [["99", "0"]], "a": []}) == "ok"           # qty 0 removes the level
    assert 99.0 not in b.bids
    bids, asks = b.top()
    assert [x[0] for x in bids] == [101.0, 100.0] and [x[0] for x in asks] == [102.0, 103.0]
    assert b.apply({"U": 110, "u": 111, "b": [], "a": []}) == "resync"                 # gap 104..109


def test_futures_book_uses_previous_update_id():
    b = LocalBook(futures=True)
    b.apply({"U": 90, "u": 95, "pu": 89, "b": [], "a": []})
    b.apply({"U": 96, "u": 105, "pu": 95, "b": [["50", "1"]], "a": []})
    assert b.set_snapshot(100, [["49", "1"]], [["51", "1"]]) == "ok"                    # 96 <= 100 <= 105 applied
    assert b.bids == {49.0: 1.0, 50.0: 1.0}
    assert b.apply({"U": 106, "u": 110, "pu": 105, "b": [], "a": [["52", "2"]]}) == "ok"
    assert b.apply({"U": 111, "u": 115, "pu": 108, "b": [], "a": []}) == "resync"       # pu != previous u


def test_snapshot_older_than_stream_resyncs():
    b = LocalBook(futures=False)
    b.apply({"U": 200, "u": 210, "b": [], "a": []})
    assert b.set_snapshot(100, [], []) == "resync"            # first buffered event does not straddle 101


def test_full_book_has_every_level():
    b = LocalBook(futures=False)
    b.set_snapshot(1, [[str(1000 - i), "1"] for i in range(3000)], [[str(1001 + i), "1"] for i in range(3000)])
    bids, asks = b.top(0)
    assert len(bids) == len(asks) == 3000 and bids[0][0] == 1000.0 and asks[0][0] == 1001.0
    assert len(b.top(20)[0]) == 20


# ------------------------------------------------------------------ live view vs recording
def test_trim_zero_means_all():
    lv = [(float(i), 1.0, 0) for i in range(1, 50)]
    assert len(trim(lv, 0)) == 49 and len(trim(lv, 5)) == 5


def test_live_state_keeps_full_book_records_top_n_throttled():
    inst = Instrument("BINANCE:SPOT:BTCUSDT", "binance", "BINANCE", "spot", "BTC", "BTCUSDT")

    class M:
        def get(self, k): return inst if k == inst.instrument_id else None

    ls = LiveState(M(), None, depth_policy=lambda iid: (0, 1000, 1000))
    book = lambda ts, shift: Event(inst.instrument_id, "T", "binance", ts, ts, "depth", {
        "bids": [(60000 - i + shift, 0.5, 0) for i in range(2500)], "asks": [(60001 + i + shift, 0.25, 0) for i in range(2500)]})
    out = ls.on_event(book(1_000, 0))
    rec = [e for e in out if e.kind == "depth"]
    assert len(ls.depth_snapshot(inst.instrument_id)["bids"]) == 2500            # live: every level
    assert len(rec) == 1 and len(rec[0].fields["bid_px"]) == 1000                # recorded: top 1000
    assert ls.snapshot(inst.instrument_id)["total_bid_qty"] == 1250.0
    assert not [e for e in ls.on_event(book(1_400, 1)) if e.kind == "depth"]      # < 1 s later: live only
    assert ls.depth_snapshot(inst.instrument_id)["bids"][0][0] == 60001.0
    assert [e for e in ls.on_event(book(2_100, 2)) if e.kind == "depth"]          # >= 1 s: recorded again


# ------------------------------------------------------------------ Nubra: every contract at full depth
def test_universe_gives_every_contract_full_depth_and_follows_the_probe():
    from tests.test_universe_expiry import CFG, DEPTH, at, master
    from app.universe import build_india
    when = at(date(2026, 12, 2))
    cfg = {k: v for k, v in DEPTH.items() if k not in ("all_20",)}
    u = build_india(master(), CFG, when, {"NIFTY": 24000}, {**cfg, "all_levels": True, "max_levels": 20})
    assert {i.depth_levels for i in u.instruments if i.source == "nubra" and i.kind != "index"} == {20}
    u2 = build_india(master(), CFG, when, {"NIFTY": 24000}, {**cfg, "all_levels": True, "max_levels": 50})
    assert {i.depth_levels for i in u2.instruments if i.source == "nubra" and i.kind != "index"} == {50}


def test_recorded_crypto_quantities_keep_fractions():
    from app.depth import to_arrays
    from app.storage.schema import ddl
    a = to_arrays([(60000.0, 0.005, 0)], [(60001.0, 1.25, 0)])
    assert a["bid_qty"] == [0.005] and a["ask_qty"] == [1.25]          # used to be int() -> 0
    stmts = "\n".join(ddl("market", {"ticks": 365, "depth": 30}))
    assert "bid_qty Array(Float64)" in stmts and "MODIFY COLUMN IF EXISTS ask_qty Array(Float64)" in stmts
