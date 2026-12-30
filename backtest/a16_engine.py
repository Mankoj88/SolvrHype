"""Amendment 16 engine: published Donchian trend ensemble (docs/backtest_preregistration.md, 16d-16f).

Timing: state, sigma from closes up to day d-1; membership from data before the month start; trades at the
open of day d; P&L from open d to open d+1 (last bar: its close). TRAIN only.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent / "data_local" / "a16"
CUTOFF = pd.Timestamp("2026-04-01", tz="UTC")
LOOKS = (5, 10, 20, 30, 60, 90, 150, 250, 360)
DAY = pd.Timedelta(days=1)


def load_k(sym):
    d = pd.read_parquet(ROOT / "k1d" / f"{sym}.parquet").set_index("ts")
    assert d.index.max() < CUTOFF
    return d


def build_universe(top=20, min_vol=2e6, min_age=365) -> pd.DataFrame:
    med, first = {}, {}
    for p in sorted((ROOT / "k1d").glob("*.parquet")):
        d = load_k(p.stem)
        qv = d.qv.reindex(pd.date_range(d.index[0], CUTOFF - DAY, freq="D"))
        first[p.stem] = d.index[0]
        # value on day m = median of the 30 days before m; needs a bar on day m-1
        med[p.stem] = qv.fillna(0).rolling(30).median().where(qv.notna()).shift(1)
    M, out = pd.DataFrame(med), []
    for m in pd.date_range("2020-01-01", "2026-03-01", freq="MS", tz="UTC"):
        r = M.loc[m].dropna()
        r = r[(r >= min_vol) & np.array([first[s] + min_age * DAY <= m for s in r.index], dtype=bool)]
        r = r.sort_values(ascending=False, kind="stable").head(top)
        out += [(m, s, i + 1, v) for i, (s, v) in enumerate(r.items())]
    return pd.DataFrame(out, columns=["month", "symbol", "rank", "med_qv"])


def donchian_state(c: np.ndarray, n: int, short=False) -> np.ndarray:
    """State decided at each close. c: contiguous closes (NaN where missing -> flat)."""
    s = pd.Series(-c if short else c)
    up, dn = s.rolling(n).max().to_numpy(), s.rolling(n).min().to_numpy()
    mid, x = (up + dn) / 2, s.to_numpy()
    st, on, stop = np.zeros(len(x)), False, np.nan
    for t in range(len(x)):
        if np.isnan(up[t]) or np.isnan(x[t]):
            on = False
            continue
        if on and x[t] < stop:            # stop known from closes up to t-1
            on = False
        elif not on and x[t] >= up[t]:
            on, stop = True, mid[t]
        if on:
            stop = max(stop, mid[t])      # applies from t+1
        st[t] = on
    return st


class Panel:
    def __init__(self, uni: pd.DataFrame, start=None):
        self.syms = sorted(uni.symbol.unique())
        n = uni.groupby("month").size()
        self.start = start or n[n >= 5].index[0]
        self.days = pd.date_range(self.start, CUTOFF - DAY, freq="D")
        full = pd.date_range(pd.Timestamp("2019-09-01", tz="UTC"), CUTOFF - DAY, freq="D")
        g = lambda f: pd.DataFrame({s: f(s) for s in self.syms})
        K = {s: load_k(s).reindex(full) for s in self.syms}
        o, c = g(lambda s: K[s].open), g(lambda s: K[s].close)
        ret = np.log(c).diff()
        self.sig = (ret.rolling(90).std() * np.sqrt(365)).shift(1).loc[self.days].to_numpy()
        self.c = c
        self.full = full
        self.o = o.loc[self.days].to_numpy()
        nxt = o.shift(-1)
        self.p1 = nxt.where(nxt.notna(), c).loc[self.days].to_numpy()       # data stop: last close
        self.gone = nxt.isna().loc[self.days].to_numpy().copy()
        self.gone[-1] = False
        fr = {}
        for s in self.syms:
            f = pd.read_parquet(ROOT / "fund" / f"{s}.parquet")
            t = f.ts.dt.round("h")
            fr[s] = f.rate.groupby((t - pd.Timedelta(seconds=1)).dt.floor("D")).sum()  # (d 00:00, d+1 00:00]
        self.f = pd.DataFrame(fr).reindex(self.days).fillna(0).to_numpy()
        self.miss_f = float((pd.DataFrame(fr).reindex(self.days).isna().to_numpy() & ~np.isnan(self.o)).mean())
        self.slot = np.zeros((len(self.days), len(self.syms)))
        ix = {s: i for i, s in enumerate(self.syms)}
        mon = self.days.tz_localize(None).to_period("M").to_timestamp().tz_localize("UTC")
        for m, gr in uni.groupby("month"):
            for s in gr.symbol:
                self.slot[np.asarray(mon == m), ix[s]] = 1 / len(gr)
        self.fee = np.array([0.00065 if s in ("BTCUSDT", "ETHUSDT") else 0.00085 for s in self.syms])
        self._st = {}

    def states(self, looks=LOOKS, short=False):
        for n in looks:
            if (n, short) not in self._st:
                a = np.column_stack([donchian_state(self.c[s].to_numpy(), n, short) for s in self.syms])
                self._st[n, short] = pd.DataFrame(a, self.full).shift(1).fillna(0).loc[self.days].to_numpy()
        return np.mean([self._st[n, short] for n in looks], axis=0)

    def run(self, S, cost=1.0, fund=1.0, band=0.2, vt=0.25, cap=2.0, equity0=None, min_order=0.0):
        """S: state matrix in [-1, 1]. Returns daily net returns and a diagnostics dict."""
        w = self.slot * S * np.nan_to_num(np.minimum(vt / self.sig, cap))
        w[np.isnan(self.o)] = 0
        eq = float(equity0 or 1.0)
        pos = np.zeros(len(self.syms))              # notional at the current open
        prevS = np.zeros(len(self.syms)); prevslot = np.zeros(len(self.syms))
        r = np.zeros(len(self.days)); G = r.copy(); T = r.copy(); C = r.copy(); F = r.copy(); eqs = r.copy()
        contrib = np.zeros(len(self.syms))
        for d in range(len(self.days)):
            tgt = w[d] * eq
            sigchg = (S[d] != prevS) | (self.slot[d] != prevslot)
            trade = sigchg | (np.abs(pos - tgt) > band * np.abs(tgt))
            new = np.where(trade, tgt, pos)
            if min_order:                            # exchange minimum order; full closes always allowed
                small = (np.abs(new - pos) < min_order) & (tgt != 0)
                new = np.where(small, pos, new)
            dv = np.abs(new - pos)
            c = dv * self.fee * cost
            gr = np.nan_to_num(self.p1[d] / self.o[d] - 1)
            pnl = new * gr
            fp = -new * self.f[d] * fund
            val = new * (1 + gr)
            ex = self.gone[d] & (val != 0)
            c2 = np.where(ex, np.abs(val) * self.fee * cost, 0)
            pos = np.where(ex, 0, val)
            tot = pnl + fp - c - c2
            contrib += tot / eq
            r[d], G[d], T[d], C[d], F[d] = tot.sum() / eq, np.abs(new).sum() / eq, (dv.sum()) / eq, (c + c2).sum() / eq, fp.sum() / eq
            assert abs(tot.sum() - (pnl.sum() + fp.sum() - c.sum() - c2.sum())) < 1e-9 * max(eq, 1)
            eq += tot.sum(); eqs[d] = eq
            prevS, prevslot = S[d], self.slot[d]
        return pd.Series(r, self.days), dict(gross=G, turn=T, cost=C, fund=F, eq=eqs, contrib=pd.Series(contrib, self.syms))


def sharpe(r):
    r = np.asarray(r)
    return r.mean() / r.std(ddof=1) * np.sqrt(365) if r.std() > 0 else np.nan


def boot(r, B=5000, block=20, seed=42):
    """Stationary bootstrap of the annualised Sharpe."""
    r, rng, n = np.asarray(r), np.random.default_rng(seed), len(r)
    new = rng.random((B, n)) < 1 / block
    new[:, 0] = True
    st = rng.integers(0, n, (B, n))
    pos = np.where(new, np.arange(n), 0)
    last = np.maximum.accumulate(pos, axis=1)
    idx = (np.take_along_axis(st, last, 1) + np.arange(n) - last) % n
    x = r[idx]
    return x.mean(1) / x.std(1, ddof=1) * np.sqrt(365)
