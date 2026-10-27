"""legacy_dipbuy_loose must equal legacy_dipbuy with conditions 4 (stoch_xover)
and 5 (macd_turn) dropped — nothing else (amendment 6a). Synthetic data only."""
import numpy as np
import pandas as pd

from backtest.signals import legacy_dipbuy, legacy_dipbuy_loose


def _frame(n=6000, seed=7):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-09-01", periods=n, freq="5min", tz="UTC")
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, n)))
    open_ = close * np.exp(rng.normal(0, 0.002, n))
    vol = rng.lognormal(10, 0.6, n) * np.where(rng.random(n) < 0.03, 4.0, 1.0)
    hi = np.maximum(open_, close) * 1.001
    lo = np.minimum(open_, close) * 0.999
    return pd.DataFrame({"open": open_, "high": hi, "low": lo, "close": close,
                         "volume": vol}, index=idx)


def test_loose_is_superset_of_legacy():
    df = _frame()
    strict = legacy_dipbuy.compute(df, None, None)
    loose = legacy_dipbuy_loose.compute(df, None, None)
    assert strict.sum() > 0 and loose.sum() > strict.sum()
    assert not (strict & ~loose).any()


def test_params_are_legacy_values_verbatim():
    for k, v in legacy_dipbuy_loose.PARAMS.items():
        assert legacy_dipbuy.PARAMS[k] == v, k
    dropped = set(legacy_dipbuy.PARAMS) - set(legacy_dipbuy_loose.PARAMS)
    assert all(k.startswith(("stoch_", "macd_")) for k in dropped)


def test_loose_equals_legacy_when_dropped_conditions_forced_true(monkeypatch):
    """Patch the two dropped indicators to always pass in legacy: the strict
    gate must then reproduce the loose gate bar for bar."""
    df = _frame(seed=11)

    class _AlwaysCross:
        def __init__(self, close, **kw):
            self.n = len(close)
            self.idx = close.index

        def stochrsi_k(self):   # alternating K/D cross from 0 -> always a cross
            return pd.Series(np.where(np.arange(self.n) % 2, 0.15, 0.05), index=self.idx)

        def stochrsi_d(self):
            return pd.Series(np.where(np.arange(self.n) % 2, 0.10, 0.10), index=self.idx)

    class _AlwaysTurn:
        def __init__(self, close, **kw):
            self.n = len(close)
            self.idx = close.index

        def macd_diff(self):    # negative and shrinking in magnitude every bar
            return pd.Series(-1.0 / (np.arange(self.n) + 1.0), index=self.idx)

    monkeypatch.setattr(legacy_dipbuy, "StochRSIIndicator", _AlwaysCross)
    monkeypatch.setattr(legacy_dipbuy, "MACD", _AlwaysTurn)
    strict = legacy_dipbuy.compute(df, None, None)
    loose = legacy_dipbuy_loose.compute(df, None, None)
    # the 2-bar stoch lookback makes every bar a cross bar or adjacent to one
    pd.testing.assert_series_equal(strict.iloc[2:], loose.iloc[2:], check_names=False)
