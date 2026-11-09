"""extreme_dip_5m — 1h return at a 3-sigma downside extreme (mean reversion).

Experiment 5 of the multiplicity budget. Registered in
docs/backtest_preregistration.md amendment 2a AND recorded here BEFORE the run.

PRE-REGISTERED THRESHOLDS (verbatim, recorded before any result was seen):
    POWER GATE: post-dedup n_events >= 300 on full train, else UNDERPOWERED
    (one re-registration allowed with z relaxed to -2.5, nothing else changed).
    PASS = at 1h OR 6h: raw diff > 0 with CI95 excluding 0, AND net at c2
    (0.15%) > 0, AND same-sign raw diff in both halves at that horizon.
    WEAK-PASS = same but net positive only at c1 (fee-only): logged as "edge
    exists but execution-cost-bound; viable only with maker-side execution",
    NOT eligible for holdout until an execution-cost analysis justifies
    c < 0.15%.
    FAIL = anything else. No re-tuning after results.
    Costs: c1 = 0.0009 round-trip (measured Hyperliquid taker fee 0.045%/leg,
    fee-only floor); c2 = 0.0015 round-trip (conservative, incl. spread
    allowance) — c2 is the PASS threshold.

WHY THIS DIRECTION: across experiments 1-4 every long-side momentum trigger
underperformed a matched random entry, while the one mean-reversion trigger
(legacy_dipbuy) was the only signal with a positive raw diff and CI excluding
zero at every horizon — it failed solely because the edge was smaller than
costs. This is a NEW hypothesis in the same direction as that partially
positive result. It is NOT an inversion of a failed hypothesis, which the
pre-registration's ban on post-hoc sign-flipping would forbid.

DEFINITION — at each closed 5m bar t:
    r1h[t] = log(close[t] / close_at_or_before[t - 1h])
    z[t]   = (r1h[t] - rolling_mean(r1h, 30d)) / rolling_std(r1h, 30d)
True at t iff z[t] <= -3.0 AND the coin is in-universe at t (universe enforced
by the engine). No other conditions.

The 1h lookback is a last-at-or-before lookup and both rolling windows are
TIME-based (30 calendar days), so the gaps thin coins have in this dataset
shorten no window silently. r1h is sampled every 5m and therefore overlaps
itself; the rolling mean/std are used purely to standardise the current move
against the coin's own recent volatility, which overlap does not invalidate.
Normalising per coin is the point: a -4% hour is routine for one coin and a
three-sigma event for another.

min_history_days (10) is part of the registered definition: z is NA until the
coin has at least 10 days of r1h history behind t, so the mean/std are not
estimated off a handful of bars. Binary and fixed; never varied.

ROLLING WINDOWS INCLUDE BAR t (pandas default closed='right', window
(t-30d, t]). r1h[t] is fully known at t's close, so including it is causal.
Fixed before running; not varied.

CAUSALITY: every input is known at t's close, and the engine enters at the
OPEN of bar t+1, strictly later. No future bar is read.

df_1h/df_4h are accepted per the signal contract and unused: all lookbacks
are computed from native 5m bars.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

SIGNAL_NAME = "extreme_dip_5m"
# Defining lookback D (amendment 10d): the 30-day z-score window of 1h returns.
DEFINING_LOOKBACK_HOURS = 30 * 24 + 1       # 721h
TIMEFRAME = "5m"

PARAMS = {
    "ret_window_hours": 1,
    "z_threshold": -3.0,
    "vol_window_days": 30,
    "min_history_days": 10,
}


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None) -> pd.Series:
    p = PARAMS
    if not len(df_5m):
        return pd.Series(False, index=df_5m.index, dtype=bool)

    times = df_5m.index.as_unit("ms").asi8
    close = df_5m["close"].to_numpy(dtype=float)

    # r1h: last-at-or-before lookup 1h back (time-based, gap-safe).
    back = times - p["ret_window_hours"] * 3_600_000
    pos = np.searchsorted(times, back, side="right") - 1
    ok = (pos >= 0)
    prev = np.where(ok, close[np.clip(pos, 0, len(close) - 1)], np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        r1h = np.log(close / prev)
    r1h = np.where(ok & (close > 0) & (prev > 0), r1h, np.nan)

    r = pd.Series(r1h, index=df_5m.index)
    win = f"{p['vol_window_days']}D"
    mu = r.rolling(win).mean()
    sd = r.rolling(win).std()
    z = (r - mu) / sd.where(sd > 0)

    valid = ~np.isnan(r1h)
    if not valid.any():
        return pd.Series(False, index=df_5m.index, dtype=bool)
    first_t = times[valid][0]
    hist_ok = (times - first_t) >= p["min_history_days"] * 86_400_000

    out = (z <= p["z_threshold"]) & pd.Series(hist_ok, index=df_5m.index)
    return out.fillna(False).astype(bool)
