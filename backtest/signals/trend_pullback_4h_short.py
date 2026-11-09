"""trend_pullback_4h_short: short-side inversion of experiment 4 (amendment 11g, budget slot 11).

A NEW hypothesis, registered in docs/backtest_preregistration.md amendment 11g before any
measurement. It was generated from the train data after experiment 4 FAILED in the long direction,
so a train PASS is a screen only, and the holdout is the test.

The trigger is trend_pullback_4h's, unchanged (EMA20 > EMA50, close > EMA50, low <= EMA20 <=
close, on closed 4h bars), held SHORT. Total return is price plus funding accrued hour by hour,
with the price-only reading beside it. De-overlap 72h; horizons 24/48/72h.

PASS iff, at 48h or 72h:
  - the CI95 lower bound of the diff against the same-direction (short) cross-sectional baseline
    is > c2;
  - the diff is > 0 in both halves;
  - power gate n >= 300.
This must hold in both return spaces and under both intervals (11c-bis, 11d).

Measured ONLY under the design amendment 11e adopted; the engine refuses every other baseline.

Run: python -m backtest.event_study --signal trend_pullback_4h_short --dedup-hours 72
         --extra-cost 0.0009 --baseline-mode xs [--sub-period half1|half2]
"""
from __future__ import annotations

import pandas as pd

from backtest.signals import trend_pullback_4h as _impl

SIGNAL_NAME = "trend_pullback_4h_short"
TIMEFRAME = _impl.TIMEFRAME
DIRECTION = "short"
NEEDS_FUNDING = True
REQUIRES_XS = True
PARAMS = _impl.PARAMS
DEFINING_LOOKBACK_HOURS = _impl.DEFINING_LOOKBACK_HOURS


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None, df_4h: pd.DataFrame | None, *,
            df_funding: pd.DataFrame | None = None) -> pd.Series:
    return _impl.compute(df_5m, df_1h, df_4h)
