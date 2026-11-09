"""breakout_24h — 24h high breakout confirmed by a volume surge.

Experiment 2 of the multiplicity budget (docs/backtest_experiments.md).

PRE-REGISTERED THRESHOLDS (recorded verbatim before any result was seen):
    PASS = net-of-cost diff > 0 with CI95 excluding 0 at 1h or 6h,
           AND same-sign effect in both train halves
           (2025-08-01..2025-11-30 vs 2025-12-01..2026-03-31),
           AND >= 5 events/day.
    FAIL = anything else; no threshold re-tuning on train after seeing results.

DEFINITION — True at 5m bar t iff:
  1. close[t] > max(high over the trailing 24h EXCLUDING bar t)
  2. volume[t] >= 2.0 * mean(volume over the trailing 24h EXCLUDING bar t)
  3. the coin is in-universe at t (enforced by the engine, not here)
No other conditions.

Both windows are TIME-based (pandas offset window, closed='left' => the
half-open interval [t-24h, t), which includes the left edge and excludes bar t
itself). Row-based windows would silently shorten across the gaps that thin
coins have in this dataset.

CAUSALITY: bar t's own close/volume are known at t's close, and the trailing
window ends strictly before t. The engine enters at the OPEN of bar t+1, so
nothing here is observable later than the decision time.

DATA-HYGIENE RULE (not a tunable parameter): bar t is only eligible if the
coin's history actually spans the full lookback, i.e. the first available bar
opens at or before t-24h. Without this, a coin's first few bars would "break
out" of a 15-minute-long window — a listing artifact, not a signal. The rule
is binary and fixed; it is not part of PARAMS and was never varied.

`volume` is base-asset volume (the parquet also carries `volume_quote`, which
the engine uses for its universe filter). Condition 2 is a ratio, so the choice
only matters if a coin's price moves far within a single 24h window; base
volume is what the live bot's burst check uses, so it is used here too.

df_1h/df_4h are accepted per the signal contract and unused: every window here
is native 5m.
"""
from __future__ import annotations

import pandas as pd

SIGNAL_NAME = "breakout_24h"
# Defining lookback D (amendment 10d): the prior-24h high and volume window.
DEFINING_LOOKBACK_HOURS = 24

PARAMS = {
    "lookback_hours": 24,
    "vol_mult": 2.0,
}


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None) -> pd.Series:
    p = PARAMS
    if not len(df_5m):
        return pd.Series(False, index=df_5m.index, dtype=bool)

    window = f"{p['lookback_hours']}h"
    # closed='left' => [t - lookback, t): prior bars only, bar t excluded.
    roll = df_5m.rolling(window, closed="left")
    prior_high = roll["high"].max()
    prior_vol_mean = roll["volume"].mean()

    breakout = df_5m["close"] > prior_high
    vol_surge = df_5m["volume"] >= p["vol_mult"] * prior_vol_mean

    # History must actually span the lookback (see DATA-HYGIENE RULE above).
    span_ok = (df_5m.index - df_5m.index[0]) >= pd.Timedelta(hours=p["lookback_hours"])
    has_window = pd.Series(span_ok, index=df_5m.index) & prior_vol_mean.notna()

    out = breakout & vol_surge & has_window & (prior_vol_mean > 0)
    return out.fillna(False).astype(bool)
