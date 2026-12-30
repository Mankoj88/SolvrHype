"""Amendment 17 stage 1. `python -m backtest.a17_study` prints DISCOVERY only; CONFIRMATION is only counted."""
import json

import numpy as np
import pandas as pd

from backtest.a17_data import H1, ROOT, yahoo

H = 3600_000


def ms(day, hh, mm=0):
    return int(pd.Timestamp(f"{day} {hh:02d}:{mm:02d}", tz="America/New_York").timestamp() * 1000)


def table():
    meta = json.loads((ROOT / "meta.json").read_text()); bk = pd.read_csv(ROOT / "books.csv").groupby("coin").half_spread.median()
    rows, mism = [], {}
    cal = {pd.Timestamp(t, unit="s", tz="UTC").tz_convert("America/New_York").date() for t in yahoo("NVDA")["timestamp"]}
    for c, info in meta.items():
        y = yahoo(c.split(":")[1]); q = y["indicators"]["quote"][0]["close"]
        close = {pd.Timestamp(t, unit="s", tz="UTC").tz_convert("America/New_York").date(): v for t, v in zip(y["timestamp"], q) if v}
        f = lambda iv: pd.read_parquet(ROOT / iv / (c.replace(":", "__") + ".parquet")).set_index("t")
        d1, k = f("1d"), {"1h": f("1h"), "4h": f("4h")}
        vol = (d1.v * d1.c); vol.index = pd.to_datetime(vol.index, unit="ms", utc=True)
        for fri in pd.date_range("2025-10-03", "2026-12-25", freq="W-FRI"):
            mon = fri + pd.Timedelta(days=3)
            if fri.date() not in cal or mon.date() not in cal: continue
            sun = (fri + pd.Timedelta(days=2)).date()
            if ms(fri.date(), 16) >= H1 + 86400000:
                iv, st, tf, te, tx = "1h", H, ms(fri.date(), 16), ms(sun, 20), ms(mon.date(), 10)
            else:
                u = lambda d, h: int((pd.Timestamp(d, tz="UTC") + pd.Timedelta(hours=h)).timestamp() * 1000)
                iv, st, tf, te, tx = "4h", 4 * H, u(fri.date(), 20), u(mon.date(), 0), u(mon.date(), 16)
            b = k[iv]
            if not all(t in b.index for t in (tf, te - st, te, tx)): continue
            v = vol[vol.index < pd.Timestamp(fri.date(), tz="UTC")].tail(30)
            if len(v) < 15 or v.median() < 1e6: continue
            pf = b.o[tf]; k0 = np.log(pf / close[fri.date()]) if fri.date() in close else np.nan
            mism.setdefault(c, []).append(abs(k0))
            rows.append(dict(coin=c, fri=fri, iv=iv, k0=k0, m=np.log(b.c[te - st] / pf), y=np.log(b.o[tx] / b.o[te]),
                             ret=b.o[tx] / b.o[te] - 1, fee=0.00009 if info["growth"] else 0.0009, hs=bk.get(c, bk.median())))
    d = pd.DataFrame(rows); bad = [c for c, v in mism.items() if not np.nanmedian(v) < .03]
    print("dropped as another instrument:", bad)
    return d[~d.coin.isin(bad) & (d.k0.abs() < .05)].reset_index(drop=True)


def fit(d):
    X = np.column_stack([np.ones(len(d)), d.m]); XX = np.linalg.inv(X.T @ X); b = XX @ X.T @ d.y; e = d.y - X @ b
    S = sum(np.outer(g, g) for g in [(X[i] * e.to_numpy()[i][:, None]).sum(0) for i in d.groupby("fri").indices.values()])
    return b, np.sqrt(np.diag(XX @ S @ XX))


def rule(d, b, spread=1.0, thr=.01):
    t = d[d.m.abs() >= thr]; r = np.sign(b * t.m) * t.ret - 2 * t.fee - 2 * t.hs * spread
    w = r.groupby(t.fri).mean(); g = np.random.default_rng(42); x = w.to_numpy()
    bs = x[g.integers(0, len(x), (10000, len(x)))].mean(1)
    gross = (np.sign(b * t.m) * t.ret).groupby(t.fri).mean().mean()
    return dict(trades=len(t), weekends=len(w), gross_bp=gross * 1e4, net_bp=w.mean() * 1e4, lo95_bp=np.percentile(bs, 5) * 1e4, hi95_bp=np.percentile(bs, 95) * 1e4, win=(w > 0).mean())


def main():
    d = table(); we = sorted(d.fri.unique()); n = int(np.floor(.6 * len(we))); D = d[d.fri.isin(we[:n])]
    print(f"weekends {len(we)}; discovery {n} ({we[0]:%F}..{we[n-1]:%F}), confirmation {len(we)-n} (unread); rows {len(d)}, discovery rows {len(D)}, coins {D.coin.nunique()}")
    b, se = fit(D); print(f"b = {b[1]:+.4f} (se {se[1]:.4f}, t {b[1]/se[1]:+.2f}); intercept {b[0]*1e4:+.1f} bp")
    print("median cost bp round trip: fee", round(2e4 * D.fee.median(), 1), "spread", round(2e4 * D.hs.median(), 1))
    r = rule(D, b[1]); print("RULE", {k: round(v, 2) for k, v in r.items()}); print("3x spread", {k: round(v, 2) for k, v in rule(D, b[1], 3).items()})
    print("PASS" if r["net_bp"] > 0 and r["lo95_bp"] > 0 and r["weekends"] >= 20 and r["trades"] >= 100 else "FAIL")
    d.to_parquet(ROOT / "table.parquet")


if __name__ == "__main__":
    main()
