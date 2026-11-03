"""Experiment 7 scorer — breakout_retest_4h, decision rule of amendment 7a.

Reads event_study output (TRAIN runs only) plus 4h TRAIN candles for the
descriptive excursion / stop-distance profile, and applies:

  POWER GATE: post-dedup n >= 300 on full train, else UNDERPOWERED.
  PASS = at 24h OR 48h, same horizon:
    (i)  net diff at c2 = raw - 0.0015 > 0 with hour-clustered CI95 of the net
         diff excluding 0 (clustered lower bound of raw diff > 0.0015);
    (ii) raw diff > 0 in BOTH train halves (own --sub-period runs).
  FAIL = anything else.

Null control (amendment 1b): null_random_4h under the same flags must have an
hour-clustered CI95 straddling 0 at 24h and 48h, else no verdict is issued.

Descriptive only: iid CI (engine), UTC-day-clustered CI, MFE/MAE within
24h/48h, entry-to-zone_low distance, and the zone_tol x retest_window grid
(never used to pick a cell). The engine's 72h column is not registered and is
not read.

Usage: python -m backtest.exp7_score   (newest run of each kind)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.event_study import TF_MS, excursion_arrays, load_tf
from backtest.execution_study import clustered_ci
from backtest.signals import breakout_retest_4h as sigmod

HERE = Path(__file__).resolve().parent
OUT_ROOT = HERE / "output"
REPORT = OUT_ROOT / "exp7_report.txt"
HOLDOUT_START = pd.Timestamp("2026-04-01", tz="UTC")

SIGNAL = "breakout_retest_4h"
NULL = "null_random_4h"
HORIZONS = ["24h", "48h"]
C1, C2 = 0.0009, 0.0015
POWER_N = 300
ITERS, SEED = 2000, 42
DEDUP_H = 48.0
GRID_TOL = [0.2, 0.3, 0.5]
GRID_RW = [8, 12, 20]
LOCKED = (0.3, 12)

_lines: list[str] = []


def P(s=""):
    print(s)
    _lines.append(s)


def pct(x):
    return "n/a" if x is None or not np.isfinite(x) else f"{x * 100:+.4f}%"


def ci_s(ci):
    return f"[{ci[0] * 100:+.4f}, {ci[1] * 100:+.4f}]"


def newest(signal: str, tag: str, need_dump: bool = True) -> Path:
    root = OUT_ROOT / signal
    cands = [d for d in sorted(root.iterdir())
             if d.is_dir() and (d / "results.json").exists()
             and d.name[len("YYYYMMDD_HHMMSSZ"):] == tag
             and (not need_dump or (d / "baseline_draws.csv").exists())]
    if not cands:
        raise SystemExit(f"no {signal} run tagged '{tag}' under {root}")
    return cands[-1]


def load_results(d: Path) -> dict:
    r = json.loads((d / "results.json").read_text(encoding="utf-8"))
    a = r["meta"]["args"]
    assert not a.get("holdout"), f"{d}: holdout run"
    assert a["round_trip_cost"] == C2 and list(a["extra_cost"] or []) == [C1], d
    assert a["k_baseline"] == 20 and a["seed"] == SEED, d
    assert a["bootstrap_iters"] == ITERS and a["dedup_hours"] == DEDUP_H, d
    assert a["min_24h_vol"] == 500_000.0 and not a.get("baseline_exclusion_hours"), d
    assert not a.get("coins"), f"{d}: restricted coin list"
    assert r["meta"]["timeframe"] == "4h" and r["meta"]["baseline_window_days"] == 7, d
    assert pd.Timestamp(r["meta"]["period_end_exclusive"]) <= HOLDOUT_START, d
    return r


def paired_events(d: Path, r: dict) -> pd.DataFrame:
    """events.csv with per-event paired diffs rebuilt from the baseline dump;
    must reproduce the engine's mean paired diff exactly."""
    ev = pd.read_csv(d / "events.csv", parse_dates=["signal_time", "entry_time"])
    bd = pd.read_csv(d / "baseline_draws.csv")
    assert ev["signal_time"].max() < HOLDOUT_START
    ev["event_ord"] = ev.groupby("coin", sort=False).cumcount()
    cnt = bd.groupby(["coin", "event_ord"]).size().rename("n_dump")
    bm = bd.groupby(["coin", "event_ord"])[[f"ret_{h}" for h in HORIZONS]].mean()
    bm.columns = [f"base_{h}" for h in HORIZONS]
    ev = ev.join(bm, on=["coin", "event_ord"]).join(cnt, on=["coin", "event_ord"])
    assert (ev["n_dump"].fillna(0).astype(int) == ev["n_baseline"]).all(), d
    for h in HORIZONS:
        ev[f"d_{h}"] = ev[f"ret_{h}"] - ev[f"base_{h}"]
        engine = r["horizons"][h]["mean_diff_paired"]
        got = ev[f"d_{h}"].dropna().mean()
        assert abs(got - engine) < 1e-9, f"{d} {h}: rebuilt {got} != engine {engine}"
    st = ev["signal_time"].dt.as_unit("ms")
    ev["k_hour"] = st.dt.floor("h").astype("int64")
    ev["k_day"] = st.dt.floor("D").astype("int64")
    return ev


def horizon_rows(ev: pd.DataFrame, r: dict) -> dict:
    out = {}
    for h_ord, h in enumerate(HORIZONS):
        dd = ev[f"d_{h}"].to_numpy(dtype=float)
        ok = ~np.isnan(dd)
        out[h] = {
            "n": int(ok.sum()),
            "diff": float(dd[ok].mean()) if ok.any() else np.nan,
            "ci_iid": tuple(r["horizons"][h]["ci95_diff"]),
            "ci_hour": clustered_ci(dd[ok], ev["k_hour"].to_numpy()[ok], ITERS, SEED, h_ord),
            "ci_day": clustered_ci(dd[ok], ev["k_day"].to_numpy()[ok], ITERS, SEED, 10 + h_ord),
            "n_hours": int(ev.loc[ok, "k_hour"].nunique()),
            "n_days": int(ev.loc[ok, "k_day"].nunique()),
            "mean_event": r["horizons"][h]["mean_event"],
            "mean_base": r["horizons"][h]["mean_baseline"],
        }
    return out


def structure_profile(ev: pd.DataFrame) -> pd.DataFrame:
    """Per event: MFE/MAE at 24h/48h and entry-to-zone_low distance."""
    rows = []
    for coin, g in ev.groupby("coin", sort=False):
        df4 = load_tf(coin, "4h", HOLDOUT_START)
        det = sigmod.compute_detail(df4).set_index("signal_time")
        times = df4.index.as_unit("ms").asi8
        hi = df4["high"].to_numpy(dtype=float)
        lo = df4["low"].to_numpy(dtype=float)
        et = g["entry_time"].dt.as_unit("ms").astype("int64").to_numpy()
        eidx = np.searchsorted(times, et)
        assert (times[eidx] == et).all(), coin
        epx = g["entry_px"].to_numpy(dtype=float)
        rec = {"coin": coin, "signal_time": g["signal_time"].to_numpy()}
        for h in HORIZONS:
            mfe, mae = excursion_arrays(times, hi, lo, eidx, epx, et,
                                        int(h[:-1]) * 3_600_000, TF_MS["4h"])
            rec[f"mfe_{h}"], rec[f"mae_{h}"] = mfe, mae
        zl = det.reindex(pd.DatetimeIndex(g["signal_time"]))["zone_low"].to_numpy()
        assert not np.isnan(zl).any(), f"{coin}: event without zone detail"
        rec["sl_dist"] = (epx - zl) / epx
        rows.append(pd.DataFrame(rec))
    return pd.concat(rows, ignore_index=True)


def pctiles(a):
    a = np.asarray(a, dtype=float)
    a = a[~np.isnan(a)]
    q = np.percentile(a, [25, 50, 75, 90])
    return (f"n={len(a):,}  mean {pct(a.mean())}  p25 {pct(q[0])}  p50 {pct(q[1])}"
            f"  p75 {pct(q[2])}  p90 {pct(q[3])}")


def main():
    sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles default to cp1252
    P("EXPERIMENT 7 — breakout_retest_4h (amendment 7a). TRAIN only.")
    P("diff = mean(event log return − mean of its matched baseline draws).")
    P("Decision CI = clustered by UTC-hour of the signal bar (2000 iters, seed 42).")
    P("iid and UTC-day-clustered CIs are DESCRIPTIVE ONLY.")
    P()

    # ---- null control (amendment 1b)
    nd = newest(NULL, "")
    nr = load_results(nd)
    nrows = horizon_rows(paired_events(nd, nr), nr)
    P(f"NULL CONTROL null_random_4h, --dedup-hours 48: "
      f"{nr['diag']['n_events_final']:,} events  ({nd.relative_to(HERE.parent)})")
    null_ok = True
    for h in HORIZONS:
        x = nrows[h]
        straddle = x["ci_hour"][0] < 0 < x["ci_hour"][1]
        null_ok &= straddle
        P(f"  {h}: diff {pct(x['diff'])}  CI hour {ci_s(x['ci_hour'])}  "
          f"CI day {ci_s(x['ci_day'])}  iid {ci_s(x['ci_iid'])}  "
          f"straddles 0: {'✓' if straddle else '✗'}")
    P(f"  null control {'PASSES' if null_ok else 'FAILS — no verdict may be issued'}")
    P()

    # ---- main runs
    dirs = {"full": newest(SIGNAL, ""),
            "half1": newest(SIGNAL, "_half1", need_dump=False),
            "half2": newest(SIGNAL, "_half2", need_dump=False)}
    res = {k: load_results(d) for k, d in dirs.items()}
    for k, d in dirs.items():
        P(f"  {k:<6} {d.relative_to(HERE.parent)}  commit {res[k]['meta']['git_commit'][:7]}")
    full = res["full"]
    dg = full["diag"]
    ev = paired_events(dirs["full"], full)
    rows = horizon_rows(ev, full)
    n_final = dg["n_events_final"]
    P(f"\nFull train: fired {dg['n_signal_bars_raw']:,} → in-universe {dg['n_in_universe']:,}"
      f" → executable {dg['n_pre_dedup']:,} → post-dedup {n_final:,} "
      f"({dg['events_per_day']:.2f}/day, {full['concentration']['n_coins_with_events']} coins, "
      f"top-5 share {full['concentration']['top5_share'] * 100:.1f}%)")
    for k in ("half1", "half2"):
        P(f"  {k}: {res[k]['diag']['n_events_final']:,} events post-dedup")
    power_ok = n_final >= POWER_N
    P(f"POWER GATE: {'passed' if power_ok else 'NOT passed'} ({n_final:,} vs {POWER_N})")
    P()
    hdr = (f"{'h':<5}{'n':>6}{'event':>11}{'baseline':>11}{'raw diff':>11}"
           f"{'CI95 hour-clustered':>24}{'net@c1':>11}{'net@c2':>11}{'half1':>11}{'half2':>11}")
    P(hdr)
    P("-" * len(hdr))
    for h in HORIZONS:
        x = rows[h]
        x["h1"] = res["half1"]["horizons"][h]["mean_diff_paired"]
        x["h2"] = res["half2"]["horizons"][h]["mean_diff_paired"]
        P(f"{h:<5}{x['n']:>6}{pct(x['mean_event']):>11}{pct(x['mean_base']):>11}"
          f"{pct(x['diff']):>11}{ci_s(x['ci_hour']):>24}{pct(x['diff'] - C1):>11}"
          f"{pct(x['diff'] - C2):>11}{pct(x['h1']):>11}{pct(x['h2']):>11}")
    P("\nnet-of-c2 diff CI95 (hour-clustered, decision) and descriptive intervals:")
    for h in HORIZONS:
        x = rows[h]
        net_ci = (x["ci_hour"][0] - C2, x["ci_hour"][1] - C2)
        P(f"  {h}: net@c2 {pct(x['diff'] - C2)} CI {ci_s(net_ci)}   | raw diff CI iid "
          f"{ci_s(x['ci_iid'])}  day-clustered {ci_s(x['ci_day'])}  "
          f"({x['n_hours']:,} hour clusters, {x['n_days']:,} day clusters)")
    P("  half-period iid CI95 (reference): " + "  ".join(
        f"{h} h1 {ci_s(res['half1']['horizons'][h]['ci95_diff'])} "
        f"h2 {ci_s(res['half2']['horizons'][h]['ci95_diff'])}" for h in HORIZONS))

    # ---- descriptive structure profile
    P("\nDESCRIPTIVE ONLY — excursions from entry (log returns, 4h-bar resolution):")
    prof = structure_profile(ev)
    for h in HORIZONS:
        P(f"  MFE {h}: {pctiles(prof[f'mfe_{h}'])}")
        P(f"  MAE {h}: {pctiles(prof[f'mae_{h}'])}")
    P(f"  entry→zone_low distance (structural SL): {pctiles(prof['sl_dist'])}")
    P(f"  share of events entering BELOW zone_low (distance < 0): "
      f"{(prof['sl_dist'] < 0).mean() * 100:.1f}%")

    # ---- descriptive grid
    P("\nDESCRIPTIVE ONLY — sensitivity grid, full train. NOT used to select a cell;")
    P("only the locked cell (0.3, 12) is scored by the decision rule.")
    ghdr = (f"{'tol':>5}{'rw':>4}{'n':>7}" + "".join(
        f"{h + ' diff':>12}{'CI hour':>22}{'net@c2':>11}" for h in HORIZONS))
    P(ghdr)
    P("-" * len(ghdr))
    for tol in GRID_TOL:
        for rw in GRID_RW:
            if (tol, rw) == LOCKED:
                gd, gr, gev, grows = dirs["full"], full, ev, rows
            else:
                gd = newest(SIGNAL, f"_tol{tol}_rw{rw}")
                gr = load_results(gd)
                assert gr["meta"]["args"]["signal_variant"] == f"tol{tol}_rw{rw}"
                gev = paired_events(gd, gr)
                grows = horizon_rows(gev, gr)
            line = f"{tol:>5}{rw:>4}{gr['diag']['n_events_final']:>7}"
            for h in HORIZONS:
                x = grows[h]
                line += f"{pct(x['diff']):>12}{ci_s(x['ci_hour']):>22}{pct(x['diff'] - C2):>11}"
            P(line + ("   <- locked" if (tol, rw) == LOCKED else ""))

    # ---- decision
    P("\nDECISION RULE (locked cell only):")
    checks = {}
    for h in HORIZONS:
        x = rows[h]
        checks[h] = {
            "(i) net@c2>0, clustered CI excl 0": (x["diff"] - C2 > 0
                                                  and x["ci_hour"][0] - C2 > 0),
            "(ii) raw diff>0 both halves": x["h1"] > 0 and x["h2"] > 0,
        }
        P(f"  {h}: " + "  ".join(f"{k} {'✓' if v else '✗'}" for k, v in checks[h].items()))
    passed = [h for h in HORIZONS if all(checks[h].values())]
    if not null_ok:
        v = "NO VERDICT — null control failed"
    elif not power_ok:
        v = "UNDERPOWERED"
    else:
        v = ("PASS at " + "/".join(passed)) if passed else "FAIL"
    P(f"\nVERDICT: {v}")
    REPORT.write_text("\n".join(_lines) + "\n", encoding="utf-8")
    print(f"\nreport: {REPORT}")


if __name__ == "__main__":
    main()
