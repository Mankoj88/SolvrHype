"""null_random_1h_long — engine null control for the 1h + funding mode, LONG.

NOT a hypothesis; consumes no multiplicity budget. Required by amendment 1b as
registered in amendment 9b: the 1h timeframe, the short side and funding-aware
total returns are new shared engine code, so a random 1h-native signal must
read ~zero (hour-clustered CI95 of the TOTAL-return diff straddling 0 at 24h,
48h AND 72h) under experiment 10's exact flags before either funding_carry
direction is scored.

Fires at uniformly random CLOSED 1h bars and so contains no information. It
exercises exactly the machinery experiment 10 depends on: 1h-native indexing,
the 5m->1h point-in-time universe mapping, next-1h-bar entry within 180m,
24/48/72h lookups, the 72h de-overlap, the +/-7d baseline window and
hour-by-hour funding accrual for events and baseline draws alike.

fire_probability = 0.01, fixed a priori in amendment 9b (null_random_4h's
per-hour rate, 0.043 per 4h bar ~ 0.011/h, rounded). The per-coin RNG is keyed
by (SEED, coin, direction tag) so the long and short controls draw
INDEPENDENT firing patterns — two tests, not one test and its mirror image.
"""
from __future__ import annotations

import zlib

import numpy as np
import pandas as pd

SIGNAL_NAME = "null_random_1h_long"
# Defining lookback D (amendment 10d): a random signal reads no price history.
DEFINING_LOOKBACK_HOURS = 0
TIMEFRAME = "1h"
NEEDS_COIN = True
NEEDS_FUNDING = True
DIRECTION = "long"

SEED = 20260728
DIRECTION_TAG = {"long": 1, "short": 2}

PARAMS = {"fire_probability": 0.01, "seed": SEED, "direction_tag": DIRECTION_TAG[DIRECTION]}


def random_fires(df_1h: pd.DataFrame | None, coin: str, direction: str) -> pd.Series:
    if df_1h is None or not len(df_1h):
        idx = df_1h.index if df_1h is not None else pd.DatetimeIndex([], tz="UTC")
        return pd.Series(False, index=idx, dtype=bool)
    rng = np.random.default_rng([SEED, zlib.crc32(coin.encode("utf-8")),
                                 DIRECTION_TAG[direction]])
    fire = rng.random(len(df_1h)) < PARAMS["fire_probability"]
    return pd.Series(fire, index=df_1h.index, dtype=bool)


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None, *, coin: str,
            df_funding: pd.DataFrame | None = None) -> pd.Series:
    return random_fires(df_1h, coin, DIRECTION)
