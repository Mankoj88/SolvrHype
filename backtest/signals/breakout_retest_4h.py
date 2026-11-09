"""breakout_retest_4h — retest of a broken, previously-defended 4h resistance zone.

Experiment 7 (multiplicity budget: 8 of N). Registered in
docs/backtest_preregistration.md amendment 7 BEFORE any computation, and
recorded here before the first run.

RATIONALE (operator's text, verbatim): experiment 2 tested a bare 24h-high
breakout and FAILED. This hypothesis adds two structural elements never
tested: (a) the level must have a prior history of >=2 bounces, (b) entry
occurs on the retest of the broken level, not on the break itself. Parameter
values are taken from the source material, not tuned.

PRE-REGISTERED THRESHOLDS (verbatim from amendment 7a):
    POWER GATE: post-dedup n >= 300 on full train, else UNDERPOWERED (one
    re-registration allowed relaxing min_touches to 1, nothing else changed).
    PASS = at 24h OR 48h, all at the SAME horizon:
      (i)  net diff at c2 (raw paired diff - 0.0015) > 0, with the clustered
           CI95 of that net diff excluding 0;
      (ii) raw diff > 0 in BOTH train halves, each from its own --sub-period run.
    FAIL = anything else. No re-tuning, no post-hoc sign-flipping.
    The zone_tol x retest_window grid is DESCRIPTIVE ONLY and must not be used
    to select a passing cell.

DEFINITION — closed 4h bars only (choices left open by the operator's text are
fixed in amendment 7a and implemented exactly as written there):
  * Zones tested for a break at bar t use only information known at the close
    of t-1: swing highs j (high[j] strictly above the 2 bars either side),
    confirmed (j+2 <= t-1), with open_time[j] >= open_time[t] - 30d.
  * zone_tol = zone_tol_atr * ATR14[t-1] (Wilder). Candidate prices sorted
    ascending; each cluster is anchored at its lowest member and absorbs every
    price within zone_tol of the anchor. P = mean of members;
    zone = [P - zone_tol/2, P + zone_tol/2].
  * Touch = bar in the same trailing window (up to t-1) with high >= zone_low
    and close < zone_low; counted greedily, each >= 12h after the previous
    counted touch. VALID iff touches >= min_touches.
  * BREAK at t: close[t-1] <= zone_high < close[t] AND volume[t] >
    SMA20(volume)[t-1]. Several valid zones crossed -> the highest is used.
    Eligible only if t is >= 35 days after the coin's first 4h bar.
  * Retest scan over bars u with open_time in (open_time[t], open_time[t] +
    retest_window_bars * 4h], in order: close[u] < zone_low -> dead;
    else low[u] <= zone_high AND close[u] > zone_high -> SIGNAL at u, stop.
  * Setups are independent; if two fire on the same bar the detail row of the
    earlier break is kept (the boolean is the same either way).

CAUSALITY: everything that decides a break at t is known at t's close
(levels/ATR/SMA from <= t-1, close/volume of t). The retest bar u is judged on
its own completed OHLC, and the engine enters at the OPEN of u+1. Tested in
backtest/tests/test_breakout_retest_4h.py by truncating the future.

NEEDS_VARIANT is used only for the descriptive sensitivity grid
(`tol0.2_rw8` etc.) and the pre-authorised UNDERPOWERED fallback (`mt1`).
With no variant the locked PARAMS are used.

df_5m/df_1h are accepted per the signal contract and unused.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

SIGNAL_NAME = "breakout_retest_4h"
# Defining lookback D (amendment 10d): the 30-day level lookback, counted from
# the break bar, plus up to 12 x 4h from the break to the retest (signal) bar.
DEFINING_LOOKBACK_HOURS = 30 * 24 + 12 * 4     # 768h
TIMEFRAME = "4h"
NEEDS_VARIANT = True

PARAMS = {
    "level_lookback_days": 30,
    "zone_tol_atr": 0.3,
    "min_touches": 2,
    "vol_sma": 20,
    "retest_window_bars": 12,
    "min_history_days": 35,
}

ATR_LEN = 14
SWING_SIDE = 2
TOUCH_SPACING_BARS = 3
BAR_MS = 4 * 3_600_000

_VARIANT_KEYS = {"tol": ("zone_tol_atr", float),
                 "rw": ("retest_window_bars", int),
                 "mt": ("min_touches", int)}

DETAIL_COLS = ["signal_time", "break_time", "zone_price", "zone_low",
               "zone_high", "n_touches", "n_members"]


def params_for(variant: str | None) -> dict:
    """Locked PARAMS, with overrides parsed from e.g. 'tol0.2_rw8' or 'mt1'."""
    p = dict(PARAMS)
    if not variant:
        return p
    for tok in variant.split("_"):
        for pre, (key, cast) in _VARIANT_KEYS.items():
            if tok.startswith(pre) and tok[len(pre):]:
                p[key] = cast(tok[len(pre):])
                break
        else:
            raise ValueError(f"unknown variant token {tok!r} in {variant!r}")
    return p


def _atr(high, low, close, n):
    prev = np.roll(close, 1)
    tr = np.maximum.reduce([high - low, np.abs(high - prev), np.abs(low - prev)])
    tr[0] = high[0] - low[0]
    return pd.Series(tr).ewm(alpha=1.0 / n, adjust=False).mean().to_numpy()


def _count_touches(times, high, close, lo_i, hi_i, zone_low, spacing_ms):
    """Greedy spaced count of rejection bars in [lo_i, hi_i]."""
    h = high[lo_i:hi_i + 1]
    c = close[lo_i:hi_i + 1]
    idx = np.flatnonzero((h >= zone_low) & (c < zone_low))
    n, last = 0, None
    for k in idx:
        tk = times[lo_i + k]
        if last is None or tk - last >= spacing_ms:
            n += 1
            last = tk
    return n


def compute_detail(df_4h: pd.DataFrame, params: dict | None = None) -> pd.DataFrame:
    """One row per signal bar: the zone that was broken and retested."""
    p = params or PARAMS
    if df_4h is None or len(df_4h) < 2 * SWING_SIDE + 2:
        return pd.DataFrame(columns=DETAIL_COLS)
    times = df_4h.index.as_unit("ms").asi8
    h = df_4h["high"].to_numpy(dtype=float)
    lo = df_4h["low"].to_numpy(dtype=float)
    c = df_4h["close"].to_numpy(dtype=float)
    v = df_4h["volume"].to_numpy(dtype=float)
    n = len(times)

    atr = _atr(h, lo, c, ATR_LEN)
    vsma = pd.Series(v).rolling(p["vol_sma"], min_periods=p["vol_sma"]).mean().to_numpy()

    sw = np.zeros(n, dtype=bool)
    s = SWING_SIDE
    core = np.ones(n - 2 * s, dtype=bool)
    for d in range(1, s + 1):
        core &= h[s:n - s] > h[s - d:n - s - d]
        core &= h[s:n - s] > h[s + d:n - s + d]
    sw[s:n - s] = core
    sw_idx = np.flatnonzero(sw)
    sw_t = times[sw_idx]

    look_ms = int(p["level_lookback_days"] * 86_400_000)
    hist_ms = int(p["min_history_days"] * 86_400_000)
    retest_ms = int(p["retest_window_bars"]) * BAR_MS
    spacing_ms = TOUCH_SPACING_BARS * BAR_MS
    tol_mult = float(p["zone_tol_atr"])
    min_touches = int(p["min_touches"])

    rows: dict[int, list] = {}
    for t in range(1, n):
        if times[t] - times[0] < hist_ms:
            continue
        if not (v[t] > vsma[t - 1]) or not (c[t] > c[t - 1]):
            continue
        tol = tol_mult * atr[t - 1]
        if not (tol > 0):
            continue
        w_start = times[t] - look_ms
        a = np.searchsorted(sw_t, w_start, side="left")
        b = np.searchsorted(sw_idx, t - 1 - s, side="right")   # j + 2 <= t - 1
        if b <= a:
            continue
        prices = np.sort(h[sw_idx[a:b]])

        # anchor clustering
        zones = []
        i = 0
        while i < len(prices):
            j = i
            while j + 1 < len(prices) and prices[j + 1] - prices[i] <= tol:
                j += 1
            zones.append((prices[i:j + 1].mean(), j - i + 1))
            i = j + 1

        crossed = [(P, m) for P, m in zones
                   if c[t - 1] <= P + tol / 2 < c[t]]
        if not crossed:
            continue
        lo_i = int(np.searchsorted(times, w_start, side="left"))
        chosen = None
        for P, m in sorted(crossed, reverse=True):
            zl = P - tol / 2
            nt = _count_touches(times, h, c, lo_i, t - 1, zl, spacing_ms)
            if nt >= min_touches:
                chosen = (P, m, nt)
                break
        if chosen is None:
            continue
        P, m, nt = chosen
        zl, zh = P - tol / 2, P + tol / 2

        u = t + 1
        while u < n and times[u] <= times[t] + retest_ms:
            if c[u] < zl:
                break
            if lo[u] <= zh and c[u] > zh:
                rows.setdefault(u, [times[u], times[t], P, zl, zh, nt, m])
                break
            u += 1

    if not rows:
        return pd.DataFrame(columns=DETAIL_COLS)
    out = pd.DataFrame([rows[k] for k in sorted(rows)], columns=DETAIL_COLS)
    for col in ("signal_time", "break_time"):
        out[col] = pd.to_datetime(out[col], unit="ms", utc=True)
    return out


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None, *, variant: str | None = None) -> pd.Series:
    if df_4h is None or not len(df_4h):
        idx = df_4h.index if df_4h is not None else pd.DatetimeIndex([], tz="UTC")
        return pd.Series(False, index=idx, dtype=bool)
    det = compute_detail(df_4h, params_for(variant))
    out = pd.Series(False, index=df_4h.index, dtype=bool)
    if len(det):
        out.loc[pd.DatetimeIndex(det["signal_time"]).as_unit(df_4h.index.unit)] = True
    return out
