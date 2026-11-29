"""Section 8: anchor capture at session end, reconstruction after downtime, flags, day boundary."""
import asyncio
from datetime import date, datetime, time

from app.anchors import (FROM_FEED, LATE_OPEN, PARTIAL_DAY, RECONSTRUCTED, AnchorBook, flag_names,
                         oi_weighted_totals)
from app.models import Event
from app.settings import IST
from app.storage.memory import MemoryStore

D = date(2026, 12, 2)      # Wednesday
IID = "NSE:NIFTY:2026-12-08:24000:CE"


def ms(d, h, m, s=0):
    return int(datetime(d.year, d.month, d.day, h, m, s, tzinfo=IST).timestamp() * 1000)


def book(started=None):
    b = AnchorBook("PROD", holidays=frozenset())
    b.start_day(D, started or ms(D, 9, 0))
    return b


def test_day_open_is_first_update_after_0915():
    b = book()
    b.on_update(IID, ms(D, 9, 14, 59), {"ltp": 99})            # pre-open: ignored
    b.on_update(IID, ms(D, 9, 15, 0), {"ltp": 100, "oi": 10})
    b.on_update(IID, ms(D, 9, 15, 5), {"ltp": 101, "oi": 11})
    a = b.day_open[IID]
    assert a["ltp"] == 100 and a["ts"] == ms(D, 9, 15) and a["flags"] == 0


def test_late_open_flag():
    b = book()
    b.on_update(IID, ms(D, 9, 16, 1), {"ltp": 100})
    assert b.day_open[IID]["flags"] & LATE_OPEN
    b2 = book()
    b2.on_update(IID, ms(D, 9, 16, 0), {"ltp": 100})
    assert not b2.day_open[IID]["flags"] & LATE_OPEN           # "after 09:16:00" is strict


def test_partial_day_flag_when_recorder_started_late():
    b = book(started=ms(D, 11, 0))
    b.on_update(IID, ms(D, 11, 0, 2), {"ltp": 100})
    flags = b.day_open[IID]["flags"]
    assert flags & PARTIAL_DAY and flags & LATE_OPEN
    assert flag_names(flags) == ["late_open", "partial_day"]


def test_missing_open_fields_filled_within_first_minute():
    b = book()
    b.on_update(IID, ms(D, 9, 15, 0), {"ltp": 100})
    b.on_update(IID, ms(D, 9, 15, 20), {"ltp": 101, "iv": 14.2, "delta": 0.5})
    b.on_update(IID, ms(D, 9, 17, 0), {"ltp": 102, "vega": 9.0})
    a = b.day_open[IID]
    assert a["ltp"] == 100 and a["iv"] == 14.2 and a["vega"] is None


def test_capture_session_end_writes_next_trading_day():
    b = book()
    b.on_update(IID, ms(D, 15, 29, 59), {"ltp": 120, "oi": 50, "iv": 13.0})
    b.on_update(IID, ms(D, 15, 31, 0), {"ltp": 999})            # post-market: not the close
    rows = b.capture_session_end()
    assert len(rows) == 1
    r = rows[0]
    assert r["kind"] == "prev_close" and r["ltp"] == 120 and r["trade_date"] == "2026-12-03"


def test_friday_close_serves_monday():
    fri = date(2026, 12, 4)
    b = AnchorBook("PROD", holidays=frozenset())
    b.start_day(fri, ms(fri, 9, 0))
    b.on_update(IID, ms(fri, 15, 0), {"ltp": 1})
    assert b.capture_session_end()[0]["trade_date"] == "2026-12-07"


def test_reconstruct_after_downtime_from_store():
    store = MemoryStore("PROD")
    prev = date(2026, 12, 1)
    evs = [Event(IID, "PROD", "nubra", ms(prev, 15, 29, 50), 0, "greeks", {"ltp": 88.0, "oi": 70.0, "iv": 15.0}),
           Event(IID, "PROD", "nubra", ms(prev, 15, 45), 0, "greeks", {"ltp": 1.0})]   # after close: excluded
    asyncio.run(store.insert_events(evs))
    rows = asyncio.run(store.last_rows_before("PROD", ms(prev, 15, 30), ms(prev, 9, 15)))
    b = book()
    assert b.reconstruct_prev_close(rows) == 1
    a = b.prev_close[IID]
    assert a["ltp"] == 88.0 and a["flags"] & RECONSTRUCTED


def test_reconstruct_does_not_override_captured():
    b = book()
    b.load([{"trade_date": D.isoformat(), "env": "PROD", "instrument_id": IID, "kind": "prev_close",
             "ts": 1, "ltp": 50, "flags": 0}])
    assert b.reconstruct_prev_close({IID: {"ltp": 1, "ts": 2}}) == 0
    assert b.prev_close[IID]["ltp"] == 50


def test_feed_previous_close_fallback():
    b = book()
    b.on_update(IID, ms(D, 9, 15), {"ltp": 100, "prev_close": 90, "prev_oi": 40})
    a = b.prev_close[IID]
    assert a["ltp"] == 90 and a["oi"] == 40 and a["flags"] & FROM_FEED


def test_changes_from_open_and_prev():
    b = book()
    b.on_update(IID, ms(D, 9, 15), {"ltp": 100, "oi": 1000, "iv": 10, "delta": 0.5, "prev_close": 80, "prev_oi": 800})
    e = b.enrich(IID, {"ltp": 110, "oi": 1100, "iv": 12, "delta": 0.55})
    assert e["chg_from_open"]["ltp"] == 10 and e["chg_from_open"]["ltp_pct"] == 10
    assert e["chg_from_open"]["iv"] == 2 and abs(e["chg_from_open"]["delta"] - 0.05) < 1e-9
    assert e["chg_from_prev"]["ltp"] == 30 and e["chg_from_prev"]["oi"] == 300
    assert e["chg_from_prev"]["iv"] is None                     # prev close had no IV


def test_day_boundary_resets_state():
    b = book()
    b.on_update(IID, ms(D, 9, 20), {"ltp": 1})
    b.start_day(date(2026, 12, 3), ms(date(2026, 12, 3), 8, 0))
    assert b.day_open == {} and b.trade_date == date(2026, 12, 3)
    b.on_update(IID, ms(D, 9, 30), {"ltp": 2})                  # yesterday's tick: outside today's session
    assert b.day_open == {}


def test_oi_weighted_totals():
    rows = [{"strike": 1, "ce": {"oi": 10, "chg_from_open": {"vega": 2.0, "theta": -1.0, "iv": 1, "delta": 0, "gamma": 0}},
             "pe": {"oi": 20, "chg_from_open": {"vega": 1.0, "theta": -2.0, "iv": 0, "delta": 0, "gamma": 0}}},
            {"strike": 2, "ce": {"oi": 5, "chg_from_open": {"vega": -1.0, "theta": 0.0, "iv": 0, "delta": 0, "gamma": 0}},
             "pe": None}]
    t = oi_weighted_totals(rows)
    assert t["ce"]["vega"] == 15 and t["pe"]["vega"] == 20 and t["net"]["vega"] == 5
    assert t["ce"]["theta"] == -10 and t["pe"]["theta"] == -40
