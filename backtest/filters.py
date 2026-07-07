"""STAGE 2 — pre-registered entry-filter hypotheses (H1-H4).

Each filter is a predicate over context available at signal time:
    (signal_time_ms, asset, <context>) -> bool      True = ALLOW the entry.
They veto signals that already PASSED the entry gate (wired via
SpotReplay(entry_filter=...)); they never touch the gate itself.

FAIL-OPEN CONTRACT: whenever the required context is missing — no snapshot
within 10 minutes, empty ctx store, missing regime field, insufficient candle
history — the filter ALLOWS the entry. Missing data must not silently block
all trading (live parity: the bot trades when a lookup fails, it does not
halt).

Hypotheses (LOCKED — pre-registered in the stage-2 protocol):
  H1 regime_breadth_filter : reject when pct_assets_down > threshold_pct
  H2 btc_trend_filter      : reject when btc_chg_24h_pct < min_btc_chg_pct
  H3 htf_trend_filter      : reject when 1h-equivalent EMA(fast) < EMA(slow).
                             NOTE: skipped from the 26 Jun - 6 Jul experiment —
                             candles start 26 Jun 00:00Z, so only 12 of the
                             required >=60 one-hour bars exist before the first
                             TRAIN signal. Implemented + unit-tested for future
                             windows with >=5 days of pre-window candle history.
  H4 combined_filter       : H1 AND H2 (both must allow)
"""
from __future__ import annotations

from bisect import bisect_right
from typing import Optional

import numpy as np
import pandas as pd

HOUR_MS = 3_600_000
SNAPSHOT_MAX_AGE_MS = 600_000   # same staleness rule as the replay's ctx lookup


class CtxStore:
    """Regime snapshots queryable by timestamp: nearest snapshot at or before
    ts, rejected if older than SNAPSHOT_MAX_AGE_MS (ctx-gap semantics matching
    SpotReplay._latest_snapshot). Build from
    data.load_ctx_snapshots(include_regime=True)."""

    def __init__(self, snapshots: list[dict]):
        self._snaps = sorted(snapshots, key=lambda s: s["ts"])
        self._ts = [s["ts"] for s in self._snaps]

    def __len__(self) -> int:
        return len(self._snaps)

    def regime_at(self, ts_ms: int) -> Optional[dict]:
        i = bisect_right(self._ts, ts_ms) - 1
        if i < 0:
            return None
        snap = self._snaps[i]
        if ts_ms - snap["ts"] > SNAPSHOT_MAX_AGE_MS:
            return None
        regime = snap.get("regime")
        return regime if regime else None


def _regime_value(ctx_store: Optional[CtxStore], ts_ms: int, key: str):
    """Regime field at ts, or None on any missing layer (fail-open trigger)."""
    if ctx_store is None or len(ctx_store) == 0:
        return None
    regime = ctx_store.regime_at(ts_ms)
    if not regime:
        return None
    value = regime.get(key)
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------------ H1

def regime_breadth_filter(
    signal_time_ms: int, asset: str, ctx_store: Optional[CtxStore],
    threshold_pct: float,
) -> bool:
    """H1: block entries in broad-selloff regimes — reject when the share of
    assets down on 24h exceeds threshold_pct. Fail-open on missing data."""
    v = _regime_value(ctx_store, signal_time_ms, "pct_assets_down")
    if v is None:
        return True
    return not (v > threshold_pct)


# ------------------------------------------------------------------------ H2

def btc_trend_filter(
    signal_time_ms: int, asset: str, ctx_store: Optional[CtxStore],
    min_btc_chg_pct: float,
) -> bool:
    """H2: block entries when BTC's 24h change is below min_btc_chg_pct
    (market leader in a slide). Fail-open on missing data."""
    v = _regime_value(ctx_store, signal_time_ms, "btc_chg_24h_pct")
    if v is None:
        return True
    return not (v < min_btc_chg_pct)


# ------------------------------------------------------------------------ H3

def htf_trend_filter(
    signal_time_ms: int, asset: str, candles: dict[str, pd.DataFrame],
    ema_fast: int = 10, ema_slow: int = 60,
) -> bool:
    """H3: reject when the 1h-equivalent trend is down (EMA fast < EMA slow on
    1h closes built from 5m candles: last 5m close of each COMPLETE hour
    strictly before the signal's hour). Fail-open when fewer than ema_slow 1h
    bars exist — which is why this hypothesis is skipped for the 26 Jun window
    (see module docstring)."""
    df = candles.get(asset)
    if df is None or len(df) == 0:
        return True
    cutoff = (signal_time_ms // HOUR_MS) * HOUR_MS   # start of signal's hour
    idx = df.index.values
    hi = int(np.searchsorted(idx, cutoff, side="left"))
    if hi == 0:
        return True
    hours = idx[:hi] // HOUR_MS
    closes = pd.Series(df["close"].values[:hi])
    hourly = closes.groupby(hours).last()
    if len(hourly) < ema_slow:
        return True   # insufficient 1h history -> fail-open
    fast = hourly.ewm(span=ema_fast, adjust=False).mean().iloc[-1]
    slow = hourly.ewm(span=ema_slow, adjust=False).mean().iloc[-1]
    return not (fast < slow)


# ------------------------------------------------------------------------ H4

def combined_filter(
    signal_time_ms: int, asset: str, ctx_store: Optional[CtxStore],
    threshold_pct: float, min_btc_chg_pct: float,
) -> bool:
    """H4: H1 AND H2 — both regime filters must allow."""
    return (
        regime_breadth_filter(signal_time_ms, asset, ctx_store, threshold_pct)
        and btc_trend_filter(signal_time_ms, asset, ctx_store, min_btc_chg_pct)
    )


def bind(filter_fn, **kwargs):
    """Adapt a filter to the SpotReplay entry_filter hook signature
    (now_ms, asset) -> bool by binding its context/params."""
    def entry_filter(now_ms: int, asset: str) -> bool:
        return filter_fn(now_ms, asset, **kwargs)
    return entry_filter
