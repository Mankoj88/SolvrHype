"""ema_cross_15m — fresh bullish EMA(5) / EMA(20) cross on closed 15m bars.

Experiment 9 (multiplicity budget: 9 of N). Registered in
docs/backtest_preregistration.md amendment 8 BEFORE any computation, and
recorded here before the first run.

PRE-REGISTERED THRESHOLDS (verbatim from amendment 8a):
    POWER GATE: post-dedup n >= 300 on full train, else UNDERPOWERED.
    PASS = net diff vs matched baseline > 0 at c2, with cluster-robust CI95
    excluding 0, at 1h OR 6h, AND same-sign raw diff in both train halves at
    that horizon.
    FAIL = anything else. No re-tuning of EMA periods, no post-hoc horizon or
    metric switching, no inversion of a failed result.

DEFINITION — closed 15m bars only:
  * ema_f = EMA(close, 5), ema_s = EMA(close, 20), pandas ewm(span, adjust=False)
    over the coin's existing 15m bars in order (gaps skipped, not filled).
  * TRUE at bar t iff ema_f[t] > ema_s[t] AND ema_f[t-1] <= ema_s[t-1]
    AND t is at least the 60th bar of the series (min_history_bars).
  * Universe membership at t is applied by the engine. De-overlap 6h per coin
    (engine --dedup-hours 6). No SAR, no volume filter, no trend gate — SAR is
    part of the exit design and deliberately NOT part of this entry test.

CAUSALITY: the value at t uses closes up to and including t only (EMA is a
recursive filter over the past); the engine enters at the OPEN of the next 15m
bar. Tested in backtest/tests/test_ema_cross_15m.py by truncating the future.

df_5m/df_1h/df_4h are accepted per the signal contract and unused.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

SIGNAL_NAME = "ema_cross_15m"
# Defining lookback D (amendment 10d): the EMA20 window, 20 x 15m.
DEFINING_LOOKBACK_HOURS = 5
TIMEFRAME = "15m"

PARAMS = {"ema_fast": 5, "ema_slow": 20, "min_history_bars": 60}


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None, *,
            df_15m: pd.DataFrame | None = None) -> pd.Series:
    if df_15m is None or not len(df_15m):
        idx = df_15m.index if df_15m is not None else pd.DatetimeIndex([], tz="UTC")
        return pd.Series(False, index=idx, dtype=bool)
    close = df_15m["close"].astype(float)
    ema_f = close.ewm(span=PARAMS["ema_fast"], adjust=False).mean()
    ema_s = close.ewm(span=PARAMS["ema_slow"], adjust=False).mean()
    above = (ema_f > ema_s).to_numpy()
    prev_not_above = np.r_[False, ~above[:-1]]      # ema_f[t-1] <= ema_s[t-1]
    warm = np.arange(len(close)) >= PARAMS["min_history_bars"] - 1
    return pd.Series(above & prev_not_above & warm, index=df_15m.index, dtype=bool)
