"""breakout_retest_4h behaves as registered in amendment 7a. Synthetic data only."""
import numpy as np
import pandas as pd

from backtest.signals import breakout_retest_4h as sig

N = 260          # 4h bars = ~43 days, past the 35-day history requirement
J1, J2 = 220, 226  # rejection wicks into the 110 level
T_BREAK = 235


def _setup(vol_break=10.0, wick2=True, dead=False):
    rng = np.random.default_rng(3)
    idx = pd.date_range("2025-08-01", periods=N, freq="4h", tz="UTC")
    c = 100 + rng.normal(0, 0.2, N)
    o = c.copy()
    h, lo = c + 0.5, c - 0.5
    v = np.ones(N)
    for j in ([J1, J2] if wick2 else [J1]):
        h[j], c[j] = 110.0, 105.0
    t = T_BREAK
    o[t], c[t], h[t], lo[t], v[t] = 100, 112, 112.5, 99.5, vol_break
    o[t + 1], c[t + 1], h[t + 1], lo[t + 1] = 112, 112, 112.5, 111.5
    if dead:  # closes back below the zone before any retest
        o[t + 2], c[t + 2], h[t + 2], lo[t + 2] = 112, 108, 112, 107.5
    else:     # retest: wick into the zone, close back above it
        o[t + 2], c[t + 2], h[t + 2], lo[t + 2] = 112, 112, 112.5, 110.05
    c[t + 3:] = 112 + rng.normal(0, 0.2, N - t - 3)
    o[t + 3:] = c[t + 3:]
    h[t + 3:], lo[t + 3:] = c[t + 3:] + 0.5, c[t + 3:] - 0.5
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c,
                         "volume": v}, index=idx)


def _fired(df, variant=None):
    return np.flatnonzero(sig.compute(None, None, df, variant=variant).to_numpy())


def test_fires_on_retest_bar_only():
    df = _setup()
    assert list(_fired(df)) == [T_BREAK + 2]
    det = sig.compute_detail(df)
    assert det["n_touches"].iloc[0] == 2
    assert det["zone_low"].iloc[0] < 110 < det["zone_high"].iloc[0]
    assert det["break_time"].iloc[0] == df.index[T_BREAK]


def test_no_volume_no_signal():
    assert len(_fired(_setup(vol_break=1.0))) == 0


def test_one_touch_needs_relaxed_variant():
    df = _setup(wick2=False)
    assert len(_fired(df)) == 0
    assert list(_fired(df, "mt1")) == [T_BREAK + 2]


def test_close_below_zone_kills_setup():
    assert len(_fired(_setup(dead=True))) == 0


def test_retest_window_is_enforced():
    # retest arrives 2 bars after the break; a 1-bar window must miss it
    assert len(_fired(_setup(), "rw1")) == 0


def test_variant_parsing():
    p = sig.params_for("tol0.5_rw20")
    assert p["zone_tol_atr"] == 0.5 and p["retest_window_bars"] == 20
    assert sig.params_for(None) == sig.PARAMS
    try:
        sig.params_for("foo1")
    except ValueError:
        pass
    else:
        raise AssertionError("bad token accepted")


def _random_walk(n=1500, seed=5):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-08-01", periods=n, freq="4h", tz="UTC")
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.015, n)))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * np.exp(np.abs(rng.normal(0, 0.006, n)))
    lo = np.minimum(o, c) * np.exp(-np.abs(rng.normal(0, 0.006, n)))
    v = rng.lognormal(10, 0.5, n)
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c,
                         "volume": v}, index=idx)


def test_no_lookahead_truncating_future_changes_nothing():
    df = _random_walk()
    full = sig.compute(None, None, df)
    assert full.sum() >= 5
    for k in range(400, len(df), 97):
        part = sig.compute(None, None, df.iloc[:k])
        assert (part.to_numpy() == full.iloc[:k].to_numpy()).all(), k
