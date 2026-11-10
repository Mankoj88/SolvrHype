"""Amendment 12, gates 2 (alignment) and 3 (accounting): docs/backtest_preregistration.md 12k."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backtest import a12_engine as en
from backtest.a12_data import membership_rows

H = pd.Timedelta(hours=1)


def synth_world(n_sym=10, days=62, seed=0, start="2021-01-01", flat_from=None):
    rng = np.random.default_rng(seed)
    t = pd.date_range(start, periods=days * 24, freq="h", tz="UTC")
    frames = {}
    for j in range(n_sym):
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(t))))
        o = np.r_[100.0, c[:-1]]
        frames[f"S{j}USDT"] = pd.DataFrame({"timestamp": t, "open": o, "high": np.maximum(o, c) * 1.001,
                                            "low": np.minimum(o, c) * 0.999, "close": c})
    syms = list(frames)
    months = pd.date_range(pd.Timestamp(start, tz="UTC"), t[-1], freq="MS")
    uni = pd.DataFrame([{"month": str(m.date()), "rank": r + 1, "symbol": s}
                        for m in months for r, s in enumerate(syms)])
    win = {"m0": str(months[0].date()), "E0": str(months[0].date())}
    w = en.build_world(syms, frames, None, uni, win, grid_end=t[-1] + H)
    return w, frames


# ---------------------------------------------------------------------------- indicators

def _ref_seeded(x, n, alpha):
    out = np.full(len(x), np.nan)
    f = int(np.argmax(~np.isnan(x)))
    out[f + n - 1] = np.mean(x[f:f + n])
    for i in range(f + n, len(x)):
        out[i] = alpha * x[i] + (1 - alpha) * out[i - 1]
    return out


def test_seeded_ema_and_wilder_match_reference_loop():
    rng = np.random.default_rng(1)
    x = np.r_[np.full(7, np.nan), rng.normal(size=300)]
    for n in (5, 20, 26):
        np.testing.assert_allclose(en.ema(x[:, None], n)[:, 0], _ref_seeded(x, n, 2 / (n + 1)),
                                   rtol=1e-12, atol=1e-12, equal_nan=True)
        np.testing.assert_allclose(en.wilder(x[:, None], n)[:, 0], _ref_seeded(x, n, 1 / n),
                                   rtol=1e-12, atol=1e-12, equal_nan=True)


def test_rsi_matches_wilder_reference():
    rng = np.random.default_rng(2)
    c = 100 + np.cumsum(rng.normal(size=200))
    d = np.diff(c)
    g, lo = np.maximum(d, 0), np.maximum(-d, 0)
    ag, al = _ref_seeded(np.r_[np.nan, g], 14, 1 / 14), _ref_seeded(np.r_[np.nan, lo], 14, 1 / 14)
    ref = 100 - 100 / (1 + ag / al)
    np.testing.assert_allclose(en.rsi(c[:, None])[:, 0], ref, rtol=1e-12, equal_nan=True)
    assert np.isnan(en.rsi(c[:, None])[13, 0]) and not np.isnan(en.rsi(c[:, None])[14, 0])


def test_definition_points_adx_28_bars_macd_34_bars():
    rng = np.random.default_rng(3)
    c = 100 + np.cumsum(rng.normal(size=120))[:, None]
    h, lo = c + 1, c - 1
    a = en.adx(h, lo, c)
    assert np.isnan(a[26, 0]) and not np.isnan(a[27, 0])
    m = en.ema(c, 12) - en.ema(c, 26)
    sg = en.ema(m, 9)
    assert np.isnan(sg[32, 0]) and not np.isnan(sg[33, 0])


def test_machine_exits_before_entries_and_reverses():
    T = 6
    v = np.ones((T, 1), bool)
    le = np.array([1, 0, 0, 0, 0, 0], bool)[:, None]
    lx = np.array([0, 0, 1, 0, 0, 0], bool)[:, None]
    se = np.array([0, 0, 1, 0, 0, 0], bool)[:, None]       # same bar as the long exit -> reverse
    sx = np.array([0, 0, 0, 0, 1, 0], bool)[:, None]
    assert list(en.machine(v, le, lx, se, sx, True)[:, 0]) == [1, 1, -1, -1, 0, 0]
    assert list(en.machine(v, le, lx, se, sx, False)[:, 0]) == [1, 1, 0, 0, 0, 0]


# ---------------------------------------------------------------------- gate 2: alignment

def test_state_decided_at_close_is_held_from_next_bar():
    w, _ = synth_world()
    p = w.p["1h"]
    s = np.zeros(p.C.shape, np.int8)
    s[30, 0] = 1
    held, _ = en.held_from_state(s, np.ones_like(s, bool), p)
    assert held[30, 0] == 0 and held[31, 0] == 1


def test_position_earns_from_next_open_only():
    w, _ = synth_world()
    sv = en.slot_view(w, "1h")
    hk = np.zeros((sv.sym.shape[0], 1, en.NSLOT), np.int8)
    a, b = 30 * 24 + 2, 30 * 24 + 9                  # inside one UTC day: no 00:00 target check
    assert sv.v[a, 0] > 0                            # sizing needs >= 20 completed daily returns
    hk[a:b, 0, 0] = 1
    price, fund, cost, _ = en.portfolio(sv, hk)
    q = sv.v[a, 0] / sv.O[a, 0]
    c = sv.c[a, 0]
    exp_price = q * (sv.O[b, 0] - sv.O[a, 0])
    exp_cost = q * sv.O[a, 0] * c + q * sv.O[b, 0] * c
    assert price[0].sum() == pytest.approx(exp_price, rel=1e-12)
    assert cost[0].sum() == pytest.approx(exp_cost, rel=1e-12)
    assert fund[0].sum() == 0.0


def test_band_rebalances_only_beyond_20pct_at_midnight():
    w, _ = synth_world()
    sv = en.slot_view(w, "1h")
    n = sv.sym.shape[0]
    hk = np.zeros((n, 1, en.NSLOT), np.int8)
    hk[30 * 24 + 2:36 * 24, 0, 0] = 1
    _, _, _, rec = en.portfolio(sv, hk, collect=True)
    q = sv.v[30 * 24 + 2, 0] / sv.O[30 * 24 + 2, 0]
    for day in range(31, 36):
        t = day * 24
        dev = abs(q * sv.O[t, 0] - sv.v[t, 0]) / sv.v[t, 0]
        if dev > en.BAND:
            assert rec["cin"][t, 0] > 0
            q = sv.v[t, 0] / sv.O[t, 0]
        else:
            assert rec["cin"][t, 0] == 0
        assert np.all(rec["cin"][t + 1: t + 24, 0] == 0)


def test_daily_filter_uses_last_completed_day():
    w, _ = synth_world()
    p4, p1d = w.p["4h"], w.p["1d"]
    F, D = en.daily_filter_on(p4, p1d, n=3)
    Cd = p1d.C[:, 0]
    e = en.ema(Cd[:, None], 3)[:, 0]
    for t in (40, 41, 45, 46):                       # 4h bars; the 6th of each day closes at 00:00
        close = p4.times[t] + pd.Timedelta(hours=4)
        d = int((close - p1d.times[0]) // pd.Timedelta(days=1)) - 1
        assert p1d.times[d] + pd.Timedelta(days=1) <= close
        assert F[t, 0] == (Cd[d] > e[d])


def test_sizing_sigma_uses_completed_days_only():
    w, frames = synth_world()
    s0 = w.sigma.copy()
    f = frames["S0USDT"].copy()
    day = 40
    rows = (f["timestamp"] >= f["timestamp"].iloc[0] + pd.Timedelta(days=day)) & \
           (f["timestamp"] < f["timestamp"].iloc[0] + pd.Timedelta(days=day + 1))
    f.loc[rows, ["open", "high", "low", "close"]] *= 3.0     # a shock inside day 40 only
    frames2 = dict(frames, S0USDT=f)
    syms = list(frames2)
    uni = pd.DataFrame([{"month": str(m.date()), "rank": r + 1, "symbol": s}
                        for m in pd.date_range("2021-01-01", "2021-03-01", freq="MS", tz="UTC")
                        for r, s in enumerate(syms)])
    w2 = en.build_world(syms, frames2, None, uni, {"m0": "2021-01-01", "E0": "2021-01-01"},
                        grid_end=f["timestamp"].iloc[-1] + H)
    np.testing.assert_array_equal(np.nan_to_num(s0[: day + 1, 0], nan=-1), np.nan_to_num(w2.sigma[: day + 1, 0], nan=-1))
    assert w2.sigma[day + 1, 0] != s0[day + 1, 0]


def test_membership_ignores_the_month_start_day():
    days = pd.date_range("2021-01-01", "2021-04-30", freq="D", tz="UTC")
    series = {f"S{j}USDT": pd.Series(np.full(len(days), 100.0 + j), index=days) for j in range(12)}
    base, _, _ = membership_rows(series, pd.date_range("2021-03-01", "2021-04-01", freq="MS", tz="UTC"))
    mar = lambda rows: [r["symbol"] for r in rows if str(r["month"]) == "2021-03-01"]  # noqa: E731
    months = pd.date_range("2021-03-01", "2021-04-01", freq="MS", tz="UTC")
    on_m = {k: v.copy() for k, v in series.items()}
    on_m["S0USDT"][pd.Timestamp("2021-03-01", tz="UTC")] = 1e12    # ON the month's first day: unused
    got, _, _ = membership_rows(on_m, months)
    assert mar(got) == mar(base) and "S0USDT" not in mar(got)
    before = {k: v.copy() for k, v in series.items()}
    before["S0USDT"][pd.Timestamp("2021-02-28", tz="UTC")] = 1e12  # day m - 1: inside the window
    got, _, _ = membership_rows(before, months)
    assert mar(got)[0] == "S0USDT"


# --------------------------------------------------------------------- gate 3: accounting

def test_accounting_identities(tmp_path):
    w, _ = synth_world(days=93)
    main, _ = en.all_configs()
    cfgs = [c for c in main if c.tf in ("4h", "1d") and c.family in ("ema", "rsi", "donchian")][:6]
    res = en.compute_all(w, cfgs, tmp_path, collect=True)
    for c in cfgs:
        r = res[c.cid]
        np.testing.assert_allclose(r["net"], r["price"] + r["fund"] - r["cost"], rtol=0, atol=1e-15)
        z = np.load(tmp_path / (en.safe(c.cid) + ".npz"))
        d0 = w.p[c.tf].day[int(np.searchsorted(w.p[c.tf].mon, w.m0))]
        assert z["contrib"].sum() == pytest.approx(z["net"][w.e0_day - d0: w.end_day - d0].sum(), abs=1e-12)
        stress = z["net"] - z["cost"]
        np.testing.assert_allclose(stress, z["price"] + z["fund"] - 2 * z["cost"], atol=1e-15)


def test_placebo_preserves_state_time_and_trade_counts():
    rng = np.random.default_rng(4)
    T = 400
    hk = np.zeros((T, en.NSLOT), np.int8)
    hk[:, 0] = np.repeat(rng.choice([-1, 0, 1], size=40), 10)
    hold = np.ones((T, en.NSLOT), bool)
    sym = np.zeros((T, en.NSLOT), np.int64)
    sym[200:, 0] = 1                                  # a membership change splits the spell
    inE = np.ones(T, bool)
    sp = en.spells_of(hold, sym, inE)
    dr = en.placebo_draws(hk, sp, 50, rng)
    for k, a, e in sp:
        seg = hk[a:e + 1, k]
        runs = lambda x: np.r_[0, np.nonzero(np.diff(x))[0] + 1]  # noqa: E731
        for b in range(50):
            pl = dr[a:e + 1, b, k]
            for val in (-1, 0, 1):
                assert (pl == val).sum() == (seg == val).sum()
            assert [pl[i] for i in runs(pl)] == [seg[i] for i in runs(seg)]   # same state sequence
            assert sorted(np.diff(np.r_[runs(pl), len(pl)])) == sorted(np.diff(np.r_[runs(seg), len(seg)]))


def test_machine_fast_equals_loop():
    rng = np.random.default_rng(5)
    T, S = 3000, 7
    valid = rng.random((T, S)) > 0.02
    x = rng.normal(size=(T, S)).cumsum(axis=0)
    # Donchian-like signals satisfy the inclusions (long entry implies short exit, and vice versa)
    hh = pd.DataFrame(x).rolling(20).max().shift(1).to_numpy()
    ll = pd.DataFrame(x).rolling(20).min().shift(1).to_numpy()
    hx = pd.DataFrame(x).rolling(10).max().shift(1).to_numpy()
    lx = pd.DataFrame(x).rolling(10).min().shift(1).to_numpy()
    v = valid & ~np.isnan(hh)
    for ls in (False, True):
        a = en.machine(v, x > hh, x < lx, x < ll, x > hx, ls)
        b = en.machine_fast(v, x > hh, x < lx, x < ll, x > hx, ls)
        np.testing.assert_array_equal(a, b)
    # arbitrary signals violate the inclusions -> the exact loop is used, still equal
    le, lx_, se, sx = (rng.random((T, S)) > 0.9 for _ in range(4))
    np.testing.assert_array_equal(en.machine(valid, le, lx_, se, sx, True),
                                  en.machine_fast(valid, le, lx_, se, sx, True))


def test_batched_portfolio_equals_single_runs():
    w, _ = synth_world()
    sv = en.slot_view(w, "4h")
    rng = np.random.default_rng(6)
    n = sv.sym.shape[0]
    hk = np.repeat(rng.choice([-1, 0, 1], size=(n // 6 + 1, 3, en.NSLOT)), 6, axis=0)[:n].astype(np.int8)
    hk[~sv.alive[:, None, :].repeat(3, axis=1)] = 0
    pb, fb, cb, _ = en.portfolio(sv, hk)
    for b in range(3):
        p1, f1, c1, _ = en.portfolio(sv, hk[:, b:b + 1, :])
        np.testing.assert_allclose(pb[b], p1[0], rtol=0, atol=1e-15)
        np.testing.assert_allclose(cb[b], c1[0], rtol=0, atol=1e-15)
