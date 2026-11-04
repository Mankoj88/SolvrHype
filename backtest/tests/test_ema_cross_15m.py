"""ema_cross_15m definition/causality and the engine's 15m mode (amendment 8a).
Synthetic data only."""
import numpy as np
import pandas as pd

from backtest import event_study as es
from backtest.aggregate_15m import to_15m
from backtest.signals import ema_cross_15m as sig


def _frame15(n=3000, seed=3, start="2025-09-01"):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=n, freq="15min", tz="UTC")
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, n)))
    open_ = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) * 1.001,
                         "low": np.minimum(open_, close) * 0.999, "close": close,
                         "volume": 1.0, "volume_quote": 1e6}, index=idx)


def test_matches_reference_definition():
    df = _frame15()
    s = sig.compute(None, None, None, df_15m=df)
    f = df["close"].ewm(span=5, adjust=False).mean()
    sl = df["close"].ewm(span=20, adjust=False).mean()
    ref = (f > sl) & (f.shift(1) <= sl.shift(1))
    ref.iloc[:59] = False
    assert s.sum() > 50
    assert (s == ref.fillna(False)).all()
    assert not s.iloc[:59].any()


def test_causal_under_truncation():
    df = _frame15(seed=9)
    full = sig.compute(None, None, None, df_15m=df)
    for cut in (200, 777, 1500, 2999):
        part = sig.compute(None, None, None, df_15m=df.iloc[:cut])
        assert (part == full.iloc[:cut]).all(), cut


def test_to_15m_groups_three_5m_bins_and_skips_empty():
    ts = pd.to_datetime(["2025-09-01 00:00", "2025-09-01 00:05", "2025-09-01 00:10",
                         "2025-09-01 00:35"], utc=True)
    df5 = pd.DataFrame({"timestamp": ts, "open": [1, 2, 3, 9], "high": [5, 6, 4, 9],
                        "low": [0.5, 1.5, 2, 9], "close": [2, 3, 3.5, 9],
                        "volume": [1, 2, 3, 4], "volume_quote": [10, 20, 30, 40],
                        "trade_count": [1, 1, 1, 1]})
    out = to_15m(df5)
    assert list(out["timestamp"]) == list(pd.to_datetime(
        ["2025-09-01 00:00", "2025-09-01 00:30"], utc=True))
    r = out.iloc[0]
    assert (r.open, r.high, r.low, r.close, r.volume, r.volume_quote, r.trade_count) == \
        (1, 6, 0.5, 3.5, 6, 60, 3)


def test_engine_15m_entry_and_universe_mapping():
    df15 = _frame15(n=40)
    times = es.index_ms(df15.index)
    rets, ok, et, epx = es.forward_return_arrays(
        times, df15["open"].to_numpy(), df15["close"].to_numpy(), np.array([5]),
        45 * 60_000, es.TF_MS["15m"], es.HORIZON_SETS["15m"])
    assert ok[0] and et[0] == times[6] and epx[0] == df15["open"].iloc[6]
    # 1h after entry = close of the bar opening at entry + 45m (index 9)
    assert np.isclose(rets["1h"][0], np.log(df15["close"].iloc[9] / epx[0]))
    # universe: 15m bar takes the 5m rolling value as of its CLOSE
    idx5 = pd.date_range("2025-09-01", periods=24 * 12 + 6, freq="5min", tz="UTC")
    vq = np.zeros(len(idx5))
    vq[-1] = 1e9                       # lands only in the last 5m bar
    df5 = pd.DataFrame({"volume_quote": vq}, index=idx5)
    native = pd.date_range(idx5[-6], periods=2, freq="15min", tz="UTC")
    m = es.universe_mask(df5, native, "15m", 5e5)
    assert list(m) == [False, True]
