"""Amendment 20 (docs/backtest_preregistration.md): hedged funding gap, one leg on Hyperliquid, one on Binance."""
import json

import numpy as np
import pandas as pd

from backtest import a18_engine as e
from backtest.a16_engine import boot
from backtest.a19_data import hb, hl_universe

ST = pd.Timestamp("2024-01-01", tz="UTC")


def load():
    """Both venues on one (day, Binance contract) grid. A Hyperliquid contract is joined by base name."""
    B, H = e.Panel(), e.Panel("hk", "hf", start="2023-05-01")
    mem = hl_universe(B, H); rk = B.rank; off = len(B.days) - len(H.days)
    by = {}
    for j, n in enumerate(H.names):
        by.setdefault(n.split("#")[0], []).append(j)
    out = {k: np.full((len(H.days), len(B.names)), np.nan) for k in ("o", "h", "l", "c", "fsig", "fpay", "oo")}
    alive = np.zeros((len(H.days), len(B.names)), bool); ends = alive.copy()
    for j, n in enumerate(B.names):
        for k in by.get(hb(n.split("#")[0].removesuffix("USDT")), []):
            a = H.alive[:, k]
            for f in out:
                out[f][a, j] = getattr(H, f)[a, k]
            alive[a, j] = True; ends[:, j] |= H.ends[:, k]
    b = {k: getattr(B, k)[off:] for k in out}
    al = alive & B.alive[off:]
    keep = al.any(0)
    D = dict(days=H.days, mem=(mem[off:] & al)[:, keep], rank=rk[off:][:, keep], alive=al[:, keep],
             end=(ends | B.ends[off:])[:, keep], names=[n for n, k in zip(B.names, keep) if k])
    D["H"] = {k: v[:, keep] for k, v in out.items()}; D["B"] = {k: v[:, keep] for k, v in b.items()}
    return D


def gap(D):
    g = pd.DataFrame(np.where(D["alive"], D["H"]["fsig"] - D["B"]["fsig"], np.nan))
    return g.rolling(30, min_periods=28).mean().to_numpy()


def decide(D, rule, g=None):
    """S[t]: +1 = short Hyperliquid / long Binance, -1 the reverse, held after the close of day t."""
    g = gap(D) if g is None else g
    T, N = g.shape; S = np.zeros((T, N)); cur = np.zeros(N)
    for t in range(T):
        ok = D["mem"][t] & ~np.isnan(g[t]) & D["alive"][t] & ~D["end"][t]
        if rule == "F1":
            a = np.where(ok, np.abs(np.nan_to_num(g[t])), -1); o = np.argsort(-a, kind="stable")
            pos = np.empty(N, int); pos[o] = np.arange(1, N + 1)
            cur = np.where(ok & (pos <= 20) & (a >= 5e-5) & (np.sign(np.nan_to_num(g[t])) == cur), cur, 0)
            for j in o:
                if (cur != 0).sum() >= 10 or a[j] < 2e-4:
                    break
                if cur[j] == 0:
                    cur[j] = np.sign(g[t, j])
        else:
            r = np.where(ok, D["rank"][t], 1e9); cur = np.where(r <= 15, cur, 0); cur = np.where(ok, cur, 0)
            for j in np.argsort(r, kind="stable"):
                if (cur != 0).sum() >= 10 or r[j] > 10:
                    break
                cur[j] = 1
        S[t] = cur
    return S


def simulate(D, S, slipH, slipB=(0.4e-4, 1.5e-4), lag=0, equity=1000.0, start=ST):
    H, B = D["H"], D["B"]; T, N = S.shape; s0 = D["days"].get_loc(start)
    eh = eb = equity / 2; qh = np.zeros(N); qb = np.zeros(N); rows = []; con = np.zeros(N); moves = liq = trades = 0
    z = np.nan_to_num
    for t in range(s0, T):
        eq0 = eh + eb; cost = 0.0
        if min(eh, eb) < .35 * eq0:
            eh = eb = (eq0 - 2) / 2; cost += 2; moves += 1
        tgt = (eh + eb) / 10
        want = np.where(D["alive"][t], S[t - 1 - lag], 0)
        nh = np.where(want == 0, 0, np.where(np.sign(-qh) == want, np.where(np.abs(qh) > 1.5 * tgt, -want * tgt, qh), -want * tgt))
        ratio = np.divide(nh, qh, out=np.zeros(N), where=qh != 0)
        nb = np.where(nh == qh, qb, np.where((qh != 0) & (np.sign(nh) == np.sign(qh)), qb * ratio, -nh))
        top = D["rank"][t - 1] <= 10
        dh, db = np.abs(nh - qh), np.abs(nb - qb); trades += (dh > 0).sum()
        ch, cb = dh * (4.5e-4 + np.where(top, *slipH)), db * (5e-4 + np.where(top, *slipB))
        # the day's worst prices, all at once
        wh = np.where(nh > 0, H["l"][t], H["h"][t]) / H["o"][t] - 1; wb = np.where(nb > 0, B["l"][t], B["h"][t]) / B["o"][t] - 1
        for q, w, x, c in ((nh, wh, eh, ch), (nb, wb, eb, cb)):
            liq += (x - c.sum() + (q * z(w)).sum()) < .05 * np.abs(q).sum()
        ph, pb = nh * z(H["oo"][t]), nb * z(B["oo"][t])
        fh, fb = -nh * z(H["fpay"][t]), -nb * z(B["fpay"][t])
        vh, vb = nh + ph, nb + pb; en = D["end"][t]
        ch = ch + np.where(en, np.abs(vh) * (4.5e-4 + slipH[1]), 0); cb = cb + np.where(en, np.abs(vb) * (5e-4 + slipB[1]), 0)
        eh += (ph + fh - ch).sum(); eb += (pb + fb - cb).sum()
        qh, qb = np.where(en, 0, vh), np.where(en, 0, vb)
        con += ph + pb + fh + fb - ch - cb
        rows.append(((eh + eb) / eq0 - 1, (ph + pb).sum() / eq0, (fh + fb).sum() / eq0, -(cost + (ch + cb).sum()) / eq0, (nh != 0).sum(), np.abs(nh).sum() / eq0))
    r = pd.DataFrame(rows, D["days"][s0:], columns=["r", "basis", "fund", "cost", "pairs", "gross"])
    return r, dict(liq=int(liq), moves=moves, trades=int(trades), con=pd.Series(con, D["names"]).sort_values())


def main():
    D = load(); sp = json.loads((e.ROOT / "hl_spreads.json").read_text()); slip = (sp["top10"] / 1e4, sp["rest"] / 1e4)
    s = lambda x: e.stats(x)["sharpe"]
    g = gap(D); rng = np.random.default_rng(3); bad = 0
    for rule in ("F1", "F2"):                                      # causality gate
        S = decide(D, rule, g)
        for t in rng.integers(300, len(D["days"]) - 5, 6):
            D2 = {**D, "H": {k: v.copy() for k, v in D["H"].items()}, "mem": D["mem"].copy(), "rank": D["rank"].copy()}
            p = rng.permutation(g.shape[1]); D2["H"]["fsig"][t + 1:] = D["H"]["fsig"][t + 1:][:, p]; D2["mem"][t + 1:] = D["mem"][t + 1:][:, p]
            bad += np.abs(decide(D2, rule)[:t + 1] - S[:t + 1]).max() > 0
    print("causality mismatches", bad, "of 12")
    for rule in ("F1", "F2"):
        S = decide(D, rule, g); d, i = simulate(D, S, slip); r = d.r
        x, xi = simulate(D, S, (5e-4, 5e-4), (5e-4, 5e-4), lag=1); b = boot(r, B=20000); h = len(r) // 2
        print("=====", rule, "pairs held", round(d.pairs.mean(), 1), "gross per leg", round(d.gross.mean(), 2), "moves", i["moves"], "leg changes", i["trades"])
        print(e.line("PRIMARY", r), "basis %+.3f fund %+.3f cost %+.3f" % tuple(d[["basis", "fund", "cost"]].mean() * 365))
        lb = np.percentile(b, 100 * .05 / 8); print("  boot 0.63%% %.2f 5%% %.2f P(<=0) %.4f" % (lb, np.percentile(b, 5), (b <= 0).mean()))
        for n, y in (("half1", r[:h]), ("half2", r[h:]), ("last 12 months", r[-365:]), ("STRESS", x.r)):
            print(e.line(n, y))
        c = [lb > 0, r[:h].mean() > 0 and r[h:].mean() > 0, r[-365:].mean() > 0, x.r.mean() > 0, i["liq"] == 0]
        usd = r.mean() * 365 * 1000
        print("EDGE", [bool(k) for k in c], "PASS" if all(c) else "FAIL", " MONEY USD/yr %.0f %s, liquidations %d (stress %d)" % (usd, "PASS" if usd > 132 else "FAIL", i["liq"], xi["liq"]))
        print("  break-even capital USD %.0f" % (132 / (usd / 1000)) if usd > 0 else "  no break-even")
        q = r.groupby(r.index.year * 10 + r.index.quarter).sum(); print("  quarters", {int(k): round(v, 3) for k, v in q.items()})
        print("  worst day %.4f; coins" % r.min(), i["con"].head(4).round(1).to_dict(), i["con"].tail(4).round(1).to_dict())
        d.to_csv(e.ROOT / f"ret_a20_{rule}.csv")


if __name__ == "__main__":
    main()
