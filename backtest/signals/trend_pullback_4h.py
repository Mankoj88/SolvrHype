"""trend_pullback_4h — pullback to the fast EMA inside a 4h uptrend.

Experiment 4 of the multiplicity budget. Registered in
docs/backtest_preregistration.md amendment 1c AND recorded here BEFORE the run.

PRE-REGISTERED THRESHOLDS (verbatim, recorded before any result was seen):
    POWER GATE: post-dedup n_events >= 300 on full train, else verdict =
    UNDERPOWERED (not PASS, not FAIL — the concept may be re-registered once
    with relaxed trigger only if underpowered).
    PASS = net-of-cost diff > 0 with CI95 excluding 0 at 48h OR 72h, AND
    same-sign raw diff in both train halves (2025-08-01..2025-11-30 /
    2025-12-01..2026-03-31) at that same horizon.
    FAIL = anything else. No post-hoc sign-flipping, no parameter re-tuning
    on train.
    Cost stays 0.0015 round-trip.

DEFINITION — all on 4h closes, closed bars only:
    uptrend[t] = EMA20[t] > EMA50[t] AND close[t] > EMA50[t]
    trigger[t] = uptrend[t] AND low[t] <= EMA20[t] AND close[t] >= EMA20[t]
True at 4h bar t iff trigger[t] and the coin is in-universe at t (universe is
enforced by the engine from 5m volume, as of t's close). No other conditions.

The trigger reads: price is trending up, dipped to touch the fast EMA
intrabar, and closed back at or above it — a pullback that was bought.

MEASUREMENT (engine-side, registered with the experiment): entry at the OPEN
of the next 4h bar; horizons 24h/48h/72h; baseline K=20 matched random
in-universe 4h bars of the same coin within +/-7 days with no event-keyed
exclusion; per-coin de-overlap keeping the FIRST event per 72h window.

CAUSALITY: EMAs, low and close all come from bar t, which is fully known at
t's close; the engine enters at the next bar's open, strictly later. `low[t]`
is the completed bar's low, not an intrabar peek — the touch is only known
once the bar has closed, which is exactly when the decision is made.

min_history_days is a data-hygiene requirement carried in PARAMS because it
was part of the registered definition: a bar is eligible only once the coin
has >= 20 days of 4h history behind it, so EMA50 (50 x 4h = 8.3 days) is
seeded rather than reflecting its own warmup ramp. Binary and fixed; never
varied.

EMA convention: pandas ewm(span=N, adjust=False), the standard recursive EMA,
seeded from the first available bar. Fixed before running.

df_5m/df_1h are accepted per the signal contract and unused: every input is a
native 4h bar. Returns a series on df_4h.index (the engine reindexes onto the
native frame for TIMEFRAME="4h" signals).
"""
from __future__ import annotations

import pandas as pd

SIGNAL_NAME = "trend_pullback_4h"
# Defining lookback D (amendment 10d): the EMA50 window, 50 x 4h.
DEFINING_LOOKBACK_HOURS = 200
TIMEFRAME = "4h"

PARAMS = {
    "ema_fast": 20,
    "ema_slow": 50,
    "min_history_days": 20,
}


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None) -> pd.Series:
    p = PARAMS
    if df_4h is None or not len(df_4h):
        idx = df_4h.index if df_4h is not None else pd.DatetimeIndex([], tz="UTC")
        return pd.Series(False, index=idx, dtype=bool)

    close = df_4h["close"]
    low = df_4h["low"]
    ema_fast = close.ewm(span=p["ema_fast"], adjust=False).mean()
    ema_slow = close.ewm(span=p["ema_slow"], adjust=False).mean()

    uptrend = (ema_fast > ema_slow) & (close > ema_slow)
    trigger = uptrend & (low <= ema_fast) & (close >= ema_fast)

    hist_ok = (df_4h.index - df_4h.index[0]) >= pd.Timedelta(
        days=p["min_history_days"])

    out = trigger & pd.Series(hist_ok, index=df_4h.index)
    return out.fillna(False).astype(bool)
