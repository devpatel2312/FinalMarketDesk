"""CANDLE PROFILE tests (docs/SPEC.md "CANDLE PROFILE", Prompt 9). Every case starts from REAL fixture
data (NIFTY instruments, books, prices, Nubra's own deltas and OI) with explicit before/after edits."""
from __future__ import annotations

import asyncio
from datetime import date

import pytest

from app.orderflow.config import load_settings
from app.orderflow.flow import FlowRouter, UnderlyingFlow
from app.orderflow.footprint import CandleFlow, Cell
from app.orderflow.instruments import InstrumentStore
from app.orderflow.models import BookLevel, OptionQuote, OptType, SelectionEvent, UnderlyingTick, Venue
from app.orderflow.normalize import nubra as nb
from app.orderflow.profile import Acc, ProfileEngine, ProfileTrade, allocate, buildup
from app.orderflow.recorder import OrderFlowRecorder
from app.orderflow.sources.replay import ReplayEnd, ReplaySource

S = load_settings()

# The money-flow table exactly as written in docs/SPEC.md (independent of app/orderflow/profile.FLOW)
SPEC_FLOW = {
    ("CE", "ask", "open"): ("bull", +1, "premium"), ("CE", "ask", "close"): ("bear", -1, "margin"),
    ("CE", "ask", "transfer"): ("bull", +1, "premium"),
    ("CE", "bid", "open"): ("bear", +1, "margin"), ("CE", "bid", "close"): ("bull", -1, "premium"),
    ("CE", "bid", "transfer"): ("bear", +1, "premium"),
    ("PE", "ask", "open"): ("bear", +1, "premium"), ("PE", "ask", "close"): ("bull", -1, "margin"),
    ("PE", "ask", "transfer"): ("bear", +1, "premium"),
    ("PE", "bid", "open"): ("bull", +1, "margin"), ("PE", "bid", "close"): ("bear", -1, "premium"),
    ("PE", "bid", "transfer"): ("bull", +1, "premium"),
}


# ------------------------------------------------------------------------------------- real data
def _real(fx):
    master = nb.instruments(fx.load("instruments_NIFTY"))
    store = InstrumentStore(Venue.NUBRA).load(master.values())
    books = {q.key: q for q in (nb.orderbook(b) for _, b in fx.load_all("depth_NIFTY_*"))}
    exp = sorted({master[k].expiry for k in books if k in master})[0]
    chain = nb.chain(next(b for _, b in fx.load_all(f"chain_NIFTY_{exp:%Y%m%d}")), master)
    return store, master, books, exp, chain


def _option(fx, opt: OptType):
    """A real NIFTY option with a two-sided book, its Nubra OI / delta / LTP and the chain's spot."""
    store, master, books, exp, chain = _real(fx)
    k = max((k for k, q in books.items() if k in master and master[k].opt is opt and master[k].expiry == exp
             and q.bids and q.asks and chain.quotes.get(k) and chain.quotes[k].oi and chain.quotes[k].feed_delta),
            key=lambda k: len(books[k].asks) + len(books[k].bids))
    cq = chain.quotes[k]
    return master[k], books[k], float(cq.oi), abs(cq.feed_delta), chain.underlying_price


def _copy(q: OptionQuote, **kw) -> OptionQuote:
    return OptionQuote(q.key, kw.get("ts_ms", q.ts_ms + 1000),
                       kw.get("bids", [BookLevel(l.price, l.qty, l.orders) for l in q.bids]),
                       kw.get("asks", [BookLevel(l.price, l.qty, l.orders) for l in q.asks]),
                       kw.get("ltp", q.ltp), kw.get("ltq", q.ltq), kw.get("volume", q.volume), source=q.source)


def _flow(fx):
    store, master, books, exp, chain = _real(fx)
    f = UnderlyingFlow(S, "india", "NIFTY", store)
    f.set_expiries([exp])
    f.on_event(chain)
    for q in books.values():
        f.on_event(q)
    now = max(q.ts_ms for q in books.values())
    f.recompute(now, force=True)
    return f, master, books, exp, chain, now


def _engine():
    return ProfileEngine("NIFTY", "india", "NSE", False, ["1m", "5m"], absorption_ratio=2.0)


# ----------------------------------------------------------------------------- 12 money-flow cases
@pytest.mark.parametrize("opt", ["CE", "PE"])
@pytest.mark.parametrize("side", ["ask", "bid"])
@pytest.mark.parametrize("kind", ["open", "close", "transfer"])
def test_money_flow_table(nubra_fx, opt, side, kind):
    inst, book, oi_units, ad, spot = _option(nubra_fx, OptType(opt))
    lot = inst.lot_size
    price = book.best_ask.price if side == "ask" else book.best_bid.price
    margin = S.profile.margin_pct["india"] * spot * lot
    traded = 4.0
    # OI change (lots) per scenario: open = +4 (all opening); close = -4 (all closing);
    # transfer = +1 -> 1 opening + 3 transfer (a pure transfer leaves OI unchanged, i.e. no OI update at all)
    d_oi = {"open": +4.0, "close": -4.0, "transfer": +1.0}[kind]
    e = _engine()
    t0 = book.ts_ms - book.ts_ms % 60_000
    e.on_oi(t0, inst, oi_units, book.ltp, ad)                                     # baseline (real OI)
    e.on_trade(ProfileTrade(t0 + 1000, inst, traded, price, side, side, ad, spot, spot, margin_per_lot=margin))
    e.on_oi(t0 + 2000, inst, oi_units + d_oi * lot, book.ltp, ad)
    tot = e.candle("1m", t0)["TOTAL"]

    def expect(k: str, lots: float) -> tuple[float, float]:
        party, sign, cap = SPEC_FLOW[(opt, side, k)]
        v = sign * lots * (price * lot if cap == "premium" else margin)
        return (v, 0.0) if party == "bull" else (0.0, v)

    parts = {"open": [("open", 4.0)], "close": [("close", 4.0)], "transfer": [("open", 1.0), ("transfer", 3.0)]}[kind]
    bull_raw = sum(expect(k, l)[0] for k, l in parts)
    bear_raw = sum(expect(k, l)[1] for k, l in parts)
    m = tot["money"]
    assert m["bull_raw"] == pytest.approx(bull_raw) and m["bear_raw"] == pytest.approx(bear_raw)
    assert m["bull"] == pytest.approx(bull_raw * ad) and m["bear"] == pytest.approx(bear_raw * ad)   # delta-weighted
    assert tot["oi"]["transfer"] == pytest.approx(3.0 if kind == "transfer" else 0.0)
    if kind == "close":                                                           # capital released, not added
        assert m["released"] == pytest.approx(abs(bull_raw + bear_raw) * ad) and m["added"] == 0


# ----------------------------------------------------------------------------------- OI allocation
def test_allocate_cases():
    assert allocate(+3, 5) == (3, 0, 2)          # OI up
    assert allocate(-2, 5) == (0, 2, 3)          # OI down
    assert allocate(0, 5) == (0, 0, 5)           # flat
    assert allocate(+9, 5) == (5, 0, 0)          # dOI > volume: clipped
    assert allocate(-9, 5) == (0, 5, 0)


def test_oi_allocated_across_ask_and_bid_by_volume_share(nubra_fx):
    inst, book, oi_units, ad, spot = _option(nubra_fx, OptType.CE)
    lot, margin = inst.lot_size, S.profile.margin_pct["india"] * spot * inst.lot_size
    a, b = book.best_ask.price, book.best_bid.price
    e = _engine()
    t0 = book.ts_ms - book.ts_ms % 60_000
    e.on_oi(t0, inst, oi_units, book.ltp, ad)
    e.on_trade(ProfileTrade(t0 + 1000, inst, 3, a, "ask", "ask", ad, spot, spot, margin_per_lot=margin))
    e.on_trade(ProfileTrade(t0 + 2000, inst, 1, b, "bid", "bid", ad, spot, spot, margin_per_lot=margin))
    assert e.candle("1m", t0)["TOTAL"]["oi"]["unallocated"] == pytest.approx(4)   # until OI changes
    e.on_oi(t0 + 2500, inst, oi_units, book.ltp, ad)                                # same OI: not an update
    assert e.candle("1m", t0)["TOTAL"]["oi"]["unallocated"] == pytest.approx(4)
    e.on_oi(t0 + 3000, inst, oi_units + 2 * lot, book.ltp, ad)                      # +2 lots over 4 traded
    oi = e.candle("1m", t0)["TOTAL"]["oi"]
    assert (oi["opening"], oi["closing"], oi["transfer"], oi["unallocated"]) == pytest.approx((2, 0, 2, 0))
    assert oi["change_lots"] == pytest.approx(2)
    # ask (3/4 of volume): 1.5 opening + 1.5 transfer -> bulls premium; bid (1/4): 0.5 opening -> bears margin,
    # 0.5 transfer -> bears premium
    m = e.candle("1m", t0)["TOTAL"]["money"]
    assert m["bull_raw"] == pytest.approx(3.0 * a * lot)
    assert m["bear_raw"] == pytest.approx(0.5 * margin + 0.5 * b * lot)


def test_oi_change_beyond_volume_is_clipped(nubra_fx):
    inst, book, oi_units, ad, spot = _option(nubra_fx, OptType.PE)
    e = _engine()
    t0 = book.ts_ms - book.ts_ms % 60_000
    e.on_oi(t0, inst, oi_units, book.ltp, ad)
    e.on_trade(ProfileTrade(t0 + 1000, inst, 2, book.best_bid.price, "bid", "bid", ad, spot, spot, margin_per_lot=1.0))
    e.on_oi(t0 + 2000, inst, oi_units + 10 * inst.lot_size, book.ltp, ad)
    oi = e.candle("1m", t0)["TOTAL"]["oi"]
    assert oi["change_lots"] == pytest.approx(10) and oi["opening"] == pytest.approx(2) and oi["transfer"] == 0


def test_mcx_oi_is_already_in_lots():
    assert S.profile.oi_in_lots("MCX") and not S.profile.oi_in_lots("NSE")


# ----------------------------------------------------------------------------------- build-up labels
def test_buildup_labels(nubra_fx):
    assert buildup(+1, +1) == "LONG BUILD-UP" and buildup(-1, +1) == "SHORT BUILD-UP"
    assert buildup(+1, -1) == "SHORT COVERING" and buildup(-1, -1) == "LONG UNWINDING"
    assert buildup(0, 5) is None and buildup(1, 0) is None
    inst, book, oi_units, ad, spot = _option(nubra_fx, OptType.CE)
    e = _engine()
    t0 = book.ts_ms - book.ts_ms % 60_000
    e.on_oi(t0, inst, oi_units, book.ltp, ad)
    e.on_premium(t0, inst, book.ltp)
    e.on_premium(t0 + 1000, inst, book.ltp + 2)                                    # premium up ...
    e.on_oi(t0 + 2000, inst, oi_units + 5 * inst.lot_size, book.ltp + 2, ad)       # ... OI up
    oi = e.candle("1m", t0)["CE"]["oi"]
    assert oi["buildup"] == "LONG BUILD-UP" and oi["buildup_counts"]["LONG BUILD-UP"] == 1
    # MTM: oi_lots x lot x dPremium; CE up = bull gain, bear loss
    pnl = e.candle("1m", t0)["TOTAL"]["pnl"]
    assert pnl["bull"] == pytest.approx(oi_units / inst.lot_size * inst.lot_size * 2) and pnl["bear"] == -pnl["bull"]


# ------------------------------------------------------- flow end to end: resolution, cancels, totals
def test_inside_spread_resolution_order(nubra_fx):
    f, master, books, exp, chain, now = _flow(nubra_fx)
    k = max((k for k in books if master[k].opt is OptType.CE and master[k].expiry == exp and books[k].asks
             and books[k].bids), key=lambda k: books[k].asks[0].price - books[k].bids[0].price)
    q, lot = books[k], master[k].lot_size
    a, b = q.asks[0].price, q.bids[0].price
    assert a - b >= 0.2, "need a real spread"
    mid = (a + b) / 2
    t = now - now % 60_000 + 60_000
    vol = q.volume

    def step(dt, ltp, traded=0):
        nonlocal vol
        vol += traded * lot
        f.on_event(_copy(q, ts_ms=t + dt, ltp=ltp, volume=vol))
    step(1000, (mid + a) / 2, 1)                       # inside, nearer the ask          -> near
    step(4000, mid - 0.05)                             # LTP below the mid, no trade
    step(5000, mid, 1)                                 # at mid, up-tick vs previous LTP -> tick
    f.on_event(UnderlyingTick(Venue.NUBRA, "NIFTY", t + 5500, f.spot + 20, "index"))
    step(6000, mid, 1)                                 # at mid, zero tick, index up      -> index (CE bought)
    step(7000, mid, 1)                                 # at mid, zero tick, index flat    -> split
    f.recompute(t + 8000, force=True)
    res = f.profile_candle("1m", t)["CE"]["inside"]["resolved"]
    assert res == {"near": 1.0, "tick": 1.0, "index": 1.0, "split": 1.0}
    assert f.diag["rule_index"] == 1 and f.diag["trade_split_5050"] == 1


def test_cancel_vs_consume_and_footprint_equals_profile(nubra_fx):
    f, master, books, exp, chain, now = _flow(nubra_fx)
    pick = lambda opt, n: max((k for k in books if master[k].opt is opt and master[k].expiry == exp and books[k].asks
                               and books[k].bids), key=lambda k: len(getattr(books[k], n)))
    ce_k, pe_k = pick(OptType.CE, "asks"), pick(OptType.PE, "bids")
    ce, pe, lot = books[ce_k], books[pe_k], master[ce_k].lot_size
    t = now - now % 60_000 + 60_000
    a0, p0, b0 = ce.asks[0], pe.asks[0], pe.bids[0]
    # CE: 1 lot bought at the ask, one order at the touch consumed
    f.on_event(_copy(ce, ts_ms=t + 1000, ltp=a0.price, volume=ce.volume + lot,
                     asks=[BookLevel(a0.price, a0.qty - lot, (a0.orders or 1) - 1)] + [BookLevel(l.price, l.qty, l.orders) for l in ce.asks[1:]]))
    # PE: 2 lots bought at the ask + 1 lot pulled from the bid without a sell (cancel)
    f.on_event(_copy(pe, ts_ms=t + 2000, ltp=p0.price, volume=pe.volume + 2 * lot,
                     asks=[BookLevel(p0.price, max(p0.qty - 2 * lot, 0), p0.orders)] + [BookLevel(l.price, l.qty, l.orders) for l in pe.asks[1:]],
                     bids=[BookLevel(b0.price, b0.qty - lot, b0.orders)] + [BookLevel(l.price, l.qty, l.orders) for l in pe.bids[1:]]))
    f.recompute(t + 3000, force=True)
    p = f.profile_candle("1m", t)
    assert p["CE"]["ask"]["lots"] == pytest.approx(1) and p["CE"]["ask"]["orders"] == pytest.approx(1)
    assert p["PE"]["ask"]["lots"] == pytest.approx(2) and p["PE"]["bid"]["lots"] == 0
    assert p["PE"]["cancelled"]["bid_lots"] == pytest.approx(1)                     # cancel, not a trade
    assert p["TOTAL"]["volume"]["trades"] == 2 and p["trade_count_approx"] is True
    # the footprint and the profile see the same trades with the same deltas
    fp = f.fp.candle("1m", t)
    fp_bull = sum(c.bull_dq for c in fp.cells.values())
    fp_bear = sum(c.bear_dq for c in fp.cells.values())
    agg = p["TOTAL"]["aggression"]
    assert agg["bull_dq"] == pytest.approx(fp_bull) and agg["bear_dq"] == pytest.approx(fp_bear)
    assert p["TOTAL"]["volume"]["dq"] == pytest.approx(fp_bull + fp_bear)
    assert p["TOTAL"]["volume"]["lots"] == pytest.approx(sum(c.bull_qty + c.bear_qty for c in fp.cells.values()))
    assert p["delta"] == pytest.approx(fp.delta)
    # resting book at open vs close moved by exactly the edits (lots)
    bk = p["TOTAL"]["book"]
    assert bk["change"][0] == pytest.approx(-1) and bk["change"][2] == pytest.approx(-3)


def test_confirmation_stat(nubra_fx):
    inst, book, oi_units, ad, spot = _option(nubra_fx, OptType.CE)
    e = _engine()
    t0 = book.ts_ms - book.ts_ms % 60_000
    ask, bid = book.best_ask.price, book.best_bid.price
    e.on_trade(ProfileTrade(t0 + 1, inst, 1, ask, "ask", "ask", ad, spot, spot + 5))   # CE bought, index up: agrees
    e.on_trade(ProfileTrade(t0 + 2, inst, 1, bid, "bid", "bid", ad, spot, spot + 5))   # CE sold, index up: disagrees
    e.on_trade(ProfileTrade(t0 + 3, inst, 1, ask, "ask", "ask", ad, spot, spot))       # index flat: not counted
    c = e.candle("1m", t0)["CE"]["confirmation"]
    assert (c["agree"], c["total"], c["pct"]) == (1, 2, 50.0)


# ----------------------------------------------------------------------------------- absorption
def _absorb_engine(nubra_fx, move: float):
    inst, book, oi_units, ad, spot = _option(nubra_fx, OptType.CE)
    e = _engine()
    t0 = book.ts_ms - book.ts_ms % 60_000
    for i in range(5):                                                           # 5 lots bought at the ask
        e.on_trade(ProfileTrade(t0 + 1000 + i, inst, 1, book.best_ask.price, "ask", "ask", ad, spot, spot))
    e.on_trade(ProfileTrade(t0 + 2000, inst, 1, book.best_bid.price, "bid", "bid", ad, spot, spot))  # 1 lot sold
    b = spot - spot % 5                                                          # the index bucket of the trades
    fp = CandleFlow(t0, "1m", open=spot, high=spot + max(move, 0) + 1, low=spot - 1, close=spot + move)
    fp.cells = {b: Cell(bull_dq=5 * ad, bear_dq=ad), b - 5: Cell(bull_dq=0.1, bear_dq=0)}
    return e, t0, fp, b


def test_absorption_vs_push(nubra_fx):
    e, t0, fp, b = _absorb_engine(nubra_fx, move=1.0)                            # buyers 5x, index +1 < 10
    v = e.candle("1m", t0, fp=fp, bucket=5, min_move=10)["verdict"]
    assert v["label"] == "ABSORPTION" and v["aggressor"] == "bull" and v["absorbed_at"] == b
    e, t0, fp, b = _absorb_engine(nubra_fx, move=12.0)                           # same flow, index +12 >= 10
    assert e.candle("1m", t0, fp=fp, bucket=5, min_move=10)["verdict"]["label"] == "BUYERS PUSH"
    a = Acc(bull_dq=1.0, bear_dq=1.2)
    assert _engine().verdict(a, 100, 100, None, 10)["label"] == "BALANCED"
    assert _engine().verdict(Acc(bull_dq=1, bear_dq=5), 100, 85, None, 10)["label"] == "SELLERS PUSH"


# ------------------------------------------------------------------- record -> replay: identical
def test_replay_rebuilds_identical_profiles(nubra_fx, tmp_path):
    store, master, books, exp, chain = _real(nubra_fx)
    base = max(q.ts_ms for q in books.values())
    t = base - base % 60_000 + 60_000
    ce_k = max((k for k in books if master[k].opt is OptType.CE and master[k].expiry == exp and books[k].asks),
               key=lambda k: len(books[k].asks))
    ce, lot = books[ce_k], master[ce_k].lot_size
    oi0 = float(chain.quotes[ce_k].oi or 0)
    events = [SelectionEvent("NIFTY", t, [exp]), chain] + list(books.values())
    vol = ce.volume
    for i in range(6):                                  # trades on both sides + OI updates + index moves
        vol += lot * (i % 3 + 1)
        price = ce.asks[0].price if i % 2 == 0 else ce.bids[0].price
        events.append(_copy(ce, ts_ms=t + 1000 * (i + 1), ltp=price, volume=vol))
        events.append(UnderlyingTick(Venue.NUBRA, "NIFTY", t + 1000 * (i + 1) + 300, chain.underlying_price + i, "index"))
        if i % 2 == 1:
            events.append(OptionQuote(ce_k, t + 1000 * (i + 1) + 500, ltp=price, oi=oi0 + lot * i, source="chain"))
    rec = OrderFlowRecorder(tmp_path, "india", "Asia/Kolkata", flush_s=0.01)
    rec.start()
    rec.record_instruments("NIFTY", list(master.values()), t)
    live = FlowRouter(S, "india", store)
    live.flow("NIFTY")
    recv = t
    for ev in events:                                    # the service's consume loop, live
        recv += 37
        live.advance(recv)
        if isinstance(ev, SelectionEvent):
            live.flow("NIFTY").set_expiries(ev.expiries)
        else:
            live.on_event(ev)
        rec.record_event(ev, "NIFTY", recv)
    live.advance(recv + 1000)
    rec.stop()
    day = date.fromisoformat(rec.dates()[0])

    async def replay():
        src = ReplaySource(S, "india", day, tmp_path, speed=0)
        await src.start()
        r = FlowRouter(S, "india", src.store)
        r.flow("NIFTY")
        async for ev in src.events():
            if isinstance(ev, ReplayEnd):
                break
            r.advance(src.position_ms)
            if isinstance(ev, SelectionEvent):
                r.flow("NIFTY").set_expiries(ev.expiries)
            else:
                r.on_event(ev)
        r.advance(src.position_ms + 1000)
        await src.stop()
        return r
    rp = asyncio.run(replay())
    lf, rf = live.flows["NIFTY"], rp.flows["NIFTY"]
    assert lf.profile_series("1m") and lf.profile_series("1m") == rf.profile_series("1m")
    assert [c.to_dict(3, 0) for c in lf.fp.series("1m")] == [c.to_dict(3, 0) for c in rf.fp.series("1m")]
    traded = next(p for p in lf.profile_series("1m") if p["t"] == t)              # the minute with the trades
    assert traded["TOTAL"]["volume"]["trades"] == 6
    assert traded["TOTAL"]["oi"]["change_lots"] != 0 and traded["TOTAL"]["oi"]["unallocated"] == pytest.approx(0)


# ------------------------------------------------------------------------------- Prompt 10 additions
def test_footprint_cell_split_contributors_and_expiry_filter(nubra_fx):
    f, master, books, exp, chain, now = _flow(nubra_fx)
    k = max((k for k in books if master[k].opt is OptType.CE and master[k].expiry == exp and books[k].asks),
            key=lambda k: len(books[k].asks))
    q, inst = books[k], master[k]
    t = now - now % 60_000 + 60_000
    d = abs(f.greeks[k].delta)
    f.on_event(_copy(q, ts_ms=t + 1000, ltp=q.asks[0].price, volume=q.volume + 2 * inst.lot_size))
    f.recompute(t + 2000, force=True)
    cd = f.fp_candle("1m", t).to_dict(3, 0)
    (cell,) = [c for c in cd["cells"].values() if c["trades"]]
    assert cell["ce"]["bull"] == pytest.approx(2 * d, abs=1e-3) and cell["pe"] == {"bull": 0.0, "bear": 0.0}
    assert cell["top"][0][0] == f"{exp.isoformat()} {inst.strike:g} CE" and cell["top"][0][1] == pytest.approx(2 * d, abs=1e-3)
    # one filter for ladder, footprint and profile: this expiry keeps the trade, another expiry hides it
    other = date(2099, 1, 1)
    assert f.fp_candle("1m", t, [exp]).volume == pytest.approx(2 * d)
    assert f.fp_candle("1m", t, [other]).volume == 0
    assert f.profile_candle("1m", t, [other]) is None or f.profile_candle("1m", t, [other])["TOTAL"]["volume"]["lots"] == 0
    assert f.profile_candle("1m", t, [exp])["TOTAL"]["volume"]["lots"] == pytest.approx(2)


def test_profile_now_zero_then_book_and_oi_on_closed_snapshot(nubra_fx):
    store, master, books, exp, chain = _real(nubra_fx)
    f = UnderlyingFlow(S, "india", "NIFTY", store)
    f.set_expiries([exp])
    empty = f.profile_now()
    assert all(v == 0 for sec in empty.values() for v in sec.values())          # zeros, not errors
    f.on_event(chain)                                                           # last-session chain: OI baseline
    for q in books.values():                                                    # last-session books
        f.on_event(q)
    f.recompute(max(q.ts_ms for q in books.values()), force=True)
    now = f.profile_now()
    oi_expected = sum(float(q.oi or 0) / master[k].lot_size for k, q in chain.quotes.items()
                      if k in master and master[k].expiry == exp)
    assert now["TOTAL"]["oi_lots"] == pytest.approx(oi_expected)
    in_exp = [q for k, q in books.items() if k in master and master[k].expiry == exp]
    assert now["TOTAL"]["bid_lots"] == pytest.approx(sum(l.qty / 65 for q in in_exp for l in q.bids))
    assert now["TOTAL"]["ask_orders"] == pytest.approx(sum(l.orders or 0 for q in in_exp for l in q.asks))
    # a reprice at "now" (wall clock, market closed) must not create an empty profile candle
    import time as _t
    wall = int(_t.time() * 1000)
    f.recompute(wall, force=True)
    assert all(p["t"] <= max(q.ts_ms for q in books.values()) + 60_000 for p in f.profile_series("1m"))
    # no ticks moved: every tick-comparison number of the snapshot candles is zero, and loading the
    # snapshot books is a baseline - not a +100k "book change"
    for p in f.profile_series("1m"):
        assert p["TOTAL"]["volume"]["lots"] == 0 and p["TOTAL"]["money"]["net"] == 0 and p["delta"] == 0
        assert all(abs(x) < 1e-6 for x in p["TOTAL"]["book"]["change"])
