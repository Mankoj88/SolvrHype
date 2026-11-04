"""Experiment 9 scorer — ema_cross_15m, decision rule of amendment 8a.

Order of checks (amendment 1b — the 15m mode is new shared engine code):
  1. null_random (5m, default flags) and null_random_4h (--dedup-hours 72),
     re-run after the engine change, must reproduce their recorded runs
     EXACTLY (event counts, paired diffs and iid CIs at every horizon);
  2. null_random_15m under exp-9 flags must have an hour-clustered CI95
     straddling 0 at 1h and 6h.
Only then is the verdict issued:
  POWER GATE: post-dedup n >= 300 on full train, else UNDERPOWERED.
  PASS = at 1h OR 6h, same horizon:
    (i)  net diff at c2 = raw - 0.0015 > 0 with hour-clustered CI95 of the net
         diff excluding 0 (clustered lower bound of raw diff > 0.0015);
    (ii) raw diff > 0 in BOTH train halves (own --sub-period runs).
  FAIL = anything else.

DESCRIPTIVE ONLY (never used for scoring): iid CI, UTC-day-clustered CI,
MFE/MAE within 6h (5m bars), TP/SL path statistics (5m bars), concentration.

Usage: python -m backtest.exp9_score   (newest run of each kind)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.event_study import load_tf
from backtest.execution_study import clustered_ci

HERE = Path(__file__).resolve().parent
OUT_ROOT = HERE / "output"
REPORT = OUT_ROOT / "exp9_report.txt"
HOLDOUT_START = pd.Timestamp("2026-04-01", tz="UTC")

SIGNAL = "ema_cross_15m"
NULL = "null_random_15m"
HORIZONS = ["1h", "6h"]
C1, C2 = 0.0009, 0.0015
POWER_N = 300
ITERS, SEED = 2000, 42
DEDUP_H = 6.0
WINDOW_MS = 6 * 3_600_000
SL = 0.01
TPS = [0.0175, 0.025]
# Recorded engine-control runs (docs/backtest_experiments.md) that the
# post-change re-runs must reproduce exactly.
RECORDED = {"null_random": "20260728_151104Z", "null_random_4h": "20260728_113640Z"}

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


def read_json(d: Path) -> dict:
    return json.loads((d / "results.json").read_text(encoding="utf-8"))


def load_results(d: Path) -> dict:
    r = read_json(d)
    a = r["meta"]["args"]
    assert not a.get("holdout"), f"{d}: holdout run"
    assert a["round_trip_cost"] == C2 and list(a["extra_cost"] or []) == [C1], d
    assert a["k_baseline"] == 20 and a["seed"] == SEED, d
    assert a["bootstrap_iters"] == ITERS and a["dedup_hours"] == DEDUP_H, d
    assert a["min_24h_vol"] == 500_000.0 and not a.get("baseline_exclusion_hours"), d
    assert not a.get("coins"), f"{d}: restricted coin list"
    m = r["meta"]
    assert m["timeframe"] == "15m" and m["baseline_window_days"] == 3, d
    assert m["entry_gap_min"] == 45 and m["horizons"] == HORIZONS, d
    assert pd.Timestamp(m["period_end_exclusive"]) <= HOLDOUT_START, d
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


def check_reproduction() -> bool:
    """Re-runs of the existing nulls must equal their recorded runs exactly."""
    ok_all = True
    for sig, ref_dir in RECORDED.items():
        ref = read_json(OUT_ROOT / sig / ref_dir)
        new_d = newest(sig, "", need_dump=False)
        new = read_json(new_d)
        assert new_d.name != ref_dir, f"{sig}: no re-run after the engine change"
        for k in ("dedup_hours", "round_trip_cost", "k_baseline", "seed", "extra_cost"):
            assert ref["meta"]["args"][k] == new["meta"]["args"][k], (sig, k)
        same = ref["diag"]["n_events_final"] == new["diag"]["n_events_final"]
        parts = [f"events {new['diag']['n_events_final']:,} "
                 f"(recorded {ref['diag']['n_events_final']:,})"]
        for h in ref["meta"]["horizons"]:
            a, b = ref["horizons"][h], new["horizons"][h]
            eq = (a["mean_diff_paired"] == b["mean_diff_paired"]
                  and a["ci95_diff"] == b["ci95_diff"]
                  and a["n_events"] == b["n_events"])
            same &= eq
            parts.append(f"{h} {pct(b['mean_diff_paired'])} {ci_s(b['ci95_diff'])}"
                         f"{'' if eq else ' ≠ recorded'}")
        P(f"  {sig:<15} re-run {new_d.name} (commit {new['meta']['git_commit'][:7]}): "
          + "  ".join(parts) + f"  -> {'EXACT' if same else 'MISMATCH'}")
        ok_all &= same
    return ok_all


def path_profile(ev: pd.DataFrame) -> pd.DataFrame:
    """Per event, walked on 5m bars from the entry 15m bar's open through the
    last 5m bar closing at or before entry + 6h: MFE/MAE (log) and, per TP,
    the first-touch outcome vs SL = -1% (simple returns). Descriptive only."""
    rows = []
    for coin, g in ev.groupby("coin", sort=False):
        df5 = load_tf(coin, "5m", HOLDOUT_START)
        t5 = df5.index.as_unit("ms").asi8
        o5 = df5["open"].to_numpy(dtype=float)
        hi = df5["high"].to_numpy(dtype=float)
        lo = df5["low"].to_numpy(dtype=float)
        et = g["entry_time"].dt.as_unit("ms").astype("int64").to_numpy()
        epx = g["entry_px"].to_numpy(dtype=float)
        a_idx = np.searchsorted(t5, et, side="left")
        b_idx = np.searchsorted(t5 + 300_000, et + WINDOW_MS, side="right") - 1
        # the 15m entry open IS the open of the first 5m bar in that 15m bin
        assert (t5[a_idx] < et + 900_000).all() and np.allclose(o5[a_idx], epx), coin
        rec = {"mfe": [], "mae": []}
        for tp in TPS:
            rec[f"out_{tp}"] = []
            rec[f"amb_{tp}"] = []
        for a, b, px in zip(a_idx, b_idx, epx):
            h, l_ = hi[a:b + 1], lo[a:b + 1]
            rec["mfe"].append(np.log(h.max() / px))
            rec["mae"].append(np.log(l_.min() / px))
            sl_hit = l_ <= px * (1 - SL)
            sl_i = int(np.argmax(sl_hit)) if sl_hit.any() else None
            for tp in TPS:
                tp_hit = h >= px * (1 + tp)
                tp_i = int(np.argmax(tp_hit)) if tp_hit.any() else None
                amb = tp_i is not None and sl_i is not None and tp_i == sl_i
                if tp_i is None and sl_i is None:
                    out = "neither"
                elif sl_i is not None and (tp_i is None or sl_i <= tp_i):
                    out = "sl_first"       # same-bar touch counted SL-first
                else:
                    out = "tp_first"
                rec[f"out_{tp}"].append(out)
                rec[f"amb_{tp}"].append(amb)
        rows.append(pd.DataFrame({"coin": coin, **rec}))
    return pd.concat(rows, ignore_index=True)


def pctiles(a):
    a = np.asarray(a, dtype=float)
    a = a[~np.isnan(a)]
    q = np.percentile(a, [25, 50, 75, 90])
    return (f"n={len(a):,}  mean {pct(a.mean())}  p25 {pct(q[0])}  p50 {pct(q[1])}"
            f"  p75 {pct(q[2])}  p90 {pct(q[3])}")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    P("EXPERIMENT 9 — ema_cross_15m (amendment 8a). TRAIN only.")
    P("diff = mean(event log return − mean of its matched baseline draws).")
    P("Decision CI = clustered by UTC-hour of the signal bar (2000 iters, seed 42).")
    P("iid and UTC-day-clustered CIs are DESCRIPTIVE ONLY.")
    P()

    # ---- engine controls (amendment 1b)
    P("ENGINE CONTROLS (amendment 1b — the 15m mode changed shared code):")
    repro_ok = check_reproduction()
    nd = newest(NULL, "")
    nr = load_results(nd)
    nev = paired_events(nd, nr)
    nrows = horizon_rows(nev, nr)
    nd_ = nr["diag"]
    P(f"  null_random_15m --dedup-hours 6: fired {nd_['n_signal_bars_raw']:,} → "
      f"executable {nd_['n_pre_dedup']:,} → post-dedup {nd_['n_events_final']:,} "
      f"({nd.relative_to(HERE.parent)})")
    null_ok = True
    for h in HORIZONS:
        x = nrows[h]
        straddle = x["ci_hour"][0] < 0 < x["ci_hour"][1]
        null_ok &= straddle
        P(f"    {h}: diff {pct(x['diff'])}  CI hour {ci_s(x['ci_hour'])}  "
          f"CI day {ci_s(x['ci_day'])}  iid {ci_s(x['ci_iid'])}  "
          f"straddles 0: {'✓' if straddle else '✗'}")
    controls_ok = repro_ok and null_ok
    P(f"  controls {'PASS' if controls_ok else 'FAIL — no verdict may be issued'}")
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
    days = dg["n_events_final"] / dg["events_per_day"]
    ev = paired_events(dirs["full"], full)
    rows = horizon_rows(ev, full)
    n_final = dg["n_events_final"]
    P(f"\nFull train ({days:.0f} days): signal fired {dg['n_signal_bars_raw']:,} "
      f"({dg['n_signal_bars_raw'] / days:,.1f}/day) → in-universe {dg['n_in_universe']:,} "
      f"({dg['n_in_universe'] / days:,.1f}/day) → executable, BEFORE de-overlap "
      f"{dg['n_pre_dedup']:,} ({dg['n_pre_dedup'] / days:,.1f}/day) → post-dedup "
      f"{n_final:,} ({dg['events_per_day']:.2f}/day)")
    P(f"  de-overlap removed {dg['n_deduped']:,} of {dg['n_pre_dedup']:,} executable "
      f"events ({dg['n_deduped'] / dg['n_pre_dedup'] * 100:.1f}%); "
      f"{full['concentration']['n_coins_with_events']} coins")
    for k in ("half1", "half2"):
        d2 = res[k]["diag"]
        P(f"  {k}: pre-dedup {d2['n_pre_dedup']:,} → post-dedup {d2['n_events_final']:,}")
    power_ok = n_final >= POWER_N
    P(f"POWER GATE: {'passed' if power_ok else 'NOT passed'} ({n_final:,} vs {POWER_N})")
    P()
    hdr = (f"{'h':<4}{'n':>8}{'event':>11}{'baseline':>11}{'raw diff':>11}"
           f"{'CI95 hour-clustered':>24}{'net@c1':>11}{'net@c2':>11}{'half1':>11}{'half2':>11}")
    P(hdr)
    P("-" * len(hdr))
    for h in HORIZONS:
        x = rows[h]
        x["h1"] = res["half1"]["horizons"][h]["mean_diff_paired"]
        x["h2"] = res["half2"]["horizons"][h]["mean_diff_paired"]
        P(f"{h:<4}{x['n']:>8}{pct(x['mean_event']):>11}{pct(x['mean_base']):>11}"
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

    # ---- descriptive
    P("\nDESCRIPTIVE ONLY — never used for scoring.")
    prof = path_profile(ev)
    P("(a) excursions within 6h of entry (log returns from entry, 5m bars):")
    P(f"  MFE 6h: {pctiles(prof['mfe'])}")
    P(f"  MAE 6h: {pctiles(prof['mae'])}")
    P("(b) path geometry, 5m bars, entry = next 15m bar open, SL −1% (simple returns);"
      " a 5m bar touching both levels counts SL-first:")
    for tp in TPS:
        o = prof[f"out_{tp}"].value_counts(normalize=True)
        P(f"  TP +{tp * 100:.2f}%: TP before SL {o.get('tp_first', 0) * 100:.1f}%  "
          f"SL before TP {o.get('sl_first', 0) * 100:.1f}%  neither within 6h "
          f"{o.get('neither', 0) * 100:.1f}%  (ambiguous same-bar events: "
          f"{int(prof[f'amb_{tp}'].sum()):,})")
    hc = ev["k_hour"].value_counts()
    top10 = hc.head(10)
    P(f"(c) concentration: top-10 UTC-hours hold {top10.sum() / len(ev) * 100:.1f}% of events "
      f"({len(hc):,} distinct hours; largest hour {top10.iloc[0]:,} events at "
      f"{pd.Timestamp(top10.index[0], unit='ms', tz='UTC')}); top-5 coins hold "
      f"{full['concentration']['top5_share'] * 100:.1f}%: "
      + ", ".join(f"{c}({n})" for c, n in full["concentration"]["top_coins"]))

    # ---- decision
    P("\nDECISION RULE:")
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
    if not controls_ok:
        v = "NO VERDICT — engine controls failed"
    elif not power_ok:
        v = "UNDERPOWERED"
    else:
        v = ("PASS at " + "/".join(passed)) if passed else "FAIL"
    P(f"\nVERDICT: {v}")
    REPORT.write_text("\n".join(_lines) + "\n", encoding="utf-8")
    print(f"\nreport: {REPORT}")


if __name__ == "__main__":
    main()
