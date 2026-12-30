"""Amendment 19 (docs/backtest_preregistration.md, 19c-19d). Usage: python -m backtest.a19_run gates | stage1 | stage2"""
import copy
import json
import sys

import numpy as np
import pandas as pd

from backtest import a18_engine as e
from backtest.a16_engine import boot
from backtest.a19_data import hb, hl_universe

s = lambda x: e.stats(x)["sharpe"]


def retail(P):
    m = pd.read_parquet(e.ROOT / "metrics.parquet")
    m["ts"] = pd.to_datetime(m.day, utc=True)
    w = m.pivot(index="ts", columns="sym", values="retail").reindex(P.days)
    x = np.column_stack([w[n.split("#")[0]].to_numpy() if n.split("#")[0] in w else np.full(len(w), np.nan) for n in P.names])
    return np.where(P.alive, x, np.nan)


def r1_target(P, mem, ratio):
    sig = -pd.DataFrame(ratio).rolling(7, min_periods=5).mean().to_numpy()
    return e.ls_weights(sig, mem, 5)


def start_day(P, mem, ratio):
    sig = pd.DataFrame(ratio).rolling(7, min_periods=5).mean().to_numpy()
    n = (~np.isnan(sig) & mem).sum(1)
    return P.days[np.where(n >= 40)[0][0] + 1], n


def shift(W, k):
    return np.vstack([np.zeros((k, W.shape[1])), W[:-k]]) if k else W


def gates():
    P = e.Panel(); mem = P.universe(); q = retail(P); W = r1_target(P, mem, q)
    st, n = start_day(P, mem, q)
    print("start", st.date(), "members with ratio from start: min", n[P.days >= st].min(), "median", np.median(n[P.days >= st]))
    rng = np.random.default_rng(5); bad = 0
    s0 = P.days.get_loc(st)
    for t in rng.integers(s0 + 30, len(P.days) - 5, 12):
        Q = copy.copy(P)
        for a in ("o", "h", "l", "c", "v", "qv", "fsig", "fpay"):
            x = getattr(P, a).copy(); x[t + 1:] = np.nan; setattr(Q, a, x)
        Q.prep(); qq = q.copy(); qq[t + 1:] = np.nan
        bad += int(np.abs(r1_target(Q, Q.universe(), np.where(Q.alive, qq, np.nan))[s0:t + 1] - W[s0:t + 1]).max() > 1e-9)
    print("causality: mismatching cuts", bad, "of 12")
    sh = []
    for seed in range(12):
        g = np.random.default_rng(300 + seed); Q = copy.copy(P); Q.oo = P.oo.copy()
        for d in range(s0, len(P.days)):
            i = np.where(P.rank[d - 1] <= 50)[0]; Q.oo[d, i] = P.oo[d, g.permutation(i)]
        sh.append(s(e.books(Q, W, 7, st, trim=1.5, fee=0, slip=(0, 0), fund=0)[0]))
    print("null world mean Sharpe %.3f SE %.3f" % (np.mean(sh), np.std(sh, ddof=1) / 12 ** .5))


def stage1():
    P = e.Panel(); mem = P.universe(); q = retail(P)
    st, _ = start_day(P, mem, q)
    W1, WS = r1_target(P, mem, q), e.s1_target(P, mem)
    R = {}
    for name, W in (("R1 retail", W1), ("R2 blend", (W1 + WS) / 2)):
        r, comp, con, _ = e.books(P, W, 7, st, trim=1.5)
        R[name] = r; b = boot(r, B=20000); h = len(r) // 2
        print("=====", name, r.index[0].date(), r.index[-1].date(), len(r)); print(e.line("PRIMARY", r, comp))
        lb = np.percentile(b, 100 * .05 / 6); print("  boot 0.83%% %.3f 5%% %.3f P(<=0) %.4f" % (lb, np.percentile(b, 5), (b <= 0).mean()))
        rs, cs, _, _ = e.books(P, W, 7, st, trim=1.5, slip=(5e-4, 5e-4), lag=1)
        base = pd.Series(con.values, [n.split("#")[0] for n in P.names]).groupby(level=0).sum().sort_values()
        W2 = W.copy(); W2[:, [n.split("#")[0] == base.index[-1] for n in P.names]] = 0
        rx = e.books(P, W2, 7, st, trim=1.5)[0]; rec = r["2024-01-01":]
        for t, x in (("half1", r[:h]), ("half2", r[h:]), ("STRESS", rs), ("without " + base.index[-1], rx), ("2024-01..2026-03", rec)):
            print(e.line(t, x))
        c = [lb > 0, s(r[:h]) > 0 and s(r[h:]) > 0, s(rs) > 0, s(rx) > 0, s(rec) > 0]
        print("CONDITIONS", [bool(x) for x in c], "STAGE 1:", "PASS" if all(c) else "FAIL")
        for y, g in r.groupby(r.index.year):
            print(e.line("  " + str(y), g, comp[r.index.year == y]))
    r = e.books(P, WS, 7, st, trim=1.5)[0]
    print(e.line("S1 same days", r), " corr with R1 %.2f" % np.corrcoef(r, R["R1 retail"])[0, 1])
    full = pd.read_csv(e.ROOT / "ret_s1.csv", index_col=0).iloc[:, 0]
    print("R3 long history = S1: 0.83%% bound %.3f" % np.percentile(boot(full, B=20000), 100 * .05 / 6))


def to_hl(W, B, H):
    out, off = np.zeros((len(H.days), len(H.names))), len(B.days) - len(H.days)
    ix = {}
    for j, n in enumerate(H.names):
        ix.setdefault(n.split("#")[0], []).append(j)
    for j, n in enumerate(B.names):
        for k in ix.get(hb(n.split("#")[0].removesuffix("USDT")), []):
            out[:, k] += np.where(H.alive[:, k], W[off:, j], 0)
    return out


def stage2(equity=1000.0):
    B, H = e.Panel(), e.Panel("hk", "hf", start="2023-05-01")
    mem = hl_universe(B, H); q = retail(B)
    H.universe()                                               # ranks for the slippage tier
    sp = json.loads((e.ROOT / "hl_spreads.json").read_text()); slip = (sp["top10"] / 1e4, sp["rest"] / 1e4)
    W1, WS = to_hl(r1_target(B, mem, q), B, H), to_hl(e.s1_target(B, mem), B, H)
    st = "2024-01-01"
    print("names in universe per day, min/median", int(mem[B.days >= st].sum(1).min()), int(np.median(mem[B.days >= st].sum(1))))
    out = {}
    for name, W in (("R1 retail", shift(W1, 1)), ("R2 blend", (shift(W1, 1) + WS) / 2), ("R3 transfer", WS)):
        A = np.mean([shift(W, k) for k in range(7)], 0)
        run = lambda **k: (lambda z: (pd.Series(z[0], H.days)[st:], z[1][H.days >= st], z[3], z[2]))(
            e.simulate(H, A, 1, 0, st, **{**dict(fee=4.5e-4, slip=slip, equity=equity, min_order=10, detail=True), **k}))
        r, comp, worst, con = run(); out[name] = r
        rs, cs, _, _ = run(slip=(5e-4, 5e-4), lag=1); h = len(r) // 2; b = boot(r)
        print("=====", name, "USD %.0f on Hyperliquid" % equity); print(e.line("PRIMARY", r, comp), " boot 5%% %.2f P(<=0) %.3f" % (np.percentile(b, 5), (b <= 0).mean()))
        print(e.line("half1", r[:h])); print(e.line("half2", r[h:])); print(e.line("STRESS", rs, cs))
        usd = r.mean() * 365 * equity
        c = [s(r) >= .7, s(r[:h]) > 0 and s(r[h:]) > 0, usd > 132, s(rs) > 0]
        print("CONDITIONS", [bool(x) for x in c], "STAGE 2:", "PASS" if all(c) else "FAIL", " USD/yr %.0f, after VPS %.0f" % (usd, usd - 132))
        x = run(min_order=0)[0]; print(e.line("  no minimum order", x))
        for (y, k), g in r.groupby([r.index.year, (r.index.month - 1) // 3 + 1]):
            print(f"  {y}Q{k} {g.sum():+.3f}", end="")
        c0 = pd.Series(con, H.names).sort_values()
        print("\n  worst day %.3f worst 30d %.3f worst intraday %.3f" % (r.min(), r.rolling(30).sum().min(), worst.min()), c0.head(3).round(2).to_dict(), c0.tail(3).round(2).to_dict())
    print(pd.DataFrame(out).corr().round(2))


if __name__ == "__main__":
    {"gates": gates, "stage1": stage1, "stage2": stage2}[sys.argv[1]]()
