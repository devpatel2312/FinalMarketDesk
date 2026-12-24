import datetime

from app.delta_boxes import Store, boxes, closing
from app.settings import IST


def chain(ce, pe):
    """ce / pe: {strike: custom delta}"""
    ks = sorted(set(ce) | set(pe))
    return {"rows": [{"strike": k, "ce": {"custom_delta": ce[k]} if k in ce else None, "pe": {"custom_delta": pe[k]} if k in pe else None} for k in ks]}


def ms(h, m, d=datetime.date(2026, 12, 23)):
    return int(datetime.datetime.combine(d, datetime.time(h, m), IST).timestamp() * 1000)


def test_one_box_from_the_pe_to_the_ce_50_percent_strike():
    """Price 25,010. CE nearest 50 %: 25,050 (0.51). PE nearest 50 %: 24,950 (-0.48). Box 24,950 (bottom) - 25,050 (top)."""
    c = chain({24950: 0.7, 25000: 0.6, 25050: 0.51, 25100: 0.33}, {24950: -0.48, 25000: -0.4, 25050: -0.6, 25100: -0.7}) | {"spot": 25010}
    assert boxes(c) == {"lo": 24950, "hi": 25050, "ce": 25050, "pe": 24950}


def test_a_single_line_when_both_are_the_same_strike_or_one_side_is_missing():
    assert boxes(chain({25000: 0.5, 25050: 0.3}, {25000: -0.5, 24950: -0.3}) | {"spot": 25010}) == {"lo": 25000, "hi": 25000, "ce": 25000, "pe": 25000}
    assert boxes(chain({25000: 0.5, 25050: 9.0}, {}) | {"spot": 25010}) == {"lo": 25000, "hi": 25000, "ce": 25000, "pe": None}


def test_only_20_strikes_on_each_side_and_nothing_without_a_price():
    ce = {25000 + 50 * k: 0.9 for k in range(-30, 31)} | {25000 + 50 * 25: 0.5, 25000 - 50 * 3: 0.52}
    assert boxes(chain(ce, {}) | {"spot": 25010})["ce"] == 24850                        # 25,000 + 25 strikes is too far
    assert boxes(chain(ce, {})) is None and boxes(None) is None


def test_closing_boxes_are_kept_for_the_next_session(tmp_path):
    c = chain({24950: 0.6, 25000: 0.5, 25050: 0.4}, {24950: -0.4, 25000: -0.5, 25050: -0.6}) | {"spot": 25010}
    s = Store(tmp_path / "b.json")
    mon, tue = datetime.date(2026, 12, 21), datetime.date(2026, 12, 22)
    assert s.answer("NIFTY", mon, c, ms(14, 0, mon))["yesterday"] is None
    assert Store(tmp_path / "b.json").data == {}                                   # not closing time: nothing kept
    s.answer("NIFTY", mon, c, ms(15, 26, mon))
    got = Store(tmp_path / "b.json").answer("NIFTY", tue, None, ms(10, 0, tue))     # after a restart
    assert got["today"] is None and got["yesterday"] == {"date": "2026-12-21", **boxes(c)}
    assert closing(ms(15, 25)) and not closing(ms(15, 24))


def test_closing_boxes_of_a_day_with_option_prices():
    """Index 25,000 -> 25,100 (closes the day before 25,000); CE 25,050 gains 50 (0.5), 25,100 gains 30 (0.3)."""
    import numpy as np
    from types import SimpleNamespace
    from app.session_quotes import Quotes
    from app.delta_boxes import MinuteBoxes, closes_of
    d = datetime.date(2026, 12, 22)
    start = ms(9, 15, d)
    n = 6 * 3600 + 15 * 60
    legs = [(25000.0, True), (25050.0, True), (25100.0, True)]
    q = Quotes(3, n)
    for j, px in enumerate((100 + 70, 80 + 50, 60 + 30)):
        q.data[:, j, :] = px * 100
    day = SimpleNamespace(date=d, start=start, legs=legs, quotes=q, price=np.full(n, 25100.0))
    before = Quotes(3, 1)
    for j, px in enumerate((100, 80, 60)):
        before.data[:, j, 0] = px * 100
    prev = closes_of(SimpleNamespace(legs=legs, quotes=before, price=np.array([25000.0])))
    assert prev == ({(25000.0, True): 100.0, (25050.0, True): 80.0, (25100.0, True): 60.0}, 25000.0)
    assert MinuteBoxes(day, prev).closing() == {"lo": 25050.0, "hi": 25050.0, "ce": 25050.0, "pe": None}     # CE only: one line
