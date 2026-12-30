"""Amendment 14, engine gate 2 (barrier unit tests) and helpers. Synthetic data only."""
import numpy as np
import pandas as pd
import pytest

from backtest import a14_engine as E

T0 = E.D.to_ms(pd.Timestamp("2021-01-04", tz="UTC"))


def path(n, o=100.0, h=100.5, l=99.5, c=100.0, start=T0, step=E.M5):
    t = start + step * np.arange(n, dtype=np.int64)
    return t, np.full(n, o), np.full(n, h), np.full(n, l), np.full(n, c)


def run(t, o, h, l, c, i0=0):
    return E.barrier_one(t, o, h, l, c, i0, int(t[i0]))


def test_same_bar_both_touched_counts_stop_first():
    t, o, h, l, c = path(50)
    h[5], l[5] = 104.0, 97.0
    px, ms, kind = run(t, o, h, l, c)
    assert kind == E.EXIT_SL and px == pytest.approx(98.0) and ms == t[5] + E.M5


def test_stop_gap_fills_at_open():
    t, o, h, l, c = path(50)
    o[7], h[7], l[7] = 96.0, 96.5, 95.0
    px, _, kind = run(t, o, h, l, c)
    assert kind == E.EXIT_SL and px == 96.0


def test_take_profit_and_tp_gap():
    t, o, h, l, c = path(50)
    h[3] = 103.5
    assert run(t, o, h, l, c)[:1] == (pytest.approx(103.0),) and run(t, o, h, l, c)[2] == E.EXIT_TP
    t, o, h, l, c = path(50)
    o[4], h[4], l[4] = 104.0, 104.5, 103.8
    px, _, kind = run(t, o, h, l, c)
    assert kind == E.EXIT_TP and px == 104.0


def test_entry_bar_touch_is_not_a_gap():
    t, o, h, l, c = path(50)
    l[0] = 97.0                          # the entry bar itself trades through the stop
    px, _, kind = run(t, o, h, l, c)
    assert kind == E.EXIT_SL and px == pytest.approx(98.0)


def test_time_stop_at_open_seven_days_later():
    n = 2016 + 10
    t, o, h, l, c = path(n)
    o[2016] = 101.0
    px, ms, kind = run(t, o, h, l, c)
    assert kind == E.EXIT_TIME and px == 101.0 and ms == t[0] + E.HOLD_MS


def test_data_stop_on_24h_gap_closes_at_last_close():
    t1, o1, h1, l1, c1 = path(100)
    c1[-1] = 99.7
    t2, o2, h2, l2, c2 = path(100, start=int(t1[-1]) + E.GAP_MS + E.M5)
    t, o, h, l, c = (np.r_[a, b] for a, b in ((t1, t2), (o1, o2), (h1, h2), (l1, l2), (c1, c2)))
    l[150] = 90.0                        # a later stop beyond the gap must not count
    px, ms, kind = run(t, o, h, l, c)
    assert kind == E.EXIT_DATA and px == 99.7 and ms == t1[-1] + E.M5


def test_train_cutoff_close():
    start = E.CUT_MS - 50 * E.M5
    t, o, h, l, c = path(50, start=start)
    c[-1] = 100.2
    px, ms, kind = run(t, o, h, l, c)
    assert kind == E.EXIT_CUT and px == 100.2 and ms == E.CUT_MS


def test_delisting_before_seven_days_is_a_data_stop():
    t, o, h, l, c = path(500)
    assert run(t, o, h, l, c)[2] == E.EXIT_DATA


def test_outcomes_accounting_and_funding_window():
    n = 3000
    t, o, h, l, c = path(n)
    h[24] = 103.2                                   # TP at bar 24 -> exit ms = 2h + 5m after entry
    five = pd.DataFrame({"timestamp": pd.to_datetime(t, unit="ms", utc=True),
                         "open": o, "high": h, "low": l, "close": c})
    rate = np.full(100, 0.0001)
    oc = E.outcomes_for("XUSDT", np.array([T0]), five, rate, T0)
    assert oc.kind[0] == E.EXIT_TP
    # settlements at T0+1h and T0+2h are inside (tau, exit]; T0 itself is not
    assert oc.fund[0] == pytest.approx(-0.0002)
    net = oc.price - oc.cost + oc.fund
    assert net[0] == pytest.approx(0.03 - E.side_cost("XUSDT") * (1 + 1.03) - 0.0002, abs=1e-12)
    assert E.side_cost("XUSDT", 2.0) == pytest.approx(2 * E.side_cost("XUSDT"))


def test_accept_one_position_per_coin():
    jump = np.array([3, 2, 3, 5, 5, 6])
    assert E.accept(np.array([0, 1, 2, 3, 4, 5]), jump).tolist() == [0, 3, 5]
    assert E.accept(np.array([1, 4]), jump).tolist() == [1, 4]


def test_bh_and_holm():
    p = np.array([0.001, 0.02, 0.04, 0.5])
    assert E.bh(p, 0.10).tolist() == [True, True, True, False]
    assert E.holm(p, 0.05).tolist() == [True, False, False, False]


def test_break_even_matches_formula_without_time_exits():
    kind = np.array([E.EXIT_TP] * 4 + [E.EXIT_SL] * 6)
    c = 0.0017
    x = np.where(kind == E.EXIT_TP, 0.03 - c, -0.02 - c)
    assert E.be_rate(kind, x) == pytest.approx((0.02 + c) / 0.05)


def test_search_space_size():
    assert E.n_combinations() == 68_200 == sum(1 for _ in E.combinations())
