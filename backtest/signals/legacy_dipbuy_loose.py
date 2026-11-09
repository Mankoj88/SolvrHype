"""legacy_dipbuy_loose — experiment 8. Registration copied VERBATIM from
docs/backtest_preregistration.md, amendment 6a:

### 6a. Registration — Experiment 8: legacy_dipbuy_loose (multiplicity budget: 7 of N)
Registered BEFORE the experiment was run. Committed before any run of this signal.

Numbering: called "experiment 8" by the operator; it is the 7th budgeted signal hypothesis (the
calibration run, the null controls and the amendment-5 execution study do not consume budget slots).

Motivation, stated up front: in live logs the two momentum-confirmation conditions of the legacy
gate (stoch_xover, macd_turn) are the ones rejecting 20/20 otherwise-qualifying candidates. This
experiment asks whether the gate WITHOUT those two conditions has a tradeable edge over a matched
random entry. It is a NEW hypothesis (a relaxed gate) in the same direction as experiment 1's
positive-but-sub-cost raw diff; it is NOT an inversion of any failed hypothesis.

Signal module backtest/signals/legacy_dipbuy_loose.py, 5m native. IDENTICAL to legacy_dipbuy
(experiment 1, backtest/signals/legacy_dipbuy.py) EXCEPT that conditions 4 (stoch_xover) and
5 (macd_turn) are DROPPED. Remaining gate, all on the latest closed 5m bar t:
  1. below_ema60:         close[t] < EMA60[t]
  2. ema_fast_below_slow: EMA10[t] < EMA60[t]
  3. green:               close[t] > open[t]
  6. vol_burst:           within the 72 bars BEFORE t (t excluded), between 1 and 10 bars have
                          volume > 1.5x the mean volume of that same 72-bar window
  plus, unchanged: the live data-sufficiency rule (>= 73 closed bars inside the trailing 240-slot
  window) and the funding minute-of-hour veto (5 minutes).
PARAMS are legacy_dipbuy's values verbatim, minus the Stoch-RSI and MACD entries that no longer feed
any condition. No other condition is added, removed or re-tuned.

Measurement: the SAME engine settings as experiment 1 —
  python -m backtest.event_study --signal legacy_dipbuy_loose [--sub-period half1|half2]
i.e. entry at the next 5m bar open; horizons 15m/1h/6h; baseline K=20 matched random in-universe 5m
bars of the same coin within ±3 days, no event-keyed exclusion (amendment 1a); round-trip cost
c2 = 0.0015; no de-overlap (experiment 1 ran without it); seed 42; 2000 bootstrap iterations;
universe = rolling 24h quote volume >= $500k. The full-train run adds --dump-baseline, a purely
additive output, so each event's baseline mean can be rebuilt for the clustered bootstrap.

INFERENCE (standing rule 4c-bis, registered before the first run): the decision CI95 is a
cluster-robust block bootstrap of the mean paired diff (event return minus the mean of that event's
matched baseline draws), resampling whole UTC-hours of the signal bar across coins, 2000 iterations,
seed 42, computed by backtest/exp8_score.py (committed with this registration). The engine's iid
CI95 is reported alongside FOR COMPARISON ONLY and carries no decision weight.
Known limitation, disclosed in advance: with no de-overlap, the same coin can fire in adjacent UTC
hours whose 6h forward windows overlap; hourly clusters do not capture that dependence, so the 6h
clustered interval may still be somewhat too narrow. This biases toward PASS and is stated here so a
6h-only PASS is read with that in mind.

Multiplicity: with 7 budgeted hypotheses spent, the doc's multiplicity rule is satisfied through the
train sub-period consistency route (condition iii below), not a Bonferroni adjustment.

  PASS = at 1h OR 6h (all four conditions at the SAME horizon):
    (i)   full-train raw diff > 0 with the CLUSTERED CI95 excluding 0;
    (ii)  full-train net-of-cost diff at c2 = 0.15% > 0 (raw diff minus 0.0015);
    (iii) raw diff > 0 in BOTH train halves (half1 2025-08-01..2025-11-30, half2
          2025-12-01..2026-03-31), each from its own --sub-period run;
    (iv)  full-train events/day >= 5.
  FAIL = anything else. No re-tuning after results, no post-hoc sign-flipping, no substitution of
  the iid interval for the clustered one.

Experiment 1 is reported side by side for comparison, its clustered CI computed by the same scorer
from its existing --dump-baseline run. That comparison is DESCRIPTIVE ONLY; experiment 1's verdict
(FAIL) stands and is not re-scored.

A PASS makes experiment 8 ELIGIBLE for nomination as the single holdout candidate; it does not
nominate it. Nomination, consuming the single-use holdout, and any live change remain separate,
explicit human decisions.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view
from ta.trend import EMAIndicator

SIGNAL_NAME = "legacy_dipbuy_loose"
# Defining lookback D (amendment 10d): the 240-candle (20h) fetch window bounds
# every input of the definition.
DEFINING_LOOKBACK_HOURS = 20

BAR_MS = 300_000

PARAMS = {
    # legacy_dipbuy PARAMS verbatim, minus the Stoch-RSI and MACD entries
    # (conditions 4 and 5 are dropped by registration, amendment 6a)
    "ema_fast_period": 10,
    "ema_slow_period": 60,
    "volume_lookback_candles": 72,
    "volume_burst_multiplier": 1.5,
    "volume_burst_min_bars": 1,
    "volume_burst_max_bars": 10,
    # live pipeline mechanics
    "candle_lookback": 240,
    "min_closed_bars": 73,
    "funding_window_minutes": 5,
}


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None) -> pd.Series:
    # Code below is legacy_dipbuy.compute() with conditions 4 and 5 removed;
    # every remaining line is unchanged.
    p = PARAMS
    n = len(df_5m)
    if n < p["min_closed_bars"] + 1:
        return pd.Series(False, index=df_5m.index)

    close = df_5m["close"]
    open_ = df_5m["open"]

    # 1+2 — EMA pullback gate
    ema_fast = EMAIndicator(close, window=p["ema_fast_period"]).ema_indicator()
    ema_slow = EMAIndicator(close, window=p["ema_slow_period"]).ema_indicator()
    below_ema60 = close < ema_slow
    ema_fast_below_slow = ema_fast < ema_slow

    # 3 — green candle
    green = close > open_

    # 6 — concentrated volume burst over the 72 bars preceding t (t excluded)
    w = p["volume_lookback_candles"]
    v = df_5m["volume"].to_numpy(dtype=float)
    burst = np.zeros(n, dtype=bool)
    if n > w:
        sw = sliding_window_view(v, w)               # sw[j] = v[j : j+w]
        mean_w = sw.mean(axis=1)
        cnt = (sw > p["volume_burst_multiplier"] * mean_w[:, None]).sum(axis=1)
        ok = ((mean_w > 0) & (cnt >= p["volume_burst_min_bars"])
              & (cnt <= p["volume_burst_max_bars"]))
        # bar t's window is v[t-w : t] = sw[t-w], valid for t in [w, n-1]
        burst[w:] = ok[: n - w]
    vol_burst = pd.Series(burst, index=df_5m.index)

    # live data-sufficiency: >= min_closed_bars bars inside the 240-slot fetch
    # window ending at t (time-based — row count alone would ignore gaps)
    times = df_5m.index.as_unit("ms").asi8
    span = p["candle_lookback"] * BAR_MS
    lo = np.searchsorted(times, times - span + BAR_MS, side="left")
    enough = (np.arange(n) - lo + 1) >= p["min_closed_bars"]
    data_ok = pd.Series(enough, index=df_5m.index)

    # funding minute-of-hour window, evaluated at decision time (bar close)
    close_min = ((times + BAR_MS) // 60_000) % 60
    wm = p["funding_window_minutes"]
    not_blocked = pd.Series(~((close_min < wm) | (60 - close_min < wm)),
                            index=df_5m.index)

    out = (below_ema60 & ema_fast_below_slow & green
           & vol_burst & data_ok & not_blocked)
    return out.fillna(False).astype(bool)
