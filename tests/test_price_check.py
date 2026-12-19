"""Wrong index prices are found with the options; real moves stay."""
import numpy as np

from app.price_check import MAX_S, PriceCheck, option_price

BASE = 83500.0


def run(index, options, cut=None):
    c, p, o = PriceCheck(), np.array(index, float), np.array(options, float)
    out = c.feed(p, o) if cut is None else np.concatenate([c.feed(p[a:b], o[a:b]) for a, b in zip([0, *cut], [*cut, len(p)])])
    return out, c.ignored


def test_a_jump_without_the_options_is_left_out_until_it_is_back():
    """SENSEX, 17 Dec 2026, 12:17: the index shows 40 points less for 10 seconds, the options stand still."""
    index = [BASE] * 300 + [BASE - 40] * 10 + [BASE] * 20
    out, ignored = run(index, [BASE + 10] * 330)
    assert np.isnan(out[300:310]).all() and ignored == 10 and np.isfinite(np.delete(out, range(300, 310))).all()
    assert np.array_equal(run(index, [BASE + 10] * 330, cut=[1, 59, 305])[0], out, equal_nan=True)            # pieces do not matter


def test_a_wrong_jump_across_the_normal_distance_is_found_too():
    """The real 12:17:34: 14 points above the normal distance, then 15 below it, and the options stand still."""
    out, ignored = run([BASE] * 300 + [BASE + 14] * 20 + [BASE - 16] * 10 + [BASE] * 5, [BASE] * 335)
    assert np.isnan(out[320:330]).all() and ignored == 10


def test_a_real_move_stays_also_when_the_options_are_a_little_late():
    index = [BASE] * 300 + [BASE + 60] * 30
    assert run(index, [BASE] * 300 + [BASE + 55] * 30)[1] == 0
    assert run(index, [BASE] * 302 + [BASE + 35] * 28)[1] == 2                                                # two seconds later, and not all of it


def test_a_slow_drift_and_small_steps_are_not_judged():
    s = np.arange(2000)
    assert run(BASE + s * 0.05, np.full(2000, BASE))[1] == 0
    assert run(BASE + 10 * (s // 100 % 2), np.full(2000, BASE))[1] == 0


def test_without_options_or_before_the_distance_is_known_nothing_is_ignored():
    jump = [BASE] * 300 + [BASE - 40] * 10
    assert run(jump, [np.nan] * 310)[1] == 0 and run([BASE] * 20 + [BASE - 40] * 20, [BASE] * 40)[1] == 0
    out, ignored = run([np.nan] * 5 + jump, [np.nan] * 5 + [BASE] * 310)
    assert ignored == 10 and np.isnan(out[:5]).all()


def test_a_new_level_that_stays_is_accepted():
    assert run([BASE] * 700 + [BASE - 40] * 500, [BASE] * 1200)[1] == MAX_S


def test_option_price_is_the_median_of_the_nearest_strikes():
    k = np.array([100.0, 110, 120, 130, 140])
    calls, puts = np.array([[21.0], [12], [5], [2], [np.nan]]), np.array([[1.0], [2], [5], [12], [21]])
    assert option_price(k, calls, puts, np.array([121.0])).tolist() == [120]                                  # 120, 120, 120, 120; 140 has no call
    assert np.isnan(option_price(k, calls * np.nan, puts, np.array([121.0]))).all() and np.isnan(option_price(k[:0], calls[:0], puts[:0], np.array([1.0]))).all()
