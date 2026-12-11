"""Amendment 14: stage-1 screen, null world (gate 4), detection table, stage 2.

  python -m backtest.a14_run detect      14j table from the real trade counts and design effects
                                          (written to its own file; prints no outcome)
  python -m backtest.a14_run gate4 [seeds]  null world (zero costs and funding), seeds 0..9
  python -m backtest.a14_run stage1      BH screen on [2020-09-01, 2024-07-01)
  python -m backtest.a14_run stage2      Holm check on [2024-07-01, 2026-04-01), the kept <= 20
Uses the cached world (a14_gates world). One process at a time.
"""
from __future__ import annotations

import json
import math
import sys
import time
from statistics import NormalDist

import numpy as np
import pandas as pd

from backtest import a14_engine as E
from backtest import a14_gates as G

OUT = E.RESULTS
PHI = NormalDist()
MIN_N = 300


# =============================================================== screen

def screen(w: E.World, net: np.ndarray, a, b, half=None, combos=None, progress=True,
           tpx: np.ndarray | None = None) -> pd.DataFrame:
    """tpx (optional): the take-profit indicator (1.0/0.0); the same matched, week-clustered test is
    then also run on it (columns tp_mean, tp_base, tp_var, tp_base_var) in the same pass."""
    win = E.window_rows(w, a, b)
    rows = np.flatnonzero(win)
    sub = {k: v[rows] for k, v in w.conds.items()}
    base = E.baseline(w, win, net)
    base_tp = E.baseline(w, win, tpx) if tpx is not None else None
    half_ms = E.D.to_ms(half) if half is not None else None
    combos = combos if combos is not None else list(E.combinations())
    recs, t0 = [], time.time()
    for ci, c in enumerate(combos):
        m = sub[c[0]] & sub[c[1]]
        for cc in c[2:]:
            m &= sub[cc]
        sig = rows[np.flatnonzero(m)]
        rec = {"i": ci, "combo": " & ".join(c), "signals": len(sig)}
        if len(sig) >= MIN_N:
            acc = E.accept(sig, w.jump)
            rec.update(E.combo_stats(w, acc, net, base, half_ms))
            if tpx is not None:
                st = E.combo_stats(w, acc, tpx, base_tp)
                rec.update(tp_mean=st.get("mean"), tp_base=st.get("base_mean"),
                           tp_var=st.get("var"), tp_base_var=st.get("base_var"))
        else:
            rec["n"] = len(sig)
        recs.append(rec)
        if progress and (ci + 1) % 10000 == 0:
            E.log(f"  screen {ci + 1:,}/{len(combos):,} ({time.time() - t0:.0f}s)")
    df = pd.DataFrame(recs)
    if "p" not in df:
        df["p"] = np.nan
    df["p"] = df["p"].where(df["n"] >= MIN_N, 1.0).fillna(1.0)
    df.attrs["base_n"] = base.n
    return df


# =============================================================== detection table (14j)

def design_effects(w: E.World, net: np.ndarray, df: pd.DataFrame, a, b, sample=500, seed=1):
    """Design effect = week-clustered variance of the mean / iid variance of the mean, on a seeded
    sample of combinations with >= MIN_N trades (no outcome is printed)."""
    win = E.window_rows(w, a, b)
    rows = np.flatnonzero(win)
    sub = {k: v[rows] for k, v in w.conds.items()}
    ok = df[df["n"] >= MIN_N]
    rng = np.random.default_rng(seed)
    pick = rng.choice(ok.index.to_numpy(), size=min(sample, len(ok)), replace=False)
    out = []
    for i in pick:
        c = df.at[i, "combo"].split(" & ")
        m = sub[c[0]].copy()
        for cc in c[1:]:
            m &= sub[cc]
        acc = E.accept(rows[np.flatnonzero(m)], w.jump)
        x = net[acc]
        iid = x.var(ddof=1) / len(x)
        cl = E.cluster_var(x, w.week[acc])
        if iid > 0 and cl == cl:
            out.append(cl / iid)
    return np.array(out)


def detection_block(df: pd.DataFrame, deffs: np.ndarray, n_total: int, label: str) -> str:
    ok = df[df["n"] >= MIN_N]
    p0 = 0.434
    sd = math.sqrt(p0 * (1 - p0))
    z1 = PHI.inv_cdf(1 - 0.10 / n_total)
    z2 = PHI.inv_cdf(1 - 0.05 / 20)
    med_n = float(ok["n"].median()) if len(ok) else float("nan")
    q = ok["n"].quantile([0.1, 0.5, 0.9]).to_dict() if len(ok) else {}
    md = float(np.median(deffs)) if len(deffs) else float("nan")
    L = [f"DETECTION TABLE (14j) — {label}; written before any outcome is printed",
         f"N = {n_total:,}; combinations with >= {MIN_N} trades: {len(ok):,}",
         f"trades per such combination: p10 {q.get(0.1, float('nan')):.0f}, median {med_n:.0f}, "
         f"p90 {q.get(0.9, float('nan')):.0f}",
         f"design effect (week clustering), {len(deffs)} sampled combinations: median {md:.2f}, "
         f"p10 {np.quantile(deffs, 0.1):.2f}, p90 {np.quantile(deffs, 0.9):.2f}" if len(deffs) else "",
         f"stage-1 bar (BH q = 0.10, one discovery, N = {n_total:,}): z = {z1:.2f}"]
    for n in sorted({int(q.get(0.1, 300)), int(med_n), int(q.get(0.9, 2000)), 300, 2000}):
        if n < 2:
            continue
        need = p0 + z1 * sd / math.sqrt(n / md)
        L.append(f"  {n:>6} trades, design effect {md:.2f}: take-profit-first rate needed {100 * need:.1f}%")
    for p in (0.46, 0.48, 0.50, 0.52):
        se = sd / math.sqrt(med_n / md)
        L.append(f"  power at a true {100 * p:.0f}% with the median trade count: "
                 f"{100 * (1 - PHI.cdf(z1 - (p - p0) / se)):.0f}%")
    L.append(f"stage-2 bar (Holm over 20): z = {z2:.2f}")
    return "\n".join(x for x in L if x)


# =============================================================== null world (gate 4)

def null_paths(sym: str, seed: int):
    """Hour blocks of real 5m bars (complete hours only, from the train windows), as ratios to the
    previous close, scaled so the mean 5m close-to-close ratio is exactly 1, resampled iid with
    replacement over the symbol's real 1h listing span. Returns (5m frame, 1h frame with real
    volumes). Zero drift by construction; independent across symbols."""
    five = pd.read_parquet(E.D.OUT / f"{sym}.parquet")
    k1 = E.load_1h_full(sym)
    t = E.D.to_ms_series(five["timestamp"])
    hour = t // E.HOUR_MS
    o, h, l, c = (five[x].to_numpy(float) for x in ("open", "high", "low", "close"))
    pc = np.r_[np.nan, c[:-1]]
    contiguous = np.r_[False, np.diff(t) == E.M5]
    g = pd.DataFrame({"hour": hour, "ok": contiguous}).groupby("hour")["ok"].agg(["size", "all"])
    good_hours = g.index[(g["size"] == 12) & g["all"]].to_numpy()
    sel = np.isin(hour, good_hours)
    R = np.stack([o / pc, h / pc, l / pc, c / pc], axis=1)[sel].reshape(-1, 12, 4)
    kappa = 1.0 / np.nanmean(R[:, :, 3])
    R = R * kappa
    rng = np.random.default_rng(seed * 1_000_003 + sum(map(ord, sym)))
    T = len(k1)
    draw = R[rng.integers(0, len(R), T)]                     # T x 12 x 4
    closes = float(k1["close"].iloc[0]) * np.cumprod(draw[:, :, 3].ravel())
    prevc = np.r_[float(k1["open"].iloc[0]), closes[:-1]]
    flat = draw.reshape(-1, 4)
    O5, H5, L5, C5 = prevc * flat[:, 0], prevc * flat[:, 1], prevc * flat[:, 2], closes
    H5 = np.maximum.reduce([H5, O5, C5])
    L5 = np.minimum.reduce([L5, O5, C5])
    t1 = E.D.to_ms_series(k1["timestamp"])
    t5 = (t1[:, None] + E.M5 * np.arange(12)[None, :]).ravel()
    f5 = pd.DataFrame({"timestamp": pd.to_datetime(t5, unit="ms", utc=True),
                       "open": O5, "high": H5, "low": L5, "close": C5})
    b = lambda a: a.reshape(T, 12)  # noqa: E731
    f1 = pd.DataFrame({"timestamp": k1["timestamp"], "open": b(O5)[:, 0], "high": b(H5).max(axis=1),
                       "low": b(L5).min(axis=1), "close": b(C5)[:, -1],
                       "volume": k1["volume"].to_numpy(float)})
    return f5, f1


def run_gate4(seeds=range(10)) -> int:
    real = G.load_world()
    syms = E.row_symbols(real)                  # symbols with member coin-bars inside E (14s)
    E.preflight(syms)
    prev = OUT / "gate4_seeds.csv"
    res = pd.read_csv(prev).to_dict("records") if prev.exists() else []
    res = [r for r in res if r["seed"] not in set(seeds)]
    for sd in seeds:
        t0 = time.time()
        cache = {}

        def paths(s, sd=sd):
            if s not in cache:
                cache.clear()
                cache[s] = null_paths(s, sd)
            return cache[s]
        w = E.build_world(syms, path_override=lambda s: paths(s)[0],
                          bars_override=lambda s: paths(s)[1], progress=False)
        net = w.price.copy()                                     # zero costs and funding
        tpx = (w.kind == E.EXIT_TP).astype(float)
        df = screen(w, net, *E.S1, half=E.S1_HALF, progress=False, tpx=tpx)
        ok = df[df["n"] >= MIN_N]
        rej = E.bh(df["p"].to_numpy(), 0.10)
        r = {"seed": sd, "eligible_this_seed": int(len(ok)), "bh_discoveries": int(rej.sum()),
             "seconds": round(time.time() - t0)}
        res.append(r)
        pd.DataFrame(res).to_csv(OUT / "gate4_seeds.csv", index=False)
        ok[["i", "n", "tp_mean", "tp_base", "tp_var", "tp_base_var"]].assign(seed=sd).to_csv(
            OUT / f"gate4_seed{sd}_rates.csv", index=False)
        E.log(f"  gate4 seed {sd} done: {r}")
    return 0


def eval_gate4() -> int:
    """14q: clause 1 pooled matched test with a Bonferroni bar from the exact eligible count;
    clause 2 at most 3 of 10 seeds with any BH discovery; report-only z distribution."""
    seeds = pd.read_csv(OUT / "gate4_seeds.csv")
    assert sorted(seeds["seed"]) == list(range(10)), "all 10 seeds are needed"
    parts = [pd.read_csv(OUT / f"gate4_seed{s}_rates.csv") for s in range(10)]
    allr = pd.concat(parts)
    cnt = allr.groupby("i")["seed"].nunique()
    elig = cnt.index[cnt == 10]                    # >= 300 trades in every seed
    g = allr[allr["i"].isin(elig)].groupby("i")
    N = g["n"].sum()
    wsum = lambda col: g.apply(lambda d: (d["n"] * d[col]).sum(), include_groups=False) / N  # noqa: E731
    mean, base = wsum("tp_mean"), wsum("tp_base")
    var = g.apply(lambda d: ((d["n"] ** 2) * (d["tp_var"] + d["tp_base_var"])).sum(),
                  include_groups=False) / N ** 2
    z = (mean - base) / np.sqrt(var)
    M = len(z)
    bar = PHI.inv_cdf(1 - 0.05 / (2 * M))
    c1 = bool(np.abs(z).max() <= bar)
    k_disc = int((seeds["bh_discoveries"] > 0).sum())
    c2 = k_disc <= 3
    L = ["GATE 4 (null world, 14q)",
         f"eligible combinations (>= {MIN_N} trades in every one of the 10 seeds): M = {M:,}",
         f"clause 1: max |pooled matched z| = {np.abs(z).max():.3f} vs two-sided family-wise 5% "
         f"Bonferroni bar z = {bar:.3f} -> {'PASS' if c1 else 'FAIL'}",
         f"clause 2: seeds with any BH discovery = {k_disc} of 10 (pass if <= 3) -> "
         f"{'PASS' if c2 else 'FAIL'}; discoveries per seed {seeds.sort_values('seed')['bh_discoveries'].tolist()}",
         f"report only: pooled z mean {z.mean():+.3f}, SD {z.std(ddof=1):.3f}, share |z| > 2 "
         f"{100 * (np.abs(z) > 2).mean():.2f}% (about 0, 1 and 4.6% for a correct engine)",
         f"GATE 4: {'PASS' if c1 and c2 else 'FAIL'}"]
    text = chr(10).join(L)
    (OUT / "gate4.txt").write_text(text + chr(10), encoding="utf-8")
    print(text)
    return 0 if c1 and c2 else 1


# =============================================================== stages

def run_stage1() -> int:
    E.preflight([], extra=[G.CACHE])
    w = G.load_world()
    net = w.net
    df = screen(w, net, *E.S1, half=E.S1_HALF)
    deffs = design_effects(w, net, df, *E.S1)
    block = detection_block(df, deffs, E.n_combinations(), "stage 1, real trade counts")
    (OUT / "detection_stage1.txt").write_text(block + "\n", encoding="utf-8")
    df.to_parquet(OUT / "stage1_all.parquet")
    E.log("detection block written: " + str(OUT / "detection_stage1.txt"))
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "gate4eval":
        sys.exit(eval_gate4())
    if cmd == "gate4":
        seeds = [int(x) for x in sys.argv[2:]] or list(range(10))
        sys.exit(run_gate4(seeds))
    sys.exit({"stage1": run_stage1}[cmd]())
