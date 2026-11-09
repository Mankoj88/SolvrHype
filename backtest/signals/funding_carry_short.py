"""funding_carry_short — experiment 10, SHORT direction (amendment 9b).

True at closed 1h bar t iff funding_rate[t] >= +0.00005 AND coin in-universe
at t: longs are paying shorts, so the short side receives funding at entry.
The position return is -log(exit/entry) + funding accrued; its matched
baseline draws are SHORTS too. Definition, causality rule and the
pre-registered thresholds (verbatim) live in backtest/signals/funding_carry.py.

PRE-REGISTERED THRESHOLDS (verbatim from amendment 9b):
    POWER GATE: post-dedup n >= 300 per direction on full train, else UNDERPOWERED
    for that direction.
    MULTIPLICITY: two directions x three horizons. PASS requires the cluster-robust
    CI to exclude zero at a Bonferroni-adjusted alpha of 0.05/2 per direction
    (horizons are nested, so take the best horizon's CI at that alpha), AND
    same-sign total-return diff in both train halves at that horizon.
    PASS = total-return diff vs matched baseline > 0 at c2, meeting the above.
    CARRY-CONFIRMED (a distinct, weaker tier worth recording): the funding
    component alone is positive and exceeds costs, but the price component
    cancels it out — i.e. carry is real but not capturable with this holding rule.
    FAIL = anything else. No threshold re-tuning, no post-hoc sign-flipping, no
    horizon shopping.

Run: python -m backtest.event_study --signal funding_carry_short --dedup-hours 72
         --extra-cost 0.0009 --dump-baseline --mfe-mae --mfe-mae-hours 72
         [--sub-period half1|half2]
"""
from __future__ import annotations

import pandas as pd

from backtest.signals import funding_carry as _impl

SIGNAL_NAME = "funding_carry_short"
TIMEFRAME = _impl.TIMEFRAME
NEEDS_FUNDING = _impl.NEEDS_FUNDING
DIRECTION = "short"
PARAMS = _impl.PARAMS
DEFINING_LOOKBACK_HOURS = _impl.DEFINING_LOOKBACK_HOURS


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None, *,
            df_funding: pd.DataFrame | None = None) -> pd.Series:
    return _impl.fires(df_1h, df_funding, DIRECTION)
