"""extreme_dip_liq — experiment 5's dip, partitioned by liquidation pressure.

Experiment 6 of the multiplicity budget. Registered in
docs/backtest_preregistration.md amendment 3b AND recorded here BEFORE the run.

PRE-REGISTERED THRESHOLDS (verbatim, recorded before any result was seen):
    POWER GATE: post-dedup n_A >= 200 on full train, else UNDERPOWERED (one
    re-registration allowed lowering the liq threshold to 0.0005, nothing else
    changed).
    PASS = A-minus-B > 0 with CI95 excluding 0 at 1h or 6h, AND A's own raw
    diff vs baseline > 0 with CI95 excluding 0 at that horizon, AND A net at
    c2 (0.15%) > 0, AND same-sign A-minus-B in both train halves.
    MECHANISM-FALSIFIED = A-minus-B CI95 excludes 0 on the NEGATIVE side, or
    both A and B negative vs baseline: logged as the liquidation-bounce
    mechanism failing in this market.
    FAIL = anything else. No re-tuning after results.

THIS IS A SEPARATION TEST, NOT A NEW TRIGGER. The dip condition is experiment
5's, copied verbatim below — same windows, same threshold, PARAMS copied not
re-tuned. The only new thing is the partition variable. Populations A and B are
drawn from an IDENTICAL candidate pool and differ solely in liq_cond, which is
what makes A-minus-B interpretable as the effect of liquidation pressure rather
than of some other difference between the samples.

    dip[t]      = z[t] <= -3.0                        (identical to exp 5)
    liq_cond[t] = trailing-15m long_liq_notional >= 0.001 * rolling 24h quote volume
    variant "A" = dip AND liq_cond        (dip came with a forced-selling cascade)
    variant "B" = dip AND NOT liq_cond    (ordinary dip)

ZERO-FILL SEMANTICS: a 5m bar absent from the liq_5m series means the coin had
NO liquidations in that window — a real observation, not missing data. The join
goes through aggregate_liquidations.join_liq_onto(), which fills absent bars
with 0. Filling with NaN would make the trailing-15m sum NaN and silently push
those bars into population B regardless of their true state, quietly biasing
the partition. This is the single easiest way to get this experiment wrong.

COVERAGE GATE: both populations are restricted to timestamps where liquidation
data exists at all (the downloaded span). A coin with no liq file was never
liquidated in the span — that is genuine zero coverage of liquidations but
still valid candle coverage, so its dips are eligible and land in B. A bar
outside the downloaded date span is eligible for NEITHER population, so A and B
always share one candidate pool.

HOLDOUT: liquidation data was downloaded for 2025-07-28..2026-03-31 only (the
holdout seal covers auxiliary datasets, amendment 3a). The coverage gate
therefore also makes a holdout run structurally impossible until that data is
deliberately fetched.

CAUSALITY: z[t] uses closed 5m bars up to t; the trailing-15m liquidation sum
covers bars whose 5m windows CLOSE at or before t's close (see the shift in
_liq_pressure); rolling 24h quote volume is trailing. Entry is the next bar's
open. Nothing is read that is not known at t's close.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backtest.aggregate_liquidations import (  # noqa: E402
    LIQ_DIR, join_liq_onto)

SIGNAL_NAME = "extreme_dip_liq"
# Defining lookback D (amendment 10d): the 30-day z-score window of 1h returns.
DEFINING_LOOKBACK_HOURS = 30 * 24 + 1       # 721h
TIMEFRAME = "5m"
NEEDS_COIN = True
NEEDS_VARIANT = True

BAR_MS = 300_000

PARAMS = {
    # --- copied verbatim from extreme_dip_5m (experiment 5). NOT re-tuned. ---
    "ret_window_hours": 1,
    "z_threshold": -3.0,
    "vol_window_days": 30,
    "min_history_days": 10,
    # --- new for this experiment ---
    "liq_window_min": 15,
    "liq_threshold_frac": 0.001,   # of rolling 24h quote volume
}

_END_EXCLUSIVE = None
_COIN_MAP: dict = {}


def setup(*, load_tf, period_start, period_end_exclusive) -> None:
    """Capture the run's period bound so the liquidation series is truncated
    exactly like every per-coin candle frame."""
    global _END_EXCLUSIVE, _COIN_MAP
    _END_EXCLUSIVE = period_end_exclusive
    import json
    mpath = Path(__file__).resolve().parents[1] / "data_local" / "manifest.json"
    if mpath.exists():
        _COIN_MAP = json.loads(mpath.read_text(encoding="utf-8")).get(
            "coin_filename_map", {})


def _load_liq(coin: str):
    fname = _COIN_MAP.get(coin)
    if not fname:
        return None
    path = LIQ_DIR / fname
    if not path.exists():
        return None
    df = pd.read_parquet(path)
    if _END_EXCLUSIVE is not None:
        df = df[df["timestamp"] < _END_EXCLUSIVE]
    return df


def _liq_pressure(df_5m: pd.DataFrame, coin: str) -> pd.Series:
    """Trailing-15m long-liquidation notional, known at each bar's CLOSE.

    join_liq_onto fills absent bars with 0 (see module docstring). The rolling
    sum is taken over the liquidation of bar t and the two before it — all of
    which have closed by t's close, so no forward information is used.
    """
    liq = _load_liq(coin)
    joined = join_liq_onto(df_5m.index, liq, cols=["long_liq_notional"])
    # TIME-based window, not a 3-bar count: thin coins have candle gaps, and a
    # row-based window would silently reach further back than 15 minutes there.
    return (joined["long_liq_notional"]
            .rolling(f"{PARAMS['liq_window_min']}min").sum())


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None, *, coin: str, variant: str) -> pd.Series:
    p = PARAMS
    if variant not in ("A", "B"):
        raise ValueError(f"{SIGNAL_NAME}: --signal-variant must be A or B, "
                         f"got {variant!r}")
    false_series = pd.Series(False, index=df_5m.index, dtype=bool)
    if not len(df_5m):
        return false_series

    times = df_5m.index.as_unit("ms").asi8
    close = df_5m["close"].to_numpy(dtype=float)

    # ---- dip condition: identical to experiment 5 ----
    back = times - p["ret_window_hours"] * 3_600_000
    pos = np.searchsorted(times, back, side="right") - 1
    ok = pos >= 0
    prev = np.where(ok, close[np.clip(pos, 0, len(close) - 1)], np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        r1h = np.log(close / prev)
    r1h = np.where(ok & (close > 0) & (prev > 0), r1h, np.nan)

    r = pd.Series(r1h, index=df_5m.index)
    win = f"{p['vol_window_days']}D"
    z = (r - r.rolling(win).mean()) / r.rolling(win).std().pipe(
        lambda s: s.where(s > 0))

    valid = ~np.isnan(r1h)
    if not valid.any():
        return false_series
    hist_ok = (times - times[valid][0]) >= p["min_history_days"] * 86_400_000
    dip = (z <= p["z_threshold"]) & pd.Series(hist_ok, index=df_5m.index)

    # ---- partition variable ----
    liq15 = _liq_pressure(df_5m, coin)
    vol24 = df_5m["volume_quote"].rolling("24h").sum()
    liq_cond = liq15 >= p["liq_threshold_frac"] * vol24

    # ---- coverage gate: identical candidate pool for A and B ----
    cov = _coverage_mask(df_5m.index)

    out = dip & cov & (liq_cond if variant == "A" else ~liq_cond)
    return out.fillna(False).astype(bool)


def _coverage_mask(index) -> pd.Series:
    """True where liquidation data was downloaded (whole-day partitions).

    Uses the manifest's aggregated date list, so a bar is eligible only when
    that UTC day's liquidation file was actually processed — a coin having no
    liquidations is coverage, a missing DAY is not.
    """
    import json
    mpath = Path(__file__).resolve().parents[1] / "data_local" / "manifest.json"
    days = set()
    if mpath.exists():
        days = set(json.loads(mpath.read_text(encoding="utf-8"))
                   .get("liq_aggregation", {}).get("dates_done", []))
    if not days:
        return pd.Series(False, index=index, dtype=bool)
    day_str = index.strftime("%Y-%m-%d")
    return pd.Series(np.isin(day_str, list(days)), index=index)
