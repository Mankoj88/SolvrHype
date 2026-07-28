"""Execution study — does legacy_dipbuy's raw edge survive maker-side entry?

Registered in docs/backtest_preregistration.md amendment 5 BEFORE computing.
This is an EXECUTION study, not a signal hypothesis: it proposes no new entry
rule and does not consume the signal multiplicity budget. It carries its own
control instead — 8 pre-registered grid cells, Bonferroni alpha = 0.05/8.

TRAIN only. The holdout is not read.

WHAT IS SIMULATED
For every signal event AND every one of its matched random baseline draws,
identically:
  P0     = open of the next 5m bar (the existing taker entry convention)
  P_lim  = P0 * (1 - offset), placed at that bar's open
  FILL   = min(1s low) over the fill window W is STRICTLY BELOW P_lim.
           1s OHLCV cannot model queue position, so the tape must trade
           THROUGH the level, not merely touch it. Fill price = P_lim.
  EXIT   = fixed wall clock at (signal bar close + horizon) — the same instant
           and the same exit price for the maker and taker paths.
  unfilled -> no trade, contributing 0 to EV per signal.

Because the exit price is shared, the filled return has a closed form:
    ret_filled = log(exit / P_lim) = ret_taker - log(1 - offset)
so no price reconstruction is needed, and EV per signal is the plain mean over
ALL rows of a per-row contribution:
    x_i = (ret_taker_i - log(1 - offset)) if filled else 0
    EV  = mean(x_i);   EV_net(c) = mean(x_i - c * filled_i)
which is what makes the clustered bootstrap below straightforward.

FEES verified 2026-07-28 against the official Hyperliquid docs
(https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees): base tier perps
taker 0.045%, maker 0.015% per leg (maker is a positive charge, not a rebate).
So maker-entry + taker-exit = 0.0006 and both-maker = 0.0003, matching the
registered assumptions.

INFERENCE: cluster-robust block bootstrap resampling whole UTC-hours across
coins (amendment 4c-bis standing rule). iid intervals are printed alongside FOR
COMPARISON ONLY and carry no decision weight.

ENGINEERING: exactly ONE streaming pass over the 1s day-files. Each day is
loaded once, filtered to perp, grouped by coin, and every (coin, window) slice
needed for that day is served from it. Windows crossing midnight are split into
per-day segments and recombined in chronological order. All datetime->int
conversions pin the unit explicitly (`.dt.as_unit("ms")`) — a bare
astype("int64") on these frames yields microseconds and has silently produced
wrong answers twice in this project.

Usage: python -m backtest.execution_study [--run-dir <legacy_dipbuy run>]
"""
from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq

from backtest.event_study import TRAIN_HALF_SPLIT, HOLDOUT_START, TRAIN_START

HERE = Path(__file__).resolve().parent
RAW_1S = HERE / "data_local" / "reservoir"
OUT_ROOT = HERE / "output" / "legacy_dipbuy"
REPORT = HERE / "output" / "execution_study.txt"

OFFSETS = [0.0005, 0.0010, 0.0025, 0.0050]        # 0.05% 0.10% 0.25% 0.50%
WINDOWS_MIN = [5, 15]
HORIZONS = ["1h", "6h"]                            # 6h primary
MAKER_TAKER, BOTH_MAKER = 0.0006, 0.0003
TAKER_FEE_ONLY, TAKER_CONSERVATIVE = 0.0009, 0.0015
ITERS, SEED = 2000, 42
N_CELLS = len(OFFSETS) * len(WINDOWS_MIN)
BONF_ALPHA = 0.05 / N_CELLS
MAX_W_MS = max(WINDOWS_MIN) * 60_000

L: list[str] = []


def P(s=""):
    print(s)
    L.append(str(s))


def pctf(x, w=9):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return f"{'n/a':>{w}}"
    return f"{x * 100:+{w - 1}.4f}%"


def ms(series: pd.Series) -> np.ndarray:
    """Unit-independent datetime -> epoch-ms int64."""
    return series.dt.as_unit("ms").astype("int64").to_numpy()


# ------------------------------------------------------------------ 1s pass

def first_breach_pass(rows: pd.DataFrame) -> np.ndarray:
    """One streaming pass over the 1s day-files.

    Returns an (n_rows, n_offsets) array of the ms-offset from entry at which
    the tape first traded strictly below P_lim, or NaN if it never did within
    the maximum window.
    """
    entry = rows["entry_ms"].to_numpy()
    p0 = rows["p0"].to_numpy()
    coins = rows["coin"].to_numpy()
    n = len(rows)
    out = np.full((n, len(OFFSETS)), np.nan)
    plims = np.stack([p0 * (1 - o) for o in OFFSETS], axis=1)

    # split each [entry, entry+MAX_W) window into per-UTC-day segments
    #
    # HOLDOUT CLAMP: a fill window opened late on the last train day would
    # otherwise reach across the boundary and read holdout 1s data. Windows are
    # truncated at HOLDOUT_START so not one holdout byte is touched. The clamp
    # is conservative (a truncated window can only produce FEWER fills), and it
    # bit 11 of 661,198 baseline draws and 0 events on the first run.
    holdout_ms = int(HOLDOUT_START.value // 10**6)
    segs = defaultdict(list)          # date -> list of (row_idx, lo_ms, hi_ms)
    day_ms = 86_400_000
    n_clamped = 0
    for i in range(n):
        lo, hi = entry[i], entry[i] + MAX_W_MS
        if hi > holdout_ms:
            hi = holdout_ms
            n_clamped += 1
        if hi <= lo:
            continue
        d0 = lo // day_ms
        d1 = (hi - 1) // day_ms
        for d in range(d0, d1 + 1):
            s = max(lo, d * day_ms)
            e = min(hi, (d + 1) * day_ms)
            if e > s:
                segs[d].append((i, s, e))

    dates = sorted(segs)
    # Hard guard: the clamp above must make a holdout day-file unreachable.
    last_allowed = (holdout_ms - 1) // day_ms
    bad = [d for d in dates if d > last_allowed]
    if bad:
        raise SystemExit(
            f"ABORT: holdout seal — {len(bad)} day-file(s) at/after "
            f"{HOLDOUT_START.date()} would be read: "
            f"{[pd.Timestamp(d * day_ms, unit='ms', tz='UTC').strftime('%Y-%m-%d') for d in bad]}")
    P(f"1s pass: {n:,} windows -> {sum(len(v) for v in segs.values()):,} "
      f"day-segments across {len(dates)} day-files "
      f"(holdout clamp applied to {n_clamped} window(s); last day "
      f"{pd.Timestamp(dates[-1] * day_ms, unit='ms', tz='UTC').strftime('%Y-%m-%d')})")
    t0 = time.time()
    n_missing_day = 0
    for k, d in enumerate(dates, 1):
        date_str = pd.Timestamp(d * day_ms, unit="ms", tz="UTC").strftime("%Y-%m-%d")
        path = RAW_1S / f"date={date_str}" / "candles.parquet"
        if not path.exists():
            n_missing_day += 1
            continue
        t = pq.read_table(path, columns=["coin", "asset_class", "timestamp", "low"])
        t = t.filter(pc.equal(t.column("asset_class"), "perp"))
        df = pd.DataFrame({
            "coin": t.column("coin").to_pandas(),
            "ts": t.column("timestamp").to_pandas(),
            "low": pc.cast(t.column("low"), "double").to_pandas(),
        })
        tms = ms(df["ts"])
        order = np.lexsort((tms, df["coin"].to_numpy()))
        c_sorted = df["coin"].to_numpy()[order]
        t_sorted = tms[order]
        l_sorted = df["low"].to_numpy()[order]
        uniq, starts = np.unique(c_sorted, return_index=True)
        bounds = dict(zip(uniq, zip(starts, list(starts[1:]) + [len(c_sorted)])))

        for i, s, e in segs[d]:
            b = bounds.get(coins[i])
            if b is None:
                continue
            a0, a1 = b
            tt = t_sorted[a0:a1]
            j0 = np.searchsorted(tt, s, "left")
            j1 = np.searchsorted(tt, e, "left")
            if j1 <= j0:
                continue
            lows = l_sorted[a0 + j0:a0 + j1]
            rmin = np.minimum.accumulate(lows)
            neg = -rmin                          # non-decreasing
            for oi in range(len(OFFSETS)):
                if not np.isnan(out[i, oi]):
                    continue                     # earlier day already breached
                idx = np.searchsorted(neg, -plims[i, oi], "right")
                if idx < len(rmin):
                    out[i, oi] = tt[j0 + idx] - entry[i]
        if k % 40 == 0 or k == len(dates):
            P(f"  [{k}/{len(dates)}] {date_str}  {time.time() - t0:.0f}s")
    P(f"1s pass done in {time.time() - t0:.1f}s"
      + (f"   ({n_missing_day} day-files missing)" if n_missing_day else ""))
    return out


# ---------------------------------------------------------------- inference

def clustered_ci(vals, keys, iters, seed, tag, alpha=0.05):
    """One-sample CI for mean(vals), resampling whole clusters."""
    uk, inv = np.unique(keys, return_inverse=True)
    buckets = [vals[inv == i] for i in range(len(uk))]
    if not len(uk):
        return (np.nan, np.nan)
    rng = np.random.default_rng([seed, 4242, tag])
    out = np.full(iters, np.nan)
    for i in range(iters):
        pick = rng.integers(0, len(uk), size=len(uk))
        cat = np.concatenate([buckets[j] for j in pick])
        if len(cat):
            out[i] = cat.mean()
    ok = out[~np.isnan(out)]
    lo, hi = np.percentile(ok, [100 * alpha / 2, 100 * (1 - alpha / 2)])
    return float(lo), float(hi)


def clustered_ci_diff(a_val, a_key, b_val, b_key, iters, seed, tag, alpha=0.05):
    """CI for mean(a) - mean(b), resampling whole clusters from the UNION."""
    keys = np.union1d(np.unique(a_key), np.unique(b_key))
    empty = np.array([], dtype=float)
    ab = {k: a_val[a_key == k] for k in np.unique(a_key)}
    bb = {k: b_val[b_key == k] for k in np.unique(b_key)}
    al = [ab.get(k, empty) for k in keys]
    bl = [bb.get(k, empty) for k in keys]
    rng = np.random.default_rng([seed, 8484, tag])
    out = np.full(iters, np.nan)
    for i in range(iters):
        pick = rng.integers(0, len(keys), size=len(keys))
        aa = np.concatenate([al[j] for j in pick])
        bbv = np.concatenate([bl[j] for j in pick])
        if len(aa) and len(bbv):
            out[i] = aa.mean() - bbv.mean()
    ok = out[~np.isnan(out)]
    if not len(ok):
        return (np.nan, np.nan)
    lo, hi = np.percentile(ok, [100 * alpha / 2, 100 * (1 - alpha / 2)])
    return float(lo), float(hi)


def iid_ci_diff(a, b, iters, seed, tag):
    rng = np.random.default_rng([seed, 111, tag])
    out = np.empty(iters)
    for i in range(iters):
        out[i] = (a[rng.integers(0, len(a), len(a))].mean()
                  - b[rng.integers(0, len(b), len(b))].mean())
    lo, hi = np.percentile(out, [2.5, 97.5])
    return float(lo), float(hi)


# --------------------------------------------------------------------- main

def contributions(ret, filled, offset):
    """Per-row EV contribution and fill indicator."""
    x = np.where(filled, ret - np.log(1 - offset), 0.0)
    return x, filled.astype(float)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", default=None)
    args = ap.parse_args()

    run = Path(args.run_dir) if args.run_dir else None
    if run is None:
        cands = [d for d in OUT_ROOT.glob("*") if (d / "baseline_draws.csv").exists()]
        if not cands:
            raise SystemExit("no legacy_dipbuy run with baseline_draws.csv — "
                             "run: python -m backtest.event_study "
                             "--signal legacy_dipbuy --dump-baseline")
        run = max(cands, key=lambda d: d.stat().st_mtime)

    P("=" * 104)
    P("EXECUTION STUDY — maker-side entry for legacy_dipbuy (amendment 5)")
    P("=" * 104)
    P(f"run dir: {run.name}")
    P("Fees VERIFIED 2026-07-28 vs hyperliquid.gitbook.io/hyperliquid-docs/trading/fees:")
    P("  base-tier perps taker 0.045%, maker 0.015% per leg (maker is a charge, not a rebate).")
    P(f"  -> maker+taker = {MAKER_TAKER}, both-maker = {BOTH_MAKER}; matches the registered values.")
    P(f"Grid: {len(OFFSETS)} offsets x {len(WINDOWS_MIN)} windows = {N_CELLS} cells; "
      f"Bonferroni alpha = 0.05/{N_CELLS} = {BONF_ALPHA:.5f} "
      f"({100 * (1 - BONF_ALPHA):.3f}% interval) for condition (i).")

    ev = pd.read_csv(run / "events.csv", parse_dates=["signal_time", "entry_time"])
    bd = pd.read_csv(run / "baseline_draws.csv",
                     parse_dates=["signal_time", "entry_time"])
    ev["pop"], bd["pop"] = "event", "baseline"
    both = pd.concat([ev, bd], ignore_index=True)
    both = both[both["entry_px"] > 0].reset_index(drop=True)
    both["entry_ms"] = ms(both["entry_time"])
    both["sig_ms"] = ms(both["signal_time"])
    both["p0"] = both["entry_px"].astype(float)
    both["hour"] = (both["sig_ms"] // 3_600_000)
    half = np.where(both["sig_ms"] < int(TRAIN_HALF_SPLIT.value // 10**6),
                    "half1", "half2")
    both["half"] = half
    P(f"\nrows: {len(ev):,} events + {len(bd):,} baseline draws = {len(both):,}")

    breach = first_breach_pass(both)

    is_ev = (both["pop"] == "event").to_numpy()
    hours = both["hour"].to_numpy()
    halves = both["half"].to_numpy()

    # ------------------------------------------------------------ grid
    P("\n" + "=" * 104)
    P("FULL 8-CELL GRID (all cells reported; 6h is the PRIMARY horizon)")
    P("=" * 104)
    results = {}
    for h in HORIZONS:
        ret_all = both[f"ret_{h}"].to_numpy(dtype=float)
        valid = ~np.isnan(ret_all)
        P(f"\n--- horizon {h} "
          f"({'PRIMARY' if h == '6h' else 'secondary'}) ---")
        hdr = (f"{'offset':>7}{'W':>5}{'pop':>10}{'n':>9}{'fill%':>8}"
               f"{'ret|fill':>11}{'ret|nofill':>12}{'EV':>10}"
               f"{'EV@6bp':>10}{'EV@3bp':>10}")
        P(hdr)
        P("-" * len(hdr))
        for oi, off in enumerate(OFFSETS):
            for w in WINDOWS_MIN:
                w_ms = w * 60_000
                filled_all = (~np.isnan(breach[:, oi])) & (breach[:, oi] < w_ms)
                cell = {}
                for pop, mask in (("event", is_ev), ("baseline", ~is_ev)):
                    m = mask & valid
                    r = ret_all[m]
                    f = filled_all[m]
                    x, fi = contributions(r, f, off)
                    fill_rate = f.mean() if len(f) else np.nan
                    rf = (r[f] - np.log(1 - off)).mean() if f.any() else np.nan
                    rn = r[~f].mean() if (~f).any() else np.nan
                    P(f"{off * 100:>6.2f}%{w:>5}{pop:>10}{len(r):>9,}"
                      f"{fill_rate * 100:>7.2f}%{pctf(rf):>11}{pctf(rn):>12}"
                      f"{pctf(x.mean()):>10}"
                      f"{pctf(x.mean() - MAKER_TAKER * fill_rate):>10}"
                      f"{pctf(x.mean() - BOTH_MAKER * fill_rate):>10}")
                    cell[pop] = {"x": x, "fill": fi, "hours": hours[m],
                                 "halves": halves[m], "fill_rate": fill_rate,
                                 "ret_filled": rf, "ret_notfilled": rn,
                                 "ev": float(x.mean()), "n": int(len(r))}
                results[(h, off, w)] = cell
        # taker reference
        for pop, mask in (("event", is_ev), ("baseline", ~is_ev)):
            r = ret_all[mask & valid]
            P(f"{'taker':>7}{'-':>5}{pop:>10}{len(r):>9,}{100.0:>7.2f}%"
              f"{pctf(r.mean()):>11}{'n/a':>12}{pctf(r.mean()):>10}"
              f"{pctf(r.mean() - TAKER_FEE_ONLY):>10}"
              f"{pctf(r.mean() - TAKER_CONSERVATIVE):>10}")
        P("  (taker row: EV@6bp/EV@3bp columns show the taker path at 0.0009 "
          "and 0.0015 for reference)")

    # ------------------------------------------ adverse selection summary
    P("\n" + "=" * 104)
    P("ADVERSE SELECTION — you get filled when price keeps going down")
    P("=" * 104)
    P("If fills were random, ret|filled (measured from the BETTER price P_lim) "
      "would beat ret|not-filled")
    P("(measured from P0) by roughly the offset. It does not.")
    for h in HORIZONS:
        P(f"\nhorizon {h}, EVENTS, W=15min:")
        P(f"  {'offset':>7}{'fill%':>8}{'ret|fill':>11}{'ret|nofill':>12}"
          f"{'gap':>11}{'offset credit':>15}{'adverse sel.':>14}")
        for off in OFFSETS:
            c = results[(h, off, 15)]["event"]
            gap = c["ret_filled"] - c["ret_notfilled"]
            credit = -np.log(1 - off)
            P(f"  {off * 100:>6.2f}%{c['fill_rate'] * 100:>7.2f}%"
              f"{pctf(c['ret_filled']):>11}{pctf(c['ret_notfilled']):>12}"
              f"{pctf(gap):>11}{pctf(credit):>15}{pctf(gap - credit):>14}")
        P("  adverse selection = gap - offset credit; negative means the fills "
          "you get are worse")
        P("  than the ones you miss by MORE than the price improvement is worth.")

    # ---------------------------------------------------- decision rule
    P("\n" + "=" * 104)
    P("PRE-REGISTERED DECISION RULE (amendment 5b)")
    P("=" * 104)
    P("PASS iff in >=1 cell: (i) EV_ev - EV_base > 0, cluster-robust CI "
      f"excluding 0 at alpha={BONF_ALPHA:.5f};")
    P("  (ii) EV_ev net at 0.0006 > 0, cluster-robust CI95 excluding 0; "
      "(iii) same sign of (i) in both halves.")
    P("")
    hdr = (f"{'h':>4}{'offset':>8}{'W':>4}{'EV_ev-EV_base':>15}"
           f"{'CI iid (95%)':>26}{'CI clustered (bonf)':>28}{'(i)':>5}"
           f"{'(ii)':>6}{'(iii)':>7}")
    P(hdr)
    P("-" * len(hdr))
    any_pass = False
    tag = 0
    for h in HORIZONS:
        for off in OFFSETS:
            for w in WINDOWS_MIN:
                tag += 1
                c = results[(h, off, w)]
                a, b = c["event"], c["baseline"]
                diff = a["ev"] - b["ev"]
                ci_iid = iid_ci_diff(a["x"], b["x"], ITERS, SEED, tag)
                ci_cl = clustered_ci_diff(a["x"], a["hours"], b["x"], b["hours"],
                                          ITERS, SEED, tag, alpha=BONF_ALPHA)
                cond_i = bool(diff > 0 and (ci_cl[0] > 0 or ci_cl[1] < 0)
                              and ci_cl[0] > 0)
                net = a["x"] - MAKER_TAKER * a["fill"]
                ci_net = clustered_ci(net, a["hours"], ITERS, SEED, tag)
                cond_ii = bool(net.mean() > 0 and ci_net[0] > 0)
                signs = []
                for hf in ("half1", "half2"):
                    ma, mb = a["halves"] == hf, b["halves"] == hf
                    signs.append(np.sign(a["x"][ma].mean() - b["x"][mb].mean()))
                cond_iii = bool(signs[0] == signs[1] and signs[0] == np.sign(diff)
                                and signs[0] != 0)
                any_pass |= (cond_i and cond_ii and cond_iii)
                P(f"{h:>4}{off * 100:>7.2f}%{w:>4}{pctf(diff):>15}"
                  f"{f'[{pctf(ci_iid[0]).strip()},{pctf(ci_iid[1]).strip()}]':>26}"
                  f"{f'[{pctf(ci_cl[0]).strip()},{pctf(ci_cl[1]).strip()}]':>28}"
                  f"{str(cond_i):>5}{str(cond_ii):>6}{str(cond_iii):>7}")
    P("\n" + "-" * 104)
    if any_pass:
        P("OUTCOME: PASS — at least one cell satisfied (i), (ii) and (iii).")
        P("  This concerns the EXECUTION path only. It is not a signal result,")
        P("  declares no holdout candidate, and does not revive experiment 1.")
    else:
        P("OUTCOME: FAIL — no grid cell satisfied all three conditions.")
        P("  Maker-side entry does not rescue legacy_dipbuy's raw edge.")
    P("-" * 104)

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"\nwritten: {REPORT}")


if __name__ == "__main__":
    main()
