"""Two-population separation test over two event-study runs.

Reads the events.csv of run A and run B (produced by backtest.event_study) and
reports, per horizon: each population's mean forward return, the A-minus-B
difference, a two-sample bootstrap CI95 of that difference, and the difference
net of each cost scenario.

The two runs must come from the same signal module, the same period, and the
same engine settings — only the population differs. That is checked against
results.json and the run aborts on a mismatch, because an A/B difference is
only interpretable when everything except the partition variable is held equal.

Two-sample bootstrap: A and B are resampled INDEPENDENTLY with replacement
(they are disjoint event sets of different sizes, so a paired bootstrap would
be wrong). Fixed seed; 2000 iterations by default.

Usage:
  python -m backtest.compare_populations <run_dir_A> <run_dir_B>
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

DEFAULT_ITERS = 2000
DEFAULT_SEED = 42
# Settings that must match for the comparison to mean anything. Everything
# except the population itself.
MUST_MATCH = ["min_24h_vol", "k_baseline", "seed", "max_entry_gap_min",
              "dedup_hours", "baseline_window_days", "round_trip_cost",
              "baseline_exclusion_hours", "sub_period"]


def load_run(d: Path):
    res = json.loads((d / "results.json").read_text(encoding="utf-8"))
    ev_path = d / "events.csv"
    ev = pd.read_csv(ev_path) if ev_path.exists() else pd.DataFrame()
    return res, ev


def two_sample_bootstrap(a: np.ndarray, b: np.ndarray, iters: int, seed: int,
                         h_ord: int):
    """Percentile CI95 for mean(a) - mean(b), resampling each independently."""
    if not len(a) or not len(b):
        return (float("nan"), float("nan"))
    rng = np.random.default_rng([seed, 777, h_ord])
    out = np.empty(iters)
    step = 200
    done = 0
    while done < iters:
        c = min(step, iters - done)
        ia = rng.integers(0, len(a), size=(c, len(a)))
        ib = rng.integers(0, len(b), size=(c, len(b)))
        out[done:done + c] = a[ia].mean(axis=1) - b[ib].mean(axis=1)
        done += c
    lo, hi = np.percentile(out, [2.5, 97.5])
    return float(lo), float(hi)


def clustered_bootstrap(a_val, a_key, b_val, b_key, iters, seed, h_ord):
    """CI95 for mean(a) - mean(b) resampling whole CLUSTERS with replacement.

    `*_key` assigns each observation to a cluster (here: its UTC hour). Clusters
    are drawn from the UNION of keys seen in either population, so A and B are
    always evaluated over the same resampled blocks of time — that is what
    preserves the cross-coin correlation an iid bootstrap destroys.

    An iid bootstrap treats 200 coins liquidating in the same minute as 200
    independent observations. They are closer to one. This is the honest
    interval; expect it to be several times wider.
    """
    keys = np.union1d(np.unique(a_key), np.unique(b_key))
    n_k = len(keys)
    if n_k == 0 or not len(a_val) or not len(b_val):
        return (float("nan"), float("nan")), 0
    # bucket observations by cluster once
    a_buckets = {k: a_val[a_key == k] for k in np.unique(a_key)}
    b_buckets = {k: b_val[b_key == k] for k in np.unique(b_key)}
    empty = np.array([], dtype=float)
    a_list = [a_buckets.get(k, empty) for k in keys]
    b_list = [b_buckets.get(k, empty) for k in keys]

    rng = np.random.default_rng([seed, 999, h_ord])
    out = np.full(iters, np.nan)
    for i in range(iters):
        pick = rng.integers(0, n_k, size=n_k)
        aa = np.concatenate([a_list[j] for j in pick]) if n_k else empty
        bb = np.concatenate([b_list[j] for j in pick]) if n_k else empty
        if len(aa) and len(bb):
            out[i] = aa.mean() - bb.mean()
    ok = out[~np.isnan(out)]
    if not len(ok):
        return (float("nan"), float("nan")), 0
    lo, hi = np.percentile(ok, [2.5, 97.5])
    return (float(lo), float(hi)), len(ok)


def fmt(x):
    return "     n/a" if x is None or (isinstance(x, float) and np.isnan(x)) \
        else f"{x * 100:+8.4f}%"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_a")
    ap.add_argument("run_b")
    ap.add_argument("--iters", type=int, default=DEFAULT_ITERS)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = ap.parse_args(argv)

    da, db = Path(args.run_a), Path(args.run_b)
    ra, ea = load_run(da)
    rb, eb = load_run(db)

    if ra["meta"]["signal"] != rb["meta"]["signal"]:
        raise SystemExit(f"ABORT: different signals "
                         f"({ra['meta']['signal']} vs {rb['meta']['signal']})")
    if ra["meta"]["period_label"] != rb["meta"]["period_label"]:
        raise SystemExit("ABORT: different periods — A/B must cover the same span")
    mism = [k for k in MUST_MATCH
            if ra["meta"]["args"].get(k) != rb["meta"]["args"].get(k)]
    if mism:
        raise SystemExit(f"ABORT: engine settings differ on {mism}; an A/B "
                         "difference is only interpretable when everything "
                         "except the population is held equal")

    va = ra["meta"]["args"].get("signal_variant")
    vb = rb["meta"]["args"].get("signal_variant")
    horizons = ra["meta"]["horizons"]
    costs = [ra["meta"]["args"]["round_trip_cost"]]
    costs += list(ra["meta"]["args"].get("extra_cost") or [])

    L = []
    L.append(f"POPULATION SEPARATION TEST — {ra['meta']['signal']}")
    L.append(f"period {ra['meta']['period_label']}")
    L.append(f"A = variant {va!r}  n={len(ea):,}   ({da.name})")
    L.append(f"B = variant {vb!r}  n={len(eb):,}   ({db.name})")
    L.append(f"two-sample bootstrap: {args.iters} iters, seed {args.seed}, "
             "A and B resampled independently")
    L.append("")
    hdr = (f"{'horizon':<8}{'n_A':>7}{'n_B':>8}{'mean_A':>11}{'mean_B':>11}"
           f"{'A-B':>11}{'CI95(A-B)':>24}")
    hdr += "".join(f"{'A-B@' + f'{c:.4f}':>13}" for c in costs)
    L.append(hdr)
    L.append("-" * len(hdr))

    rows = {}
    for h_ord, h in enumerate(horizons):
        col = f"ret_{h}"
        a = ea[col].to_numpy(dtype=float) if col in ea else np.array([])
        b = eb[col].to_numpy(dtype=float) if col in eb else np.array([])
        a = a[~np.isnan(a)]
        b = b[~np.isnan(b)]
        ma = float(a.mean()) if len(a) else float("nan")
        mb = float(b.mean()) if len(b) else float("nan")
        d = ma - mb
        ci = two_sample_bootstrap(a, b, args.iters, args.seed, h_ord)
        line = (f"{h:<8}{len(a):>7,}{len(b):>8,}{fmt(ma):>11}{fmt(mb):>11}"
                f"{fmt(d):>11}"
                f"{f'[{fmt(ci[0]).strip()},{fmt(ci[1]).strip()}]':>24}")
        line += "".join(f"{fmt(d - c):>13}" for c in costs)
        L.append(line)
        rows[h] = {"n_a": len(a), "n_b": len(b), "mean_a": ma, "mean_b": mb,
                   "a_minus_b": d, "ci95": list(ci),
                   "net_by_cost": {f"{c:.4f}": d - c for c in costs}}

    L.append("")
    L.append("A-B is the difference of MEAN forward returns (log-returns from "
             "entry open). Cost columns subtract a round-trip; note both "
             "populations would pay it, so the cost-adjusted A-B is the "
             "conservative 'is A tradeable relative to B' reading.")
    txt = "\n".join(L)
    print(txt)

    out = {"signal": ra["meta"]["signal"], "period": ra["meta"]["period_label"],
           "variant_a": va, "variant_b": vb, "run_a": str(da), "run_b": str(db),
           "iters": args.iters, "seed": args.seed, "horizons": rows}
    dest = da / "population_comparison.json"
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    (da / "population_comparison.txt").write_text(txt + "\n", encoding="utf-8")
    print(f"\nwritten: {dest}")
    return out


if __name__ == "__main__":
    main()
