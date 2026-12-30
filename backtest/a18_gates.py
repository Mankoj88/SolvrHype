"""Amendment 18 gates (18g). Prints no real strategy return. Usage: python -m backtest.a18_gates s1|s2|s3"""
import copy
import sys

import numpy as np

from backtest import a18_ctrend as ct
from backtest import a18_engine as e

START = {"s1": "2020-08-01", "s2": "2020-12-01", "s3": "2022-08-01"}
EVERY = {"s1": 7, "s2": 3, "s3": 7}
TRIM = {"s1": 1.5, "s2": None, "s3": None}


def target(P, k):
    if k == "s1":
        return e.s1_target(P)
    if k == "s2":
        return e.s2_target(P)
    return ct.s3_target(P, P.universe())[0]


def truncated(P, t):
    Q = copy.copy(P)
    for a in ("o", "h", "l", "c", "v", "qv", "fsig", "fpay"):
        x = getattr(P, a).copy()
        x[t + 1:] = np.nan
        setattr(Q, a, x)
    Q.prep()
    return Q


def main(k):
    P = e.Panel()
    W = target(P, k)
    first = np.where(np.abs(W).sum(1) > 0)[0][0]
    print(k, "first target", P.days[first].date(), "days with target", int((np.abs(W).sum(1) > 0).sum()),
          "net", np.abs(W.sum(1)).max(), "gross max", np.abs(W).sum(1).max())
    s0 = P.days.get_loc(START[k])
    rng = np.random.default_rng(1)
    bad = 0
    cuts = sorted(rng.integers(max(s0, first) + 5, len(P.days) - 5, 3 if k == "s3" else 12))
    for t in cuts:
        Q = truncated(P, t)
        # a contract whose data stops at t is "ending" for Q; targets at t itself must still agree
        bad += int(np.abs(target(Q, k)[max(first, t - 40):t + 1] - W[max(first, t - 40):t + 1]).max() > 1e-9)
    print("causality: cuts", len(cuts), "mismatching", bad)
    r0 = e.simulate(P, W, EVERY[k], 0, START[k], trim=TRIM[k])[0]
    t = cuts[len(cuts) // 2]
    Q = copy.copy(P)
    Q.oo = P.oo.copy(); Q.oo[t:] = rng.normal(0, .05, Q.oo[t:].shape)
    r1 = e.simulate(Q, W, EVERY[k], 0, START[k], trim=TRIM[k])[0]
    print("scrambled future: max past change", np.abs(r1[:t] - r0[:t]).max())
    sh = []
    for seed in range(12):
        g = np.random.default_rng(100 + seed)
        Q = copy.copy(P); Q.oo = P.oo.copy()
        for d in range(s0, len(P.days)):
            i = np.where(P.rank[d - 1] <= (50 if k != "s2" else 150))[0]
            Q.oo[d, i] = P.oo[d, g.permutation(i)]
        r = e.books(Q, W, EVERY[k], START[k], trim=TRIM[k], fee=0, slip=(0, 0), fund=0)[0]
        sh.append(e.stats(r)["sharpe"])
    print("null world mean Sharpe %.3f SE %.3f" % (np.mean(sh), np.std(sh, ddof=1) / 12 ** .5))


if __name__ == "__main__":
    main(sys.argv[1])
