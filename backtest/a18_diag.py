"""Amendment 18, after stage 2: why does S1 earn on Binance and not on Hyperliquid? DIAGNOSTICS ONLY, nothing is selected here.
a  Binance prices and funding, Binance universe (reference)          b  same, only coins Hyperliquid listed at the time
c  Hyperliquid prices and universe, SIGNAL from Binance funding      d  Hyperliquid as registered"""
import numpy as np
import pandas as pd

from backtest import a18_engine as e
from backtest.a12_data import exclusion_reason

S = "2024-01-01"
B, H = e.Panel(), e.Panel("hk", "hf", start="2023-05-01")
hb = lambda n: ("k" + n[4:] if n.startswith("1000") and not n.startswith("1000000") else n)
bn = [hb(n.split("#")[0].removesuffix("USDT")) for n in B.names]
hn = [n.split("#")[0] for n in H.names]
off = len(B.days) - len(H.days)
live = {}
for j, n in enumerate(hn):
    live[n] = live.get(n, False) | H.alive[:, j]
listed = np.zeros_like(B.alive)
for j, n in enumerate(bn):
    if n in live:
        listed[off:, j] = live[n]


def show(tag, P, W, **k):
    r, c, _, _ = e.books(P, W, 7, S, trim=1.5, **k)
    print(e.line(tag, r, c), flush=True)
    return r


a = show("a Binance, own universe", B, e.s1_target(B))
q = B.qv
B.qv = np.where(listed, q, np.nan)
b = show("b Binance, coins HL lists", B, e.s1_target(B))
B.qv = q
fee = dict(fee=4.5e-4, slip=(.54e-4, 1.67e-4))
keep = np.array([not exclusion_reason(n + "USDT") for n in hn])
H.qv = np.where(keep, H.qv, np.nan)
mem = H.universe(min_med=2.5e5)
d = show("d HL as registered", H, e.s1_target(H, mem), **fee)
own = H.fsig.copy()
col = {}
for j, n in enumerate(bn):
    x = B.fsig[off:, j]
    col[n] = np.where(np.isnan(col[n]), x, col[n]) if n in col else x
bf = np.column_stack([col.get(n, np.full(len(H.days), np.nan)) for n in hn])
m2 = mem & (H.days >= pd.Timestamp(S, tz="UTC"))[:, None]
print("HL universe coin-days with Binance funding %.3f" % (~np.isnan(bf[m2])).mean())
H.fsig = np.where(np.isnan(bf), own, bf)
c = show("c HL, signal from Binance funding", H, e.s1_target(H, mem), **fee)
H.fsig = own
for n in e.s1_signals(H, mem):
    show("  HL only " + n, H, e.s1_target(H, mem, [n]), **fee)
print(pd.DataFrame(dict(a=a, b=b, c=c, d=d)).corr().round(2))
both = ~np.isnan(bf) & ~np.isnan(own) & m2
print("daily funding, same coin and day: HL mean %.5f Binance mean %.5f corr %.2f" % (own[both].mean(), bf[both].mean(), np.corrcoef(own[both], bf[both])[0, 1]))
