"""Amendment 18: second implementation of S1 and S2 written from 18d, sharing no code with a18_engine.
Differences on purpose: contracts are not split (a reused ticker just keeps its history but is dropped for 60 days after a
break), books are held as unit quantities of coin, wealth is marked in dollars, and every book is one Python dict.
Usage: python -m backtest.a18_check s1|s2"""
import glob
import os
import sys

import numpy as np
import pandas as pd

R = os.path.join(os.path.dirname(__file__), "data_local", "a18")
BAD = "PLTR INTC CRCL PAYP EWY EWJ COIN XPT XPD COPPER".split()


def load():
    px, f_in, f_day = [], {}, {}
    for p in glob.glob(R + "/bk/*.parquet"):
        s = os.path.basename(p)[:-8]
        if s[:-4] in BAD:
            continue
        d = pd.read_parquet(p)
        d = d[d.vol > 0].sort_values("ts")
        d["sym"] = s
        br = (d.ts.diff() >= pd.Timedelta(days=4)) | ((d.open / d.close.shift() - 1).abs() > .6)
        d["seq"] = br.cumsum()
        d["n"] = d.groupby("seq").cumcount() + 1
        px.append(d)
        q = pd.read_parquet(R + f"/bf/{s}.parquet") if os.path.exists(R + f"/bf/{s}.parquet") else None
        if q is not None and len(q):
            hr = q.ts.dt.round("h")
            f_day[s] = q.rate.groupby(hr.dt.normalize()).sum()
            f_in[s] = q.rate.groupby((hr - pd.Timedelta(minutes=1)).dt.normalize()).sum()
    return pd.concat(px), pd.DataFrame(f_day), pd.DataFrame(f_in)


def run(which):
    d, fday, fin = load()
    piv = lambda c: d.pivot(index="ts", columns="sym", values=c).sort_index()
    O, C, Q, A = piv("open"), piv("close"), piv("qv"), piv("n")
    idx, cols = O.index, O.columns
    fday, fin = fday.reindex(index=idx, columns=cols), fin.reindex(index=idx, columns=cols).fillna(0)
    last = {s: C[s].last_valid_index() for s in cols}
    brk = {(t, s) for s in cols for t in A.index[(A[s] == 1).to_numpy()]}
    med = Q.fillna(0).rolling(30).median()
    med = med.where(A >= 60)
    order = med.rank(axis=1, ascending=False, method="first")

    def weights_s1(t):
        u = order.loc[t]; u = list(u[u <= 50].index)
        i = idx.get_loc(t)
        fw = fday.iloc[i - 29:i + 1][u]
        cl = C.iloc[i - 30:i + 1][u].ffill(limit=2)
        sig = {}
        for L in (7, 14, 30):
            sig["c", L] = -fw.iloc[-L:].mean().where(fw.iloc[-L:].notna().sum() >= L - 2)
            sig["m", L] = (cl.iloc[-2] / cl.iloc[-1 - L] - 1)
        sig["x", 14] = sig["c", 14].rank(pct=True) + sig["m", 14].rank(pct=True)
        w = pd.Series(0.0, u)
        for x in sig.values():
            x = x.dropna().sort_values(kind="stable"); k = len(x) // 5
            if len(x) >= 20:
                w[x.index[-k:]] += .5 / k / 7; w[x.index[:k]] -= .5 / k / 7
        return w[w != 0].to_dict()

    m90 = Q.fillna(0).rolling(90).mean()
    pm, ps = fday.shift(1).rolling(90, min_periods=85).mean(), fday.shift(1).rolling(90, min_periods=85).std()
    Z = ((fday - pm) / ps.where(ps > 1e-9)).where((m90 >= 5e6) & (A >= 91))

    def weights_s2(t):
        x = Z.loc[t].dropna().sort_values(kind="stable"); k = len(x) // 10
        if len(x) < 20:
            return {}
        return {**{s: .5 / k for s in x.index[:k]}, **{s: -.5 / k for s in x.index[-k:]}}

    wf, every, start = (weights_s1, 7, "2020-08-01") if which == "s1" else (weights_s2, 3, "2020-06-17")
    s0 = idx.get_loc(pd.Timestamp(start, tz="UTC"))
    cache = {t: wf(t) for t in idx[s0 - 1:-1]}
    Of = O.bfill()
    Od, Cd, Ofd = O.to_dict("index"), C.to_dict("index"), Of.to_dict("index")
    fd, od = fin.to_dict("index"), order.to_dict("index")
    allr = []
    for b in range(every):
        cash, qty, tw, rets = 100.0, {}, {}, []
        for i in range(s0, len(idx)):
            t, y = idx[i], idx[i - 1]
            p = Ofd[t]
            val = {s: q * p[s] for s, q in qty.items()}
            eq = cash + sum(val.values()); e0 = eq
            if (i - s0) % every == b or i == s0:
                tw = {s: w for s, w in cache[y].items() if t <= last[s] and (t, s) not in brk}
                new = {s: w * eq for s, w in tw.items()}
            else:
                new = {s: (tw[s] * eq if which == "s1" and abs(v) > 1.5 * abs(tw[s]) * eq else v) for s, v in val.items()}
            for s in set(new) | set(val):
                dv = new.get(s, 0) - val.get(s, 0)
                cash -= dv + abs(dv) * (5e-4 + (.4e-4 if od[y][s] <= 10 else 1.5e-4))
            qty = {s: v / p[s] for s, v in new.items() if v}
            nxt = Ofd[idx[i + 1]] if i + 1 < len(idx) else None
            for s in list(qty):
                cash -= new[s] * fd[t][s]
                if last[s] == t or nxt is None or (idx[i + 1], s) in brk:      # contract over: out at the close
                    v = qty.pop(s) * Cd[t][s]
                    cash += v - (abs(v) * 6.5e-4 if nxt is not None else 0)
            eq1 = cash + sum(q * nxt[s] for s, q in qty.items()) if nxt is not None else cash
            rets.append(eq1 / e0 - 1)
        allr.append(rets)
    r = pd.Series(np.mean(allr, 0), idx[s0:])
    ref = pd.read_csv(R + f"/ret_{which}.csv", index_col=0).iloc[:, 0].to_numpy()
    print(which, "check Sharpe %.3f, mean %.3f/yr; engine %.3f, %.3f; correlation %.4f" % (
        r.mean() / r.std() * 365 ** .5, r.mean() * 365, ref.mean() / ref.std(ddof=1) * 365 ** .5, ref.mean() * 365, np.corrcoef(r, ref)[0, 1]))


if __name__ == "__main__":
    run(sys.argv[1])
