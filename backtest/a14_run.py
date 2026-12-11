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

NL = chr(10)
BP = 1e4
X_LO = E.D.to_ms(pd.Timestamp("2024-10-28 20:00", tz="UTC"))     # 14q stage-2 exclusion window
X_HI = E.D.to_ms(pd.Timestamp("2024-10-28 22:00", tz="UTC"))


def accepted(w: E.World, combo, win: np.ndarray) -> np.ndarray:
    return E.accept(np.flatnonzero(E.combo_mask(w, combo, win)), w.jump)


def neighbour_combos(combo):
    for j, c in enumerate(combo):
        for nb in E.NEIGHBOURS.get(c, []):
            yield c, nb, combo[:j] + (nb,) + combo[j + 1:]


def split_timing(w: E.World, acc: np.ndarray, net: np.ndarray, win: np.ndarray, base_mean: float):
    """14r.3 (report only): coin selection = trade net - same-time mean of the OTHER member coins'
    bar outcomes; timing = that same-time mean - plain baseline. Trades with no other coin at their
    entry time are left out of the split (counted)."""
    rows = np.flatnonzero(win)
    u, inv = np.unique(w.entry_ms[rows], return_inverse=True)
    s, c = np.bincount(inv, weights=net[rows]), np.bincount(inv)
    k = np.searchsorted(u, w.entry_ms[acc])
    S, C = s[k] - net[acc], c[k] - 1
    ok = C > 0
    other = S[ok] / C[ok]
    return dict(sel=float((net[acc][ok] - other).mean()), timing=float((other - base_mean).mean()),
                split_n=int(ok.sum()))


def weekly(w: E.World, acc: np.ndarray, net: np.ndarray, a, b) -> dict:
    """14i: fixed 25% of a constant equity per position, at most 4 open; earlier signal wins, ties by
    monthly volume rank, then symbol. P&L booked in the ISO week of the exit; every week of the window
    counts (empty weeks are 0). R = 25% x (2% + round-trip cost at the stop) per trade."""
    o = np.lexsort((w.sym[acc], w.vrank[acc], w.entry_ms[acc]))
    taken, opn = [], []
    for r in acc[o]:
        t = w.entry_ms[r]
        opn = [e for e in opn if e > t]
        if len(opn) < 4:
            taken.append(r)
            opn.append(w.exit_ms[r])
    taken = np.asarray(taken, np.int64)
    pnl = 0.25 * net[taken]
    sc = np.array([E.side_cost(s) for s in w.syms])[w.sym[taken]]
    r_unit = 0.25 * (0.02 + sc * (1 + 0.98))
    wk0 = (E.D.to_ms(a) - E.MONDAY_OFFSET) // E.WEEK_MS
    wk1 = (E.D.to_ms(b) - 1 - E.MONDAY_OFFSET) // E.WEEK_MS
    wk = np.clip((w.exit_ms[taken] - E.MONDAY_OFFSET) // E.WEEK_MS, wk0, None) - wk0
    nw = int(max(wk1 - wk0 + 1, wk.max() + 1 if len(wk) else 1))
    W = np.bincount(wk, weights=pnl, minlength=nw)
    WR = np.bincount(wk, weights=pnl / r_unit, minlength=nw)
    cum = np.cumsum(W)
    dd = float((np.maximum.accumulate(np.r_[0.0, cum]) - np.r_[0.0, cum]).max())
    streak = run = 0
    for v in W:
        run = run + 1 if v < 0 else 0
        streak = max(streak, run)
    active = np.bincount(wk, minlength=nw) > 0
    return dict(port_trades=len(taken), skipped=len(acc) - len(taken), weeks=nw,
                active_weeks=int(active.sum()), total_pct=100 * float(W.sum()), total_R=float(WR.sum()),
                pos_share=float((W > 0).mean()), pos_share_active=float((W[active] > 0).mean()) if active.any() else float("nan"),
                worst_pct=100 * float(W.min()), worst_R=float(WR.min()), maxdd_pct=100 * dd,
                losing_streak=int(streak), trades_per_week=len(taken) / nw)


def fmt_weekly(d: dict) -> str:
    return (f"    weekly (14i, 4 slots x 25%): {d['port_trades']} trades ({d['skipped']} skipped for slots), "
            f"{d['trades_per_week']:.2f}/week over {d['weeks']} weeks; total {d['total_pct']:+.2f}% "
            f"({d['total_R']:+.1f} R); profitable weeks {100 * d['pos_share']:.0f}% of all, "
            f"{100 * d['pos_share_active']:.0f}% of active; worst week {d['worst_pct']:+.2f}% "
            f"({d['worst_R']:+.1f} R); max drawdown {d['maxdd_pct']:.2f}%; longest losing streak "
            f"{d['losing_streak']} weeks")


def run_detect() -> int:
    """14j: screen stage 1 (outcomes stay in memory/parquet, nothing printed) and write the detection
    table from the real trade counts and design effects BEFORE any outcome is read."""
    E.preflight([], extra=[G.CACHE])
    w = G.load_world()
    net = w.net
    df = screen(w, net, *E.S1, half=E.S1_HALF)
    assert len(df) == E.n_combinations(), (len(df), E.n_combinations())
    deffs = design_effects(w, net, df, *E.S1)
    block = detection_block(df, deffs, E.n_combinations(), "stage 1, real trade counts")
    (OUT / "detection_stage1.txt").write_text(block + NL, encoding="utf-8")
    df.to_parquet(OUT / "stage1_all.parquet")
    print(block)
    return 0


def run_stage1() -> int:
    """14f with 14r: BH q = 0.10 over all N; conditions 2-5; keep <= 20 by the 95% lower bound."""
    assert (OUT / "detection_stage1.txt").exists(), "run `detect` first (14j)"
    df = pd.read_parquet(OUT / "stage1_all.parquet")
    w = G.load_world()
    net = w.net
    win = E.window_rows(w, *E.S1)
    base = E.baseline(w, win, net)
    df["c1"] = E.bh(df["p"].to_numpy(), 0.10)
    df["c2"] = (df["mean"] > 0) & (df["tp_rate"] > df["be"]) & (df["tp_rate"] > df["base_tp"])
    df["c3"] = df["n"] >= MIN_N
    df["c4"] = ((df["half1"] > 0) & (df["half2"] > 0) & (df["share1"] >= 0.25)
                & (df["share2"] >= 0.25))
    pre = df["c1"] & df["c2"] & df["c3"] & df["c4"]
    df["c5"] = False
    vetoes = {}
    for i in df.index[pre]:
        combo = tuple(df.at[i, "combo"].split(" & "))
        bad = []
        for c, nb, nc in neighbour_combos(combo):
            acc = accepted(w, nc, win)
            m = float(net[acc].mean()) if len(acc) else float("nan")
            if m < 0:
                bad.append(f"{c}->{nb} n={len(acc)} {m * BP:+.1f}bp")
        vetoes[i] = bad
        df.at[i, "c5"] = not bad
    df["pass"] = pre & df["c5"]
    passed = df[df["pass"]]
    kept = passed.sort_values(["lb", "n", "i"], ascending=[False, False, True]).head(20)
    kept.to_csv(OUT / "stage1_kept.csv", index=False)
    passed.to_csv(OUT / "stage1_pass.csv", index=False)
    elig = df[df["c3"]]
    pmin = float(df["p"].min())
    L = ["STAGE 1 (14f with 14r), [2020-09-01, 2024-07-01)",
         f"baseline (plain, {base.n:,} member coin-bars): net {base.mean * BP:+.2f} bp per bar, "
         f"take-profit-first {100 * base.tp:.2f}%",
         f"N = {len(df):,}; with >= {MIN_N} trades: {len(elig):,}",
         f"smallest p = {pmin:.3g}; BH (q = 0.10) single-discovery threshold 0.10/N = {0.10 / len(df):.3g}",
         f"condition 1 (BH discovery): {int(df['c1'].sum())}",
         f"condition 2 (net > 0, TP > break-even, TP > baseline), among >= 300 trades: "
         f"{int((df['c2'] & df['c3']).sum()):,}",
         f"condition 4 (both halves > 0, >= 25% of trades each), among >= 300 trades: "
         f"{int((df['c4'] & df['c3']).sum()):,}",
         f"conditions 2-4 together (ignoring 1): {int((df['c2'] & df['c3'] & df['c4']).sum()):,}",
         f"conditions 1-4: {int(pre.sum())}; neighbour veto removed {int((pre & ~df['c5']).sum())}",
         f"STAGE 1 PASS: {len(passed)}; kept for stage 2: {len(kept)}"]
    L.append(NL + "Descriptive only (not a pass): the 10 smallest p-values")
    for _, r in elig.sort_values("p").head(10).iterrows():
        L.append(f"  #{int(r['i'])} {r['combo']}: n {int(r['n'])}, net {r['mean'] * BP:+.1f} bp "
                 f"(halves {r['half1'] * BP:+.1f} / {r['half2'] * BP:+.1f}, shares "
                 f"{100 * r['share1']:.0f}/{100 * r['share2']:.0f}%), TP {100 * r['tp_rate']:.1f}% vs "
                 f"break-even {100 * r['be']:.1f}% and baseline {100 * r['base_tp']:.1f}%, t {r['t']:.2f}, "
                 f"p {r['p']:.2g}")
    if len(kept):
        L.append(NL + "KEPT (ranked by the one-sided 95% lower bound of net expectancy)")
        for _, r in kept.iterrows():
            acc = accepted(w, tuple(r["combo"].split(" & ")), win)
            sp = split_timing(w, acc, net, win, base.mean)
            L.append(f"  #{int(r['i'])} {r['combo']}: n {int(r['n'])}, net {r['mean'] * BP:+.1f} bp "
                     f"(lb {r['lb'] * BP:+.1f}), TP {100 * r['tp_rate']:.1f}% (be {100 * r['be']:.1f}%), "
                     f"p {r['p']:.2g}; split: coin selection {sp['sel'] * BP:+.1f} bp, timing "
                     f"{sp['timing'] * BP:+.1f} bp ({sp['split_n']} trades)")
            L.append(fmt_weekly(weekly(w, acc, net, *E.S1)))
    text = NL.join(L)
    (OUT / "stage1_report.txt").write_text(text + NL, encoding="utf-8")
    print(text)
    return 0


def _s2_stats(w, acc, x, x2):
    k = w.kind[acc]
    mean = float(x.mean()) if len(x) else float("nan")
    var = E.cluster_var(x, w.week[acc])
    t = mean / math.sqrt(var) if var == var and var > 0 else float("nan")
    return dict(n=len(acc), mean=mean, t=t, p=(1 - PHI.cdf(t)) if t == t else 1.0,
                lb=mean - 1.645 * math.sqrt(var) if var == var else float("nan"),
                tp=float((k == E.EXIT_TP).mean()) if len(k) else float("nan"),
                be=E.be_rate(k, x) if len(k) else float("nan"),
                mean2x=float(x2.mean()) if len(x2) else float("nan"))


def run_stage2() -> int:
    """14g on the kept candidates; 14q exclusion report; 14r split; 14i weekly."""
    kept = pd.read_csv(OUT / "stage1_kept.csv")
    if not len(kept):
        msg = "STAGE 2: no candidate was kept by stage 1; nothing to check. Stop rule (14l) applies."
        (OUT / "stage2_report.txt").write_text(msg + NL, encoding="utf-8")
        print(msg)
        return 0
    w = G.load_world()
    net = w.net
    net2 = w.price - 2 * w.cost + w.fund
    win = E.window_rows(w, *E.S2)
    base = E.baseline(w, win, net)
    recs = []
    for _, r in kept.iterrows():
        acc = accepted(w, tuple(r["combo"].split(" & ")), win)
        st = _s2_stats(w, acc, net[acc], net2[acc])
        keep = ~((w.entry_ms[acc] < X_HI) & (w.exit_ms[acc] > X_LO))
        ax = acc[keep]
        sx = _s2_stats(w, ax, net[ax], net2[ax])
        recs.append(dict(i=int(r["i"]), combo=r["combo"], **st,
                         **{f"x_{k}": v for k, v in sx.items()}, x_dropped=int((~keep).sum()),
                         **split_timing(w, acc, net, win, base.mean), wk=weekly(w, acc, net, *E.S2)))
    df = pd.DataFrame(recs)
    df["holm"] = E.holm(df["p"].to_numpy(), 0.05)
    df["pass"] = df["holm"] & (df["tp"] > df["be"]) & (df["mean2x"] > 0)
    df.drop(columns="wk").to_csv(OUT / "stage2.csv", index=False)
    L = ["STAGE 2 (14g), [2024-07-01, 2026-04-01)",
         f"baseline (plain, report only): net {base.mean * BP:+.2f} bp per bar, TP {100 * base.tp:.2f}%",
         f"candidates: {len(df)}; Holm one-sided 5%: {int(df['holm'].sum())}; STAGE 2 PASS: {int(df['pass'].sum())}"]
    for _, r in df.sort_values("lb", ascending=False).iterrows():
        L.append(f"  #{r['i']} {r['combo']}: n {r['n']}, net {r['mean'] * BP:+.1f} bp (lb {r['lb'] * BP:+.1f}), "
                 f"t {r['t']:.2f}, p {r['p']:.3g}, Holm {'yes' if r['holm'] else 'no'}; TP {100 * r['tp']:.1f}% "
                 f"vs be {100 * r['be']:.1f}%; 2x costs {r['mean2x'] * BP:+.1f} bp -> "
                 f"{'PASS' if r['pass'] else 'fail'}")
        L.append(f"    split (14r.3): coin selection {r['sel'] * BP:+.1f} bp, timing {r['timing'] * BP:+.1f} bp "
                 f"({r['split_n']} trades)")
        L.append(f"    excl. 2024-10-28 20:00-21:59 (14q, {r['x_dropped']} trades dropped): n {r['x_n']}, net "
                 f"{r['x_mean'] * BP:+.1f} bp, t {r['x_t']:.2f}, TP {100 * r['x_tp']:.1f}% vs be "
                 f"{100 * r['x_be']:.1f}%, 2x {r['x_mean2x'] * BP:+.1f} bp")
        L.append(fmt_weekly(r["wk"]))
    text = NL.join(L)
    (OUT / "stage2_report.txt").write_text(text + NL, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "gate4eval":
        sys.exit(eval_gate4())
    if cmd == "gate4":
        seeds = [int(x) for x in sys.argv[2:]] or list(range(10))
        sys.exit(run_gate4(seeds))
    sys.exit({"detect": run_detect, "stage1": run_stage1, "stage2": run_stage2}[cmd]())
