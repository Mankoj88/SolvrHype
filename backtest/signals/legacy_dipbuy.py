"""legacy_dipbuy — faithful reconstruction of the live spot entry gate at HEAD.

Source of truth: strategy/spot_strategy.py::evaluate_entry() and the config.py
SPOT dict at commit 4914448 (current HEAD), read as reference text only — no
bot module is imported. PARAMS mirror config values verbatim, never re-tuned.
Calibration expectation (pre-registered): this signal produced no edge over
208 live round-trips, so diff-vs-baseline should be ~0 or negative.

THE GATE — all six must hold on the latest CLOSED 5m bar t (live iloc[-2]):
  1. below_ema60:         close[t] < EMA60[t]
  2. ema_fast_below_slow: EMA10[t] < EMA60[t]           (June EMA pullback gate)
  3. green:               close[t] > open[t]
  4. stoch_xover:  Stoch-RSI(10,5,5) golden cross within the last 2 closed
                   bars; a cross bar has K>D with K<=D on the bar before AND
                   both K,D <= 20 on that PRIOR bar (compute_stoch_golden_cross)
  5. macd_turn:    MACD(10,30,10) histogram negative at t and shrinking in
                   magnitude vs t-1 (is_macd_turning_from_negative) — i.e.
                   histogram rising while still below zero
  6. vol_burst:    within the 72 bars BEFORE t (t itself excluded, mirroring
                   iloc[-(lb+2):-2]), between 1 and 10 bars have volume >
                   1.5x the mean volume of that same 72-bar window

OMITTED — cannot be reproduced from OHLCV alone:
  * funding-rate magnitude gate (|funding| > 0.5%/hour skips the asset):
    needs funding-rate history.
  * top-20-by-dayNtlVlm candidate cap per scan cycle, 3-signals-per-cycle cap,
    position slots / anti-duplicate / cooldowns: portfolio and cross-sectional
    live state, deliberately out of scope for a per-coin event study. The
    engine's universe filter (rolling 24h quote-vol >= $500k) stands in for
    the ctx dayNtlVlm >= SCAN_MIN_24H_VOLUME_USD gate.

NOT A GATE AT HEAD (despite older specs): the ctx-level 24h drop pre-filter
(min_daily_drop_pct=2.0) was REMOVED from the live pipeline — scan() comments
"The dayDrop pre-filter was removed", n_drop_fail is never incremented, and
evaluate_entry() computes drop_pct as a DIAGNOSTIC only. Faithfulness to HEAD
therefore means no drop condition here either.

REPRODUCED beyond the six conditions:
  * insufficient-data rule: live needs MIN_BARS_NEEDED=74 rows (73 closed +
    the in-progress stub) inside its 240-slot (20h) fetch window -> here:
    >= 73 bars whose opens lie within the trailing 20h ending at bar t.
  * funding minute-of-hour window (NEVER_TRADE_FUNDING_WINDOW_MINUTES=5):
    scan() refuses to trade when the UTC minute-of-hour is < 5 or > 55; on
    the 5m lattice this permanently vetoes the bar closing exactly on the
    hour (its scan window is minutes :00-:04).

APPROXIMATIONS:
  * Indicators run over full history instead of the live trailing 240-bar
    fetch window; EMA/MACD/StochRSI are converged far past warmup so the
    difference is negligible (stage-1 replay validated this gate shape at
    92.4% entry match vs the live DB).
  * Live enters at market seconds-to-minutes after the closed bar; the engine
    convention is entry at the next bar's open.

Uses only df_5m; df_1h/df_4h are accepted per the signal contract and ignored
(the live gate is 5m-only).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view
from ta.momentum import StochRSIIndicator
from ta.trend import MACD, EMAIndicator

SIGNAL_NAME = "legacy_dipbuy"
# Defining lookback D (amendment 10d): the 240-candle (20h) fetch window bounds
# every input of the definition.
DEFINING_LOOKBACK_HOURS = 20

BAR_MS = 300_000

PARAMS = {
    # config.SPOT at HEAD — mirrored verbatim
    "ema_fast_period": 10,
    "ema_slow_period": 60,
    "stoch_rsi_length": 10,
    "stoch_rsi_k_smooth": 5,
    "stoch_rsi_d_smooth": 5,
    "stoch_rsi_oversold": 20.0,
    "stoch_cross_lookback": 2,
    "macd_fast": 10,
    "macd_slow": 30,
    "macd_signal": 10,
    "volume_lookback_candles": 72,
    "volume_burst_multiplier": 1.5,
    "volume_burst_min_bars": 1,
    "volume_burst_max_bars": 10,
    # live pipeline mechanics
    "candle_lookback": 240,        # SPOT["candle_lookback"] fetch window
    "min_closed_bars": 73,         # MIN_BARS_NEEDED=74 incl. in-progress stub
    "funding_window_minutes": 5,   # NEVER_TRADE_FUNDING_WINDOW_MINUTES
}


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None) -> pd.Series:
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

    # 4 — Stoch-RSI golden cross within lookback (oversold checked on the bar
    # BEFORE the cross, with <=, exactly as compute_stoch_golden_cross)
    ind = StochRSIIndicator(close, window=p["stoch_rsi_length"],
                            smooth1=p["stoch_rsi_k_smooth"],
                            smooth2=p["stoch_rsi_d_smooth"])
    k = ind.stochrsi_k() * 100
    d = ind.stochrsi_d() * 100
    osold = p["stoch_rsi_oversold"]
    gc = ((k > d) & (k.shift(1) <= d.shift(1))
          & (k.shift(1) <= osold) & (d.shift(1) <= osold))
    stoch_xover = gc.copy()
    for s in range(1, p["stoch_cross_lookback"]):
        stoch_xover = stoch_xover | gc.shift(s, fill_value=False)

    # 5 — MACD histogram turning from negative
    hist = MACD(close, window_slow=p["macd_slow"], window_fast=p["macd_fast"],
                window_sign=p["macd_signal"]).macd_diff()
    macd_turn = (hist < 0) & (hist.abs() < hist.shift(1).abs())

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

    out = (below_ema60 & ema_fast_below_slow & green & stoch_xover
           & macd_turn & vol_burst & data_ok & not_blocked)
    return out.fillna(False).astype(bool)
