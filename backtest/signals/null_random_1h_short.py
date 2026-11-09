"""null_random_1h_short — engine null control for the 1h + funding mode, SHORT.

NOT a hypothesis; consumes no multiplicity budget (amendment 1b, as registered
in amendment 9b). The short twin of null_random_1h_long, with an INDEPENDENT
firing pattern (direction tag 2 in the per-coin RNG key).

This control matters most. The train window was a broad alt drawdown, so
random SHORTS have positive raw returns. A same-direction matched baseline
(random shorts in the same coin, +/-7d) must neutralise that: the raw event
mean is expected to be positive and the paired diff ~0. If it is not ~0 at
24h/48h/72h, the short-side machinery is broken and no experiment-10 verdict
may be issued.
"""
from __future__ import annotations

import pandas as pd

from backtest.signals.null_random_1h_long import (DIRECTION_TAG, SEED,
                                                   random_fires)

SIGNAL_NAME = "null_random_1h_short"
# Defining lookback D (amendment 10d): a random signal reads no price history.
DEFINING_LOOKBACK_HOURS = 0
TIMEFRAME = "1h"
NEEDS_COIN = True
NEEDS_FUNDING = True
DIRECTION = "short"

PARAMS = {"fire_probability": 0.01, "seed": SEED, "direction_tag": DIRECTION_TAG[DIRECTION]}


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None, *, coin: str,
            df_funding: pd.DataFrame | None = None) -> pd.Series:
    return random_fires(df_1h, coin, DIRECTION)
