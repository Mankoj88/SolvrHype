"""Amendment 20: recomputation from the raw files, pair by pair, without a18_engine's returns or a20's simulator.
Only the position list (who was held when) is taken from a20_run. Fixed USD 100 legs, no compounding, no transfers."""
import json

import numpy as np
import pandas as pd

from backtest import a18_engine as e
from backtest import a20_run as r
from backtest.a19_data import hb

D = r.load(); days = D["days"]; sp = json.loads((e.ROOT / "hl_spreads.json").read_text())
raw = lambda d, s: pd.read_parquet(e.ROOT / d / f"{s}.parquet").set_index("ts").sort_index()
cache = {}
for rule in ("F1", "F2"):
    S = r.decide(D, rule); tot = dict(basis=0.0, fund=0.0, cost=0.0); n = 0; by = {}
    s0 = days.get_loc(r.ST)
    for j, name in enumerate(D["names"]):
        b = name.split("#")[0]; h = hb(b.removesuffix("USDT")); x = S[s0 - 1:-1, j]; t = 0
        while t < len(x):
            if x[t] == 0:
                t += 1; continue
            u = t
            while u < len(x) and x[u] == x[t]:
                u += 1
            a, z = days[s0 + t], (days[s0 + u] if s0 + u < len(days) else e.CUT)
            if b not in cache:
                cache[b] = raw("hk", h), raw("bk", b), raw("hf", h), raw("bf", b)
            hk, bk, hf, bf = cache[b]
            at = lambda k: (k.open[a], k.open[z] if z in k.index else k.close[k.index < z].iloc[-1])
            (h0, h1), (b0, b1) = at(hk), at(bk); d = x[t]
            fh = hf[(hf.index > a + pd.Timedelta(minutes=1)) & (hf.index <= z + pd.Timedelta(minutes=1))].rate
            fb = bf[(bf.index > a + pd.Timedelta(minutes=1)) & (bf.index <= z + pd.Timedelta(minutes=1))].rate
            # funding is paid on the value of the day: scale by that day's open
            sh = (hk.open.reindex(fh.index.floor("D"), method="ffill").to_numpy() / h0 * fh.to_numpy()).sum()
            sb = (bk.open.reindex(fb.index.floor("D"), method="ffill").to_numpy() / b0 * fb.to_numpy()).sum()
            leg = 100.0
            ba, fu = d * leg * ((b1 / b0) - (h1 / h0)), d * leg * (sh - sb)
            co = leg * (1 + h1 / h0) * (4.5e-4 + sp["rest"] / 1e4) + leg * (1 + b1 / b0) * (5e-4 + 1.5e-4)
            tot["basis"] += ba; tot["fund"] += fu; tot["cost"] -= co; n += 1; by[b] = by.get(b, 0) + ba + fu - co; t = u
    y = (len(days) - s0) / 365
    print(rule, "episodes", n, "USD a year on fixed 100 legs:", {k: round(v / y, 1) for k, v in tot.items()}, "net %.1f" % (sum(tot.values()) / y), "coins positive %d of %d" % (sum(v > 0 for v in by.values()), len(by)))
# when was F1 liquidated, and how far is F2's account from it
slip = (sp["top10"] / 1e4, sp["rest"] / 1e4)
for rule in ("F1", "F2"):
    S = r.decide(D, rule)
    q = S[s0 - 1:-1]; H, B = D["H"], D["B"]
    hh = np.nan_to_num(np.where(q > 0, H["h"][s0:] / H["o"][s0:] - 1, 1 - H["l"][s0:] / H["o"][s0:]) * (q != 0)).sum(1) / 10
    bb = np.nan_to_num(np.where(q > 0, 1 - B["l"][s0:] / B["o"][s0:], B["h"][s0:] / B["o"][s0:] - 1) * (q != 0)).sum(1) / 10
    for n_, v in (("Hyperliquid", hh), ("Binance", bb)):
        k = np.argsort(-v)[:3]; print(rule, n_, "worst one-day loss of equity:", [(str(days[s0 + i].date()), round(float(v[i]), 3)) for i in k])
