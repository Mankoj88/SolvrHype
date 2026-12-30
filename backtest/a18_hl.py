"""Amendment 18 stage 2: Hyperliquid's own candles and hourly funding (18f). Usage: a18_hl spreads | s1 | s2"""
import json
import sys
import time

import numpy as np
import pandas as pd

from backtest import a18_engine as e
from backtest.a12_data import exclusion_reason
from backtest.a16_engine import boot
from backtest.a18_data import post
from backtest.a18_gates import EVERY, TRIM


def spreads():
    """Half spreads of today's 50 most traded perps, 6 rounds; ranks by 24h volume. No return is read or stored."""
    m, c = post({"type": "metaAndAssetCtxs"})
    v = pd.Series({u["name"]: float(x["dayNtlVlm"]) for u, x in zip(m["universe"], c) if not u.get("isDelisted")})
    names = [n for n in v.sort_values(ascending=False).index if not exclusion_reason(n + "USDT")][:50]
    H = {n: [] for n in names}
    for _ in range(6):
        for n in names:
            b, a = post({"type": "l2Book", "coin": n})["levels"]
            b, a = float(b[0]["px"]), float(a[0]["px"])
            H[n].append((a - b) / (a + b) * 1e4)
            time.sleep(0.05)
    h = pd.DataFrame(H).mean()
    out = {"top10": float(h[:10].mean()), "rest": float(h[10:].mean()), "max": float(h.max()), "vol_rank50": float(v[names[-1]])}
    (e.ROOT / "hl_spreads.json").write_text(json.dumps(out))
    print(out, h.round(1).to_dict())


def main(k):
    P = e.Panel("hk", "hf", start="2023-05-01")
    keep = np.array([not exclusion_reason(n.split("#")[0] + "USDT") for n in P.names])
    P.qv = np.where(keep, P.qv, np.nan)
    if k == "s1":
        mem = P.universe(min_med=2.5e5)
        W = e.s1_target(P, mem)
    else:
        W = e.s2_target(P)
    sp = json.loads((e.ROOT / "hl_spreads.json").read_text())
    slip = (sp["top10"] / 1e4, sp["rest"] / 1e4)
    f0 = P.days[np.where(np.abs(W).sum(1) > 0)[0][0] + 1]
    start = max(pd.Timestamp("2024-01-01", tz="UTC"), f0)
    if k == "s1":
        mm = mem & (P.days >= start)[:, None]
        print("members without funding record: %.4f" % np.isnan(P.fsig[mm]).mean())
    kw = dict(trim=TRIM[k], fee=4.5e-4)
    r, comp, contrib, R = e.books(P, W, EVERY[k], start, slip=slip, detail=True, **kw)
    r.to_csv(e.ROOT / f"ret_hl_{k}.csv")
    b = boot(r)
    print("=====", k, "Hyperliquid", r.index[0].date(), r.index[-1].date(), len(r), "days; slip bp", np.round(np.array(slip) * 1e4, 2))
    print(e.line("PRIMARY", r, comp), " boot 5%% %.2f P(<=0) %.3f" % (np.percentile(b, 5), (b <= 0).mean()))
    B = pd.read_csv(e.ROOT / f"ret_{k}.csv", index_col=0, parse_dates=True).iloc[:, 0].reindex(r.index)
    cor = np.corrcoef(r, B)[0, 1]
    print(e.line("Binance, same days", B), " correlation %.3f" % cor)
    n = EVERY[k]
    WA = sum(np.vstack([np.zeros((i, W.shape[1])), W[:len(W) - i]]) for i in range(n)) / n
    acc = {}
    for cap, mo in ((1000, 10), (1000, 0), (300, 10)):
        q = e.simulate(P, WA, 1, 0, start, slip=slip, fee=4.5e-4, equity=cap, min_order=mo, detail=True)
        x = pd.Series(q[0], P.days)[start:]
        acc[cap, mo] = x
        print(e.line(f"one account USD {cap}, min order {mo}", x, q[1][-len(x):]), " worst intraday %.3f" % q[3].min())
    a = acc[1000, 10]
    s = lambda x: e.stats(x)["sharpe"]
    print("CONDITIONS", [bool(s(r) > 0), bool(s(a) > 0), bool(cor >= .4)], "STAGE 2:", "PASS" if s(r) > 0 and s(a) > 0 and cor >= .4 else "FAIL")
    print("--- report only")
    rs, cs, _, _ = e.books(P, W, n, start, slip=(5e-4, 5e-4), lag=1, **kw)
    print(e.line("stress slip 5bp + 1 day late", rs, cs))
    for y, g in a.groupby([a.index.year, (a.index.month - 1) // 3 + 1]):
        print(e.line(f"USD 1000 {y[0]} Q{y[1]}", g))
    print("USD 1000: P&L per year before VPS %.0f, after USD 132 of VPS %.0f" % (a.mean() * 365e3, a.mean() * 365e3 - 132))
    base = pd.Series(contrib.values, P.names).sort_values()
    print("worst / best coins", base.head(4).round(2).to_dict(), base.tail(4).round(2).to_dict())
    print("worst day %.3f, worst 30 days %.3f" % (a.min(), a.rolling(30).sum().min()))


if __name__ == "__main__":
    spreads() if sys.argv[1] == "spreads" else main(sys.argv[1])
