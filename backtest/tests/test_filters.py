"""Unit tests — STAGE 2 filter predicates (backtest/filters.py).

Core contract under test: correct reject/allow decisions AND fail-open on any
missing context (empty store, stale snapshot, absent regime field, short
candle history) — missing data must never silently block all entries.
"""
import numpy as np
import pandas as pd
import pytest

from backtest.filters import (
    HOUR_MS, SNAPSHOT_MAX_AGE_MS, CtxStore, bind, btc_trend_filter,
    combined_filter, htf_trend_filter, regime_breadth_filter,
)

pytestmark = [pytest.mark.unit]

T0 = 1_782_432_000_000   # 2026-06-26 00:00:00 UTC


def make_store(regimes: dict[int, dict]) -> CtxStore:
    """{ts_ms: regime_dict} -> CtxStore (assets block irrelevant to filters)."""
    return CtxStore([{"ts": ts, "assets": {}, "regime": r}
                     for ts, r in regimes.items()])


# ------------------------------------------------------------------- CtxStore

def test_ctx_store_nearest_at_or_before():
    store = make_store({T0: {"pct_assets_down": 10.0},
                        T0 + 300_000: {"pct_assets_down": 90.0}})
    assert store.regime_at(T0 + 200_000)["pct_assets_down"] == 10.0
    assert store.regime_at(T0 + 300_000)["pct_assets_down"] == 90.0
    assert store.regime_at(T0 - 1) is None                    # nothing before

def test_ctx_store_stale_snapshot_is_none():
    store = make_store({T0: {"pct_assets_down": 90.0}})
    assert store.regime_at(T0 + SNAPSHOT_MAX_AGE_MS) is not None
    assert store.regime_at(T0 + SNAPSHOT_MAX_AGE_MS + 1) is None


# ------------------------------------------------------------------------- H1

def test_h1_rejects_above_threshold_allows_below():
    t = T0 + 60_000
    store = make_store({T0: {"pct_assets_down": 72.5}})
    assert regime_breadth_filter(t, "SOL", store, threshold_pct=70) is False
    assert regime_breadth_filter(t, "SOL", store, threshold_pct=80) is True
    assert regime_breadth_filter(t, "SOL", store, threshold_pct=72.5) is True  # > only

def test_h1_fail_open_paths():
    t = T0 + 60_000
    assert regime_breadth_filter(t, "SOL", None, threshold_pct=40) is True
    assert regime_breadth_filter(t, "SOL", make_store({}), threshold_pct=40) is True
    stale = make_store({T0 - 2 * SNAPSHOT_MAX_AGE_MS: {"pct_assets_down": 99.0}})
    assert regime_breadth_filter(t, "SOL", stale, threshold_pct=40) is True
    missing_key = make_store({T0: {"btc_chg_24h_pct": -5.0}})
    assert regime_breadth_filter(t, "SOL", missing_key, threshold_pct=40) is True


# ------------------------------------------------------------------------- H2

def test_h2_rejects_below_min_allows_above():
    t = T0 + 60_000
    store = make_store({T0: {"btc_chg_24h_pct": -2.5}})
    assert btc_trend_filter(t, "SOL", store, min_btc_chg_pct=-2.0) is False
    assert btc_trend_filter(t, "SOL", store, min_btc_chg_pct=-3.0) is True
    assert btc_trend_filter(t, "SOL", store, min_btc_chg_pct=-2.5) is True  # < only

def test_h2_fail_open_paths():
    t = T0 + 60_000
    assert btc_trend_filter(t, "SOL", None, min_btc_chg_pct=0.0) is True
    assert btc_trend_filter(t, "SOL", make_store({}), min_btc_chg_pct=0.0) is True
    missing_key = make_store({T0: {"pct_assets_down": 50.0}})
    assert btc_trend_filter(t, "SOL", missing_key, min_btc_chg_pct=0.0) is True


# ------------------------------------------------------------------------- H3

def _candles_1h_trend(n_hours: int, slope: float) -> dict[str, pd.DataFrame]:
    n = n_hours * 12
    t = T0 + 300_000 * np.arange(n)
    close = 100.0 + slope * np.arange(n) / 12.0
    df = pd.DataFrame({"open": close, "high": close, "low": close,
                       "close": close, "volume": 1000.0},
                      index=pd.Index(t, name="time"))
    return {"SOL": df}

def test_h3_rejects_1h_downtrend_allows_uptrend():
    signal_t = T0 + 65 * HOUR_MS + 900_000    # mid-hour after 65h of history
    down = _candles_1h_trend(66, slope=-0.5)
    up = _candles_1h_trend(66, slope=+0.5)
    assert htf_trend_filter(signal_t, "SOL", down) is False
    assert htf_trend_filter(signal_t, "SOL", up) is True

def test_h3_fail_open_insufficient_history():
    signal_t = T0 + 30 * HOUR_MS              # only 30 of >=60 1h bars exist
    down = _candles_1h_trend(30, slope=-0.5)
    assert htf_trend_filter(signal_t, "SOL", down) is True

def test_h3_fail_open_unknown_asset_or_empty():
    signal_t = T0 + 65 * HOUR_MS
    assert htf_trend_filter(signal_t, "XYZ", _candles_1h_trend(66, -0.5)) is True
    assert htf_trend_filter(signal_t, "SOL", {}) is True

def test_h3_uses_only_complete_hours_before_signal():
    """A violent up-move INSIDE the signal's own (incomplete) hour must not
    flip the 1h trend read: only closed hours count."""
    candles = _candles_1h_trend(66, slope=-0.5)
    df = candles["SOL"]
    signal_t = int(df.index[-1]) + 300_000    # right after the last 5m bar
    last_hour_start = (signal_t // HOUR_MS) * HOUR_MS
    in_hour = df.index >= last_hour_start
    df.loc[in_hour, "close"] = 1e6            # absurd spike in current hour
    assert htf_trend_filter(signal_t, "SOL", candles) is False  # still rejects


# ------------------------------------------------------------------------- H4

def test_h4_requires_both_to_allow():
    t = T0 + 60_000
    good = make_store({T0: {"pct_assets_down": 30.0, "btc_chg_24h_pct": 1.0}})
    bad_breadth = make_store({T0: {"pct_assets_down": 95.0, "btc_chg_24h_pct": 1.0}})
    bad_btc = make_store({T0: {"pct_assets_down": 30.0, "btc_chg_24h_pct": -5.0}})
    kw = {"threshold_pct": 50, "min_btc_chg_pct": -2.0}
    assert combined_filter(t, "SOL", good, **kw) is True
    assert combined_filter(t, "SOL", bad_breadth, **kw) is False
    assert combined_filter(t, "SOL", bad_btc, **kw) is False

def test_h4_fail_open_when_no_ctx():
    assert combined_filter(T0, "SOL", None, threshold_pct=50,
                           min_btc_chg_pct=-2.0) is True
    assert combined_filter(T0, "SOL", make_store({}), threshold_pct=50,
                           min_btc_chg_pct=-2.0) is True


# ----------------------------------------------------------------------- bind

def test_bind_adapts_to_replay_hook_signature():
    store = make_store({T0: {"pct_assets_down": 72.5}})
    hook = bind(regime_breadth_filter, ctx_store=store, threshold_pct=70)
    assert hook(T0 + 60_000, "SOL") is False
    assert hook(T0 - 1, "SOL") is True        # before first snapshot: fail-open
