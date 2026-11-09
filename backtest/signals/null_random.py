"""null_random — engine null control. NOT a hypothesis; consumes no budget.

Fires at uniformly random bars at a rate comparable to a real candidate signal.
It contains no information by construction, so a correct engine MUST report
diff-vs-baseline ~= 0 at every horizon, with CI95 straddling 0.

Why this exists: on 2026-07-28 the engine's baseline sampler excluded bars
within +/-6h of any event, which stripped the pool of the run-up INTO each
event and fabricated a +0.56% 6h "edge" for a momentum signal that had none.
A null control makes that class of bug self-announcing — run it after ANY
change to baseline sampling, universe filtering, or return measurement, and
treat a non-zero result as a broken engine rather than a discovery.

Determinism: the per-coin RNG is keyed by (SEED, coin) so results do not
depend on coin processing order or on how many coins are run.

Interpreting it: a small non-zero diff is expected from sampling noise. What
must NOT appear is a diff that is large, horizon-scaling, or CI-excluding-0.
"""
from __future__ import annotations

import zlib

import numpy as np
import pandas as pd

SIGNAL_NAME = "null_random"
# Defining lookback D (amendment 10d): a random signal reads no price history.
DEFINING_LOOKBACK_HOURS = 0
NEEDS_COIN = True

SEED = 20260728

PARAMS = {
    # ~ matches breakout_24h's firing rate (~0.5% of bars), so the null control
    # is compared at a similar event count / statistical power.
    "fire_probability": 0.005,
    "seed": SEED,
}


def compute(df_5m: pd.DataFrame, df_1h: pd.DataFrame | None,
            df_4h: pd.DataFrame | None, *, coin: str) -> pd.Series:
    n = len(df_5m)
    if not n:
        return pd.Series(False, index=df_5m.index, dtype=bool)
    rng = np.random.default_rng([SEED, zlib.crc32(coin.encode("utf-8"))])
    fire = rng.random(n) < PARAMS["fire_probability"]
    return pd.Series(fire, index=df_5m.index, dtype=bool)
