"""Amendment 12 scorer: the stationary bootstrap and the SPA_c max-of-N threshold (12h)."""
from __future__ import annotations

import numpy as np

from backtest import a12_score as sc


def test_stationary_indices_valid_with_mean_block_length():
    rng = np.random.default_rng(0)
    idx = sc.stationary_indices(400, 300, 10.0, rng)
    assert idx.min() >= 0 and idx.max() < 400
    cont = (idx[:, 1:] == (idx[:, :-1] + 1) % 400).mean()
    assert abs(cont - 0.9) < 0.01                      # continue with prob 1 - 1/10 (or a lucky jump)


def test_spa_recentring_never_raises_the_bar_and_drops_very_poor():
    rng = np.random.default_rng(1)
    n = 800
    good = rng.normal(0.0, 0.01, (10, n))
    poor = rng.normal(-0.004, 0.01, (10, n))         # t ~ -11: far below -sqrt(2 ln ln n)
    R = np.vstack([good, poor])
    mom = sc.boot_moments(R, sc.stationary_indices(n, 500, 10.0, rng))
    spa, rc = sc.max_test(R, mom, "spa"), sc.max_test(R, mom, "rc")
    assert spa["n_very_poor"] >= 10                   # all ten poor; a null one may cross -2.0 by chance
    assert spa["c"] <= rc["c"] + 1e-12


def test_strong_signal_clears_the_bar():
    rng = np.random.default_rng(2)
    n = 1500
    R = rng.normal(0.0, 0.01, (30, n))
    R[0] += 0.003                                      # per-day Sharpe 0.3, annualised ~5.7
    mom = sc.boot_moments(R, sc.stationary_indices(n, 400, 10.0, rng))
    c = sc.max_test(R, mom, "spa")["c"]
    assert R[0].mean() / R[0].std() > c
    assert all(R[k].mean() / R[k].std() < c for k in range(1, 30))
