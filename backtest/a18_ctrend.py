"""Amendment 18, S3: CTREND (JFQA 60(7), 2025) on perps. Choices the paper leaves open, fixed before results:
- indicator values missing for lack of history get rank 0 (the cross-sectional middle); cci and chaikin use 20 days;
- volatility/price levels scaled by the close, volume SMAs by the current volume, as the paper states;
- each indicator's forecast for week s uses coefficients averaged over the 52 weeks that END by s, so the elastic net
  is fitted only on forecasts that were themselves out of sample; first target after 104 weeks;
- returns are close to close over 7 days; lambda from a 40-point path by AICc with df = number of non-zero weights.
"""
from __future__ import annotations

import warnings

import numpy as np
import pandas as pd
from sklearn.linear_model import enet_path

from backtest.a18_engine import ls_weights

warnings.filterwarnings("ignore")


def indicators(P):
    c, h, l, v = (pd.DataFrame(x).ffill(limit=2) for x in (P.c, P.h, P.l, P.qv))
    d = c.diff()
    up, dn = d.clip(lower=0).rolling(14).mean(), (-d.clip(upper=0)).rolling(14).mean()
    rsi = 100 * up / (up + dn)
    ll, hh = l.rolling(14).min(), h.rolling(14).max()
    K = (c - ll) / (hh - ll)
    I = {"rsi": rsi, "stochK": K, "stochD": K.rolling(3).mean(),
         "stochRSI": (rsi - rsi.rolling(14).min()) / (rsi.rolling(14).max() - rsi.rolling(14).min())}
    tp = (h + l + c) / 3
    ma = tp.rolling(20).mean()
    mad = sum((tp.shift(k) - ma).abs() for k in range(20)) / 20
    I["cci"] = (tp - ma) / (0.015 * mad)
    for n in (3, 5, 10, 20, 50, 100, 200):
        I[f"sma{n}"] = c.rolling(n).mean() / c
        I[f"volsma{n}"] = v.rolling(n).mean() / v
    for nm, x in (("macd", c), ("volmacd", v)):
        f, s = x.ewm(span=12, adjust=False, min_periods=26).mean(), x.ewm(span=26, adjust=False, min_periods=26).mean()
        m = (s - f) / f
        I[nm], I[nm + "_sig"] = m, m - m.ewm(span=9, adjust=False).mean()
    I["chaikin"] = (((c - l) - (h - c)) / (h - l) * v).rolling(20).sum() / v.rolling(20).sum()
    m20, sd = c.rolling(20).mean(), c.rolling(20).std()
    I["boll_low"], I["boll_mid"], I["boll_high"] = (m20 - 2 * sd) / c, m20 / c, (m20 + 2 * sd) / c
    I["boll_width"] = 4 * sd / m20
    assert len(I) == 28
    return I


def s3_target(P, mem, min_n=25):
    T, N = P.c.shape
    X = np.zeros((28, T, N))
    for j, x in enumerate(indicators(P).values()):
        a = pd.DataFrame(np.where(mem & P.alive, x.replace([np.inf, -np.inf], np.nan).to_numpy(), np.nan))
        n = a.notna().sum(axis=1).to_numpy()[:, None]
        X[j] = np.nan_to_num((a.rank(axis=1).to_numpy() - 1) / np.maximum(n - 1, 1) - 0.5)
    c = pd.DataFrame(P.c).ffill(limit=2).to_numpy()
    y = np.full((T, N), np.nan)
    y[:-7] = c[7:] / c[:-7] - 1
    y = np.where(mem, y, np.nan)
    A, B = np.full((T, 28), np.nan), np.full((T, 28), np.nan)
    for s in range(T - 7):
        ok = ~np.isnan(y[s])
        if ok.sum() < min_n:
            continue
        xs, ys = X[:, s, ok], y[s, ok]
        xm = xs.mean(1)
        vx = ((xs - xm[:, None]) ** 2).mean(1)
        b = np.where(vx > 1e-9, ((xs - xm[:, None]) * (ys - ys.mean())).mean(1) / np.maximum(vx, 1e-9), 0)
        A[s], B[s] = ys.mean() - b * xm, b
    F = np.full((T, 28, N), np.nan)
    for t in range(7 * 52, T):
        k = t - 7 * np.arange(1, 53)
        if np.isnan(A[k, 0]).any():
            continue
        F[t] = A[k].mean(0)[:, None] + B[k].mean(0)[:, None] * X[:, t]
    sig, used = np.full((T, N), np.nan), np.zeros(T)
    for t in range(7 * 104, T):
        k = t - 7 * np.arange(1, 53)
        if np.isnan(F[k, 0, 0]).any() or np.isnan(F[t, 0, 0]):
            continue
        XX, yy = [], []
        for s in k:
            ok = ~np.isnan(y[s])
            XX.append(F[s][:, ok].T); yy.append(y[s, ok])
        XX, yy = np.vstack(XX), np.concatenate(yy)
        Z, u = (XX - XX.mean(0)) * 100, (yy - yy.mean()) * 100
        _, co, _ = enet_path(Z, u, l1_ratio=0.5, n_alphas=40, eps=1e-3, max_iter=2000, tol=1e-3)
        n, df = len(u), (co != 0).sum(0)
        rss = ((u[:, None] - Z @ co) ** 2).sum(0)
        aic = n * np.log(rss / n) + 2 * df + 2 * df * (df + 1) / (n - df - 1)
        w = co[:, aic.argmin()] > 0
        used[t] = w.sum()
        if w.any():
            sig[t] = F[t][w].mean(0)
    return ls_weights(sig, mem, 5), used
