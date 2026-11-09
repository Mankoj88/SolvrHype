"""Generic event-study engine for entry-signal research.

Measures whether a candidate entry signal predicts forward returns by
comparing signal events against a matched random-entry baseline (same coin,
+/-3 days), on point-in-time universe membership.

Data: backtest/data_local/agg/{5m,15m,1h,4h}/{coin}.parquet — closed OHLCV bars,
`timestamp` = bar OPEN time (UTC). Gaps are possible for thin coins, so every
window/horizon here is TIME-based, never row-based.

Conventions (leak-proof by construction):
  * A signal True at bar t is known at t's CLOSE (t+5m). Entry is at the OPEN
    of the first bar strictly after t; if that bar opens more than
    --max-entry-gap-min after t's close the event is dropped (not executable).
  * Forward returns: log(close_at_horizon / entry_open), horizon measured from
    the entry open. If the exact bar is missing, use the last bar CLOSING
    at-or-before the horizon; if that close is more than half the horizon
    away -> NA.
  * Universe: rolling 24h quote-volume (time-based sum of volume_quote) at the
    signal bar must be >= --min-24h-vol. Point-in-time: membership at t uses
    only trailing data — no survivorship, no future volume.
  * Higher-TF context for signals: join_higher_tf_asof() aligns the last 1h/4h
    bar CLOSED strictly before each 5m bar close (no partial-bar leakage).
  * Baseline: for each event, K random in-universe bars of the SAME coin
    within +/-3 days — controls for coin identity and period drift.
  * Direction (amendment 9b): a signal may declare DIRECTION = "short"; its
    position return is then -log(exit/entry), and its baseline draws take the
    SAME direction. Default "long" (every signal before experiment 10).
  * Funding (amendment 9b): a signal declaring NEEDS_FUNDING = True gets the
    coin's hourly funding (agg/funding_1h, same period truncation) as
    df_funding=, and every position — event AND baseline draw — is measured as
    total = direction-adjusted price return + funding accrued HOUR BY HOUR at
    each settlement's own recorded rate over the settlements E < H <= exit.
    Sign (Hyperliquid docs, verified 2026-11-09): a positive rate means longs
    pay shorts, so a long accrues -rate and a short +rate. A missing hour
    accrues 0 and is COUNTED. Price, funding and total are reported apart.

BASELINE EXCLUSION — WHY THERE IS NONE BY DEFAULT (measured 2026-07-28):
    An earlier revision excluded baseline candidates within +/-6h of any
    signal bar, intending to stop the baseline from re-sampling the event
    itself. That exclusion MANUFACTURES edge, and the artifact is large.
    A bar sitting a few hours BEFORE an event has a forward window that
    captures the run-up INTO that event. Excluding those bars strips the
    baseline pool of its best forward returns, so the baseline sinks and the
    signal looks predictive. Measured on breakout_24h over SUI/ENA/NEAR:

        bars 0-6h BEFORE an event (excluded) : mean 6h fwd ret  +2.19%
        bars 0-6h AFTER  an event (excluded) : mean 6h fwd ret  +0.07%
        surviving baseline pool              : mean 6h fwd ret  -0.56%
        the event bars themselves            : mean 6h fwd ret  +0.15%

    The 6h diff-vs-baseline scaled monotonically with the exclusion width
    (0h: +0.01%, 1h: +0.08%, 6h: +0.56%, 12h: +0.72%) while the event mean
    never moved — the whole effect lived in the corrupted baseline. With the
    exclusion the question silently becomes "rallies vs periods with no
    rally", which answers itself.

    So: no event-keyed exclusion. The pool is every in-universe, executable
    bar in the +/-3d window. It may include event bars (a few % of the pool),
    which dilutes a real effect slightly — an error toward the NULL, the safe
    direction for a program hunting for edge. --baseline-exclusion-hours
    reproduces the biased variant for diagnostics only.

BASELINE MODES (amendment 10, 2026-11-09) — the third baseline defect:
    "legacy" is the pool above: K uniform draws within +/-W of the event. It
    is neutral for random entries but NOT for a signal that conditions on the
    move into the event. A draw placed before the event has a forward window
    that overlaps the event's defining move (and, just after the event, the
    event's own forward window), so it carries that move into the baseline.
    Down-move signals get a depressed baseline and up-move signals an
    inflated one. The bias is about M x H / (2W), with M the event's excess
    move over its defining window, so it matters at 24-72h horizons and
    hardly at 15m-6h.
    "buffered" (--baseline-mode buffered) was registered to remove it. Let D
    be the signal's DEFINING_LOOKBACK_HOURS, H the longest horizon of the run,
    and B = D + H. Every draw with |s - t| <= B is excluded, MIRRORED on both
    sides so the draws stay symmetric about t and a linear drift trend
    cancels. Then K/2 draws come from each of two equal bands, [t-B-L', t-B)
    and (t+B, t+B+L'], with L' = the timeframe's baseline half-window,
    truncated equally on both sides near the data's edges. Draws must have
    their full H-window inside the data. The event set is identical in both
    modes.
    IT FAILED ITS VALIDATION GATE and is NOT adopted (amendment 10e,
    backtest/output/amend10_gate.txt). Under random entry the exact design
    bias is up to 2.8% at 48-72h. The legacy window's bias cancels across
    events only because every bar is drawn about as often as it is an event.
    Draws placed 3-42 days away, with no events allowed near any edge, break
    that balance, and the train window's drift changes over weeks. Kept only
    to reproduce the gate: the engine REFUSES --baseline-mode buffered unless
    --i-understand-buffered-failed-gate is also given (process_coin likewise
    needs allow_failed_baseline=True). Legacy stays the default and
    reproduces every run.
  * PERIOD GUARD: default runs read ONLY the pre-registered TRAIN window
    (docs/backtest_preregistration.md). Anything later requires --holdout AND
    --i-understand-single-use together.

Run:  python -m backtest.event_study --signal legacy_dipbuy
Deterministic: all randomness derives from --seed (baseline draws are keyed
per (seed, coin, event) so results do not depend on coin processing order).
No bot imports — config/strategy/execution are never imported here.
"""
from __future__ import annotations

import argparse
import importlib
import json
import subprocess
import sys
import zlib
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = Path(__file__).resolve().parent / "data_local" / "agg"
OUTPUT_ROOT = Path(__file__).resolve().parent / "output"

BAR_MS = 300_000
TF_MS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000}

# A signal declares its native TIMEFRAME; events, entries and forward returns
# are all measured on that grid. Each timeframe carries its own horizon set —
# 15m/1h/6h is meaningless on 4h bars, where one bar IS 4h.
HORIZON_SETS = {
    "5m": ["15m", "1h", "6h"],
    "15m": ["1h", "6h"],          # amendment 8a
    "1h": ["24h", "48h", "72h"],  # amendment 9b — the long-horizon set of 4h mode
    "4h": ["24h", "48h", "72h"],
}
HORIZONS_MS = {
    "15m": 900_000, "1h": 3_600_000, "6h": 21_600_000,
    "24h": 86_400_000, "48h": 172_800_000, "72h": 259_200_000,
}
# Default entry-gap tolerance per native timeframe: how late the entry bar may
# open after the signal bar closes before the event is dropped as unexecutable.
# 15m: 45 min = 3 bar-widths, the same tolerance in bars as 5m (amendment 8a).
# 1h: 180 min = 3 bar-widths, likewise (amendment 9b).
DEFAULT_ENTRY_GAP_MIN = {"5m": 15, "15m": 45, "1h": 180, "4h": 240}
# Default matched-baseline half-window. 4h bars are ~48x sparser than 5m, so a
# +/-3d window would hold too few candidates to draw K=20 without replacement.
# 1h takes the 4h mode's +/-7d: same 24h/48h/72h horizon set (amendment 9b).
DEFAULT_BASELINE_WINDOW_DAYS = {"5m": 3, "15m": 3, "1h": 7, "4h": 7}

# Position direction (amendment 9b). Price-return sign per direction.
DIRECTIONS = ("long", "short")
# FUNDING SIGN — verified 2026-11-09 against the official Hyperliquid docs
# (trading/funding: positive funding -> "the long position will pay the short
# position"; negative -> "the short position will pay the long position").
# Per settled hour, accrued funding as a fraction of notional = sign * rate.
FUNDING_ACCRUAL_SIGN = {"long": -1.0, "short": 1.0}
FUNDING_DIR = DATA_ROOT / "funding_1h"
HOUR_MS = 3_600_000
# Backwards-compatible alias (5m default) — experiments 1-3 were run with this.
BASELINE_WINDOW_MS = 3 * 86_400_000

# Baseline neighbourhood exclusion — DEFAULT 0 (disabled). See the module
# docstring's "BASELINE EXCLUSION" note: any event-keyed exclusion of nearby
# bars biases the baseline, so the honest matched-random baseline uses none.
# Retained as a CLI knob purely to reproduce/diagnose the biased variant.
DEFAULT_BASELINE_EXCLUSION_HOURS = 0.0

# Baseline sampling mode (amendment 10). "legacy" = K uniform draws within
# +/-W (amendment 1a); "buffered" = the mirrored buffer of amendment 10c. The
# default followed the amendment-10 gate, which FAILED (2026-11-09): buffered is
# NOT adopted and stays available only to reproduce that gate.
PROCESS_COIN_MODES = ("legacy", "buffered")
# Same-time cross-sectional baselines (amendment 11; backtest/xs_baseline.py). A mode runs only
# if amendment 11e's gate adopted it (xs_baseline.ADOPTED_MODE).
XS_MODES = ("xs", "xs-beta")
BASELINE_MODES = PROCESS_COIN_MODES + XS_MODES
DEFAULT_BASELINE_MODE = "legacy"

# Pre-registered split (docs/backtest_preregistration.md — LOCKED, immutable).
TRAIN_START = pd.Timestamp("2025-08-01 00:00:00", tz="UTC")
HOLDOUT_START = pd.Timestamp("2026-04-01 00:00:00", tz="UTC")
# Train halves — the pre-registration's "consistency across train sub-periods"
# multiplicity control. Both halves live entirely inside TRAIN.
TRAIN_HALF_SPLIT = pd.Timestamp("2025-12-01 00:00:00", tz="UTC")
SUB_PERIODS = {
    "half1": (TRAIN_START, TRAIN_HALF_SPLIT),
    "half2": (TRAIN_HALF_SPLIT, HOLDOUT_START),
}

HOLDOUT_WARNING = """
!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
!!  HOLDOUT RUN — SINGLE-USE DATA IS BEING CONSUMED                       !!
!!  Per docs/backtest_preregistration.md the holdout period may be        !!
!!  evaluated ONCE per declared final candidate. A candidate that fails   !!
!!  holdout is dead permanently. No adjust-and-retry.                     !!
!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
"""


# --------------------------------------------------------------------- data

def index_ms(idx: pd.DatetimeIndex) -> np.ndarray:
    """Epoch-ms int64 view of a (tz-aware) DatetimeIndex, resolution-safe."""
    return idx.as_unit("ms").asi8


def ms_to_ts(ms: np.ndarray) -> pd.DatetimeIndex:
    """Epoch-ms ints -> UTC timestamps; negative (= 'no value') -> NaT."""
    a = np.asarray(ms, dtype=np.int64).astype(float)
    a[np.asarray(ms) < 0] = np.nan
    return pd.to_datetime(a, unit="ms", utc=True)


def load_tf(coin: str, tf: str, end_exclusive: pd.Timestamp | None):
    """One coin/timeframe parquet as a time-indexed frame, sorted, de-duped,
    truncated so no bar OPENS at/after `end_exclusive` (a bar opening before
    the boundary closes at most one tf-width later and contains only trades
    before its close — with the boundary on the tf lattice that is entirely
    pre-boundary data)."""
    path = DATA_ROOT / tf / f"{coin}.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path).set_index("timestamp").sort_index()
    if df.index.has_duplicates:
        df = df[~df.index.duplicated(keep="last")]
    if end_exclusive is not None:
        df = df[df.index < end_exclusive]
    return df if len(df) else None


def load_funding(coin: str, end_exclusive: pd.Timestamp | None) -> pd.DataFrame:
    """The coin's hourly funding settlements (agg/funding_1h, written by
    backtest/download_funding.py) indexed by settlement hour, truncated like
    the candles: no record at or after `end_exclusive`.

    DATA CONTRACT: a missing hour means NO DATA, not zero funding — nothing is
    filled here. Returns an EMPTY frame (never None) when the coin has no file,
    so signals see "no funding known" rather than a crash."""
    path = FUNDING_DIR / f"{coin}.parquet"
    if not path.exists():
        return pd.DataFrame({"funding_rate": pd.Series([], dtype=float),
                             "premium": pd.Series([], dtype=float)},
                            index=pd.DatetimeIndex([], tz="UTC", name="timestamp"))
    df = pd.read_parquet(path).set_index("timestamp").sort_index()
    if end_exclusive is not None:
        df = df[df.index < end_exclusive]
    ms = index_ms(df.index)
    if len(ms) and (np.any(ms % HOUR_MS) or np.any(np.diff(ms) <= 0)):
        raise ValueError(f"{coin}: funding timestamps not unique UTC hours")
    if df["funding_rate"].isna().any():
        raise ValueError(f"{coin}: NaN funding_rate (data contract violated)")
    return df


def join_higher_tf_asof(df_5m: pd.DataFrame, df_htf: pd.DataFrame | None,
                        tf: str) -> pd.DataFrame:
    """Align higher-TF bars to the 5m index without partial-bar leakage.

    For each 5m bar t, selects the last `tf` bar whose CLOSE is strictly
    before t's close. Returns a frame on df_5m.index with df_htf's columns
    suffixed `_{tf}`; rows with no prior closed bar are NaN. Signals needing
    1h/4h context MUST use this (or equivalent) — never .reindex/.ffill on
    open times, which leaks the still-forming bar.
    """
    cols = [f"{c}_{tf}" for c in (df_htf.columns if df_htf is not None else [])]
    if df_htf is None or not len(df_htf):
        return pd.DataFrame(index=df_5m.index, columns=cols, dtype=float)
    t5_close = index_ms(df_5m.index) + TF_MS["5m"]
    th_close = index_ms(df_htf.index) + TF_MS[tf]
    pos = np.searchsorted(th_close, t5_close, side="left") - 1
    safe = np.clip(pos, 0, len(df_htf) - 1)
    out = df_htf.iloc[safe].to_numpy(dtype=float)
    out[pos < 0] = np.nan
    return pd.DataFrame(out, index=df_5m.index, columns=cols)


# ----------------------------------------------------------------- returns

def forward_return_arrays(times: np.ndarray, opens: np.ndarray,
                          closes: np.ndarray, sig_idx: np.ndarray,
                          max_entry_gap_ms: int, bar_ms: int = BAR_MS,
                          horizon_order: list[str] | None = None,
                          return_exit: bool = False):
    """Entry mapping + forward returns for signal bars `sig_idx`.

    Entry = open of the first bar strictly after the signal bar, required to
    open within `max_entry_gap_ms` of the signal bar's close. Returns
    (rets: {horizon: float array (NaN=invalid)}, entry_ok, entry_t, entry_px),
    all aligned to sig_idx. `bar_ms`/`horizon_order` follow the signal's native
    timeframe. With return_exit=True a fifth element is appended: {horizon:
    int64 close time (ms) of the exit bar, -1 where the return is invalid} —
    the instant the position is treated as closed, used for funding accrual.
    """
    horizon_order = horizon_order or HORIZON_SETS["5m"]
    n = len(times)
    m = len(sig_idx)
    entry_ok = np.zeros(m, dtype=bool)
    entry_t = np.zeros(m, dtype=np.int64)
    entry_px = np.full(m, np.nan)
    rets = {h: np.full(m, np.nan) for h in horizon_order}
    exits = {h: np.full(m, -1, dtype=np.int64) for h in horizon_order}
    if m == 0:
        if return_exit:
            return rets, entry_ok, entry_t, entry_px, exits
        return rets, entry_ok, entry_t, entry_px

    ei = sig_idx + 1
    has_next = ei < n
    ei_safe = np.clip(ei, 0, n - 1)
    sig_close = times[sig_idx] + bar_ms
    entry_ok = has_next & (times[ei_safe] - sig_close <= max_entry_gap_ms)
    entry_t = times[ei_safe]
    entry_px = opens[ei_safe].astype(float)
    entry_ok &= entry_px > 0

    close_times = times + bar_ms
    for h in horizon_order:
        h_ms = HORIZONS_MS[h]
        target = entry_t + h_ms
        j = np.searchsorted(close_times, target, side="right") - 1
        jj = np.clip(j, 0, n - 1)
        gap = target - close_times[jj]
        valid = entry_ok & (j >= ei_safe) & (gap <= h_ms // 2)
        r = rets[h]
        r[valid] = np.log(closes[jj[valid]] / entry_px[valid])
        exits[h][valid] = close_times[jj[valid]]
    if return_exit:
        return rets, entry_ok, entry_t, entry_px, exits
    return rets, entry_ok, entry_t, entry_px


def funding_accrual(entry_t: np.ndarray, exit_t: np.ndarray,
                    f_hours: np.ndarray, f_rates: np.ndarray,
                    direction: str):
    """Funding accrued by positions held from entry_t to exit_t (epoch ms).

    One settlement per hour held: the settlement at hour H pays the funding of
    [H - 1h, H), so a position held over [E, X) takes every settlement H with
    E < H <= X — the settlement AT E belongs to the hour before entry. EACH
    HOUR USES ITS OWN RECORDED RATE (f_rates at f_hours, unique UTC hours); the
    rate at entry is never held constant (funding mean-reverts, and assuming
    persistence is the likeliest way to fabricate a carry edge). An hour with
    no record accrues 0 and is COUNTED as missing.

    Returns (accrued, n_expected, n_missing) aligned to the inputs; accrued is
    sign * sum(rate) with sign = FUNDING_ACCRUAL_SIGN[direction] (long -rate,
    short +rate), as a fraction of ENTRY notional. Positions with exit_t < 0
    (no valid exit) get NaN and zero counts.
    """
    sign = FUNDING_ACCRUAL_SIGN[direction]
    entry_t = np.asarray(entry_t, dtype=np.int64)
    exit_t = np.asarray(exit_t, dtype=np.int64)
    m = len(entry_t)
    acc = np.full(m, np.nan)
    valid = exit_t >= 0
    first = (entry_t // HOUR_MS + 1) * HOUR_MS     # first settlement strictly after E
    last = (exit_t // HOUR_MS) * HOUR_MS           # last settlement at or before X
    n_exp = np.where(valid, np.maximum((last - first) // HOUR_MS + 1, 0), 0)
    if f_hours is None or not len(f_hours):
        acc[valid] = 0.0
        return acc, n_exp.astype(np.int64), n_exp.astype(np.int64)
    f_hours = np.asarray(f_hours, dtype=np.int64)
    h0 = f_hours[0]
    k_n = int((f_hours[-1] - h0) // HOUR_MS) + 1
    k = (f_hours - h0) // HOUR_MS
    dense_rate = np.zeros(k_n)
    dense_have = np.zeros(k_n, dtype=np.int64)
    dense_rate[k] = np.asarray(f_rates, dtype=float)
    dense_have[k] = 1
    c_rate = np.concatenate([[0.0], np.cumsum(dense_rate)])
    c_have = np.concatenate([[0], np.cumsum(dense_have)])
    kf = np.clip((first - h0) // HOUR_MS, 0, k_n)
    kl = np.clip((last - h0) // HOUR_MS, -1, k_n - 1)
    has = valid & (kl >= kf)
    total = np.zeros(m)
    have = np.zeros(m, dtype=np.int64)
    total[has] = c_rate[kl[has] + 1] - c_rate[kf[has]]
    have[has] = c_have[kl[has] + 1] - c_have[kf[has]]
    acc[valid] = sign * total[valid]
    n_miss = np.where(valid, n_exp - have, 0)
    return acc, n_exp.astype(np.int64), n_miss.astype(np.int64)


# ---------------------------------------------------------------- per-coin

def universe_mask(df5: pd.DataFrame, native_index: pd.DatetimeIndex, tf: str,
                  min_vol: float) -> np.ndarray:
    """Point-in-time universe membership on `native_index`.

    Membership is always decided from 5m quote volume (trailing 24h, time-based
    window) — the same measure the live bot's volume gate uses. For a native
    timeframe coarser than 5m, each native bar takes the rolling value of the
    last 5m bar CLOSING at or before that native bar's close, i.e. as of the
    moment the signal decision is made. Never a later 5m bar.
    """
    roll24 = df5["volume_quote"].rolling("24h").sum().to_numpy(dtype=float)
    if tf == "5m":
        return roll24 >= min_vol
    t5_close = index_ms(df5.index) + TF_MS["5m"]
    tn_close = index_ms(native_index) + TF_MS[tf]
    pos = np.searchsorted(t5_close, tn_close, side="right") - 1
    vals = np.where(pos >= 0, roll24[np.clip(pos, 0, len(roll24) - 1)], np.nan)
    return vals >= min_vol          # NaN compares False -> out of universe


def entry_executable(times: np.ndarray, opens: np.ndarray, bar_ms: int,
                     max_entry_gap_ms: int) -> np.ndarray:
    """True where bar i has an executable entry: the next bar opens within
    max_entry_gap_ms of bar i's close, at a positive price (baseline pool rule)."""
    n = len(times)
    has_entry = np.zeros(n, dtype=bool)
    if n > 1:
        has_entry[:-1] = ((times[1:] - (times[:-1] + bar_ms))
                          <= max_entry_gap_ms) & (opens[1:] > 0)
    return has_entry


def buffered_bands(event_t: np.ndarray, pool_times: np.ndarray, buffer_ms: int,
                   band_ms: int, s0_ms: int, s1_ms: int):
    """Mirror-symmetric baseline bands of amendment 10c, as index ranges.

    For each event time t (bar open, ms), with B = buffer_ms:
        before = [t - B - L', t - B)    after = (t + B, t + B + L']
        L' = min(band_ms, (t - B) - s0_ms, s1_ms - (t + B))
    so the two bands are mirror images about t, equally truncated near the
    data's edges (s0 = earliest possible pool bar, s1 = latest pool bar whose
    full horizon window fits). `pool_times` must be sorted ascending.
    Returns (b_lo, b_hi, a_lo, a_hi, l_eff): pool_times[b_lo:b_hi] is the
    before band and pool_times[a_lo:a_hi] the after band. Both are empty
    where L' <= 0.
    """
    t = np.asarray(event_t, dtype=np.int64)
    l_eff = np.minimum(np.minimum(np.int64(band_ms), (t - buffer_ms) - s0_ms),
                       s1_ms - (t + buffer_ms))
    ok = l_eff > 0
    b_lo = np.searchsorted(pool_times, t - buffer_ms - l_eff, side="left")
    b_hi = np.searchsorted(pool_times, t - buffer_ms, side="left")
    a_lo = np.searchsorted(pool_times, t + buffer_ms, side="right")
    a_hi = np.searchsorted(pool_times, t + buffer_ms + l_eff, side="right")
    b_hi = np.where(ok, b_hi, b_lo)
    a_hi = np.where(ok, a_hi, a_lo)
    return b_lo, b_hi, a_lo, a_hi, l_eff


def dedup_first_of_cluster(event_times: np.ndarray, dedup_ms: int) -> np.ndarray:
    """Boolean mask keeping the FIRST event of each cluster: once an event is
    accepted, later events on the same coin are suppressed until `dedup_ms`
    has elapsed. `event_times` must be ascending."""
    keep = np.zeros(len(event_times), dtype=bool)
    if dedup_ms <= 0:
        keep[:] = True
        return keep
    last = np.iinfo(np.int64).min // 2
    for i, t in enumerate(event_times):
        if t - last >= dedup_ms:
            keep[i] = True
            last = t
    return keep


def excursion_arrays(times: np.ndarray, highs: np.ndarray, lows: np.ndarray,
                     entry_idx: np.ndarray, entry_px: np.ndarray,
                     entry_t: np.ndarray, window_ms: int, bar_ms: int,
                     direction: str = "long"):
    """MFE/MAE within `window_ms` of entry, as log-returns from the entry open.

    The window spans the entry bar through the last bar CLOSING at or before
    entry + window_ms — the same right edge the forward-return lookup uses, so
    excursions and horizon returns describe the same interval. Descriptive
    output only: it never feeds event selection or statistics.
    Direction-aware: for a short the favourable excursion is the fall,
    -log(min low / entry), and the adverse one the rise, -log(max high / entry)
    (unbounded — a short's loss has no floor). Price only; funding excluded.
    """
    if direction == "short":
        mfe_l, mae_l = excursion_arrays(times, highs, lows, entry_idx, entry_px,
                                        entry_t, window_ms, bar_ms)
        return -mae_l, -mfe_l
    m = len(entry_idx)
    mfe = np.full(m, np.nan)
    mae = np.full(m, np.nan)
    if m == 0:
        return mfe, mae
    close_times = times + bar_ms
    end = np.searchsorted(close_times, entry_t + window_ms, side="right") - 1
    for i in range(m):
        a, b = entry_idx[i], end[i]
        if b < a or not entry_px[i] > 0:
            continue
        mfe[i] = np.log(highs[a:b + 1].max() / entry_px[i])
        mae[i] = np.log(lows[a:b + 1].min() / entry_px[i])
    return mfe, mae


def process_coin(coin: str, signal_mod, *, period_start: pd.Timestamp,
                 period_end_exclusive: pd.Timestamp | None, min_vol: float,
                 k_baseline: int, seed: int, max_entry_gap_ms: int,
                 excl_ms: int = 0, tf: str = "5m", dedup_ms: int = 0,
                 baseline_window_ms: int = BASELINE_WINDOW_MS,
                 horizon_order: list[str] | None = None,
                 mfe_mae_window_ms: int = 0, variant: str | None = None,
                 direction: str = "long", funding: bool = False,
                 baseline_mode: str = "legacy", defining_lookback_ms: int = 0,
                 allow_failed_baseline: bool = False):
    """Full event-study pass for one coin. Returns a dict of light arrays
    (events + matched baseline returns) or None; frames are freed on return
    so peak memory stays one coin's worth.

    `baseline_mode` "legacy" draws K uniform bars within +/-baseline_window_ms.
    "buffered" (amendment 10c) excludes every draw within D + H of the event,
    on both sides, with D = defining_lookback_ms and H the longest horizon. It
    then draws K/2 from each of two mirror bands of length baseline_window_ms
    beyond that buffer. Buffered FAILED its amendment-10 gate, so it raises
    unless allow_failed_baseline=True (reproduction of that failure only).

    `tf` is the signal's native timeframe: events, entry and forward returns
    are measured on that grid, while universe membership always comes from 5m
    volume (see universe_mask). `direction` sets the position's price-return
    sign for events AND baseline draws; `funding` (signal NEEDS_FUNDING) adds
    hour-by-hour funding accrual to both, making `ret` the total return."""
    if baseline_mode not in PROCESS_COIN_MODES:
        raise ValueError(f"baseline_mode {baseline_mode!r} not in {PROCESS_COIN_MODES} "
                         "(cross-sectional modes run through backtest.xs_baseline)")
    if baseline_mode == "buffered" and not allow_failed_baseline:
        raise ValueError("baseline_mode='buffered' FAILED its amendment-10 validation gate "
                         "and is not adopted; pass allow_failed_baseline=True only to "
                         "reproduce that failure")
    horizon_order = horizon_order or HORIZON_SETS[tf]
    bar_ms = TF_MS[tf]
    df5 = load_tf(coin, "5m", period_end_exclusive)
    if df5 is None or len(df5) < 100:
        return None
    df1h = load_tf(coin, "1h", period_end_exclusive)
    df4h = load_tf(coin, "4h", period_end_exclusive)
    df15 = load_tf(coin, "15m", period_end_exclusive) if tf == "15m" else None

    native = {"5m": df5, "15m": df15, "1h": df1h, "4h": df4h}.get(tf)
    if native is None or len(native) < 10:
        return None

    # Signals that compare a coin against a reference asset declare NEEDS_COIN
    # so they can identify (and skip) the reference itself.
    kw = {"coin": coin} if getattr(signal_mod, "NEEDS_COIN", False) else {}
    if getattr(signal_mod, "NEEDS_VARIANT", False):
        kw["variant"] = variant
    if tf == "15m":
        kw["df_15m"] = df15
    if funding:
        df_f = load_funding(coin, period_end_exclusive)
        f_hours = index_ms(df_f.index)
        f_rates = df_f["funding_rate"].to_numpy(dtype=float)
        kw["df_funding"] = df_f
    sig = signal_mod.compute(df5, df1h, df4h, **kw)
    sig = sig.reindex(native.index).fillna(False).to_numpy(dtype=bool)

    times = index_ms(native.index)
    opens = native["open"].to_numpy(dtype=float)
    closes = native["close"].to_numpy(dtype=float)
    n = len(times)

    in_univ = universe_mask(df5, native.index, tf, min_vol)

    start_ms = int(period_start.value // 10**6)
    period = times >= start_ms  # upper bound enforced by load truncation

    n_sig_raw = int((sig & period).sum())
    cand_idx = np.flatnonzero(sig & in_univ & period)
    n_in_univ = len(cand_idx)
    if n_in_univ == 0:
        return {"coin": coin, "n_sig_raw": n_sig_raw, "n_in_univ": 0,
                "n_dropped_no_entry": 0, "n_pre_dedup": 0, "n_deduped": 0,
                "events": None}

    ev_rets, ev_ok, ev_entry_t, ev_entry_px, ev_exit = forward_return_arrays(
        times, opens, closes, cand_idx, max_entry_gap_ms, bar_ms, horizon_order,
        return_exit=True)
    # De-overlap AFTER executability, so a suppressed window is never spent on
    # an event that would have been dropped anyway.
    sel = np.flatnonzero(ev_ok)
    n_pre_dedup = len(sel)
    n_dropped = int(n_in_univ - n_pre_dedup)
    sel = sel[dedup_first_of_cluster(times[cand_idx[sel]], dedup_ms)]
    n_deduped = int(n_pre_dedup - len(sel))
    event_idx = cand_idx[sel]
    if len(event_idx) == 0:
        return {"coin": coin, "n_sig_raw": n_sig_raw, "n_in_univ": n_in_univ,
                "n_dropped_no_entry": n_dropped, "n_pre_dedup": n_pre_dedup,
                "n_deduped": n_deduped, "events": None}

    # Baseline pool: in-universe, in-period, executable entry. By default NO
    # event-keyed neighbourhood exclusion — see the module docstring: excluding
    # bars near events strips the pool of the run-up returns and fabricates
    # edge. excl_ms > 0 reproduces that biased variant for diagnostics only.
    has_entry = entry_executable(times, opens, bar_ms, max_entry_gap_ms)
    near_event = np.zeros(n, dtype=bool)
    all_sig_times = times[sig]
    if excl_ms > 0 and len(all_sig_times):
        pos = np.searchsorted(all_sig_times, times)
        left_ok = pos > 0
        near_event[left_ok] |= (times[left_ok]
                                - all_sig_times[pos[left_ok] - 1]) <= excl_ms
        right_ok = pos < len(all_sig_times)
        near_event[right_ok] |= (all_sig_times[np.clip(pos, 0, len(all_sig_times) - 1)][right_ok]
                                 - times[right_ok]) <= excl_ms
    pool_all = np.flatnonzero(in_univ & period & has_entry & ~near_event)
    pool_times = times[pool_all]

    coin_key = zlib.crc32(coin.encode("utf-8"))
    picks, pick_counts, sides = [], [], []
    n_band_truncated = 0
    if baseline_mode == "buffered":
        # Amendment 10c. Draws need their full H-window inside the data, and
        # the bands mirror each other about the event (equal span, equal count).
        h_max_ms = max(HORIZONS_MS[h] for h in horizon_order)
        buffer_ms = int(defining_lookback_ms) + h_max_ms
        s0_ms = max(start_ms, int(times[0]))
        s1_ms = int(times[-1]) - h_max_ms
        pool_b = pool_all[times[pool_all] <= s1_ms]
        b_lo, b_hi, a_lo, a_hi, l_eff = buffered_bands(
            times[event_idx], times[pool_b], buffer_ms, baseline_window_ms,
            s0_ms, s1_ms)
        n_band_truncated = int(((l_eff > 0) & (l_eff < baseline_window_ms)).sum())
        half = k_baseline // 2
        for m_i in range(len(event_idx)):
            k = int(min(half, b_hi[m_i] - b_lo[m_i], a_hi[m_i] - a_lo[m_i]))
            if k > 0:
                rng = np.random.default_rng([seed, coin_key, m_i])
                before = rng.choice(pool_b[b_lo[m_i]:b_hi[m_i]], size=k, replace=False)
                after = rng.choice(pool_b[a_lo[m_i]:a_hi[m_i]], size=k, replace=False)
                picks.append(np.concatenate([before, after]))
                sides.append(np.concatenate([np.full(k, -1, dtype=np.int64),
                                             np.full(k, 1, dtype=np.int64)]))
            pick_counts.append(2 * max(k, 0))
    else:
        for m_i, e_i in enumerate(event_idx):
            lo = np.searchsorted(pool_times, times[e_i] - baseline_window_ms, side="left")
            hi = np.searchsorted(pool_times, times[e_i] + baseline_window_ms, side="right")
            pool = pool_all[lo:hi]
            take = min(k_baseline, len(pool))
            if take:
                rng = np.random.default_rng([seed, coin_key, m_i])
                picks.append(rng.choice(pool, size=take, replace=False))
            pick_counts.append(take)
    all_picks = (np.concatenate(picks) if picks
                 else np.array([], dtype=np.int64))
    b_rets, _, b_entry_t, b_entry_px, b_exit = forward_return_arrays(
        times, opens, closes, all_picks, max_entry_gap_ms, bar_ms, horizon_order,
        return_exit=True)

    # Position returns. Long + no funding (every signal before experiment 10)
    # leaves the log price returns untouched, so those paths are unchanged.
    ev_price = {h: ev_rets[h][sel] for h in horizon_order}
    b_price = b_rets
    if direction == "short":
        ev_price = {h: -v for h, v in ev_price.items()}
        b_price = {h: -v for h, v in b_rets.items()}
    ev_out, b_out = {"ret": ev_price}, {"ret": b_price}
    if funding:
        for entry, exits, price, out in (
                (ev_entry_t[sel], {h: ev_exit[h][sel] for h in horizon_order},
                 ev_price, ev_out),
                (b_entry_t, b_exit, b_price, b_out)):
            out.update({"pret": price, "fund": {}, "fmiss": {}, "fexp": {},
                        "exit": exits, "ret": {}})
            for h in horizon_order:
                acc, n_exp, n_miss = funding_accrual(entry, exits[h], f_hours,
                                                     f_rates, direction)
                out["fund"][h], out["fexp"][h], out["fmiss"][h] = acc, n_exp, n_miss
                out["ret"][h] = price[h] + acc          # NaN where no valid exit

    offsets = np.concatenate([[0], np.cumsum(pick_counts)])

    def _split(arrs):
        return {h: [arrs[h][offsets[i]:offsets[i + 1]]
                    for i in range(len(event_idx))] for h in horizon_order}
    base_split = _split(b_out["ret"])

    if mfe_mae_window_ms > 0:
        mfe, mae = excursion_arrays(
            times, native["high"].to_numpy(dtype=float),
            native["low"].to_numpy(dtype=float), event_idx + 1,
            ev_entry_px[sel], ev_entry_t[sel], mfe_mae_window_ms, bar_ms,
            direction=direction)
    else:
        mfe = mae = np.full(len(event_idx), np.nan)

    components = None
    if funding:
        components = {
            "ev": {k: ev_out[k] for k in ("pret", "fund", "fmiss", "fexp", "exit")},
            "base_price": _split(b_out["pret"]),
            "base_fund": _split(b_out["fund"]),
            "base_fmiss": _split(b_out["fmiss"]),
            "base_fexp": _split(b_out["fexp"]),
            "draws": {k: b_out[k] for k in ("pret", "fund", "fmiss", "fexp", "exit")},
        }

    base_draws = {
        "time_ms": times[all_picks],
        "entry_time_ms": b_entry_t,
        "entry_px": b_entry_px,
        "ret": b_out["ret"],
        "event_ord": np.repeat(np.arange(len(event_idx)), pick_counts),
    }
    if baseline_mode == "buffered":
        # -1 = drawn from the before band, +1 = the after band (amendment 10c)
        base_draws["side"] = (np.concatenate(sides) if sides
                              else np.array([], dtype=np.int64))

    out = {
        "coin": coin,
        "n_sig_raw": n_sig_raw,
        "n_in_univ": n_in_univ,
        "n_dropped_no_entry": n_dropped,
        "n_pre_dedup": n_pre_dedup,
        "n_deduped": n_deduped,
        "events": {
            "time_ms": times[event_idx],
            "entry_time_ms": ev_entry_t[sel],
            "entry_px": ev_entry_px[sel],
            "mfe": mfe,
            "mae": mae,
            "ret": ev_out["ret"],
            "base": base_split,
            "n_base": np.array(pick_counts, dtype=np.int64),
            # Price / funding / missing-hour breakdown (funding runs only).
            "components": components,
            # The individual baseline draws. Purely additive output — nothing
            # here feeds selection or statistics — so downstream studies can
            # give the baseline the SAME treatment as the events (e.g. the
            # maker-fill simulation of amendment 5).
            "base_draws": base_draws,
        },
    }
    if baseline_mode == "buffered":
        out["n_band_truncated"] = n_band_truncated
    return out


# ------------------------------------------------------------------- stats

def bootstrap_ci_mean(d: np.ndarray, iters: int, seed_key: list[int],
                      chunk: int = 100):
    """Percentile 95% CI for mean(d) by resampling d with replacement."""
    nd = len(d)
    if nd == 0:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed_key)
    means = np.empty(iters)
    done = 0
    while done < iters:
        c = min(chunk, iters - done)
        idx = rng.integers(0, nd, size=(c, nd))
        means[done:done + c] = d[idx].mean(axis=1)
        done += c
    lo, hi = np.percentile(means, [2.5, 97.5])
    return (float(lo), float(hi))


def horizon_stats(ev: np.ndarray, base_means: np.ndarray,
                  base_pooled: np.ndarray, *, cost: float, iters: int,
                  seed: int, h_ord: int, extra_costs: list[float] | None = None) -> dict:
    valid_ev = ~np.isnan(ev)
    paired = valid_ev & ~np.isnan(base_means)
    d = ev[paired] - base_means[paired]
    pooled = base_pooled[~np.isnan(base_pooled)]

    def _m(a, f):
        return float(f(a)) if len(a) else float("nan")

    mean_ev = _m(ev[valid_ev], np.mean)
    mean_diff = _m(d, np.mean)
    ci = bootstrap_ci_mean(d, iters, [seed, 10_000 + h_ord])
    net_diff = mean_diff - cost
    return {
        "n_events": int(valid_ev.sum()),
        "n_paired": int(paired.sum()),
        "n_baseline_samples": int(len(pooled)),
        "mean_event": mean_ev,
        "median_event": _m(ev[valid_ev], np.median),
        "mean_baseline": _m(pooled, np.mean),
        "median_baseline": _m(pooled, np.median),
        "mean_diff_paired": mean_diff,
        "median_diff_paired": _m(d, np.median),
        "ci95_diff": list(ci),
        "net_of_cost_mean_event": mean_ev - cost,
        "net_of_cost_mean_diff": net_diff,
        # Additional cost scenarios (e.g. a fee-only floor vs a spread-inclusive
        # figure). Keyed by the cost as a string so results.json stays readable.
        "net_diff_by_cost": {f"{c:.4f}": mean_diff - c
                             for c in ([cost] + list(extra_costs or []))},
        "suspicious_positive": bool(net_diff > 0.0015
                                    and not np.isnan(ci[0]) and ci[0] > 0),
    }


def component_stats(ev: np.ndarray, base_means: np.ndarray,
                    base_pooled: np.ndarray, *, iters: int,
                    seed_key: list[int]) -> dict:
    """Mean / paired diff / iid CI95 for one return component (price or
    funding) — reported beside the total, never instead of it."""
    valid_ev = ~np.isnan(ev)
    paired = valid_ev & ~np.isnan(base_means)
    d = ev[paired] - base_means[paired]
    pooled = base_pooled[~np.isnan(base_pooled)]

    def _m(a, f):
        return float(f(a)) if len(a) else float("nan")
    return {"n_events": int(valid_ev.sum()), "n_paired": int(paired.sum()),
            "mean_event": _m(ev[valid_ev], np.mean),
            "median_event": _m(ev[valid_ev], np.median),
            "mean_baseline": _m(pooled, np.mean),
            "mean_diff_paired": _m(d, np.mean),
            "ci95_diff": list(bootstrap_ci_mean(d, iters, seed_key))}


def coverage_stats(n_miss: np.ndarray, n_exp: np.ndarray,
                   valid: np.ndarray) -> dict:
    """Funding coverage of held positions: missing hours accrue 0, so how many
    there were must be visible."""
    n_miss, n_exp = n_miss[valid], n_exp[valid]
    n = int(len(n_miss))
    return {"n_positions": n,
            "share_any_missing": float((n_miss > 0).mean()) if n else float("nan"),
            "mean_missing_hours": float(n_miss.mean()) if n else float("nan"),
            "missing_hours": int(n_miss.sum()), "expected_hours": int(n_exp.sum())}


# -------------------------------------------------------------------- main

def git_commit_hash() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True,
            text=True, check=True).stdout.strip()
    except Exception:
        return "unknown"


def jsonable(o):
    if isinstance(o, dict):
        return {k: jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [jsonable(v) for v in o]
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return None if np.isnan(f) else f
    return o


def fmt_pct(x: float) -> str:
    return "     n/a" if x is None or (isinstance(x, float) and np.isnan(x)) \
        else f"{x * 100:+8.4f}%"


def build_summary(meta, diag, horizons, concentration, excursions=None,
                  components=None, coverage=None) -> str:
    a = meta["args"]
    L = []
    var = f"  variant={a['signal_variant']}" if a.get("signal_variant") else ""
    dirn = meta.get("direction", "long")
    dtag = "  SHORT" if dirn == "short" else ""
    L.append(f"EVENT STUDY — {meta['signal']}  [{meta['timeframe']}-native]{var}{dtag}")
    L.append(f"run {meta['run_timestamp']}  commit {meta['git_commit'][:12]}  "
             f"period {meta['period_label']}")
    L.append(f"universe: rolling 24h quote-vol >= ${a['min_24h_vol']:,.0f} "
             f"(point-in-time, from 5m volume) | entry: next {meta['timeframe']} "
             f"bar open, max gap {meta['entry_gap_min']}m | "
             f"cost {a['round_trip_cost']:.4f} round-trip")
    excl_h = a["baseline_exclusion_hours"]
    excl_s = ("no event-keyed exclusion (unbiased)" if excl_h <= 0
              else f"*** BIASED: excl +/-{excl_h}h of any signal bar ***")
    bb = meta.get("baseline_buffered")
    if bb:
        L.append(f"baseline: BUFFERED (amendment 10c) — {bb['draws_per_side']} + "
                 f"{bb['draws_per_side']} matched random in-universe {meta['timeframe']} "
                 f"bars/event from two mirror bands of {bb['band_hours']:g}h beyond "
                 f"|s - t| > B = D {bb['defining_lookback_hours']:g}h + H "
                 f"{bb['h_max_hours']:g}h = {bb['buffer_hours']:g}h ({bb['d_source']}), "
                 f"same coin, {excl_s} | seed {a['seed']}")
    else:
        L.append(f"baseline: K={a['k_baseline']} matched random in-universe "
                 f"{meta['timeframe']} bars/event, +/-{meta['baseline_window_days']}d "
                 f"same coin, {excl_s} | seed {a['seed']}")
    if meta["dedup_hours"] > 0:
        L.append(f"de-overlap: keep FIRST event per coin per "
                 f"{meta['dedup_hours']}h window")
    if dirn == "short":
        L.append("direction: SHORT — position price return = -log(exit/entry); "
                 "baseline draws take the SAME direction")
    if meta.get("funding_accrual"):
        L.append("funding: ACTIVE — returns below are TOTAL = price + funding accrued "
                 "hour by hour at each settlement's recorded rate (E < H <= exit); "
                 "missing hour = 0 and counted; positive rate = longs pay shorts")
    L.append("")
    dd = (f", de-overlapped {diag['n_deduped']}" if meta["dedup_hours"] > 0 else "")
    L.append(f"coins with events: {diag['n_coins_with_events']}/{diag['n_coins_processed']} | "
             f"events: {diag['n_events_final']} "
             f"(signal fired {diag['n_signal_bars_raw']}, in-universe {diag['n_in_universe']}, "
             f"dropped no-entry {diag['n_dropped_no_entry']}{dd}) | "
             f"events/day: {diag['events_per_day']:.2f}")
    if meta["dedup_hours"] > 0:
        L.append(f"event counts: raw (pre-dedup) {diag['n_pre_dedup']} -> "
                 f"post-dedup {diag['n_events_final']}")
    top = ", ".join(f"{c}({n})" for c, n in concentration["top_coins"])
    L.append(f"concentration: top-5 coins hold {concentration['top5_share'] * 100:.1f}% "
             f"of events: {top}")
    L.append("")
    hdr = (f"{'horizon':<8}{'n_ev':>6}{'mean_ev':>10}{'med_ev':>10}"
           f"{'mean_base':>11}{'med_base':>10}{'diff':>10}"
           f"{'CI95(diff)':>22}{'net_diff':>10}{'net_ev':>10}")
    L.append(hdr)
    L.append("-" * len(hdr))
    for h in meta["horizons"]:
        s = horizons[h]
        ci = s["ci95_diff"]
        ci_s = (f"[{fmt_pct(ci[0]).strip()},{fmt_pct(ci[1]).strip()}]"
                if ci and ci[0] is not None else "n/a")
        L.append(f"{h:<8}{s['n_events']:>6}{fmt_pct(s['mean_event']):>10}"
                 f"{fmt_pct(s['median_event']):>10}{fmt_pct(s['mean_baseline']):>11}"
                 f"{fmt_pct(s['median_baseline']):>10}{fmt_pct(s['mean_diff_paired']):>10}"
                 f"{ci_s:>22}{fmt_pct(s['net_of_cost_mean_diff']):>10}"
                 f"{fmt_pct(s['net_of_cost_mean_event']):>10}")
    extra = [c for c in (a["extra_cost"] or [])]
    if extra:
        L.append("")
        costs = [a["round_trip_cost"]] + extra
        hdr2 = f"{'horizon':<8}" + "".join(f"{'net@' + f'{c:.4f}':>12}" for c in costs)
        L.append(hdr2)
        L.append("-" * len(hdr2))
        for h in meta["horizons"]:
            by = horizons[h]["net_diff_by_cost"]
            L.append(f"{h:<8}" + "".join(
                f"{fmt_pct(by[f'{c:.4f}']):>12}" for c in costs))
    L.append("")
    L.append("returns are log-returns from entry open; diff = paired mean(event - "
             "mean of that event's baseline draws); net = minus round-trip cost.")
    if components:
        L.append("")
        L.append("decomposition (price + funding = total; iid CI95 here, reference only):")
        hdr4 = (f"{'horizon':<8}{'component':<10}{'mean_ev':>10}{'mean_base':>11}"
                f"{'diff':>10}{'CI95(diff)':>22}")
        L.append(hdr4)
        L.append("-" * len(hdr4))
        for h in meta["horizons"]:
            rows = [("price", components["price"][h]),
                    ("funding", components["funding"][h]), ("total", horizons[h])]
            for name, s in rows:
                ci = s["ci95_diff"]
                ci_s = (f"[{fmt_pct(ci[0]).strip()},{fmt_pct(ci[1]).strip()}]"
                        if ci and ci[0] is not None else "n/a")
                L.append(f"{h if name == 'price' else '':<8}{name:<10}"
                         f"{fmt_pct(s['mean_event']):>10}{fmt_pct(s['mean_baseline']):>11}"
                         f"{fmt_pct(s['mean_diff_paired']):>10}{ci_s:>22}")
    if coverage:
        L.append("")
        L.append("funding coverage (missing hour = 0 accrual, counted):")
        for h in meta["horizons"]:
            e, b = coverage[h]["events"], coverage[h]["baseline"]
            L.append(f"  {h}: events with any missing hour {e['share_any_missing'] * 100:.2f}% "
                     f"({e['missing_hours']:,}/{e['expected_hours']:,} hours) | baseline draws "
                     f"{b['share_any_missing'] * 100:.2f}% "
                     f"({b['missing_hours']:,}/{b['expected_hours']:,} hours)")
    if excursions:
        L.append("")
        L.append(f"MFE/MAE profile within {excursions['window_hours']}h of entry "
                 "(log-returns from entry open; DESCRIPTIVE ONLY):")
        hdr3 = (f"{'':<8}{'n':>7}{'mean':>10}{'p25':>10}{'p50':>10}"
                f"{'p75':>10}{'p90':>10}")
        L.append(hdr3)
        L.append("-" * len(hdr3))
        for name in ("mfe", "mae"):
            s = excursions[name]
            if not s:
                continue
            L.append(f"{name.upper():<8}{s['n']:>7}{fmt_pct(s['mean']):>10}"
                     f"{fmt_pct(s['p25']):>10}{fmt_pct(s['p50']):>10}"
                     f"{fmt_pct(s['p75']):>10}{fmt_pct(s['p90']):>10}")
    flags = [h for h in meta["horizons"] if horizons[h]["suspicious_positive"]]
    if flags:
        L.append("")
        L.append(f"*** SANITY FLAG ({','.join(flags)}): strongly positive net-of-cost "
                 "diff with CI excluding 0. Before believing this, audit the engine "
                 "for look-ahead leaks (signal uses bar t data known only after "
                 "t close; higher-TF partial-bar join; baseline pool contaminated "
                 "or mis-matched). Strong positives are bugs until proven otherwise.")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Event-study engine for entry signals")
    ap.add_argument("--signal", required=True,
                    help="module name under backtest/signals/")
    ap.add_argument("--min-24h-vol", type=float, default=500_000.0,
                    dest="min_24h_vol")
    ap.add_argument("--round-trip-cost", type=float, default=0.0015)
    ap.add_argument("--k-baseline", type=int, default=20)
    ap.add_argument("--bootstrap-iters", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--max-entry-gap-min", type=int, default=None,
                    help="entry bar must open within N minutes of the signal "
                         "bar's close (default: per timeframe, 5m=15, 15m=45, 1h=180, 4h=240)")
    ap.add_argument("--dedup-hours", type=float, default=0.0,
                    help="per-coin de-overlap: after an accepted event, "
                         "suppress further events on that coin for N hours, "
                         "keeping the FIRST of each cluster. Default 0 (off)")
    ap.add_argument("--signal-variant", default=None,
                    help="passed to signals declaring NEEDS_VARIANT (e.g. the "
                         "A/B populations of a partition test); also tags the "
                         "output directory")
    ap.add_argument("--extra-cost", type=float, nargs="*", default=None,
                    help="additional round-trip cost scenarios to report "
                         "alongside --round-trip-cost (e.g. a fee-only floor)")
    ap.add_argument("--dump-baseline", action="store_true",
                    help="also write baseline_draws.csv (one row per matched "
                         "random draw) so downstream studies can treat the "
                         "baseline identically to the events")
    ap.add_argument("--mfe-mae", action="store_true",
                    help="also report the MFE/MAE excursion profile of events "
                         "within --mfe-mae-hours of entry (descriptive only)")
    ap.add_argument("--mfe-mae-hours", type=float, default=6.0)
    ap.add_argument("--baseline-window-days", type=float, default=None,
                    help="matched-baseline half-window in days (default: per "
                         "timeframe, 5m=3, 15m=3, 1h=7, 4h=7 — 4h bars are sparser)")
    ap.add_argument("--baseline-exclusion-hours", type=float,
                    default=DEFAULT_BASELINE_EXCLUSION_HOURS,
                    help="DIAGNOSTIC ONLY: exclude baseline candidates within "
                         "+/-N hours of any signal bar. Default 0 (off) — a "
                         "non-zero value biases the baseline downward for "
                         "up-move signals and fabricates edge; see module doc")
    ap.add_argument("--baseline-mode", choices=BASELINE_MODES,
                    default=DEFAULT_BASELINE_MODE,
                    help="matched-baseline sampling (amendment 10): 'legacy' = K "
                         "uniform draws within +/-window (the default); 'buffered' "
                         "= draws within D+H of the event excluded on both sides, "
                         "K/2 from each of two mirror bands beyond. Buffered FAILED "
                         "its validation gate (amendment 10e), is NOT adopted, and "
                         "refuses to run without --i-understand-buffered-failed-gate")
    ap.add_argument("--i-understand-buffered-failed-gate", action="store_true",
                    help="required with --baseline-mode buffered: acknowledges that "
                         "the mode FAILED its amendment-10 gate (under random entry it "
                         "fabricates a bias of up to 2.8%% at 48-72h) and is run only "
                         "to reproduce that failure")
    ap.add_argument("--defining-lookback-hours", type=float, default=None,
                    help="buffered mode, NULL CONTROLS ONLY (modules declaring "
                         "D = 0): run the null at another signal's D")
    ap.add_argument("--out-tag", default=None,
                    help="extra suffix for the output directory name (labels "
                         "re-runs so other scorers' newest-run lookup is unaffected)")
    ap.add_argument("--coins", nargs="*", default=None,
                    help="optional coin subset (default: all parquets)")
    ap.add_argument("--sub-period", choices=sorted(SUB_PERIODS), default=None,
                    help="restrict a TRAIN run to one pre-registered train half "
                         "(half1=2025-08-01..2025-11-30, half2=2025-12-01..2026-03-31)")
    ap.add_argument("--holdout", action="store_true",
                    help="evaluate the HOLDOUT period (single-use!)")
    ap.add_argument("--i-understand-single-use", action="store_true")
    args = ap.parse_args(argv)

    if args.holdout or args.i_understand_single_use:
        if not (args.holdout and args.i_understand_single_use):
            ap.error("--holdout and --i-understand-single-use must be given together")
        if args.sub_period:
            ap.error("--sub-period applies to TRAIN only; the holdout is evaluated "
                     "whole, once (docs/backtest_preregistration.md)")
        print(HOLDOUT_WARNING, file=sys.stderr)
        period_start, period_end_exclusive = HOLDOUT_START, None
        period_label = f"HOLDOUT {HOLDOUT_START.date()}..end-of-data (SINGLE USE)"
    elif args.sub_period:
        period_start, period_end_exclusive = SUB_PERIODS[args.sub_period]
        period_label = (f"TRAIN/{args.sub_period} {period_start.date()}.."
                        f"{(period_end_exclusive - pd.Timedelta(days=1)).date()} "
                        f"(train sub-period, holdout untouched)")
    else:
        period_start, period_end_exclusive = TRAIN_START, HOLDOUT_START
        period_label = (f"TRAIN {TRAIN_START.date()}..2026-03-31 "
                        f"(pre-registered, holdout untouched)")

    signal_mod = importlib.import_module(f"backtest.signals.{args.signal}")
    signal_name = getattr(signal_mod, "SIGNAL_NAME", args.signal)
    params = getattr(signal_mod, "PARAMS", {})
    tf = getattr(signal_mod, "TIMEFRAME", "5m")
    if tf not in HORIZON_SETS:
        ap.error(f"signal declares TIMEFRAME={tf!r}; supported: "
                 f"{sorted(HORIZON_SETS)}")
    horizon_order = HORIZON_SETS[tf]
    direction = getattr(signal_mod, "DIRECTION", "long")
    if direction not in DIRECTIONS:
        ap.error(f"signal declares DIRECTION={direction!r}; supported: {DIRECTIONS}")
    funding = bool(getattr(signal_mod, "NEEDS_FUNDING", False))
    entry_gap_min = (args.max_entry_gap_min if args.max_entry_gap_min is not None
                     else DEFAULT_ENTRY_GAP_MIN[tf])
    baseline_window_days = (args.baseline_window_days
                            if args.baseline_window_days is not None
                            else DEFAULT_BASELINE_WINDOW_DAYS[tf])
    # The buffered baseline FAILED its amendment-10 gate: refuse it unless the
    # caller explicitly acknowledges that (reproduction of the failure only).
    if args.baseline_mode == "buffered" and not args.i_understand_buffered_failed_gate:
        ap.error("--baseline-mode buffered FAILED its validation gate (amendment 10e: "
                 "under random entry it fabricates a bias of up to 2.8% at 48-72h) "
                 "and is NOT adopted. It runs only to reproduce that failure, with "
                 "--i-understand-buffered-failed-gate.")
    if args.i_understand_buffered_failed_gate and args.baseline_mode != "buffered":
        ap.error("--i-understand-buffered-failed-gate applies to --baseline-mode "
                 "buffered only")
    # Amendment 11: a cross-sectional mode runs only if its gate adopted it, and modules
    # registered as measured only under the adopted design refuse every other baseline.
    if args.baseline_mode in XS_MODES:
        from backtest import xs_baseline as _xs
        if args.baseline_mode != _xs.ADOPTED_MODE:
            ap.error(f"--baseline-mode {args.baseline_mode} was not adopted by amendment 11e "
                     f"(adopted: {_xs.ADOPTED_MODE})")
    if getattr(signal_mod, "REQUIRES_XS", False) and args.baseline_mode not in XS_MODES:
        ap.error(f"signal {args.signal} is registered to be measured only under the "
                 "cross-sectional design amendment 11e adopted (amendment 11g)")
    # Defining lookback D (amendment 10d): required by the buffered baseline.
    module_d = getattr(signal_mod, "DEFINING_LOOKBACK_HOURS", None)
    d_hours = None
    if args.baseline_mode == "buffered":
        if module_d is None:
            ap.error(f"signal {args.signal} declares no DEFINING_LOOKBACK_HOURS; the "
                     "buffered baseline needs it (amendment 10d)")
        if args.defining_lookback_hours is not None:
            if float(module_d) != 0.0:
                ap.error("--defining-lookback-hours may override D only for modules "
                         "declaring D = 0 (the null controls; amendment 10d)")
            d_hours = float(args.defining_lookback_hours)
        else:
            d_hours = float(module_d)
        if d_hours < 0:
            ap.error("the defining lookback D must be >= 0")
    elif args.defining_lookback_hours is not None:
        ap.error("--defining-lookback-hours applies to --baseline-mode buffered only")
    h_max_hours = max(HORIZONS_MS[h] for h in horizon_order) / 3_600_000
    # Optional one-shot hook for signals needing cross-coin reference data
    # (e.g. a BTC series): loaded once, under the SAME period truncation as
    # every per-coin frame, so a train run never reads a holdout row.
    if hasattr(signal_mod, "setup"):
        signal_mod.setup(load_tf=load_tf, period_start=period_start,
                         period_end_exclusive=period_end_exclusive)

    coins = (sorted(args.coins) if args.coins else
             sorted(p.stem for p in (DATA_ROOT / "5m").glob("*.parquet")))
    if not coins:
        sys.exit(f"no 5m parquets found under {DATA_ROOT / '5m'}")

    max_gap_ms = entry_gap_min * 60_000
    excl_ms = int(args.baseline_exclusion_hours * 3_600_000)
    dedup_ms = int(args.dedup_hours * 3_600_000)
    baseline_window_ms = int(baseline_window_days * 86_400_000)
    mfe_mae_window_ms = int(args.mfe_mae_hours * 3_600_000) if args.mfe_mae else 0
    if excl_ms > 0 and args.baseline_mode != "legacy":
        ap.error("--baseline-exclusion-hours is a legacy-mode diagnostic; it cannot be "
                 f"combined with --baseline-mode {args.baseline_mode}")
    if args.baseline_mode in XS_MODES:
        from backtest import xs_baseline as _xs
        return _xs.run_xs_engine(
            signal_mod, args, signal_name=signal_name, params=params, tf=tf,
            horizon_order=horizon_order, direction=direction, funding=funding,
            entry_gap_min=entry_gap_min, period_start=period_start,
            period_end=period_end_exclusive, period_label=period_label, coins=coins,
            d_hours=float(module_d) if module_d is not None else None)
    if args.baseline_mode == "buffered":
        print("WARNING: --baseline-mode buffered FAILED its validation gate "
              "(amendment 10e): under random entry it fabricates a bias of up to "
              "2.8% at 48-72h. NOT adopted — running only to reproduce that gate.",
              file=sys.stderr)
    if excl_ms > 0:
        print("WARNING: --baseline-exclusion-hours > 0 biases the baseline "
              "(fabricates edge for up-move signals). Diagnostic use only.",
              file=sys.stderr)

    ev_coins: list[str] = []
    ev_times: list[int] = []
    ev_entry_t: list[int] = []
    ev_entry_px: list[float] = []
    ev_mfe: list[float] = []
    ev_mae: list[float] = []
    bd_rows: list[dict] = []
    ev_ret = {h: [] for h in horizon_order}
    ev_nbase: list[int] = []
    base_mean = {h: [] for h in horizon_order}
    base_pool = {h: [] for h in horizon_order}
    diag = {"n_coins_processed": 0, "n_signal_bars_raw": 0, "n_in_universe": 0,
            "n_dropped_no_entry": 0, "n_events_final": 0,
            "n_events_no_baseline": 0, "n_coins_with_events": 0,
            "n_pre_dedup": 0, "n_deduped": 0}
    if args.baseline_mode == "buffered":
        diag["n_events_band_truncated"] = 0     # events whose bands were shortened
    # funding runs: per-component event values, per-event baseline means and
    # pooled draws, and missing-hour counts (events and draws)
    fcol = {k: {h: [] for h in horizon_order}
            for k in ("pret", "fund", "fmiss", "fexp", "exit")}
    bmean_c = {k: {h: [] for h in horizon_order} for k in ("price", "fund")}
    bpool_c = {k: {h: [] for h in horizon_order}
               for k in ("price", "fund", "fmiss", "fexp")}

    def _nanmean_each(arrs):
        return [float(np.nanmean(a)) if len(a) and not np.all(np.isnan(a))
                else float("nan") for a in arrs]

    for i, coin in enumerate(coins):
        res = process_coin(
            coin, signal_mod, period_start=period_start,
            period_end_exclusive=period_end_exclusive,
            min_vol=args.min_24h_vol, k_baseline=args.k_baseline,
            seed=args.seed, max_entry_gap_ms=max_gap_ms, excl_ms=excl_ms,
            tf=tf, dedup_ms=dedup_ms, baseline_window_ms=baseline_window_ms,
            horizon_order=horizon_order, mfe_mae_window_ms=mfe_mae_window_ms,
            variant=args.signal_variant, direction=direction, funding=funding,
            baseline_mode=args.baseline_mode,
            defining_lookback_ms=int(round((d_hours or 0.0) * 3_600_000)),
            allow_failed_baseline=args.i_understand_buffered_failed_gate)
        if res is None:
            continue
        if "n_band_truncated" in res:
            diag["n_events_band_truncated"] += res["n_band_truncated"]
        diag["n_coins_processed"] += 1
        diag["n_signal_bars_raw"] += res["n_sig_raw"]
        diag["n_in_universe"] += res["n_in_univ"]
        diag["n_dropped_no_entry"] += res["n_dropped_no_entry"]
        diag["n_pre_dedup"] += res["n_pre_dedup"]
        diag["n_deduped"] += res["n_deduped"]
        ev = res["events"]
        if ev is None:
            continue
        m = len(ev["time_ms"])
        diag["n_events_final"] += m
        diag["n_coins_with_events"] += 1
        ev_coins.extend([coin] * m)
        ev_times.extend(ev["time_ms"].tolist())
        ev_entry_t.extend(ev["entry_time_ms"].tolist())
        ev_entry_px.extend(ev["entry_px"].tolist())
        ev_mfe.extend(ev["mfe"].tolist())
        ev_mae.extend(ev["mae"].tolist())
        ev_nbase.extend(ev["n_base"].tolist())
        diag["n_events_no_baseline"] += int((ev["n_base"] == 0).sum())
        for h in horizon_order:
            ev_ret[h].extend(ev["ret"][h].tolist())
            for arr in ev["base"][h]:
                base_pool[h].append(arr)
            base_mean[h].extend(
                float(np.nanmean(a)) if len(a) and not np.all(np.isnan(a))
                else float("nan") for a in ev["base"][h])
        comp = ev.get("components")
        if funding and comp is not None:
            for h in horizon_order:
                for k in fcol:
                    fcol[k][h].extend(comp["ev"][k][h].tolist())
                bmean_c["price"][h].extend(_nanmean_each(comp["base_price"][h]))
                bmean_c["fund"][h].extend(_nanmean_each(comp["base_fund"][h]))
                for k, key in (("price", "pret"), ("fund", "fund"),
                               ("fmiss", "fmiss"), ("fexp", "fexp")):
                    bpool_c[k][h].append(comp["draws"][key][h])
        if args.dump_baseline and ev.get("base_draws") is not None:
            bd = ev["base_draws"]
            if len(bd["time_ms"]):
                extra_cols = {}
                if funding and comp is not None:
                    dr = comp["draws"]
                    for h in horizon_order:
                        extra_cols[f"pret_{h}"] = dr["pret"][h]
                        extra_cols[f"fund_{h}"] = dr["fund"][h]
                        extra_cols[f"fmiss_{h}"] = dr["fmiss"][h]
                        extra_cols[f"exit_{h}"] = ms_to_ts(dr["exit"][h])
                if "side" in bd:     # buffered mode only: legacy dumps unchanged
                    extra_cols["side"] = bd["side"]
                bd_rows.append(pd.DataFrame({
                    "coin": coin,
                    "event_ord": bd["event_ord"],
                    "signal_time": pd.to_datetime(bd["time_ms"], unit="ms", utc=True),
                    "entry_time": pd.to_datetime(bd["entry_time_ms"], unit="ms", utc=True),
                    "entry_px": bd["entry_px"],
                    **{f"ret_{h}": bd["ret"][h] for h in horizon_order},
                    **extra_cols,
                }))
        if m:
            print(f"[{i + 1}/{len(coins)}] {coin}: events={m}", file=sys.stderr)

    period_end_for_days = (period_end_exclusive if period_end_exclusive is not None
                           else pd.Timestamp.now(tz="UTC"))
    period_days = max((period_end_for_days - period_start).total_seconds() / 86400, 1e-9)
    diag["events_per_day"] = diag["n_events_final"] / period_days

    horizons = {}
    for h_ord, h in enumerate(horizon_order):
        pooled = (np.concatenate(base_pool[h]) if base_pool[h]
                  else np.array([], dtype=float))
        horizons[h] = horizon_stats(
            np.asarray(ev_ret[h], dtype=float),
            np.asarray(base_mean[h], dtype=float), pooled,
            cost=args.round_trip_cost, iters=args.bootstrap_iters,
            seed=args.seed, h_ord=h_ord, extra_costs=args.extra_cost)

    components = coverage = None
    if funding:
        def _cat(lst, dtype=float):
            return np.concatenate(lst).astype(dtype) if lst else np.array([], dtype=dtype)
        components = {"price": {}, "funding": {}}
        coverage = {}
        for h_ord, h in enumerate(horizon_order):
            for c_ord, (name, ek, bk) in enumerate((("price", "pret", "price"),
                                                    ("funding", "fund", "fund"))):
                components[name][h] = component_stats(
                    np.asarray(fcol[ek][h], dtype=float),
                    np.asarray(bmean_c[bk][h], dtype=float), _cat(bpool_c[bk][h]),
                    iters=args.bootstrap_iters,
                    seed_key=[args.seed, 20_000 + 1_000 * c_ord + h_ord])
            ev_valid = ~np.isnan(np.asarray(fcol["fund"][h], dtype=float))
            b_fund = _cat(bpool_c["fund"][h])
            coverage[h] = {
                "events": coverage_stats(np.asarray(fcol["fmiss"][h], dtype=np.int64),
                                         np.asarray(fcol["fexp"][h], dtype=np.int64),
                                         ev_valid),
                "baseline": coverage_stats(_cat(bpool_c["fmiss"][h], np.int64),
                                           _cat(bpool_c["fexp"][h], np.int64),
                                           ~np.isnan(b_fund))}

    excursions = None
    if mfe_mae_window_ms > 0:
        def _pctiles(a):
            a = np.asarray(a, dtype=float)
            a = a[~np.isnan(a)]
            if not len(a):
                return None
            p = np.percentile(a, [25, 50, 75, 90])
            return {"n": int(len(a)), "mean": float(a.mean()),
                    "p25": float(p[0]), "p50": float(p[1]),
                    "p75": float(p[2]), "p90": float(p[3])}
        excursions = {"window_hours": args.mfe_mae_hours,
                      "mfe": _pctiles(ev_mfe), "mae": _pctiles(ev_mae)}

    counts = pd.Series(ev_coins).value_counts() if ev_coins else pd.Series(dtype=int)
    top5 = counts.head(5)
    concentration = {
        "top5_share": float(top5.sum() / counts.sum()) if len(counts) else float("nan"),
        "top_coins": [[c, int(n)] for c, n in top5.items()],
        "n_coins_with_events": int(len(counts)),
    }

    run_ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    meta = {
        "signal": signal_name,
        "params": params,
        "args": {k: v for k, v in vars(args).items()},
        "git_commit": git_commit_hash(),
        "period_label": period_label,
        "period_start": str(period_start),
        "period_end_exclusive": str(period_end_exclusive),
        "run_timestamp": run_ts,
        "horizons": horizon_order,
        "timeframe": tf,
        "entry_gap_min": entry_gap_min,
        "dedup_hours": args.dedup_hours,
        "baseline_window_days": baseline_window_days,
        "engine": "backtest.event_study",
        "direction": direction,
        "funding_accrual": funding,
        "baseline_mode": args.baseline_mode,
    }
    if args.baseline_mode == "buffered":
        meta["baseline_buffered"] = {
            "defining_lookback_hours": d_hours,
            "d_source": ("override (null control)" if args.defining_lookback_hours is not None
                         else "signal module"),
            "h_max_hours": h_max_hours,
            "buffer_hours": d_hours + h_max_hours,
            "band_hours": baseline_window_days * 24.0,
            "draws_per_side": args.k_baseline // 2,
            "rule": "amendment 10c: draws with |s - t| <= D + H excluded on both sides; "
                    "k = min(K/2, n_before, n_after) from each mirror band "
                    "[t-B-L', t-B) and (t+B, t+B+L']; draw windows inside the data",
        }
    if funding:
        meta["funding_convention"] = (
            "positive rate = longs pay shorts (Hyperliquid docs, verified "
            "2026-11-09); long accrues -rate, short +rate per settlement H with "
            "entry < H <= exit, each hour at its own recorded rate; missing "
            "hour = 0 accrual, counted; fraction of entry notional")
    summary = build_summary(meta, diag, horizons, concentration, excursions,
                            components, coverage)

    # Full-period runs keep the plain {run_timestamp} dir; sub-period runs are
    # tagged so the six-run grid stays readable on disk.
    tag = "".join(f"_{t}" for t in (args.signal_variant, args.sub_period) if t)
    if args.baseline_mode == "buffered":
        tag += f"_bufD{d_hours:g}h"
    if args.out_tag:
        tag += f"_{args.out_tag}"
    outdir = OUTPUT_ROOT / signal_name / (run_ts + tag)
    outdir.mkdir(parents=True, exist_ok=True)
    results = {"meta": meta, "diag": diag, "horizons": horizons,
               "concentration": concentration, "excursions": excursions,
               "per_coin_event_counts": {c: int(n) for c, n in counts.items()}}
    if funding:
        results["components"] = components
        results["funding_coverage"] = coverage
    (outdir / "results.json").write_text(
        json.dumps(jsonable(results), indent=2), encoding="utf-8")
    (outdir / "summary.txt").write_text(summary + "\n", encoding="utf-8")
    if ev_coins:
        extra_cols = {}
        if funding:     # funding runs only: earlier runs' CSVs stay byte-identical
            for h in horizon_order:
                extra_cols[f"pret_{h}"] = fcol["pret"][h]
                extra_cols[f"fund_{h}"] = fcol["fund"][h]
                extra_cols[f"fmiss_{h}"] = fcol["fmiss"][h]
                extra_cols[f"exit_{h}"] = ms_to_ts(np.asarray(fcol["exit"][h], dtype=np.int64))
            if mfe_mae_window_ms > 0:
                extra_cols["mfe"] = ev_mfe
                extra_cols["mae"] = ev_mae
        events_df = pd.DataFrame({
            "coin": ev_coins,
            "signal_time": pd.to_datetime(ev_times, unit="ms", utc=True),
            "entry_time": pd.to_datetime(ev_entry_t, unit="ms", utc=True),
            "entry_px": ev_entry_px,
            **{f"ret_{h}": ev_ret[h] for h in horizon_order},
            "n_baseline": ev_nbase,
            **extra_cols,
        })
        events_df.to_csv(outdir / "events.csv", index=False)
    if args.dump_baseline and bd_rows:
        pd.concat(bd_rows, ignore_index=True).to_csv(
            outdir / "baseline_draws.csv", index=False)

    print(summary)
    print(f"\noutput: {outdir}", file=sys.stderr)
    return results


if __name__ == "__main__":
    main()
