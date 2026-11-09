"""null_random_15m — engine null control for the 15m mode (amendment 8a).

NOT a hypothesis; consumes no multiplicity budget. Required by amendment 1b:
the 15m timeframe mode is new shared engine code, so a random 15m-native
signal must read ~zero (hour-clustered CI95 straddling 0 at 1h and 6h) under
experiment 9's exact flags (--dedup-hours 6) before ema_cross_15m is scored.

Fires at uniformly random CLOSED 15m bars and so contains no information. It
exercises exactly the machinery experiment 9 depends on: 15m-native indexing,
the 5m->15m point-in-time universe mapping, next-15m-bar entry within 45m,
1h/6h forward lookups, the 6h de-overlap and the +/-3d baseline window.

fire_probability = 0.04 was fixed a priori in amendment 8a, before any
computation (a typical EMA(5/20) cross rate on 15m bars); with the 6h
de-overlap the post-dedup count is dominated by the dedup window anyway.

Determinism: the per-coin RNG is keyed by (SEED, coin).
"""
from __future__ import annotations

import zlib

import numpy as np
import pandas as pd

SIGNAL_NAME = "null_random_15m"
# Defining lookback D (amendment 10d): a random signal reads no price history.
DEFINING_LOOKBACK_HOURS = 0
TIMEFRAME = "15m"
NEEDS_COIN = True

SEED = 20260728

PARAMS = {"fire_probability": 0.04, "seed": SEED}


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None, *, coin: str,
            df_15m: pd.DataFrame | None = None) -> pd.Series:
    if df_15m is None or not len(df_15m):
        idx = df_15m.index if df_15m is not None else pd.DatetimeIndex([], tz="UTC")
        return pd.Series(False, index=idx, dtype=bool)
    rng = np.random.default_rng([SEED, zlib.crc32(coin.encode("utf-8"))])
    fire = rng.random(len(df_15m)) < PARAMS["fire_probability"]
    return pd.Series(fire, index=df_15m.index, dtype=bool)
