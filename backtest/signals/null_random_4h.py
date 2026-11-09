"""null_random_4h — engine null control for 4h/long-horizon mode.

NOT a hypothesis; consumes no multiplicity budget. Required by amendment 1b of
docs/backtest_preregistration.md: after any change to baseline sampling,
universe filtering or return measurement — including the addition of a
timeframe mode or horizon set — the null control must be re-run under the
changed configuration and must read ~zero at every horizon before any real
result from that configuration is trusted.

This is the 4h twin of null_random. It fires at uniformly random CLOSED 4h
bars and therefore contains no information: a correct engine MUST report
diff-vs-baseline ~= 0 at 24h/48h/72h with CI95 straddling 0. It exercises
exactly the machinery experiment 4 depends on — 4h-native indexing, the
5m->4h point-in-time universe mapping, next-4h-bar entry, long-horizon
last-at-or-before return lookups, the 72h de-overlap rule and the +/-7d
baseline window.

Run it with the SAME engine flags as the real 4h signal (notably
--dedup-hours 72), or it is not a control for that configuration.

fire_probability is set so the post-dedup event count lands in the same
order of magnitude as trend_pullback_4h's, keeping statistical power
comparable. It was chosen from the trigger's raw firing rate, which is a
property of the signal definition rather than an outcome, and was fixed
before any forward return was computed.

Determinism: the per-coin RNG is keyed by (SEED, coin), so results do not
depend on coin processing order or on how many coins are run.
"""
from __future__ import annotations

import zlib

import numpy as np
import pandas as pd

SIGNAL_NAME = "null_random_4h"
# Defining lookback D (amendment 10d): a random signal reads no price history.
DEFINING_LOOKBACK_HOURS = 0
TIMEFRAME = "4h"
NEEDS_COIN = True

SEED = 20260728

PARAMS = {
    # Measured raw trigger rate of trend_pullback_4h over an 8-coin sample
    # (SUI/ENA/NEAR/BTC/ETH/SOL/DOGE/AVAX): 0.0429 of closed 4h bars. Set from
    # the signal's definition, before any forward return was computed.
    "fire_probability": 0.043,
    "seed": SEED,
}


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None, *, coin: str) -> pd.Series:
    if df_4h is None or not len(df_4h):
        idx = df_4h.index if df_4h is not None else pd.DatetimeIndex([], tz="UTC")
        return pd.Series(False, index=idx, dtype=bool)
    rng = np.random.default_rng([SEED, zlib.crc32(coin.encode("utf-8"))])
    fire = rng.random(len(df_4h)) < PARAMS["fire_probability"]
    return pd.Series(fire, index=df_4h.index, dtype=bool)
