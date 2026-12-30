"""Amendment 16: universe | gates | report. Gates must pass before `report` is read."""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

from backtest.a16_engine import CUTOFF, DAY, LOOKS, ROOT, Panel, boot, build_universe, donchian_state, sharpe


def stats(r, d=None):
    e = (1 + r).cumprod()
    s = dict(sharpe=sharpe(r), cagr=e.iloc[-1] ** (365 / len(r)) - 1, vol=r.std() * 365 ** .5, mdd=(1 - e / e.cummax().clip(lower=1)).max())
    if d is not None:
        s |= dict(gross=d["gross"].mean(), turn_yr=d["turn"].mean() * 365, cost_yr=d["cost"].mean() * 365, fund_yr=d["fund"].mean() * 365)
    return s


def fmt(n, s):
    print(f"{n:34s}" + " ".join(f"{k}={v:+.3f}" if k == "sharpe" else f"{k}={v:.3f}" for k, v in s.items()))


def gates(p):
    # 1 causality: states/sigma computed on truncated data equal the full-data ones
    rng, bad = np.random.default_rng(1), 0
    for _ in range(150):
        s = p.syms[rng.integers(len(p.syms))]; n = LOOKS[rng.integers(9)]; cut = int(rng.integers(400, len(p.full)))
        c = p.c[s].to_numpy()
        bad += (donchian_state(c[:cut], n) != donchian_state(c, n)[:cut]).any()
    print("gate1 causality mismatches", bad)
    # 1b full-pipeline: garbage in the future must not change past returns
    S = p.states(); r0, _ = p.run(S)
    q = Panel(UNI); k = len(q.days) // 2
    fcut = q.days[k]
    q.c = q.c.copy(); q.c.loc[q.c.index >= fcut] *= np.random.default_rng(2).uniform(.5, 2, q.c.loc[q.c.index >= fcut].shape)
    ret = np.log(q.c).diff(); q.sig = (ret.rolling(90).std() * 365 ** .5).shift(1).loc[q.days].to_numpy()
    r1, _ = q.run(q.states())
    print("gate1b max |past diff|", np.abs(r0[:k + 1] - r1[:k + 1]).max(), "future differs", bool((r0[k + 1:] != r1[k + 1:]).any()))
    # 2 toy: 1 asset enters at the open after the signal
    c = np.array([5, 4, 3, 4, 5, 6, 7, 5, 4.0]); print("gate2 state n=3", donchian_state(c, 3))
    # 3 accounting: total = price + funding - cost (asserted in run); zero state -> zero
    z, _ = p.run(S * 0); print("gate3 zero-state sum", z.abs().sum())
    # 4 null world: per-symbol iid resampled, de-meaned daily returns, no costs/funding
    sh = []
    for seed in range(12):
        g = np.random.default_rng(100 + seed); q = Panel.__new__(Panel); q.__dict__.update(p.__dict__); q._st = {}
        cc = {}
        for s in p.syms:
            x = p.c[s]; v = x.dropna(); rr = v.pct_change().dropna().to_numpy(); rr = (1 + rr) / (1 + rr).mean() - 1
            cc[s] = pd.Series(np.r_[1, np.cumprod(1 + g.choice(rr, len(rr)))], v.index).reindex(p.full)
        q.c = pd.DataFrame(cc); o = q.c.shift(1).where(q.c.notna())
        lr = np.log(q.c).diff(); q.sig = (lr.rolling(90).std() * 365 ** .5).shift(1).loc[p.days].to_numpy()
        q.o = o.loc[p.days].to_numpy(); q.p1 = q.c.loc[p.days].to_numpy()
        r, _ = q.run(q.states(), cost=0, fund=0); sh.append(sharpe(r))
    print(f"gate4 null Sharpe mean {np.mean(sh):+.3f} sd {np.std(sh, ddof=1):.3f} se {np.std(sh, ddof=1) / 12 ** .5:.3f}")


def report(p):
    print("window", p.days[0].date(), p.days[-1].date(), len(p.days), "days; symbols", len(p.syms), "missing funding share", round(p.miss_f, 4))
    S = p.states(); L = np.ones_like(S)
    r, d = p.run(S); h = len(r) // 2; b = boot(r)
    rs, ds = p.run(S, cost=2, fund=1.5); rc, dc = p.run(L)
    fmt("PRIMARY", stats(r, d)); print("  bootstrap 5% / 50% / 95%:", np.percentile(b, [5, 50, 95]).round(3), " P(Sharpe<=0)", (b <= 0).mean())
    fmt("half1", stats(r[:h])); fmt("half2", stats(r[h:])); fmt("stress 2x cost, 1.5x funding", stats(rs, ds))
    fmt("timing control (always long)", stats(rc, dc))
    db = np.random.default_rng(0)
    print("PASS:", dict(c1=np.percentile(b, 5) > 0, c2=sharpe(r[:h]) > 0 and sharpe(r[h:]) > 0, c3=sharpe(rs) > 0, c4=sharpe(r) > sharpe(rc)))
    print("--- report only")
    post = r[r.index >= "2025-04-01"]; fmt("after paper 2025-04..2026-03", stats(post)); fmt("  control same period", stats(rc[post.index]))
    for y, g in r.groupby(r.index.year): fmt(str(y), stats(g)); fmt("  control", stats(rc[g.index]))
    fmt("no cost, no funding", stats(*p.run(S, cost=0, fund=0)))
    for n in LOOKS: fmt(f"look-back {n} alone", stats(*p.run(p.states((n,)))))
    Ss = S - p.states(short=True); fmt("long/short", stats(*p.run(Ss)))
    for k in (10, 5):
        q = Panel(UNI[UNI["rank"] <= k], start=p.start); fmt(f"top {k}", stats(*q.run(q.states())))
        for K in (1000,): fmt(f"  top {k}, USD {K}, min order 10", stats(*q.run(q.states(), equity0=K, min_order=10)))
    u = pd.DataFrame([(m, s, i + 1, 0) for m in UNI.month.unique() for i, s in enumerate(("BTCUSDT", "ETHUSDT"))], columns=UNI.columns)
    q = Panel(u, start=p.start); rb, db_ = q.run(q.states()); fmt("BTC+ETH", stats(rb, db_)); fmt("  control BTC+ETH", stats(*q.run(np.ones_like(q.slot))))
    fmt("  BTC+ETH after paper", stats(rb[post.index])); fmt("  BTC+ETH USD 1000 min 10", stats(*q.run(q.states(), equity0=1000, min_order=10)))
    fmt("top 20, USD 1000, min order 10", stats(*p.run(S, equity0=1000, min_order=10)))
    print("contribution top/bottom:", d["contrib"].sort_values().round(3).iloc[[0, 1, 2, -3, -2, -1]].to_dict(), "positive share", round((d["contrib"] > 0).mean(), 2))
    x = rc.to_numpy(); beta = np.cov(r, x)[0, 1] / x.var(ddof=1); print(f"beta to control {beta:.2f}, alpha/yr {(r.mean() - beta * x.mean()) * 365:.3f}, IR {sharpe(r - beta * rc):+.2f}")
    r.to_csv(ROOT / "primary_returns.csv")


if __name__ == "__main__":
    if sys.argv[1] == "universe":
        u = build_universe(); u.to_csv(ROOT / "universe.csv", index=False)
        n = u.groupby("month").size(); print(n.to_string()); print(u[u.month == u.month.max()].to_string()); print(sorted(u.symbol.unique()))
    else:
        UNI = pd.read_csv(ROOT / "universe.csv", parse_dates=["month"])
        p = Panel(UNI); (gates if sys.argv[1] == "gates" else report)(p)
