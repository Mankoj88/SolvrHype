"""Amendment 21, T1: second implementation from the published formulas, sharing only the raw panels with a21_run.
Signals by numpy windows, neutrality by a KKT solve, P&L in pandas (no simulator, no minimum order)."""
import json

import numpy as np
import pandas as pd

from backtest import a18_engine as e
from backtest import a21_run as r
from backtest.a19_data import hb, hl_universe


def solve(w, X, v, free):
    """min sum((x-w)^2 / (2 (1/v)))... i.e. variance-weighted move, s.t. X'x = 0, only free names move."""
    i = np.where(free)[0] if free.sum() > 4 else np.arange(len(w)); k = X.shape[1]
    A = np.block([[np.diag(v[i]), X[i]], [X[i].T, np.zeros((k, k))]])
    b = np.r_[np.zeros(len(i)), -X.T @ w]
    out = w.copy(); out[i] += np.linalg.solve(A, b)[:len(i)]
    return out


def zs(x):
    g = np.isfinite(x); o = np.zeros(len(x)); o[g] = np.clip((x[g] - np.mean(x[g])) / np.std(x[g], ddof=1), -3, 3)
    return o


def weights(P, mem, flow, first):
    c = pd.DataFrame(P.c).ffill(limit=2).to_numpy(); ret = np.full_like(c, np.nan); ret[1:] = c[1:] / c[:-1] - 1
    f = np.where(P.alive, P.fsig, np.nan); j = P.names.index("BTCUSDT"); dec = .5 ** (np.arange(89, -1, -1) / 30); dec /= dec.sum()
    out = np.zeros_like(c); cur = np.zeros(c.shape[1])
    for t in range(first, len(c)):
        want = np.zeros(c.shape[1]); idx = []
        for i in np.where(mem[t])[0]:
            a, m = ret[t - 59:t + 1, i], ret[t - 89:t + 1, j]; b = ret[t - 89:t + 1, i]; g = np.isfinite(b) & np.isfinite(m)
            if np.isfinite(a).sum() < 40 or g.sum() < 60 or np.nanstd(a) == 0:
                continue
            # pandas' rolling cov uses pairs, its rolling var the market's own window
            beta = np.cov(b[g], m[g])[0, 1] / np.var(m[np.isfinite(m)], ddof=1)
            tr = 0.0
            for n in (28, 55, 110):
                x = c[t - n + 1:t + 1, i]; hi, lo = x.max(), x.min(); tr += (2 * c[t, i] - hi - lo) / (hi - lo) if hi > lo else np.nan
            fd, fl = f[t - 13:t + 1, i], flow[t - 13:t + 1, i]
            sd = np.nanstd(a, ddof=1)
            idx.append((i, beta, sd, tr / 3, -np.nanmean(fd) if np.isfinite(fd).sum() >= 7 else np.nan, np.nanmean(fl) if np.isfinite(fl).sum() >= 7 else np.nan, -sd))
        if len(idx) >= 10:
            a = np.array(idx); i = a[:, 0].astype(int); sd = a[:, 2]; X = np.c_[np.ones(len(a)), a[:, 1]]
            q = zs(zs(a[:, 3]) + zs(a[:, 4]) + zs(a[:, 5]) + zs(a[:, 6])); h = np.nan_to_num(ret[t - 89:t + 1][:, i])
            w = solve(q / sd, X, sd ** 2, np.ones(len(a), bool))
            for _ in range(8):
                w = np.clip(w * min(.15 / np.sqrt(365 * np.sum(dec * (h @ w) ** 2)), 3 / np.abs(w).sum()), -.05, .05)
                for _ in range(3):
                    w = np.clip(solve(w, X, sd ** 2, np.abs(w) < .05 * .999), -.05, .05)
            want[i] = w
        cur = np.where(P.alive[t], cur + 2 / 15 * (want - cur), 0); out[t] = cur
    return out


def main():
    B, H = e.Panel(), e.Panel("hk", "hf", start="2023-05-01"); fl = r.share(B); st = pd.Timestamp("2024-01-01", tz="UTC")
    first = B.days.get_loc(st) - 90; k = B.days >= st                 # smoothing forgets its start: (13/15)^90 = 3e-6
    df = lambda x, P: pd.DataFrame(x, P.days, P.names)
    for label, mem in (("Binance", B.universe()), ("Hyperliquid", hl_universe(B, H))):
        S = weights(B, mem, fl, first); mine = r.t1(B, mem, fl)
        print(label, "max |w difference| %.1e, correlation %.6f" % (np.abs(S - mine)[k].max(), np.corrcoef(S[k].ravel(), mine[k].ravel())[0, 1]))
        w = df(S, B)
        if label == "Binance":
            O, F, cost = df(B.o, B), df(B.fpay, B), 6.5e-4
        else:
            names = [hb(n.split("#")[0].removesuffix("USDT")) for n in B.names]
            w = w.T.groupby(names).sum().T; cols = [n for n in H.names if "#" not in n]
            O, F, w = df(H.o, H)[cols], df(H.fpay, H)[cols], w.reindex(index=H.days, columns=cols).fillna(0)
            cost = 4.5e-4 + json.loads((e.ROOT / "hl_spreads.json").read_text())["rest"] / 1e4
        w = w.shift(2).where(O.notna(), 0).fillna(0); g = (O.shift(-1) / O - 1).fillna(0)
        pnl = (w * g).sum(axis=1) - (w * F.fillna(0)).sum(axis=1) - (w - (w * (1 + g)).shift(1).fillna(0)).abs().sum(axis=1) * cost
        print("  second P&L", e.line("", pnl[st:]).strip())


if __name__ == "__main__":
    main()
