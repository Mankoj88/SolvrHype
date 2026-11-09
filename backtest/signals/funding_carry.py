"""funding_carry — shared implementation of experiment 10's two directions.

Experiment 10 (multiplicity budget: 10 of N), registered in
docs/backtest_preregistration.md amendment 9b BEFORE any computation. The
thin modules funding_carry_long / funding_carry_short set DIRECTION and call
fires() below; nothing else differs between them.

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
  Operationalised in amendment 9b (CI = hour-clustered 97.5% interval):
    PASS at h: total diff - c2 > 0, CI lower bound of total diff > c2, total
    diff > 0 in both halves. CARRY-CONFIRMED at h: funding diff - c2 > 0, CI
    lower bound of funding diff > c2, funding diff > 0 in both halves, price
    diff < 0. Scored by backtest/exp10_score.py.

DEFINITION — closed 1h bars, PARAMS = {funding_threshold: 0.00005} (LOCKED: ~0.12%
of carry per day, chosen a priori against the 0.15% round-trip cost; no grid):
    long : True at bar t iff funding_rate[t] <= -0.00005   (shorts pay longs)
    short: True at bar t iff funding_rate[t] >= +0.00005   (longs pay shorts)
  plus coin in-universe at t (applied by the engine). De-overlap 72h per coin,
  first event of each cluster (engine --dedup-hours 72).

CAUSALITY — "only funding known at or before t may enter the signal":
  funding_rate[t] is the record whose settlement hour EQUALS bar t's open time
  (settled at the START of bar t from the previous hour's premiums, published
  within milliseconds of t — an hour before the decision at t's close). Exact
  hour match only: a missing record gives no signal, never an older one. The
  settlement at t + 1h is not used (it is published just AFTER t's close).
  Tested in backtest/tests/test_funding_carry.py by truncating and perturbing
  the future.

SIGN (Hyperliquid docs, verified 2026-11-09): a positive rate means longs pay
shorts. So the long fires when shorts are paying longs, the short when longs
are paying shorts — each holds the side that RECEIVES funding at entry.
"""
from __future__ import annotations

import pandas as pd

TIMEFRAME = "1h"
NEEDS_FUNDING = True
PARAMS = {"funding_threshold": 0.00005}
# Defining lookback D (amendment 10d): 72h, set by the operator — the selloff
# (or rally) that drives funding to an extreme before the signal hour.
DEFINING_LOOKBACK_HOURS = 72


def fires(df_1h: pd.DataFrame | None, df_funding: pd.DataFrame | None,
          direction: str) -> pd.Series:
    """Boolean series on df_1h.index (bar OPEN times)."""
    if df_1h is None or not len(df_1h):
        idx = df_1h.index if df_1h is not None else pd.DatetimeIndex([], tz="UTC")
        return pd.Series(False, index=idx, dtype=bool)
    if df_funding is None or not len(df_funding):
        return pd.Series(False, index=df_1h.index, dtype=bool)
    # exact-hour join: the settlement at bar t's open, else NaN (-> False)
    rate = df_funding["funding_rate"].reindex(df_1h.index)
    thr = PARAMS["funding_threshold"]
    if direction == "long":
        hit = rate <= -thr
    elif direction == "short":
        hit = rate >= thr
    else:
        raise ValueError(f"direction must be long/short, got {direction!r}")
    return hit.fillna(False).astype(bool)
