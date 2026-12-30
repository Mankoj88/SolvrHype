"""Target weights of the paper books that go beyond carry + momentum (rules: docs/backtest_preregistration.md, amendment 21).

Pure functions of daily panels, checked against backtest/a21_run.py in tests/Unit/test_paper_books.py.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

SMOOTH = 45          # days replayed for the 2/15 trading speed; what came earlier weighs 0.2%


def z(x: np.ndarray) -> np.ndarray:
    out, g = np.zeros_like(x), np.isfinite(x)
    if g.sum() >= 10 and x[g].std() > 0:
        out[g] = np.clip((x[g] - x[g].mean()) / x[g].std(ddof=1), -3, 3)
    return out


def project(w, X, var, free):
    """Remove dollar and BTC-beta exposure, moving low-variance weights first and names at their cap not at all."""
    free = free if free.sum() > 4 else np.ones(len(w), bool)
    D = np.where(free[:, None], X / var[:, None], 0.0)
    return w - D @ np.linalg.solve(X.T @ D, X.T @ w)


def members(qv: pd.DataFrame, top: int = 50, age: int = 60) -> pd.DataFrame:
    med = qv.fillna(0).rolling(30).median().where((qv.notna().cumsum() >= age) & qv.notna())
    return med.where(med > 0).rank(axis=1, ascending=False, method="first") <= top


def four_sleeves(close, share, fund, mem) -> pd.Series:
    """T1. All panels end on the signal day. Trade the result one full day later."""
    names, alive = close.columns, close.notna()
    c = close.ffill(limit=2); r = c / c.shift(1) - 1
    chan = lambda n: (2 * c - c.rolling(n).max() - c.rolling(n).min()) / (c.rolling(n).max() - c.rolling(n).min()).where(lambda x: x > 0)
    vol = r.rolling(60, min_periods=40).std()
    sig = [((chan(28) + chan(55) + chan(110)) / 3), -fund.reindex(index=c.index, columns=names).where(alive).rolling(14, min_periods=7).mean(),
           share.where(alive).rolling(14, min_periods=7).mean(), -vol]
    beta = r.rolling(90, min_periods=60).cov(r["BTC"]).div(r["BTC"].rolling(90, min_periods=60).var(), axis=0)
    dec = 0.5 ** (np.arange(90)[::-1] / 30); dec /= dec.sum()
    cur = np.zeros(len(names)); R = r.fillna(0).to_numpy()
    for t in range(len(c) - SMOOTH, len(c)):
        ok = mem.iloc[t].to_numpy() & np.isfinite(beta.iloc[t].to_numpy()) & (vol.iloc[t].to_numpy() > 0)
        want = np.zeros(len(names))
        if ok.sum() >= 10:
            sd = vol.iloc[t].to_numpy()[ok]; X = np.column_stack([np.ones(ok.sum()), beta.iloc[t].to_numpy()[ok]]); h = R[t - 89:t + 1][:, ok]
            w = project(z(sum(z(s.iloc[t].to_numpy(float)[ok]) for s in sig)) / sd, X, sd ** 2, np.ones(ok.sum(), bool))
            for _ in range(8):
                v = np.sqrt(dec @ (h @ w) ** 2 * 365)                 # today's weights replayed over 90 days
                w = np.clip(w * min(.15 / v, 3 / np.abs(w).sum()), -.05, .05)
                for _ in range(3):
                    w = np.clip(project(w, X, sd ** 2, np.abs(w) < .05 * .999), -.05, .05)
            want[ok] = w
        cur = np.where(alive.iloc[t], cur + 2 / 15 * (want - cur), 0)
    return pd.Series(cur, names)


def regime_momentum(close, qv) -> pd.Series:
    """T2. Long the 5 strongest of the 24 most traded coins, only while BTC is above its 100-day mean."""
    c = close.ffill(limit=2); out = pd.Series(0.0, c.columns)
    if c["BTC"].iloc[-1] <= c["BTC"].iloc[-100:].mean():
        return out
    m = (c.iloc[-1] / c.iloc[-31] - 1).where(members(qv, 24).iloc[-1] & (close.notna().sum() >= 90)).dropna().sort_values(ascending=False, kind="stable")[:5]
    m = m[m > 0]
    if m.empty:
        return out
    w = np.array(m / m.sum())
    if len(w) * .4 >= 1:
        for _ in range(8):
            hi = w > .4 + 1e-12
            if not hi.any():
                break
            ex = (w[hi] - .4).sum(); w[hi] = .4; lo = w < .4 - 1e-12; w[lo] += ex * w[lo] / w[lo].sum()
    sd = ((c / c.shift(1) - 1)[m.index].iloc[-21:].fillna(0).to_numpy() @ w).std(ddof=1)
    out[m.index] = w * min(1, max(.25, .018 / sd))
    return out
