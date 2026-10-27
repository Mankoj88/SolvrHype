"""Experiment 8 scorer — legacy_dipbuy_loose, decision rule of amendment 6a.

Reads event_study output only (no candle data, TRAIN runs only) and applies
the pre-registered rule:

  PASS = at 1h OR 6h, all at the SAME horizon:
    (i)   full-train raw diff > 0 with the CLUSTERED CI95 excluding 0
    (ii)  full-train net diff at c2 = 0.0015 > 0
    (iii) raw diff > 0 in BOTH train halves (own --sub-period runs)
    (iv)  full-train events/day >= 5
  FAIL = anything else.

Clustered CI95: block bootstrap of the mean paired diff (event return minus
the mean of that event's matched baseline draws), resampling whole UTC-hours
of the signal bar across coins, 2000 iterations, seed 42. Per-event baseline
means are rebuilt from the full run's baseline_draws.csv (--dump-baseline);
the rebuilt mean paired diff must reproduce the engine's own figure, else the
scorer aborts. iid CIs are the engine's and are reported for comparison only.

Experiment 1 (legacy_dipbuy) is scored by the same code for a DESCRIPTIVE
side-by-side; its verdict stands and is not re-scored.

Usage: python -m backtest.exp8_score   (picks the newest run of each kind;
override with --loose-full/--loose-half1/... directory paths)
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.execution_study import clustered_ci

HERE = Path(__file__).resolve().parent
OUT_ROOT = HERE / "output"
REPORT = OUT_ROOT / "exp8_report.txt"
HOLDOUT_START = pd.Timestamp("2026-04-01", tz="UTC")

HORIZONS = ["15m", "1h", "6h"]
DECISION_HORIZONS = ["1h", "6h"]
COST_C2 = 0.0015
MIN_EVENTS_PER_DAY = 5.0
ITERS = 2000
SEED = 42

_lines: list[str] = []


def P(s=""):
    print(s)
    _lines.append(s)


def pct(x):
    return "n/a" if x is None or not np.isfinite(x) else f"{x * 100:+.4f}%"


def ci_s(ci):
    return f"[{ci[0] * 100:+.4f}, {ci[1] * 100:+.4f}]"


def newest(signal: str, suffix: str, need_dump: bool) -> Path:
    root = OUT_ROOT / signal
    cands = []
    for d in sorted(root.iterdir()):
        if not d.is_dir() or not (d / "results.json").exists():
            continue
        tag = d.name[len("YYYYMMDD_HHMMSSZ"):]
        if tag != suffix:
            continue
        if need_dump and not (d / "baseline_draws.csv").exists():
            continue
        cands.append(d)
    if not cands:
        raise SystemExit(f"no {signal} run with tag '{suffix}'"
                         f"{' and baseline_draws.csv' if need_dump else ''} under {root}")
    return cands[-1]


def load_results(d: Path) -> dict:
    r = json.loads((d / "results.json").read_text(encoding="utf-8"))
    a = r["meta"]["args"]
    # engine settings must be experiment 1's (amendment 6a "Measurement").
    # Runs older than a flag lack its key; absent == that flag's default.
    assert a.get("holdout", False) is False, f"{d}: holdout run"
    assert a["round_trip_cost"] == COST_C2 and a["k_baseline"] == 20, d
    assert a["seed"] == SEED and a["bootstrap_iters"] == ITERS, d
    assert a.get("dedup_hours", 0) == 0 and a["min_24h_vol"] == 500_000.0, d
    assert not a.get("baseline_exclusion_hours"), d
    assert not a.get("coins"), f"{d}: restricted coin list"
    end = pd.Timestamp(r["meta"]["period_end_exclusive"])
    assert end <= HOLDOUT_START, f"{d}: period reaches the holdout"
    return r


def clustered_full(d: Path, r: dict) -> dict:
    """Clustered CI95 per horizon from a full-train --dump-baseline run."""
    ev = pd.read_csv(d / "events.csv", parse_dates=["signal_time"])
    bd = pd.read_csv(d / "baseline_draws.csv")
    assert ev["signal_time"].max() < HOLDOUT_START
    # events.csv is written coin by coin in event order; event_ord in the
    # baseline dump is the per-coin event index.
    ev["event_ord"] = ev.groupby("coin", sort=False).cumcount()
    cnt = bd.groupby(["coin", "event_ord"]).size().rename("n_dump")
    bm = bd.groupby(["coin", "event_ord"])[[f"ret_{h}" for h in HORIZONS]].mean()
    bm.columns = [f"base_{h}" for h in HORIZONS]
    ev = ev.join(bm, on=["coin", "event_ord"]).join(cnt, on=["coin", "event_ord"])
    nb = ev["n_dump"].fillna(0).astype(int)
    assert (nb == ev["n_baseline"]).all(), "baseline dump does not align with events"
    keys = (ev["signal_time"].dt.floor("h").dt.as_unit("ms")
            .astype("int64").to_numpy())
    out = {}
    for h_ord, h in enumerate(HORIZONS):
        d_ = (ev[f"ret_{h}"] - ev[f"base_{h}"]).to_numpy(dtype=float)
        ok = ~np.isnan(d_)
        engine = r["horizons"][h]["mean_diff_paired"]
        assert abs(d_[ok].mean() - engine) < 1e-9, (
            f"{h}: rebuilt diff {d_[ok].mean()} != engine {engine}")
        out[h] = {"ci_clustered": clustered_ci(d_[ok], keys[ok], ITERS, SEED, h_ord),
                  "n_hours": int(len(np.unique(keys[ok])))}
    return out


def score(signal: str, dirs: dict) -> dict:
    full = load_results(dirs["full"])
    halves = {k: load_results(dirs[k]) for k in ("half1", "half2")}
    cl = clustered_full(dirs["full"], full)
    rows = {}
    for h in HORIZONS:
        f = full["horizons"][h]
        rows[h] = {
            "diff": f["mean_diff_paired"],
            "ci_iid": tuple(f["ci95_diff"]),
            "ci_cl": cl[h]["ci_clustered"],
            "net": f["mean_diff_paired"] - COST_C2,
            "h1": halves["half1"]["horizons"][h]["mean_diff_paired"],
            "h1_ci": tuple(halves["half1"]["horizons"][h]["ci95_diff"]),
            "h2": halves["half2"]["horizons"][h]["mean_diff_paired"],
            "h2_ci": tuple(halves["half2"]["horizons"][h]["ci95_diff"]),
            "n_hours": cl[h]["n_hours"],
        }
    return {"signal": signal, "dirs": dirs, "rows": rows,
            "n_events": full["diag"]["n_events_final"],
            "epd": full["diag"]["events_per_day"],
            "epd_h1": halves["half1"]["diag"]["events_per_day"],
            "epd_h2": halves["half2"]["diag"]["events_per_day"],
            "commit": full["meta"]["git_commit"]}


def verdict(s: dict) -> tuple[str, dict]:
    checks = {}
    for h in DECISION_HORIZONS:
        r = s["rows"][h]
        checks[h] = {
            "(i) diff>0, clustered CI excl 0": r["diff"] > 0 and r["ci_cl"][0] > 0,
            "(ii) net@0.0015 > 0": r["net"] > 0,
            "(iii) diff>0 both halves": r["h1"] > 0 and r["h2"] > 0,
            "(iv) events/day >= 5": s["epd"] >= MIN_EVENTS_PER_DAY,
        }
    passed = [h for h in DECISION_HORIZONS if all(checks[h].values())]
    return ("PASS at " + "/".join(passed) if passed else "FAIL"), checks


def report(sides: list[dict]):
    for s in sides:
        P(f"{s['signal']}: {s['n_events']:,} events, {s['epd']:.2f}/day full train "
          f"(half1 {s['epd_h1']:.2f}/day, half2 {s['epd_h2']:.2f}/day), "
          f"engine commit {s['commit'][:7]}")
        for k, d in s["dirs"].items():
            P(f"    {k:<6} {d.relative_to(HERE.parent)}")
    P()
    hdr = (f"{'signal':<22}{'h':<5}{'raw diff':>11}{'CI95 clustered':>24}"
           f"{'CI95 iid (ref)':>24}{'net@c2':>11}{'half1':>11}{'half2':>11}")
    P(hdr)
    P("-" * len(hdr))
    for h in HORIZONS:
        for s in sides:
            r = s["rows"][h]
            P(f"{s['signal']:<22}{h:<5}{pct(r['diff']):>11}{ci_s(r['ci_cl']):>24}"
              f"{ci_s(r['ci_iid']):>24}{pct(r['net']):>11}{pct(r['h1']):>11}{pct(r['h2']):>11}")
    P()
    P("half-period iid CI95 (engine, reference only):")
    for h in HORIZONS:
        for s in sides:
            r = s["rows"][h]
            P(f"  {s['signal']:<22}{h:<5} half1 {ci_s(r['h1_ci'])}   half2 {ci_s(r['h2_ci'])}")
    P()
    for s in sides:
        P(f"distinct UTC-hours (clusters), {s['signal']}: "
          + ", ".join(f"{h} {s['rows'][h]['n_hours']:,}" for h in HORIZONS))


def main(argv=None):
    ap = argparse.ArgumentParser()
    for sig in ("loose", "legacy"):
        for k in ("full", "half1", "half2"):
            ap.add_argument(f"--{sig}-{k}", type=Path, default=None)
    args = ap.parse_args(argv)

    def dirs_for(signal, prefix):
        return {k: getattr(args, f"{prefix}_{k}") or newest(
                    signal, "" if k == "full" else f"_{k}", need_dump=(k == "full"))
                for k in ("full", "half1", "half2")}

    loose = score("legacy_dipbuy_loose", dirs_for("legacy_dipbuy_loose", "loose"))
    legacy = score("legacy_dipbuy", dirs_for("legacy_dipbuy", "legacy"))

    P("EXPERIMENT 8 — legacy_dipbuy_loose (amendment 6a). TRAIN only.")
    P("diff = mean(event return − mean of its matched baseline draws), log returns.")
    P("Decision CI = clustered (whole UTC-hours, 2000 iters, seed 42); iid = reference only.")
    P("Experiment 1 rows are DESCRIPTIVE; its verdict (FAIL) stands.")
    P()
    report([loose, legacy])
    P()
    v, checks = verdict(loose)
    P("DECISION RULE (experiment 8 only):")
    for h in DECISION_HORIZONS:
        P(f"  {h}: " + "  ".join(f"{k} {'✓' if ok else '✗'}" for k, ok in checks[h].items()))
    P(f"\nVERDICT: {v}")
    REPORT.write_text("\n".join(_lines) + "\n", encoding="utf-8")
    print(f"\nreport: {REPORT}")


if __name__ == "__main__":
    main()
