"""
Regression — spot_strategy.evaluate_entry() extraction (backtest STAGE 1).

scan()'s Stage-2 entry gate (indicator computation + the six ANDed conditions
+ the snapshot values) was extracted VERBATIM into the pure module-level
function spot_strategy.evaluate_entry(df) so the offline backtest harness can
call the exact production gate. This file proves the refactor changed nothing:

  REFERENCE_GATE below is a line-for-line copy of the PRE-refactor inline
  pipeline (spot_strategy.py scan(), as of commit 67fbf3a): compute_stoch_rsi
  -> alias stoch_k/d -> compute_macd -> compute_ema -> compute_drop_pct ->
  the six conditions -> snapshot values. Every fixture (seeded random walks +
  engineered pass/fail setups) must produce IDENTICAL verdicts, per-condition
  booleans, and snapshot values from both implementations.

Closed-candle contract: latest CLOSED candle is iloc[-2]; iloc[-1] is the
in-progress candle and is excluded from every window.
"""
import math

import numpy as np
import pandas as pd
import pytest

from config import SPOT
from strategy.indicators import (
    compute_stoch_rsi, compute_macd, compute_ema,
    compute_drop_pct, is_green_candle,
    is_macd_turning_from_negative, has_concentrated_volume_burst,
)
from strategy.spot_strategy import evaluate_entry, MIN_BARS_NEEDED

pytestmark = [pytest.mark.regression]


# ---------------------------------------------------------------------------
# REFERENCE: verbatim pre-refactor inline gate (spot_strategy.scan(), 67fbf3a).
# Do NOT "improve" this — it is the frozen baseline the refactor is compared
# against.
# ---------------------------------------------------------------------------

def reference_gate(df: pd.DataFrame):
    df = df.copy()  # the original mutated its (cached) df; isolate the fixture
    df = compute_stoch_rsi(
        df,
        length=SPOT["stoch_rsi_length"],
        k_smooth=SPOT["stoch_rsi_k_smooth"],
        d_smooth=SPOT["stoch_rsi_d_smooth"],
        oversold=SPOT["stoch_rsi_oversold"],
    )
    df["stoch_k"] = df["stoch_rsi_k"]
    df["stoch_d"] = df["stoch_rsi_d"]
    df = compute_macd(
        df,
        fast=SPOT["macd_fast"],
        slow=SPOT["macd_slow"],
        signal=SPOT["macd_signal"],
    )
    df = compute_ema(
        df,
        fast=SPOT["ema_fast_period"],
        slow=SPOT["ema_slow_period"],
    )

    drop_pct = compute_drop_pct(df, lookback=SPOT["drop_lookback_candles"])
    close_last = float(df["close"].iloc[-2])
    ema_fast_last = float(df["ema_fast"].iloc[-2])
    ema_slow_last = float(df["ema_slow"].iloc[-2])
    cond_below_ema = close_last < ema_slow_last
    cond_ema_cross = ema_fast_last < ema_slow_last
    cond_green = is_green_candle(df)
    lb = SPOT["stoch_cross_lookback"]
    gc_window = df["stoch_golden_cross"].values[-(lb + 1):-1]
    cond_stoch = bool(gc_window.any())
    cond_macd = is_macd_turning_from_negative(df)
    cond_vol = has_concentrated_volume_burst(
        df,
        lookback=SPOT["volume_lookback_candles"],
        multiplier=SPOT["volume_burst_multiplier"],
        min_bars=SPOT["volume_burst_min_bars"],
        max_bars=SPOT["volume_burst_max_bars"],
    )

    conds = {
        "below_ema60": cond_below_ema,
        "ema_fast_below_slow": cond_ema_cross,
        "green": cond_green,
        "stoch_xover": cond_stoch,
        "macd_turn": cond_macd,
        "vol_burst": cond_vol,
    }
    passed = all(conds.values())

    latest = df.iloc[-2]
    avg_prev = df["volume"].iloc[-5:-2].mean()
    vol_ratio = float(latest["volume"] / avg_prev) if avg_prev > 0 else 0.0
    snapshot = {
        "close": close_last,
        "ema_fast": ema_fast_last,
        "ema_slow": ema_slow_last,
        "stoch_k": float(latest["stoch_rsi_k"]),
        "stoch_d": float(latest["stoch_rsi_d"]),
        "macd_hist": float(latest["macd_hist"]),
        "drop_pct": drop_pct,
        "vol_ratio": vol_ratio,
        "ts_ms": int(latest.name),
    }
    return passed, conds, snapshot


# ---------------------------------------------------------------------------
# Fixtures — raw OHLCV frames shaped like _fetch_5m_candles() output.
# ---------------------------------------------------------------------------

BAR_MS = 300_000
T0 = 1_782_432_000_000  # 2026-06-26 00:00 UTC, matches real candle data


def _mk_df(close, volume, open_=None, high=None, low=None) -> pd.DataFrame:
    n = len(close)
    close = np.asarray(close, dtype=float)
    if open_ is None:
        open_ = np.concatenate([[close[0]], close[:-1]])
    open_ = np.asarray(open_, dtype=float)
    if high is None:
        high = np.maximum(open_, close) * 1.001
    if low is None:
        low = np.minimum(open_, close) * 0.999
    df = pd.DataFrame({
        "time": T0 + BAR_MS * np.arange(n),
        "open": open_, "high": high, "low": low,
        "close": close, "volume": np.asarray(volume, dtype=float),
    })
    return df.set_index("time")


def _random_walk_df(seed: int, n: int = 241) -> pd.DataFrame:
    rng = np.random.RandomState(seed)
    steps = rng.normal(0, 0.004, n)
    close = 100.0 * np.exp(np.cumsum(steps))
    volume = rng.lognormal(mean=6.5, sigma=0.6, size=n)
    # occasional bursts so vol_burst is exercised both ways
    for j in rng.choice(n, size=rng.randint(0, 6), replace=False):
        volume[j] *= rng.uniform(2, 8)
    return _mk_df(close, volume)


def _engineered_pass_df(n: int = 241) -> pd.DataFrame:
    """Accelerating noisy downtrend + tiny green bounce — satisfies all six
    conditions on iloc[-2] (verified against the frozen reference gate).

    The acceleration (quadratic decline) keeps macd_hist clearly negative at
    the end; the sin wiggle keeps RSI/Stoch-RSI defined (a straight line makes
    StochRSI 0/0 -> NaN); the final +0.1 bounce is the green candle that pops
    Stoch-RSI K above D from the oversold floor and shrinks |macd_hist|."""
    n_decline = n - 2
    x = np.linspace(0, 1, n_decline)
    base = 110.0 - 15.0 * x ** 2
    wig = 0.05 * np.sin(np.arange(n_decline) * 0.7)
    close = list(base + wig)
    last = close[-1]
    close += [last + 0.1,    # iloc[-2]: green (close > open=prev close)
              last + 0.1]    # iloc[-1]: in-progress, excluded
    volume = np.full(n, 1000.0)
    volume[-30] = 5000.0     # concentrated burst inside the 72-bar window
    volume[-40] = 4000.0
    return _mk_df(np.array(close), volume)


ENGINEERED = {
    "flat": lambda: _mk_df(np.full(241, 100.0), np.full(241, 1000.0)),
    "pass_setup": _engineered_pass_df,
    "uptrend": lambda: _mk_df(np.linspace(90, 110, 241), np.full(241, 1000.0)),
    "crash": lambda: _mk_df(np.linspace(120, 80, 241),
                            np.r_[np.full(200, 1000.0), np.full(41, 3000.0)]),
}


def _assert_same(df: pd.DataFrame, label: str):
    ref_passed, ref_conds, ref_snap = reference_gate(df)
    new_passed, details = evaluate_entry(df)
    assert new_passed == ref_passed, f"{label}: verdict diverged"
    assert details["conds"] == ref_conds, f"{label}: per-condition booleans diverged"
    for key, ref_val in ref_snap.items():
        new_val = details[key]
        if isinstance(ref_val, float) and math.isnan(ref_val):
            assert math.isnan(new_val), f"{label}: {key} NaN-ness diverged"
        else:
            assert new_val == pytest.approx(ref_val, rel=0, abs=0), (
                f"{label}: snapshot value {key} diverged ({new_val} != {ref_val})"
            )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("seed", range(30))
def test_random_walks_identical(seed):
    _assert_same(_random_walk_df(seed), f"seed={seed}")


@pytest.mark.parametrize("name", sorted(ENGINEERED))
def test_engineered_cases_identical(name):
    _assert_same(ENGINEERED[name](), name)


def test_engineered_pass_setup_actually_passes():
    """Guard against a vacuous suite: at least one fixture must PASS the gate
    in BOTH implementations (agreement on all-False-conds only would be weak)."""
    df = _engineered_pass_df()
    ref_passed, ref_conds, _ = reference_gate(df)
    new_passed, details = evaluate_entry(df)
    assert ref_passed is True, f"reference gate rejected the pass fixture: {ref_conds}"
    assert new_passed is True, f"extracted gate rejected the pass fixture: {details['conds']}"


def test_condition_level_coverage():
    """Across the fixture set, every condition must be observed both True and
    False somewhere — proves the equality assertions exercise each branch."""
    seen_true, seen_false = set(), set()
    frames = [_random_walk_df(s) for s in range(30)]
    frames += [build() for build in ENGINEERED.values()]
    for df in frames:
        _, conds, _ = reference_gate(df)
        for name, val in conds.items():
            (seen_true if val else seen_false).add(name)
    all_conds = {"below_ema60", "ema_fast_below_slow", "green",
                 "stoch_xover", "macd_turn", "vol_burst"}
    assert seen_true == all_conds, f"never True: {all_conds - seen_true}"
    assert seen_false == all_conds, f"never False: {all_conds - seen_false}"


def test_evaluate_entry_does_not_mutate_input():
    df = _random_walk_df(7)
    before = df.copy(deep=True)
    evaluate_entry(df)
    pd.testing.assert_frame_equal(df, before)


def test_insufficient_data_guard():
    """Below MIN_BARS_NEEDED the gate must fail closed (scan() checks length
    first, so this branch only serves offline callers)."""
    df = _random_walk_df(3).iloc[: MIN_BARS_NEEDED - 1]
    passed, details = evaluate_entry(df)
    assert passed is False
    assert details.get("insufficient_data") is True
    assert not any(details["conds"].values())
