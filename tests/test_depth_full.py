"""Full-depth order books: live-vs-recorded depth, Nubra contracts all at full depth (no 5-level tier,
no fixed 20 cap)."""
from datetime import date

from app.depth import trim
from app.livestate import LiveState
from app.models import Event, Instrument


# ------------------------------------------------------------------ live view vs recording
def test_trim_zero_means_all():
    lv = [(float(i), 1.0, 0) for i in range(1, 50)]
    assert len(trim(lv, 0)) == 49 and len(trim(lv, 5)) == 5


def test_live_state_keeps_full_book_records_top_n_throttled():
    inst = Instrument("NSE:RELIANCE", "nubra", "NSE", "stock", "RELIANCE", "RELIANCE")

    class M:
        def get(self, k): return inst if k == inst.instrument_id else None

    ls = LiveState(M(), None, depth_policy=lambda iid: (0, 1000, 1000))
    book = lambda ts, shift: Event(inst.instrument_id, "T", "nubra", ts, ts, "depth", {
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


def test_recorded_quantities_keep_fractions():
    from app.depth import to_arrays
    from app.storage.schema import ddl
    a = to_arrays([(60000.0, 0.005, 0)], [(60001.0, 1.25, 0)])
    assert a["bid_qty"] == [0.005] and a["ask_qty"] == [1.25]          # used to be int() -> 0
    stmts = "\n".join(ddl("market", {"ticks": 365, "depth": 30}))
    assert "bid_qty Array(Float64)" in stmts and "MODIFY COLUMN IF EXISTS ask_qty Array(Float64)" in stmts
