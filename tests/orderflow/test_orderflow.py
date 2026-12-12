"""Order-flow tests. Every case starts from a REAL captured book (tests/fixtures) and applies explicit
before/after changes - no random or generated books."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import numpy as np
import pytest

from app.orderflow.aggressor import Direction, classify, index_direction
from app.orderflow.config import load_settings
from app.orderflow.consumption import book_changes
from app.orderflow.flow import UnderlyingFlow
from app.orderflow.footprint import NO_ORDERFLOW, Cell
from app.orderflow.instruments import InstrumentStore
from app.orderflow.ladder import Ladder, bucket_floor
from app.orderflow.models import Aggressor, BookLevel, OptionQuote, OptType, TradeTick, Venue
from app.orderflow.normalize import binance as bn
from app.orderflow.normalize import nubra as nb

S = load_settings()


# ---------------------------------------------------------------------------------- helpers
def _books(fx, asset="NIFTY"):
    out = {}
    for _, b in fx.load_all(f"depth_{asset}_*"):
        q = nb.orderbook(b)
        out[q.key] = q
    return out


def _pick(fx, opt: OptType, asset="NIFTY"):
    """A real two-sided book of the requested type (nearest expiry, deepest book)."""
    master = nb.instruments(fx.load(f"instruments_{asset}"))
    books = [q for k, q in _books(fx, asset).items() if k in master and master[k].opt is opt and q.bids and q.asks]
    q = max(books, key=lambda q: (len(q.bids) + len(q.asks), -master[q.key].expiry.toordinal()))
    return master[q.key], q


def _copy(q: OptionQuote, **kw) -> OptionQuote:
    """New quote (fresh memo) with explicit changes."""
    return OptionQuote(kw.get("key", q.key), kw.get("ts_ms", q.ts_ms + 1000),
                       kw.get("bids", [BookLevel(l.price, l.qty, l.orders) for l in q.bids]),
                       kw.get("asks", [BookLevel(l.price, l.qty, l.orders) for l in q.asks]),
                       kw.get("ltp", q.ltp), kw.get("ltq", q.ltq), kw.get("volume", q.volume), source=q.source)


# ---------------------------------------------------------------------------- aggressor table
def test_aggressor_table_all_four_cases(nubra_fx):
    _, ce = _pick(nubra_fx, OptType.CE)
    _, pe = _pick(nubra_fx, OptType.PE)
    cases = [  # (option, book, trade price, expected aggressor, expected index direction)
        (OptType.CE, ce, ce.best_ask.price, Aggressor.BUY, Direction.BULLISH),    # CE bought at ask
        (OptType.PE, pe, pe.best_bid.price, Aggressor.SELL, Direction.BULLISH),   # PE sold at bid
        (OptType.CE, ce, ce.best_bid.price, Aggressor.SELL, Direction.BEARISH),   # CE sold at bid
        (OptType.PE, pe, pe.best_ask.price, Aggressor.BUY, Direction.BEARISH),    # PE bought at ask
    ]
    for opt, book, px, agg, direction in cases:
        a, rule = classify(px, book.best_bid.price, book.best_ask.price)
        assert (a, rule) == (agg, "ask" if agg is Aggressor.BUY else "bid")
        assert index_direction(opt, a) is direction
    # beyond the touch still counts (at/above ask, at/below bid)
    assert classify(ce.best_ask.price + 5, ce.best_bid.price, ce.best_ask.price)[0] is Aggressor.BUY
    assert classify(ce.best_bid.price - 5, ce.best_bid.price, ce.best_ask.price)[0] is Aggressor.SELL


def test_aggressor_inside_and_mid_spread(nubra_fx):
    _, ce = _pick(nubra_fx, OptType.CE)
    b, a = ce.best_bid.price, ce.best_ask.price
    assert a - b >= 0.1, "need a real spread of at least two ticks"
    mid = (a + b) / 2
    # resolution order (Prompt 9): nearer side -> tick rule on the option's LTP -> index direction -> split
    assert classify(mid + (a - mid) / 2, b, a) == (Aggressor.BUY, "near")         # closer to the ask
    assert classify(mid - (mid - b) / 2, b, a) == (Aggressor.SELL, "near")        # closer to the bid
    assert classify(mid, b, a, last_price=mid - 1) == (Aggressor.BUY, "tick")      # exactly mid: up-tick
    assert classify(mid, b, a, last_price=mid + 1) == (Aggressor.SELL, "tick")     # down-tick
    # zero tick: index direction is the tie-breaker (up -> CE bought / PE sold; down -> opposite)
    assert classify(mid, b, a, mid, index_move=+4, opt=OptType.CE) == (Aggressor.BUY, "index")
    assert classify(mid, b, a, mid, index_move=-4, opt=OptType.CE) == (Aggressor.SELL, "index")
    assert classify(mid, b, a, mid, index_move=+4, opt=OptType.PE) == (Aggressor.SELL, "index")
    assert classify(mid, b, a, mid, index_move=-4, opt=OptType.PE) == (Aggressor.BUY, "index")
    # the index is ONLY a tie-breaker: a quote-rule trade ignores it
    assert classify(b, b, a, mid, index_move=+50, opt=OptType.CE) == (Aggressor.SELL, "bid")
    assert classify(mid, b, a, mid, index_move=0, opt=OptType.CE) == (Aggressor.UNKNOWN, "split")
    assert classify(mid, b, a) == (Aggressor.UNKNOWN, "split")                     # -> split 50/50
    assert index_direction(OptType.CE, Aggressor.UNKNOWN) is Direction.UNKNOWN


# --------------------------------------------------------------------------- consume vs cancel
def test_consumed_vs_cancelled(nubra_fx):
    _, prev = _pick(nubra_fx, OptType.CE)
    a0, a1 = prev.asks[0], prev.asks[1]
    # after: best ask fully taken, second ask lost 1 lot more than what traded beyond the first, a bid shrinks
    lot = 65
    executed = a0.qty + lot                               # buyer took all of a0 and one lot of a1
    new_asks = [BookLevel(a1.price, a1.qty - 2 * lot, a1.orders)] + [BookLevel(l.price, l.qty, l.orders) for l in prev.asks[2:]]
    new_bids = [BookLevel(prev.bids[0].price, prev.bids[0].qty - lot, prev.bids[0].orders)] + \
               [BookLevel(l.price, l.qty, l.orders) for l in prev.bids[1:]]
    new = _copy(prev, asks=new_asks, bids=new_bids)
    ch = {(c.is_ask, c.price): c for c in book_changes(prev, new, {Aggressor.BUY: executed}, max_levels=99)}
    c0, c1, cb = ch[(True, a0.price)], ch[(True, a1.price)], ch[(False, prev.bids[0].price)]
    assert (c0.consumed, c0.cancelled) == (a0.qty, 0)               # touch fully consumed
    assert (c1.consumed, c1.cancelled) == (lot, lot)                # 1 lot traded, 1 lot pulled
    assert (cb.consumed, cb.cancelled) == (0, lot)                  # bid side shrink without a sell = cancel
    assert c0.orders_consumed == a0.orders                          # the level's orders disappeared, all consumed
    # same shrinkage with NO volume: everything is a cancel (never infer trades from depth alone)
    for c in book_changes(prev, new, {}, max_levels=99):
        assert c.consumed == 0 and c.cancelled == c.reduced


def test_level_pushed_out_of_window_is_not_a_cancel(nubra_fx):
    _, prev = _pick(nubra_fx, OptType.CE)
    n = len(prev.asks)
    better = BookLevel(prev.asks[0].price - 0.05, 65, 1)
    new = _copy(prev, asks=[better] + [BookLevel(l.price, l.qty, l.orders) for l in prev.asks[:-1]])
    assert book_changes(prev, new, {}, max_levels=n) == [] or all(not c.is_ask for c in book_changes(prev, new, {}, max_levels=n))


# ------------------------------------------------------------------------------- imbalance
def test_imbalance_flags():
    assert Cell(bull_dq=300, bear_dq=100).imbalance(3) == "bull"          # exactly 3x
    assert Cell(bull_dq=299, bear_dq=100).imbalance(3) is None
    assert Cell(bull_dq=10, bear_dq=45).imbalance(3) == "bear"
    assert Cell(bull_dq=50, bear_dq=0).imbalance(3) == "bull"             # one-sided
    assert Cell().imbalance(3) is None
    assert Cell(bull_dq=50, bear_dq=0).imbalance(3, min_dq=100) is None   # too small to highlight


# ------------------------------------------------------------------------- bucket aggregation
def _flow(fx, asset="NIFTY"):
    rows = fx.load(f"instruments_{asset}")
    master = nb.instruments(rows)
    store = InstrumentStore(Venue.NUBRA).load(master.values())
    books = _books(fx, asset)
    exp = sorted({master[k].expiry for k in books if k in master})[0]
    chain = nb.chain(next(b for _, b in fx.load_all(f"chain_{asset}_{exp:%Y%m%d}")), master)
    f = UnderlyingFlow(S, "india", asset, store)
    f.set_expiries([exp])
    f.on_event(chain)
    for q in books.values():
        f.on_event(q)                                  # first sight = baseline, never a trade
    now = max(q.ts_ms for q in books.values())
    assert f.recompute(now, force=True)
    return f, master, books, now


def test_ladder_bucket_aggregation(nubra_fx):
    f, master, books, now = _flow(nubra_fx)
    view = f.ladder_view()
    size = S.orderflow.bucket_for("NIFTY")
    assert view and all(abs(px / size - round(px / size)) < 1e-9 for px in view)       # lower edges on the grid
    p = f.pricings[0]
    v = p.lv_valid
    sup, res = Ladder.totals(view)
    assert res == pytest.approx(p.lv_dq[v & p.lv_resistance].sum())
    assert sup == pytest.approx(p.lv_dq[v & ~p.lv_resistance].sum())
    # every level landed in the bucket containing its S*
    for px, row in list(view.items())[:20]:
        in_b = v & (bucket_floor(p.lv_px, size) == px)
        assert row.res_dq + row.sup_dq == pytest.approx(p.lv_dq[in_b].sum())
        assert row.res_qty + row.sup_qty == pytest.approx(p.lv_lots[in_b].sum())      # quantity in lots
    # tooltip breakdown of the biggest bucket adds up and carries lots / orders
    big = max(view.values(), key=lambda r: r.res_dq + r.sup_dq)
    bd = f.ladder.breakdown(big.price, limit=10_000)
    assert sum(r["dq"] for r in bd) == pytest.approx(big.res_dq + big.sup_dq)
    assert all(r["lots"] == r["qty"] / 65 and r["orders"] is not None for r in bd)
    # per-expiry filter: a filter on an expiry we do not hold gives an empty ladder
    assert f.ladder_view([datetime(2030, 1, 1).date()]) == {}
    assert f.fp.series("1m") == [], "baseline books must not create trades"


# --------------------------------------------------------------------------- end to end flow
def test_flow_trade_consumption_and_footprint(nubra_fx):
    f, master, books, now = _flow(nubra_fx)
    ce_key = max((k for k in books if master[k].opt is OptType.CE and master[k].expiry == f.expiries[0]
                  and books[k].asks and books[k].bids), key=lambda k: len(books[k].asks))
    pe_key = max((k for k in books if master[k].opt is OptType.PE and master[k].expiry == f.expiries[0]
                  and books[k].asks and books[k].bids), key=lambda k: len(books[k].bids))
    ce, pe = books[ce_key], books[pe_key]
    spot = f.spot
    t0 = now - now % 60_000 + 120_000                         # start of a minute: both trades in one 1m candle
    # CE: one lot bought at the ask, consuming one order at the touch -> BULLISH
    a0 = ce.asks[0]
    lot = master[ce_key].lot_size
    ce2 = _copy(ce, ts_ms=t0 + 1_000, ltp=a0.price, volume=ce.volume + lot,
                asks=[BookLevel(a0.price, a0.qty - lot, (a0.orders or 1) - 1)] + [BookLevel(l.price, l.qty, l.orders) for l in ce.asks[1:]])
    # PE: two lots bought at the ask -> BEARISH; plus a cancelled bid (shrink without a sell)
    p0, b0 = pe.asks[0], pe.bids[0]
    pe2 = _copy(pe, ts_ms=t0 + 2_000, ltp=p0.price, volume=pe.volume + 2 * lot,
                asks=[BookLevel(p0.price, max(p0.qty - 2 * lot, 0), p0.orders)] + [BookLevel(l.price, l.qty, l.orders) for l in pe.asks[1:]],
                bids=[BookLevel(b0.price, b0.qty - lot, b0.orders)] + [BookLevel(l.price, l.qty, l.orders) for l in pe.bids[1:]])
    # a trade is weighted with the delta valid at its moment (the pricing before the trade's update)
    d_ce, d_pe = abs(f.greeks[ce_key].delta), abs(f.greeks[pe_key].delta)
    f.on_event(ce2)
    f.on_event(pe2)
    f.recompute(t0 + 3_000, force=True)
    c = f.fp.candle("1m", t0)
    assert c is not None
    cell = c.cell(float(bucket_floor(spot, f.bucket)))       # index_at_trade: footprint at the index price
    assert cell.bull_dq == pytest.approx(1 * d_ce)            # footprint = traded LOTS x |delta|
    assert cell.bear_dq == pytest.approx(2 * d_pe)
    assert cell.bull_qty == pytest.approx(1) and cell.bear_qty == pytest.approx(2)
    assert cell.trades == 2 and cell.unknown_dq == 0
    assert cell.ask_orders_consumed == pytest.approx(1)      # the CE touch lost one order to the trade
    canc = sum(x.cancelled_qty for x in c.cells.values())
    assert canc == pytest.approx(1)                          # the PE bid shrink with no sell (1 lot)
    assert c.delta == pytest.approx(d_ce - 2 * d_pe)
    assert c.poc == float(bucket_floor(spot, f.bucket))
    assert f.fp.net_delta(t0) == pytest.approx(c.delta)
    # candles we did not capture are reported as no_orderflow
    st = f.fp.status("1m", [c.ts_ms, c.ts_ms - 86_400_000])
    assert st[c.ts_ms] == "captured" and st[c.ts_ms - 86_400_000] == NO_ORDERFLOW


def test_flow_implied_footprint_source(nubra_fx):
    s2 = S.model_copy(update={"orderflow": S.orderflow.model_copy(update={"footprint_price_source": "implied"})})
    f, master, books, now = _flow(nubra_fx)
    f.s = s2
    k = max((k for k in books if master[k].opt is OptType.CE and master[k].expiry == f.expiries[0]
             and books[k].asks), key=lambda k: len(books[k].asks))
    q = books[k]
    f.on_event(_copy(q, ts_ms=now + 60_000, ltp=q.asks[0].price, volume=q.volume + 65))
    f.recompute(now + 61_000, force=True)
    cells = f.fp.candle("1m", now + 60_000).cells
    (px, cell), = [(p, c) for p, c in cells.items() if c.trades]
    assert px >= bucket_floor(f.spot, f.bucket)               # CE bought at the ask maps at/above the index
    assert cell.bull_dq > 0 and cell.bear_dq == 0


def test_unknown_aggressor_split_5050(nubra_fx):
    f, master, books, now = _flow(nubra_fx)
    k = max((k for k in books if master[k].expiry == f.expiries[0] and books[k].asks and books[k].bids),
            key=lambda k: books[k].asks[0].price - books[k].bids[0].price)
    q = books[k]
    mid = (q.asks[0].price + q.bids[0].price) / 2
    f.on_event(_copy(q, ts_ms=now + 59_000, ltp=mid))                           # LTP moves to the mid (no volume)
    f.on_event(_copy(q, ts_ms=now + 60_000, ltp=mid, volume=q.volume + 130))   # trade AT the mid: zero tick, index flat
    f.recompute(now + 61_000, force=True)
    cell = next(c for c in f.fp.candle("1m", now + 60_000).cells.values() if c.trades)
    assert cell.bull_dq == pytest.approx(cell.bear_dq) and cell.unknown_dq == pytest.approx(cell.bull_dq * 2)
    assert f.diag["trade_split_5050"] == 1


def test_binance_trade_uses_exchange_side(binance_fx):
    info = binance_fx.load("exchangeInfo")
    store = InstrumentStore(Venue.BINANCE).load(bn.instruments(info).values())
    msgs = [m["msg"]["data"] for m in binance_fx.load("ws_optionTrade")]
    d = msgs[0]
    inst = store.by_key[f"binance:{d['s']}"]
    f = UnderlyingFlow(S, "crypto", inst.underlying, store)
    f.set_expiries([inst.expiry])
    idx = bn.index_ws(binance_fx.load("ws_index")[0]["msg"]["data"])
    f.on_event(next(t for t in idx if t.underlying == inst.underlying))
    mark = binance_fx.load("ws_optionMarkPrice")
    for m in mark:
        for x in m["msg"]["data"]:
            if x["s"] == d["s"]:
                f.on_event(bn.mark_top(x))                    # gives the venue delta until our own pricing runs
    t = bn.trade_ws(d)
    t = replace(t, ts_ms=f.spot_ts + 1)
    f.on_event(t)
    f.recompute(force=True)
    cells = [c for c in f.fp.candle("1m", t.ts_ms).cells.values() if c.trades]
    assert cells, f.diag
    want = index_direction(inst.opt, t.aggressor)
    assert (cells[0].bull_dq > 0) == (want is Direction.BULLISH) and cells[0].unknown_dq == 0
    assert f.diag["rule_exchange"] == 1


def test_depth_book_is_not_replaced_by_top_of_book(binance_fx):
    """Binance symbols with a depth stream also get 1-level tops from the mark stream: depth must win."""
    store = InstrumentStore(Venue.BINANCE).load(bn.instruments(binance_fx.load("exchangeInfo")).values())
    msg = binance_fx.load("ws_depth20")[0]["msg"]["data"]
    depth = bn.depth(msg["s"], msg)
    inst = store.by_key[depth.key]
    f = UnderlyingFlow(S, "crypto", inst.underlying, store)
    f.set_expiries([inst.expiry])
    f.on_event(depth)
    top = OptionQuote(depth.key, depth.ts_ms + 500, depth.bids[:1], depth.asks[:1], source="top", feed_delta=0.4)
    f.on_event(top)
    assert f.books[depth.key] is depth and f.tops[depth.key] is top
    stale = OptionQuote(depth.key, depth.ts_ms + 11_000, depth.bids[:1], depth.asks[:1], source="top")
    f.on_event(stale)                                  # depth went quiet (re-centred away): top takes over
    assert f.books[depth.key] is stale
