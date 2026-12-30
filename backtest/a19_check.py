"""Amendment 19 diagnostics, after the result, nothing selected: is the Hyperliquid failure real or a mapping fault?"""
import numpy as np
import pandas as pd

from backtest import a18_engine as e
from backtest import a19_run as r
from backtest.a19_data import hb, hl_universe

B, H = e.Panel(), e.Panel("hk", "hf", start="2023-05-01")
q = r.retail(B); mt = B.universe(); mh = hl_universe(B, H); B.universe()
st = "2024-01-01"; off = len(B.days) - len(H.days)
for n, f in (("R1", lambda m: r.r1_target(B, m, q)), ("S1", lambda m: e.s1_target(B, m))):
    print(e.line(n + " Binance, own top 50", e.books(B, f(mt), 7, st, trim=1.5)[0]))
    print(e.line(n + " Binance, HL-listed top 50", e.books(B, f(mh), 7, st, trim=1.5)[0]))
# same coin, same day: open-to-open returns must agree on both exchanges
W = r.to_hl(np.where(mh, 1.0, 0.0), B, H); i0 = H.days.get_loc(pd.Timestamp(st, tz="UTC"))
print("coin-days in universe %d, mapped %d" % (mh[off + i0:].sum(), (W[i0:] > 0).sum()))
by = {}
for j, n in enumerate(H.names):
    by.setdefault(n.split("#")[0], []).append(j)
c = []
for j, n in enumerate(B.names):
    for k in by.get(hb(n.split("#")[0].removesuffix("USDT")), []):
        ok = mh[off:, j] & H.alive[:, k]; ok[:i0] = False
        x, y = B.oo[off:, j][ok], H.oo[:, k][ok]; g = np.isfinite(x) & np.isfinite(y)
        if g.sum() > 30:
            c.append((n, g.sum(), np.corrcoef(x[g], y[g])[0, 1], np.abs(x[g] - y[g]).mean()))
c = pd.DataFrame(c, columns=["coin", "days", "corr", "absdiff"])
print("pairs", len(c), "median corr %.4f, below 0.98: %d" % (c["corr"].median(), (c["corr"] < .98).sum()))
print(c.sort_values("corr").head(8).to_string())
