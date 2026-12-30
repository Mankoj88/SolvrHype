"""Amendment 21 (docs/backtest_preregistration.md, 21b-21c). Usage: python -m backtest.a21_run gates | stage1 | stage2"""
import copy
import json
import sys

import numpy as np
import pandas as pd

from backtest import a18_engine as e
from backtest.a16_engine import boot
from backtest.a19_data import hl_universe
from backtest.a19_run import shift, to_hl

S1 = "2020-10-01"
s = lambda x: e.stats(x)["sharpe"]


def share(P):
    d = pd.read_parquet(e.ROOT / "taker.parquet").pivot(index="ts", columns="sym", values="share").reindex(P.days)
    k = [n.split("#")[0] for n in P.names]
    return np.where(P.alive, np.column_stack([d[x].to_numpy() if x in d else np.full(len(d), np.nan) for x in k]), np.nan)


def rets(P):
    c = pd.DataFrame(P.c).ffill(limit=2)
    return (c / c.shift(1) - 1).to_numpy()


def z(x, ok):
    out = np.zeros_like(x); use = ok & np.isfinite(x)
    if use.sum() >= 10 and x[use].std() > 0:
        out[use] = np.clip((x[use] - x[use].mean()) / x[use].std(ddof=1), -3, 3)
    return out


def project(w, X, var, free):
    if free.sum() <= 4:
        free = np.ones(len(w), bool)
    XD = np.where(free[:, None], X / var[:, None], 0.0)
    return w - XD @ np.linalg.solve(X.T @ XD, X.T @ w)


def t1(P, mem, fl):
    """Target before the one-day trading delay, after 2/15 smoothing."""
    c = pd.DataFrame(P.c).ffill(limit=2); R = rets(P); r = pd.DataFrame(R)
    don = lambda n: (c - (c.rolling(n).max() + c.rolling(n).min()) / 2) / ((c.rolling(n).max() - c.rolling(n).min()) / 2).where(lambda x: x > 0)
    vol = r.rolling(60, min_periods=40).std().to_numpy()
    sig = [((don(28) + don(55) + don(110)) / 3).to_numpy(),
           -pd.DataFrame(np.where(P.alive, P.fsig, np.nan)).rolling(14, min_periods=7).mean().to_numpy(),
           pd.DataFrame(fl).rolling(14, min_periods=7).mean().to_numpy(), -vol]
    b = r.iloc[:, P.names.index("BTCUSDT")]
    beta = r.rolling(90, min_periods=60).cov(b).div(b.rolling(90, min_periods=60).var(), axis=0).to_numpy()
    dec = 0.5 ** (np.arange(90)[::-1] / 30); dec /= dec.sum(); R0 = np.nan_to_num(R)
    W = np.zeros_like(R)
    for t in range(90, len(R)):
        ok = mem[t] & np.isfinite(beta[t]) & (vol[t] > 0)
        if ok.sum() < 10:
            continue
        q = z(sum(z(x[t], ok) for x in sig), ok)[ok]
        if not q.any():
            continue
        sd = vol[t, ok]; X = np.column_stack([np.ones(ok.sum()), beta[t, ok]]); h = R0[t - 89:t + 1][:, ok]
        w = project(q / sd, X, sd ** 2, np.ones(ok.sum(), bool))
        for _ in range(8):
            v = np.sqrt(dec @ (h @ w) ** 2 * 365)
            w = np.clip(w * min(.15 / v, 3 / np.abs(w).sum()), -.05, .05)
            for _ in range(3):
                w = np.clip(project(w, X, sd ** 2, np.abs(w) < .05 * .999), -.05, .05)
        W[t, ok] = w
    out = np.zeros_like(W); cur = np.zeros(W.shape[1])
    for t in range(len(W)):
        cur = np.where(P.alive[t], cur + 2 / 15 * (W[t] - cur), 0); out[t] = cur
    return out


def t2(P, rank):
    c = pd.DataFrame(P.c).ffill(limit=2); C = c.to_numpy(); R0 = np.nan_to_num(rets(P))
    j = P.names.index("BTCUSDT"); gate = C[:, j] > c.iloc[:, j].rolling(100).mean().to_numpy()
    W = np.zeros_like(C)
    for t in range(100, len(C)):
        if not gate[t]:
            continue
        m = np.where((rank[t] <= 24) & (P.age[t] >= 90), C[t] / C[t - 30] - 1, np.nan)
        i = [k for k in np.argsort(-np.nan_to_num(m, nan=-9), kind="stable")[:5] if m[k] > 0]
        if not i:
            continue
        w = m[i] / m[i].sum()
        if len(i) * .4 >= 1:
            for _ in range(8):
                ov = w > .4 + 1e-12
                if not ov.any():
                    break
                ex = (w[ov] - .4).sum(); w[ov] = .4; un = w < .4 - 1e-12
                w[un] += ex * w[un] / w[un].sum()
        sd = (R0[t - 20:t + 1][:, i] @ w).std(ddof=1)
        W[t, i] = w * min(1, max(.25, .018 / sd))
    return W


def t3(P, mem):
    r = pd.DataFrame(rets(P)); ex = r.sub(r.where(pd.DataFrame(P.alive)).mean(axis=1), axis=0)
    pk = np.sqrt((pd.DataFrame(np.log(P.h / P.l)) ** 2 / (4 * np.log(2))).rolling(30, min_periods=15).mean())
    iv = ex.rolling(20, min_periods=10).std()
    zs = (iv - iv.rolling(20, min_periods=10).mean()) / iv.rolling(20, min_periods=10).std().replace(0, np.nan)
    tot = 0
    for F, k in ((pk - pk.shift(20), 1), (zs, 2)):
        x = F.where(pd.DataFrame(mem)); x = -x.sub(x.mean(axis=1), axis=0).div(x.std(axis=1).replace(0, np.nan), axis=0).clip(-3, 3)
        tot = tot + k * x.div(x.abs().sum(axis=1).replace(0, np.nan), axis=0).fillna(0) / 3
    x = tot.to_numpy(); n = np.maximum((mem.sum(1) * .3).round().astype(int), 1)
    rk = pd.DataFrame(np.where(x != 0, -np.abs(x), np.nan)).rank(axis=1, method="first").to_numpy()
    d = np.where(rk <= n[:, None], np.sign(x), 0.0)
    return d / np.maximum(np.abs(d).sum(1), 1)[:, None]


def targets(P, mem, rank, fl):
    a, b = shift(t1(P, mem, fl), 1), t2(P, rank)
    return {"T1 four sleeves": a, "T2 regime momentum": b, "T3 volatility reversal": t3(P, mem), "T4 mix": (a + b) / 2}


def one(P, W, st, **k):
    z_ = e.simulate(P, W, 1, 0, st, detail=True, **k); m = P.days >= pd.Timestamp(st, tz="UTC")
    return pd.Series(z_[0], P.days)[m], z_[1][m], z_[2], z_[3]


def gates():
    P = e.Panel(); mem = P.universe(); fl = share(P); T = targets(P, mem, P.rank, fl); s0 = P.days.get_loc(S1)
    rng = np.random.default_rng(5); bad = dict.fromkeys(T, 0)
    n = (np.isfinite(pd.DataFrame(fl).rolling(14, min_periods=7).mean().to_numpy()) & mem).sum(1)[s0:]
    print("members with flow: min", n.min(), "median", np.median(n), "BTC share mean %.3f" % np.nanmean(fl[:, P.names.index("BTCUSDT")]))
    for t in rng.integers(s0, len(P.days) - 5, 4):
        Q = copy.copy(P); Q.alive = P.alive.copy(); Q.alive[t + 1:] = P.alive[t]
        for a in ("o", "h", "l", "c", "v", "qv", "fsig", "fpay"):
            x = getattr(P, a).copy(); x[t + 1:] = x[t + 1:][:, rng.permutation(x.shape[1])]; setattr(Q, a, x)
        Q.age = np.cumsum(~np.isnan(Q.c), 0) * ~np.isnan(Q.c); f2 = fl.copy(); f2[t + 1:] = np.nan
        m2 = Q.universe()
        for k, W in targets(Q, m2, Q.rank, f2).items():
            bad[k] += int(np.abs(W[:t + 1] - T[k][:t + 1]).max() > 1e-9)
    print("causality: mismatching cuts of 4", bad); P.universe()
    for k in ("T1 four sleeves", "T3 volatility reversal"):
        sh = []
        for seed in range(12):
            g = np.random.default_rng(300 + seed); Q = copy.copy(P); Q.oo = P.oo.copy()
            for d in range(s0, len(P.days)):
                i = np.where(P.rank[d - 1] <= 50)[0]; Q.oo[d, i] = P.oo[d, g.permutation(i)]
            sh.append(s(one(Q, T[k], S1, fee=0, slip=(0, 0), fund=0)[0]))
        print("null world", k, "%.3f SE %.3f" % (np.mean(sh), np.std(sh, ddof=1) / 12 ** .5))


def stage1():
    P = e.Panel(); mem = P.universe(); T = targets(P, mem, P.rank, share(P)); R = {}
    for k, W in T.items():
        r, comp, con, _ = one(P, W, S1); R[k] = r; b = boot(r, B=20000); h = len(r) // 2; lb = np.percentile(b, 100 * .05 / 12)
        base = pd.Series(con, [n.split("#")[0] for n in P.names]).groupby(level=0).sum().sort_values()
        W2 = W.copy(); W2[:, [n.split("#")[0] == base.index[-1] for n in P.names]] = 0
        v = {"half1": r[:h], "half2": r[h:], "STRESS": one(P, W, S1, slip=(5e-4, 5e-4), lag=1)[0], "without " + base.index[-1]: one(P, W2, S1)[0], "2024-01..2026-03": r["2024-01-01":]}
        print("=====", k); print(e.line("PRIMARY", r, comp)); print("  boot 0.42%% %.3f 5%% %.3f P(<=0) %.4f" % (lb, np.percentile(b, 5), (b <= 0).mean()))
        for n, x in v.items():
            print(e.line(n, x))
        print("  2025-01..2026-03 %.2f; years" % s(r["2025-01-01":]), {y: round(s(g), 2) for y, g in r.groupby(r.index.year)})
        c = [lb > 0] + [s(x) > 0 for x in v.values()]
        print("CONDITIONS", [bool(x) for x in c], "STAGE 1:", "PASS" if all(c) else "FAIL")
    pd.DataFrame(R).to_csv(e.ROOT / "ret_a21_binance.csv"); print(pd.DataFrame(R).corr().round(2).to_string())


def stage2(eq=1000.0):
    B, H = e.Panel(), e.Panel("hk", "hf", start="2023-05-01"); mem = hl_universe(B, H)
    T = targets(B, mem, B.rank, share(B)); H.universe(); st = "2024-01-01"; R = {}
    from backtest.a19_data import hl_listed
    q = B.qv; B.qv = np.where(hl_listed(B, H), q, np.nan); B.universe(); rk = B.rank; B.qv = q
    T["T2 regime momentum"] = t2(B, rk); T["T4 mix"] = (T["T1 four sleeves"] + T["T2 regime momentum"]) / 2
    sp = json.loads((e.ROOT / "hl_spreads.json").read_text()); slip = (sp["top10"] / 1e4, sp["rest"] / 1e4)
    for k, W in T.items():
        W = to_hl(W, B, H); f = lambda **o: one(H, W, st, **{**dict(fee=4.5e-4, slip=slip, equity=eq, min_order=10.0), **o})
        r, comp, con, worst = f(); R[k] = r; x = f(slip=(5e-4, 5e-4), lag=1)[0]; h = len(r) // 2; b = boot(r); usd = r.mean() * 365 * eq
        print("=====", k, "USD %.0f on Hyperliquid" % eq); print(e.line("PRIMARY", r, comp), " boot 5%% %.2f P(<=0) %.3f" % (np.percentile(b, 5), (b <= 0).mean()))
        for n, y in (("half1", r[:h]), ("half2", r[h:]), ("STRESS", x), ("  no minimum order", f(min_order=0.0)[0])):
            print(e.line(n, y))
        c = [s(r) >= .7, s(r[:h]) > 0 and s(r[h:]) > 0, usd > 132, s(x) > 0]
        print("CONDITIONS", [bool(y) for y in c], "STAGE 2:", "PASS" if all(c) else "FAIL", " USD/yr %.0f, after VPS %.0f" % (usd, usd - 132))
        print("  quarters", {f"{y}Q{q}": round(g.sum(), 3) for (y, q), g in r.groupby([r.index.year, r.index.quarter])}, "worst day %.3f, intraday %.3f" % (r.min(), worst.min()))
        c0 = pd.Series(con, H.names).sort_values(); print("  coins", c0.head(3).round(2).to_dict(), c0.tail(3).round(2).to_dict())
    pd.DataFrame(R).to_csv(e.ROOT / "ret_a21_hl.csv"); print(pd.DataFrame(R).corr().round(2).to_string())


if __name__ == "__main__":
    {"gates": gates, "stage1": stage1, "stage2": stage2}[sys.argv[1]]()
