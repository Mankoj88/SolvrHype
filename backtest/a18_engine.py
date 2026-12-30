"""Amendment 18 engine: three published market-neutral portfolios (docs/backtest_preregistration.md, 18c-18g).

Index t is the UTC day. Targets decided at the close of day t are traded at the open of day t+1; P&L runs open to open.
Funding paid/received during a holding day covers settlements in (t 00:00, t+1 00:00]; the SIGNAL's funding covers
[t 00:00, t+1 00:00), so the midnight settlement is never used before it is known.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent / "data_local" / "a18"
CUT = pd.Timestamp("2026-04-01", tz="UTC")
DAY = pd.Timedelta(days=1)
# listings on stocks, ETFs and metals that A12's exclusion list (written earlier) does not know
NONCRYPTO = {"PLTR", "INTC", "CRCL", "PAYP", "EWY", "EWJ", "COIN", "XPT", "XPD", "COPPER"}


def split_contracts(d: pd.DataFrame):
    d = d[d.vol > 0]
    if d.empty:
        return []
    gap = d.index.to_series().diff() >= 4 * DAY
    jump = (d.open / d.close.shift(1) - 1).abs() > 0.6
    return [g for _, g in d.groupby((gap | jump).cumsum())]


class Panel:
    def __init__(self, k="bk", f="bf", start="2019-12-01", syms=None):
        self.days = pd.date_range(pd.Timestamp(start, tz="UTC"), CUT - DAY, freq="D")
        K, F1, F2 = {}, {}, {}
        for p in sorted((ROOT / k).glob("*.parquet")):
            s = p.stem
            if s.removesuffix("USDT") in NONCRYPTO or (syms is not None and s not in syms):
                continue
            d = pd.read_parquet(p).set_index("ts")
            assert d.empty or d.index.max() < CUT
            fp = ROOT / f / f"{s}.parquet"
            fd = pd.read_parquet(fp) if fp.exists() else pd.DataFrame({"ts": pd.to_datetime([], utc=True), "rate": []})
            t = fd.ts.dt.round("h")
            sig = fd.rate.groupby(t.dt.floor("D")).sum()
            pay = fd.rate.groupby((t - pd.Timedelta(seconds=1)).dt.floor("D")).sum()
            for i, g in enumerate(split_contracts(d)):
                n = s if i == 0 else f"{s}#{i}"
                K[n] = g
                m = (sig.index >= g.index[0]) & (sig.index <= g.index[-1])
                F1[n], F2[n] = sig[m], pay[(pay.index >= g.index[0]) & (pay.index <= g.index[-1])]
        self.names = list(K)
        g = lambda c: pd.DataFrame({n: K[n][c] for n in K}).reindex(self.days).to_numpy()
        self.o, self.h, self.l, self.c, self.v, self.qv = (g(x) for x in ("open", "high", "low", "close", "vol", "qv"))
        self.fsig = pd.DataFrame(F1).reindex(self.days)[self.names].to_numpy()
        self.fpay = pd.DataFrame(F2).reindex(self.days)[self.names].to_numpy()
        self.prep()

    def prep(self):
        has = ~np.isnan(self.c)
        self.age = np.cumsum(has, 0) * has
        nxt = np.vstack([self.o[1:], np.full((1, self.o.shape[1]), np.nan)])
        # one or two missing days inside a contract: value at the next open that exists
        nb = pd.DataFrame(self.o).bfill().to_numpy()
        last = np.array([np.where(x)[0][-1] if x.any() else -1 for x in has.T])
        self.last = last
        T = len(self.o)
        self.oo = np.full(self.o.shape, 0.0)
        ox = pd.DataFrame(self.o).bfill().to_numpy()
        px = np.where(np.isnan(self.o), nb, self.o)
        for j in range(self.o.shape[1]):
            L = last[j]
            if L < 0:
                continue
            a = np.where(has[:, j])[0][0]
            self.oo[a:L, j] = px[a + 1:L + 1, j] / px[a:L, j] - 1
            self.oo[L, j] = self.c[L, j] / self.o[L, j] - 1
        self.alive = np.zeros_like(has)
        for j, L in enumerate(last):
            if L >= 0:
                self.alive[np.where(has[:, j])[0][0]:L + 1, j] = True
        self.ends = np.zeros_like(has)
        for j, L in enumerate(last):
            if 0 <= L < T - 1:
                self.ends[L, j] = True

    def universe(self, top=50, min_age=60, min_med=0.0):
        m = pd.DataFrame(self.qv).fillna(0).rolling(30).median().to_numpy()
        m = np.where((self.age >= min_age) & (m > min_med), m, np.nan)
        rk = pd.DataFrame(m).rank(axis=1, ascending=False, method="first").to_numpy()
        self.rank = np.where(np.isnan(rk), 999, rk)
        return self.rank <= top


def ls_weights(sig, mem, q, min_n=20):
    """Top 1/q long, bottom 1/q short, 0.5 gross each. sig: higher = long."""
    W = np.zeros_like(sig)
    x = np.where(mem, sig, np.nan)
    for t in range(len(x)):
        ok = np.where(~np.isnan(x[t]))[0]
        n = len(ok) // q
        if len(ok) < min_n or n < 1:
            continue
        o = ok[np.argsort(x[t][ok], kind="stable")]
        W[t, o[-n:]] = 0.5 / n
        W[t, o[:n]] = -0.5 / n
    return W


def pct_rank(sig, mem):
    x = pd.DataFrame(np.where(mem, sig, np.nan))
    return x.rank(axis=1, pct=True).to_numpy()


def s1_signals(P: Panel, mem):
    fs = pd.DataFrame(np.where(P.alive, P.fsig, np.nan))
    c = pd.DataFrame(P.c).ffill(limit=2).to_numpy()
    out = {}
    for L in (7, 14, 30):
        out[f"carry_{L}"] = -fs.rolling(L, min_periods=max(L - 2, 1)).mean().to_numpy()
        m = np.full_like(c, np.nan)
        m[L:] = c[L - 1:-1] / c[:-L] - 1
        out[f"mom_{L}"] = np.where(P.age > L, m, np.nan)
    a, b = pct_rank(out["carry_14"], mem), pct_rank(out["mom_14"], mem)
    out["combo_14"] = (a + b) / 2
    return out


def s1_target(P, mem=None, keys=None):
    mem = P.universe() if mem is None else mem
    S = s1_signals(P, mem)
    return np.mean([ls_weights(S[k], mem, 5) for k in (keys or S)], axis=0)


def s2_target(P):
    vol90 = pd.DataFrame(P.qv).fillna(0).rolling(90).mean().to_numpy()
    f = pd.DataFrame(np.where(P.alive, P.fsig, np.nan))
    prev = f.shift(1).rolling(90, min_periods=85)
    sd = prev.std()
    z = ((f - prev.mean()) / sd.where(sd > 1e-9)).to_numpy()
    P.universe()                                      # ranks for slippage
    return ls_weights(-z, (vol90 >= 5e6) & (P.age >= 91), 10)


def simulate(P, W, every, phase, start, trim=None, fee=5e-4, slip=(0.4e-4, 1.5e-4), lag=0, fund=1.0,
             equity=None, min_order=0.0, detail=False):
    """One book. W[t] decided at close t, traded at open t+1+lag on rebalance days."""
    T, N = W.shape
    s0 = P.days.get_loc(start)
    eq = float(equity or 1.0)
    pos = np.zeros(N); tgt = np.zeros(N)
    r = np.zeros(T); comp = np.zeros((T, 4)); contrib = np.zeros(N); worst = np.zeros(T)
    for t in range(s0, T):
        reb = (t - phase) % every == 0
        new = pos.copy()
        if reb:
            tgt = np.where(P.alive[t], W[t - 1 - lag], 0.0)
            new = tgt * eq
        elif trim:
            over = np.abs(pos) > trim * np.abs(tgt) * eq + 1e-12
            new = np.where(over, tgt * eq, pos)
        if min_order:
            new = np.where((np.abs(new - pos) < min_order) & (new != 0), pos, new)
        sl = np.where(P.rank[t - 1] <= 10, slip[0], slip[1])
        dv = np.abs(new - pos)
        c = dv * (fee + sl)
        pnl = new * P.oo[t]
        fp = -new * np.nan_to_num(P.fpay[t]) * fund
        val = new + pnl
        c2 = np.where(P.ends[t], np.abs(val) * (fee + sl), 0)
        tot = pnl + fp - c - c2
        contrib += tot / eq
        if detail:
            px = np.where(new > 0, P.l[t], P.h[t]) / P.o[t] - 1
            worst[t] = (new * np.nan_to_num(px)).sum() / eq
        comp[t] = pnl.sum() / eq, fp.sum() / eq, -(c + c2).sum() / eq, dv.sum() / eq
        r[t] = tot.sum() / eq
        eq += tot.sum()
        pos = np.where(P.ends[t], 0, val)
        if eq <= 0:
            r[t:] = 0; r[t] = -1
            break
    return r, comp, contrib, worst


def books(P, W, every, start, **kw):
    R = [simulate(P, W, every, ph, start, **kw) for ph in range(every)]
    s0 = P.days.get_loc(start)
    r = pd.Series(np.mean([x[0] for x in R], 0)[s0:], P.days[s0:])
    return r, np.mean([x[1] for x in R], 0)[s0:], pd.Series(np.mean([x[2] for x in R], 0), P.names), R


def stats(r, comp=None):
    x = np.asarray(r); e = np.cumprod(1 + x); dd = 1 - e / np.maximum.accumulate(np.r_[1, e])[1:]
    o = dict(sharpe=x.mean() / x.std(ddof=1) * np.sqrt(365), ann=x.mean() * 365, vol=x.std(ddof=1) * np.sqrt(365), mdd=dd.max())
    if comp is not None:
        o.update(price=comp[:, 0].mean() * 365, fund=comp[:, 1].mean() * 365, cost=comp[:, 2].mean() * 365, turn=comp[:, 3].mean() * 365)
    return o


def line(name, r, comp=None):
    return f"{name:34s}" + " ".join(f"{k}={v:+.3f}" for k, v in stats(r, comp).items())
