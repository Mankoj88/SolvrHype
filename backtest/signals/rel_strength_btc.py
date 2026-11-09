"""rel_strength_btc — 12h outperformance vs BTC, at a 30-day relative extreme.

Experiment 3 of the multiplicity budget (docs/backtest_experiments.md).

PRE-REGISTERED THRESHOLDS (recorded verbatim before any result was seen):
    PASS = net-of-cost diff > 0 with CI95 excluding 0 at 1h or 6h,
           AND same-sign effect in both train halves
           (2025-08-01..2025-11-30 vs 2025-12-01..2026-03-31),
           AND >= 5 events/day.
    FAIL = anything else; no threshold re-tuning on train after seeing results.

DEFINITION:
    rs[t] = log(close[t] / close[t-12h]) - log(btc[t] / btc[t-12h])
True at 5m bar t iff:
  1. rs[t] >= rolling 90th percentile of rs over the trailing 30 days
     (time-based window, requires >= 10 days of rs history at t)
  2. close[t] > open[t]  (green bar)
  3. the coin is in-universe at t (enforced by the engine, not here)

LOOKUPS are last-at-or-before: close[t-12h] is the last bar of that series
OPENING at or before t-12h, and likewise for both BTC legs. Time-based, so the
gaps thin coins have in this dataset shorten no window silently.

PERCENTILE WINDOW includes bar t (pandas default closed='right', i.e. the
window is (t-30d, t]). rs[t] is fully known at t's close, so including it is
causal — it is the plain reading of "rolling 90th percentile over the trailing
30 days", and it makes the condition "rs[t] is in the top decile of its own
recent history". Fixed before running; not varied.

CAUSALITY: every input is known at t's close. The BTC bar opening at t closes
at t+5m — simultaneously with the coin's bar t — and the engine enters at the
OPEN of bar t+1, strictly later. No partial or future bar is read. BTC is
loaded ONCE in setup() under the run's period truncation, so a train run
never touches a holdout row.

REFERENCE ASSET EXCLUDED FROM ITS OWN STUDY: for BTC, rs[t] is identically 0,
so the 90th percentile is also 0 and condition 1 degenerates to 0 >= 0 — always
true. BTC would then fire on every green in-universe bar (~half of all bars),
flooding the event set with a self-comparison that measures nothing. compute()
therefore returns all-False for BTC. This is a degeneracy fix, not a filter:
it removes a case where the signal is undefined, and is reported in the
verdict rather than hidden.

DATA-HYGIENE RULE (not a tunable parameter): the matched BTC bar must be no
more than 1h stale. BTC in this dataset is 99.999% complete with a single
10-minute gap across the year, so this guard binds on essentially no bars; it
exists so a future gappy refresh degrades to "no signal" instead of comparing
against a days-old BTC price. Fixed and binary; never varied.

df_1h/df_4h are accepted per the signal contract and unused: all lookbacks are
computed from native 5m bars.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

SIGNAL_NAME = "rel_strength_btc"
# Defining lookback D (amendment 10d): the 30-day percentile window of 12h
# relative returns.
DEFINING_LOOKBACK_HOURS = 30 * 24 + 12      # 732h
NEEDS_COIN = True

BTC_SYMBOL = "BTC"
MAX_BTC_STALENESS_MS = 3_600_000     # data-hygiene guard, see module docstring

PARAMS = {
    "rs_hours": 12,
    "pct": 0.90,
    "pct_window_days": 30,
    # From the registered definition ("min 10 days of history"); stated here so
    # the run's recorded PARAMS are complete. Not a tuning knob.
    "min_history_days": 10,
}

_BTC_TIMES: np.ndarray | None = None
_BTC_CLOSE: np.ndarray | None = None


def setup(*, load_tf, period_start, period_end_exclusive) -> None:
    """Load the shared BTC reference series once, under the run's period
    truncation (called by the engine before the coin loop)."""
    global _BTC_TIMES, _BTC_CLOSE
    df = load_tf(BTC_SYMBOL, "5m", period_end_exclusive)
    if df is None or not len(df):
        raise RuntimeError(
            f"{SIGNAL_NAME}: reference series {BTC_SYMBOL} 5m not available — "
            "cannot compute relative strength")
    _BTC_TIMES = df.index.as_unit("ms").asi8
    _BTC_CLOSE = df["close"].to_numpy(dtype=float)


def _asof(src_times: np.ndarray, src_vals: np.ndarray, target: np.ndarray):
    """Last-at-or-before lookup. Returns (values, age_ms); NaN/-1 where the
    target predates the series."""
    pos = np.searchsorted(src_times, target, side="right") - 1
    ok = pos >= 0
    safe = np.clip(pos, 0, len(src_times) - 1)
    vals = np.where(ok, src_vals[safe], np.nan)
    age = np.where(ok, target - src_times[safe], -1)
    return vals, age


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None, *, coin: str) -> pd.Series:
    p = PARAMS
    false_series = pd.Series(False, index=df_5m.index, dtype=bool)
    if not len(df_5m) or coin == BTC_SYMBOL:
        return false_series          # reference asset: rs undefined (see docstring)
    if _BTC_TIMES is None:
        raise RuntimeError(f"{SIGNAL_NAME}: setup() was not called by the engine")

    times = df_5m.index.as_unit("ms").asi8
    close = df_5m["close"].to_numpy(dtype=float)
    back = times - p["rs_hours"] * 3_600_000

    own_then, _ = _asof(times, close, back)
    btc_now, btc_now_age = _asof(_BTC_TIMES, _BTC_CLOSE, times)
    btc_then, _ = _asof(_BTC_TIMES, _BTC_CLOSE, back)

    with np.errstate(divide="ignore", invalid="ignore"):
        rs = (np.log(close / own_then) - np.log(btc_now / btc_then))
    rs = np.where((close > 0) & (own_then > 0) & (btc_now > 0) & (btc_then > 0)
                  & (btc_now_age >= 0) & (btc_now_age <= MAX_BTC_STALENESS_MS),
                  rs, np.nan)
    # An own-history shorter than the rs lookback yields no valid rs anyway
    # (own_then is NaN), so no separate guard is needed for it.

    valid = ~np.isnan(rs)
    if not valid.any():
        return false_series

    rs_s = pd.Series(rs, index=df_5m.index)
    q = rs_s.rolling(f"{p['pct_window_days']}D").quantile(p["pct"])

    # >= min_history_days of rs history behind bar t.
    first_rs_t = times[valid][0]
    hist_ok = (times - first_rs_t) >= p["min_history_days"] * 86_400_000

    out = (rs_s >= q) & pd.Series(hist_ok, index=df_5m.index) \
        & (df_5m["close"] > df_5m["open"])
    return out.fillna(False).astype(bool)
