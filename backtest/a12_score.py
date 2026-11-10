"""Amendment 12 scorer — docs/backtest_preregistration.md 12h (statistics, condition 1) and 12i
(selection). Reads backtest/output/a12/runs/ and placebo/ (written by backtest/a12_engine.py).

  python -m backtest.a12_score power    REPORTED FIRST (12h): the Sharpe the max-of-N test requires (c),
                                        the DSR > 0.95 bar, and each one's power at true net Sharpe
                                        1.0 and 1.5 -> backtest/output/a12/power_block.txt. Nothing
                                        about any configuration's mean, Sharpe or P&L is printed.
  python -m backtest.a12_score report   the full 12i report (refuses until power_block.txt exists)
                                        -> backtest/output/a12/report.txt and report.json

Condition 1 (12h): stationary bootstrap (Politis-Romano), mean block 10 days, B = 5,000, seed 42,
one sequence of day indices per replication shared by every configuration. Hansen (2005) SPA_c
recentring: g_k = mean_k if mean_k >= -A_k else 0, A_k = sqrt(omega_k^2 * 2 ln ln n / n), omega_k^2 =
n x the bootstrap variance of configuration k's resampled mean. Null maximum M*_b = max_k
(resampled mean - g_k) / resampled SD; c = the 95th percentile of M*_b; condition 1 holds for k iff
its Sharpe (non-annualised) > c.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import norm

from backtest import a12_engine as en

OUT = en.OUT
RUNS = OUT / "runs"
PLAC = OUT / "placebo"
B_BOOT = 5000
BLOCK = 10.0
SEED = 42
G = 0.5772156649015329


# ------------------------------------------------------------------------------------- data

def window():
    return json.loads((en.A12 / "window.json").read_text(encoding="utf-8"))


def e_slice():
    win = window()
    d_m0 = int(en.day_num([pd.Timestamp(win["m0"], tz="UTC")])[0])
    d_e0 = int(en.day_num([pd.Timestamp(win["E0"], tz="UTC")])[0])
    d_end = int(en.day_num([en.CUTOFF])[0])
    return d_e0 - d_m0, d_end - d_m0, win


def load(cfg) -> dict:
    z = np.load(RUNS / (en.safe(cfg.cid) + ".npz"))
    meta = json.loads((RUNS / (en.safe(cfg.cid) + ".json")).read_text(encoding="utf-8"))
    a, b, _ = e_slice()
    return {"net": z["net"][a:b], "cost": z["cost"][a:b], "contrib": z["contrib"], "meta": meta}


def stationary_indices(n: int, B: int, mean_block: float, rng: np.random.Generator) -> np.ndarray:
    p = 1.0 / mean_block
    idx = np.empty((B, n), np.int64)
    idx[:, 0] = rng.integers(0, n, B)
    jump = rng.random((B, n)) < p
    fresh = rng.integers(0, n, (B, n))
    for t in range(1, n):
        idx[:, t] = np.where(jump[:, t], fresh[:, t], (idx[:, t - 1] + 1) % n)
    return idx


def boot_moments(R: np.ndarray, idx: np.ndarray, chunk: int = 20) -> tuple[np.ndarray, np.ndarray]:
    """Resampled means and SDs: (B, N) each."""
    B = idx.shape[0]
    N = R.shape[0]
    mu, sd = np.empty((B, N)), np.empty((B, N))
    for b0 in range(0, B, chunk):
        x = R[:, idx[b0:b0 + chunk]]                      # (N, c, n)
        mu[b0:b0 + chunk] = x.mean(axis=2).T
        sd[b0:b0 + chunk] = x.std(axis=2).T
    return mu, sd


def max_test(R: np.ndarray, mom: tuple, recentre: str) -> dict:
    n = R.shape[1]
    mbar = R.mean(axis=1)
    mu, sd = mom
    omega2 = n * mu.var(axis=0)
    A = np.sqrt(omega2 * 2 * math.log(math.log(n)) / n)
    g = mbar.copy() if recentre == "rc" else np.where(mbar >= -A, mbar, 0.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        null_sr = np.where(sd > 0, (mu - g) / sd, -np.inf)
        boot_sr = np.where(sd > 0, mu / sd, np.nan)
    M = null_sr.max(axis=1)
    return {"c": float(np.quantile(M, 0.95)), "mean_max": float(M.mean()),
            "n_very_poor": int((mbar < -A).sum()), "V0": float(np.nanvar(boot_sr, axis=0).mean())}


def moments(x: np.ndarray) -> tuple[float, float, float]:
    sr = x.mean() / x.std() if x.std() > 0 else 0.0
    z = (x - x.mean()) / (x.std() if x.std() > 0 else 1.0)
    return sr, float((z ** 3).mean()), float((z ** 4).mean())


def dsr_bar(sr0: float, n: int, g3: float, g4: float) -> float:
    """Per-day Sharpe at which DSR = 0.95."""
    lo, hi = sr0, sr0 + 1.0
    for _ in range(200):
        m = (lo + hi) / 2
        z = (m - sr0) * math.sqrt(n - 1) / math.sqrt(max(1 - g3 * m + (g4 - 1) / 4 * m * m, 1e-12))
        lo, hi = (m, hi) if z < norm.ppf(0.95) else (lo, m)
    return (lo + hi) / 2


def power(bar_d: float, s_ann: float, n: int, g3: float, g4: float) -> float:
    s = s_ann / math.sqrt(365.0)
    se = math.sqrt(max(1 - g3 * s + (g4 - 1) / 4 * s * s, 1e-12) / (n - 1))
    return float(1 - norm.cdf((bar_d - s) / se))


def main_matrix():
    cfgs, veto = en.all_configs()
    runs = {c.cid: load(c) for c in cfgs}
    R = np.vstack([runs[c.cid]["net"] for c in cfgs])
    return cfgs, veto, runs, R


# ---------------------------------------------------------------------------------- power

def cmd_power(_a) -> None:
    cfgs, _veto, _runs, R = main_matrix()
    n = R.shape[1]
    rng = np.random.default_rng(SEED)
    mom = boot_moments(R, stationary_indices(n, B_BOOT, BLOCK, rng))
    spa = max_test(R, mom, "spa")
    rc = max_test(R, mom, "rc")
    g3s, g4s = zip(*[moments(r)[1:] for r in R])
    g3, g4 = float(np.median(g3s)), float(np.median(g4s))
    dbar = dsr_bar(rc["mean_max"], n, g3, g4)
    ann = math.sqrt(365.0)
    neff = math.log(0.95) / math.log(norm.cdf(spa["c"] / math.sqrt(spa["V0"])))
    block = {
        "n_days": n, "N": len(cfgs), "bootstrap": {"B": B_BOOT, "mean_block_days": BLOCK, "seed": SEED},
        "max_test_c_annual": spa["c"] * ann, "very_poor_configs_kept_at_their_mean": spa["n_very_poor"],
        "dsr_bar_annual": dbar * ann, "dsr_sr0_annual": rc["mean_max"] * ann,
        "median_skew": g3, "median_kurtosis": g4, "N_eff_implied_by_c": neff,
        "power": {f"true_{s}": {"max_test": power(spa["c"], s, n, g3, g4), "dsr": power(dbar, s, n, g3, g4)}
                  for s in (1.0, 1.5)}}
    txt = [
        "AMENDMENT 12 — BAR AND POWER (12h), written before any configuration's mean, Sharpe or P&L "
        "is printed",
        f"E: {n} days; N = {len(cfgs)} configurations; stationary bootstrap B = {B_BOOT}, mean block "
        f"{BLOCK:.0f} days, seed {SEED}",
        "",
        f"Max-of-N test (SPA_c recentring): required annualised net Sharpe c = {block['max_test_c_annual']:.3f}"
        f"   ({spa['n_very_poor']} configurations significantly negative, kept at their mean)",
        f"   power at true net Sharpe 1.0: {block['power']['true_1.0']['max_test']:.1%}   "
        f"at 1.5: {block['power']['true_1.5']['max_test']:.1%}",
        f"DSR > 0.95 (reference): required annualised net Sharpe {block['dsr_bar_annual']:.3f} "
        f"(SR0 = {block['dsr_sr0_annual']:.3f}, median skew {g3:.2f}, kurtosis {g4:.2f})",
        f"   power at true net Sharpe 1.0: {block['power']['true_1.0']['dsr']:.1%}   "
        f"at 1.5: {block['power']['true_1.5']['dsr']:.1%}",
        f"N_eff implied by c (independent configurations with the same 95th-percentile maximum): {neff:.1f}",
    ]
    (OUT / "power_block.txt").write_text("\n".join(txt) + "\n", encoding="utf-8")
    (OUT / "power_block.json").write_text(json.dumps(block, indent=1), encoding="utf-8")
    print("\n".join(txt))


# --------------------------------------------------------------------------------- report

def neighbours(c, by_id: dict) -> list[str]:
    f, p, tf, ls = c.family, c.params, c.tf, c.ls
    key = lambda fam, par, veto=False: en.Cfg(fam, par, tf, ls, veto).cid  # noqa: E731
    if f == "ema":
        i = en.EMA_GRID.index(p)
        return [key("ema", en.EMA_GRID[j]) for j in (i - 1, i + 1) if 0 <= j < len(en.EMA_GRID)]
    pairs = {"donchian": [(20,), (55,)], "rsi": [(30, 70), (25, 75)], "supertrend": [(10, 2), (10, 3)],
             "tsmom": [(20,), (60,)]}
    if f in pairs:
        return [key(f, q) for q in pairs[f] if q != p]
    veto = {"macd": [(10, 21, 7), (14, 31, 11)], "bbfade": [(16, 2), (24, 2)], "bbbreak": [(16, 2), (24, 2)],
            "psar": [(0.015, 0.015, 0.15), (0.025, 0.025, 0.25)], "c1": [(9, 21, 200)],
            "c2": [(35, 50, 200), (45, 60, 200)], "c3": [(20, 20), (20, 30)],
            "c4": [(20, 20, 30, 70), (20, 30, 30, 70)], "c5": [(3,), (12,)]}
    return [key(f, q, True) for q in veto[f]]


def max_dd(x: np.ndarray) -> float:
    eq = 1 + np.cumsum(x)
    return float((np.maximum.accumulate(np.maximum(eq, 1.0)) - eq).max())


def cmd_report(_a) -> None:
    if not (OUT / "power_block.txt").exists():
        sys.exit("refusing: run `python -m backtest.a12_score power` first (12h order)")
    block = json.loads((OUT / "power_block.json").read_text(encoding="utf-8"))
    cfgs, veto, runs, R = main_matrix()
    n = R.shape[1]
    ann = math.sqrt(365.0)
    a, b, win = e_slice()
    split = int((pd.Timestamp(win["halves"][1][0], tz="UTC") - pd.Timestamp(win["E0"], tz="UTC")) / pd.Timedelta(days=1))
    rng = np.random.default_rng(SEED)
    mom = boot_moments(R, stationary_indices(n, B_BOOT, BLOCK, rng))
    spa = max_test(R, mom, "spa")
    assert abs(spa["c"] * ann - block["max_test_c_annual"]) < 1e-12, "c differs from the power block"
    rc = max_test(R, mom, "rc")
    sens = {}
    for k, blk in ((43, 5.0), (44, 20.0)):
        mom_k = boot_moments(R, stationary_indices(n, B_BOOT, blk, np.random.default_rng(k)))
        sens[f"block_{blk:.0f}"] = max_test(R, mom_k, "spa")["c"] * ann
    vruns = {c.cid: load(c) for c in veto}
    allruns = {**runs, **vruns}
    bh = load(en.bh_config())
    sr_bh = moments(bh["net"])[0] * ann
    uni = pd.read_csv(en.A12 / "universe.csv")
    syms = list(pd.read_csv(en.A12 / "members.csv")["symbol"])
    mE = uni[uni["month"] >= win["E0"]].groupby("symbol").size()
    long_members = [s for s in syms if mE.get(s, 0) >= 12]
    need4 = math.ceil(0.6 * len(long_members))
    lm_idx = [syms.index(s) for s in long_members]
    C = np.corrcoef(R)
    lam = np.linalg.eigvalsh(np.nan_to_num(C))
    rows = []
    for k, c in enumerate(cfgs):
        r = runs[c.cid]
        x = r["net"]
        sr, g3, g4 = moments(x)
        dsr = float(norm.cdf((sr - rc["mean_max"]) * math.sqrt(n - 1) /
                             math.sqrt(max(1 - g3 * sr + (g4 - 1) / 4 * sr * sr, 1e-12))))
        h1, h2 = moments(x[:split])[0] * ann, moments(x[split:])[0] * ann
        stress = moments(x - r["cost"])[0] * ann
        nb = neighbours(c, allruns)
        nb_ok = all(allruns[q]["net"].sum() > 0 for q in nb)
        pos = int((r["contrib"][lm_idx] > 0).sum())
        pl = np.load(PLAC / (en.safe(c.cid) + ".npy"))
        p95 = float(np.quantile(pl, 0.95))
        cond = {"1": sr > spa["c"], "2": h1 > 0 and h2 > 0, "3": nb_ok, "4": pos >= need4,
                "5": stress > 0, "6": sr * ann > p95, "7": (sr * ann > sr_bh) if not c.ls else True}
        m = r["meta"]
        rows.append({"cid": c.cid, "sharpe": sr * ann, "half1": h1, "half2": h2, "stress_sharpe": stress,
                     "dsr_ref": dsr, "placebo_p95": p95, "placebo_pct": float((pl < sr * ann).mean()),
                     "neighbours": {q: allruns[q]["net"].sum() for q in nb},
                     "long_members_positive": f"{pos}/{len(long_members)}", "cond": cond,
                     "candidate": all(cond.values()), "net_E": float(x.sum()), "max_dd": max_dd(x),
                     **{k2: m[k2] for k2 in ("round_trips", "win_rate", "profit_factor", "avg_gross",
                                             "time_in_market", "turnover_per_year", "price_E", "funding_E",
                                             "fee_E", "slippage_E", "hl_missing_hours_held")}})
    cand = sorted([r for r in rows if r["candidate"]], key=lambda r: (-r["sharpe"], -r["dsr_ref"]))
    out = {"power_block": block, "c_annual": spa["c"] * ann, "c_rc_annual": rc["c"] * ann,
           "c_sensitivity": sens, "dsr_sr0_annual": rc["mean_max"] * ann,
           "N": len(cfgs), "participation_ratio": float(lam.sum() ** 2 / (lam ** 2).sum()),
           "bh_sharpe": sr_bh, "bh_net_E": float(bh["net"].sum()), "bh_max_dd": max_dd(bh["net"]),
           "long_members": long_members, "cond4_needs": need4,
           "candidates": [r["cid"] for r in cand], "rows": rows}
    (OUT / "report.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    L = [open(OUT / "power_block.txt", encoding="utf-8").read().rstrip(), "",
         f"c (SPA_c) {out['c_annual']:.3f}; reality check {out['c_rc_annual']:.3f}; block 5d "
         f"{sens['block_5']:.3f}, 20d {sens['block_20']:.3f} (reference); participation ratio "
         f"{out['participation_ratio']:.1f}; BH Sharpe {sr_bh:.3f}, net {out['bh_net_E']:+.3f}, max DD "
         f"{out['bh_max_dd']:.3f}",
         f"condition 4: {need4} of {len(long_members)} members with >= 12 months in E: {', '.join(long_members)}",
         "",
         "config | Sharpe | H1 | H2 | stress | DSR | plc p95 | 1 2 3 4 5 6 7 | net E | maxDD | trips | win | PF | gross | turn/yr"]
    for r in sorted(rows, key=lambda r: -r["sharpe"]):
        cc = " ".join("Y" if r["cond"][k] else "." for k in "1234567")
        pf = "-" if r["profit_factor"] is None else f"{r['profit_factor']:.2f}"
        wr = "-" if r["win_rate"] is None else f"{r['win_rate']:.2f}"
        L.append(f"{r['cid']:<30} | {r['sharpe']:+.2f} | {r['half1']:+.2f} | {r['half2']:+.2f} | "
                 f"{r['stress_sharpe']:+.2f} | {r['dsr_ref']:.2f} | {r['placebo_p95']:+.2f} | {cc} | "
                 f"{r['net_E']:+.3f} | {r['max_dd']:.3f} | {r['round_trips']} | {wr} | {pf} | "
                 f"{r['avg_gross']:.2f} | {r['turnover_per_year']:.1f}")
    L += ["", "CANDIDATES (all seven conditions), ranked by Sharpe: " +
          (", ".join(r["cid"] for r in cand) if cand else "none — the result is negative")]
    (OUT / "report.txt").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L[-1:]))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["power", "report"])
    a = ap.parse_args(argv)
    {"power": cmd_power, "report": cmd_report}[a.cmd](a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
