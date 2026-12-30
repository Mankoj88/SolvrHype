"""Amendment 18 stage 1 (18f). Usage: python -m backtest.a18_run s1|s2|s3"""
import sys

import numpy as np
import pandas as pd

from backtest import a18_engine as e
from backtest.a16_engine import boot
from backtest.a18_gates import EVERY, TRIM, target


def main(k):
    P = e.Panel()
    W = target(P, k)
    first = P.days[np.where(np.abs(W).sum(1) > 0)[0][0] + 1]
    start = max(first, pd.Timestamp("2020-08-01", tz="UTC")) if k == "s1" else first
    kw = dict(trim=TRIM[k])
    r, comp, contrib, R = e.books(P, W, EVERY[k], start, detail=True, **kw)
    r.to_csv(e.ROOT / f"ret_{k}.csv")
    b = boot(r); half = len(r) // 2
    print("=====", k, r.index[0].date(), r.index[-1].date(), len(r), "days")
    print(e.line("PRIMARY", r, comp))
    print("  boot 1.67%% / 5%% / 50%% : %.3f %.3f %.3f  P(<=0) %.4f" % (*np.percentile(b, [1.667, 5, 50]), (b <= 0).mean()))
    h1, h2 = r[:half], r[half:]
    print(e.line("half1", h1)); print(e.line("half2", h2, comp[half:]))
    rs, cs, _, _ = e.books(P, W, EVERY[k], start, slip=(5e-4, 5e-4), lag=1, **kw)
    print(e.line("STRESS slip 5bp + 1 day late", rs, cs))
    base = pd.Series(contrib.values, [n.split("#")[0] for n in P.names]).groupby(level=0).sum().sort_values()
    top = base.index[-1]
    W2 = W.copy(); W2[:, [n.split("#")[0] == top for n in P.names]] = 0
    rx = e.books(P, W2, EVERY[k], start, **kw)[0]
    print(e.line(f"without {top} ({base.iloc[-1]:+.2f})", rx))
    recent = r[r.index >= "2024-01-01"]
    print(e.line("2024-01..2026-03", recent, comp[-len(recent):]))
    s = lambda x: e.stats(x)["sharpe"]
    c = [np.percentile(b, 1.667) > 0, s(h1) > 0 and s(h2) > 0, s(rs) > 0, s(rx) > 0, s(recent) > 0]
    print("CONDITIONS", [bool(x) for x in c], "STAGE 1:", "PASS" if all(c) else "FAIL")
    print("--- report only")
    for y, g in r.groupby(r.index.year):
        print(e.line(str(y), g, comp[r.index.year == y]))
    print("weekday/phase Sharpes", [round(s(x[0][-len(r):]), 2) for x in R])
    print("worst / best coins", base.head(4).round(2).to_dict(), base.tail(4).round(2).to_dict())
    print("worst intraday mark (all coins at their adverse extreme) %.3f" % min(x[3].min() for x in R))
    print("worst day %.3f, worst 30 days %.3f" % (r.min(), r.rolling(30).sum().min()))
    btc = pd.Series(P.oo[:, P.names.index("BTCUSDT")], P.days)[r.index]
    print("beta to BTC %.3f" % (np.cov(r, btc)[0, 1] / btc.var()))
    if k == "s1":
        mem = P.universe()
        for n in e.s1_signals(P, mem):
            q = e.books(P, e.s1_target(P, mem, [n]), 7, start, trim=1.5)
            print(e.line("  only " + n, q[0], q[1]))


if __name__ == "__main__":
    main(sys.argv[1])
