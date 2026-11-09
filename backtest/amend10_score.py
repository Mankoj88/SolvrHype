"""Amendment 10 scorer — the buffered-baseline gate (10e), then the re-measurement
(10f) and the short-horizon check (10g).

  python -m backtest.amend10_score --gate-only   -> backtest/output/amend10_gate.txt
  python -m backtest.amend10_score --short-only  -> backtest/output/amend10_short.txt (10g only)
  python -m backtest.amend10_score               -> backtest/output/amend10_report.txt

GATE (10e). G1: the exact design bias of backtest/baseline_bias.py
(backtest/output/amend10_bias.json); every buffered cell must satisfy
|bias| < 0.05%. G2: every named null run under --baseline-mode buffered must have
an hour-clustered CI95 (2000 iters, seed 42) of its total-return diff that
straddles 0 at every horizon. |mean| is shown against 0.1% but does not gate.
Each null appears beside the same null under the legacy baseline, with the
change between the two (the same events, so the change carries no event noise).
Amendment 1b: the legacy re-runs must reproduce the recorded runs exactly.

RE-MEASUREMENT (10f), only after the gate reads ADOPT: experiments 10, 4 and 7,
legacy and buffered side by side, each under its own registered rule and alpha.
SHORT-HORIZON CHECK (10g, descriptive): the implied legacy correction
M x H / (2W) for experiments 1, 2, 3, 5, 6, 8, 9.

OUTCOME, 2026-11-09: the gate FAILED. G1: under random entry the buffered design
fabricates a bias of up to 2.8% in magnitude at 48-72h, and 51 of 68 buffered
cells are at or above 0.05%. The fix was NOT adopted and 10f was not run.
report_remeasurement() is kept only so that the registered code stays
reproducible.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from backtest import exp7_score as e7
from backtest import exp10_score as e10
from backtest.baseline_bias import CONFIGS, GATE_ABS
from backtest.event_study import (DEFAULT_BASELINE_WINDOW_DAYS, DEFAULT_ENTRY_GAP_MIN,
                                  HOLDOUT_START, HORIZONS_MS, TRAIN_START,
                                  entry_executable, index_ms, load_tf, universe_mask)
from backtest.execution_study import clustered_ci

HERE = Path(__file__).resolve().parent
OUT_ROOT = HERE / "output"
GATE_TXT = OUT_ROOT / "amend10_gate.txt"
REPORT = OUT_ROOT / "amend10_report.txt"
BIAS_JSON = OUT_ROOT / "amend10_bias.json"
ITERS, SEED = 2000, 42
C1, C2 = 0.0009, 0.0015
NULL_MEAN_REF = 0.001
H_MS = 3_600_000

_lines: list[str] = []


def P(s=""):
    print(s, flush=True)
    _lines.append(s)


def pct(x, nd=4):
    return "n/a" if x is None or not np.isfinite(x) else f"{x * 100:+.{nd}f}%"


def ci_s(c, nd=4):
    return f"[{c[0] * 100:+.{nd}f}, {c[1] * 100:+.{nd}f}]"


def read_json(d: Path) -> dict:
    return json.loads((d / "results.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------- run lookup

def find_run(signal: str, *, mode: str, dedup: float, extra=None, sub=None,
             d_hours=None, out_tag=None, need_dump: bool = True) -> Path:
    """Newest run of `signal` whose recorded arguments match exactly."""
    hits = []
    for d in sorted((OUT_ROOT / signal).iterdir()):
        if not (d / "results.json").exists():
            continue
        if need_dump and not (d / "baseline_draws.csv").exists():
            continue
        r = read_json(d)
        a, m = r["meta"]["args"], r["meta"]
        if a.get("holdout") or a.get("coins") or a.get("signal_variant"):
            continue
        if (a.get("baseline_mode") or "legacy") != mode or a.get("sub_period") != sub:
            continue
        if float(a.get("dedup_hours") or 0.0) != float(dedup):
            continue
        if list(a.get("extra_cost") or []) != list(extra or []):
            continue
        if (a.get("out_tag") or None) != out_tag:
            continue
        if mode == "buffered" and (float(m["baseline_buffered"]["defining_lookback_hours"])
                                   != float(d_hours)):
            continue
        hits.append(d)
    if not hits:
        raise SystemExit(f"no {signal} run: mode={mode} dedup={dedup} extra={extra} "
                         f"sub={sub} D={d_hours} out_tag={out_tag}")
    return hits[-1]


def legacy_run(signal, **kw) -> Path:
    """The amendment-10 legacy re-run if there is one, else the recorded run."""
    try:
        return find_run(signal, mode="legacy", out_tag="a10legacy", **kw)
    except SystemExit:
        return find_run(signal, mode="legacy", out_tag=None, **kw)


# ------------------------------------------------------------- paired diffs

def paired(d: Path, r: dict) -> pd.DataFrame:
    """events.csv + per-event baseline means from the dump; must rebuild the
    engine's paired diff and n exactly. Buffered dumps: equal counts per side."""
    ev = pd.read_csv(d / "events.csv")
    bd = pd.read_csv(d / "baseline_draws.csv")
    for df in (ev, bd):
        df["signal_time"] = pd.to_datetime(df["signal_time"], utc=True)
    assert ev["signal_time"].max() < HOLDOUT_START and bd["signal_time"].max() < HOLDOUT_START
    hs = r["meta"]["horizons"]
    ev["event_ord"] = ev.groupby("coin", sort=False).cumcount()
    comps = ["ret"] + (["pret", "fund"] if f"pret_{hs[0]}" in ev.columns else [])
    cols = [f"{k}_{h}" for k in comps for h in hs]
    bm = bd.groupby(["coin", "event_ord"])[cols].mean()
    bm.columns = [f"b{c}" for c in cols]
    ev = ev.join(bm, on=["coin", "event_ord"])
    if "side" in bd.columns:
        s = bd.groupby(["coin", "event_ord"])["side"].sum()
        assert (s == 0).all(), f"{d}: unequal before/after draw counts"
    for h in hs:
        for k in comps:
            ev[f"d{k}_{h}"] = ev[f"{k}_{h}"] - ev[f"b{k}_{h}"]
        hz = r["horizons"][h]
        assert abs(ev[f"dret_{h}"].dropna().mean() - hz["mean_diff_paired"]) < 1e-9, (d, h)
        assert int(ev[f"dret_{h}"].notna().sum()) == hz["n_paired"], (d, h)
    st = ev["signal_time"].dt.as_unit("ms")
    ev["k_hour"] = st.dt.floor("h").astype("int64")
    ev["k_day"] = st.dt.floor("D").astype("int64")
    return ev


def hci(v: np.ndarray, keys: np.ndarray, tag: int, alpha: float = 0.05):
    ok = ~np.isnan(v)
    return clustered_ci(v[ok], keys[ok], ITERS, SEED, tag, alpha=alpha)


def straddles(c) -> bool:
    return c[0] < 0 < c[1]


# ------------------------------------------------------------- 1b reproduction

REPRO = [  # (signal, legacy kwargs, recorded dir for diag+horizons, dir+files byte-compared)
    ("null_random", dict(dedup=0), "20260728_151104Z", "20261109_070411Z", ["events.csv"]),
    ("null_random_4h", dict(dedup=72), "20260728_113640Z", "20261109_070409Z", ["events.csv"]),
    ("null_random_15m", dict(dedup=6, extra=[0.0009]), "20261104_092633Z", "20261104_092633Z",
     ["events.csv", "baseline_draws.csv"]),
    ("null_random_1h_long", dict(dedup=72, extra=[0.0009]), "20261109_084356Z",
     "20261109_084356Z", ["events.csv", "baseline_draws.csv"]),
    ("null_random_1h_short", dict(dedup=72, extra=[0.0009]), "20261109_084356Z",
     "20261109_084356Z", ["events.csv", "baseline_draws.csv"]),
]


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def same_run(new: Path, ref: Path) -> bool:
    a, b = read_json(ref), read_json(new)
    ok = a["diag"] == {k: v for k, v in b["diag"].items() if k in a["diag"]}
    for h in a["meta"]["horizons"]:
        ok &= all(a["horizons"][h][k] == b["horizons"][h][k] for k in a["horizons"][h])
    return ok


def check_reproduction() -> bool:
    P("AMENDMENT 1b — legacy mode after the engine change reproduces the recorded runs:")
    ok_all = True
    for sig, kw, ref, byte_ref, files in REPRO:
        new = find_run(sig, mode="legacy", out_tag="a10legacy", **kw)
        ok = same_run(new, OUT_ROOT / sig / ref)
        parts = [f"diag+horizons vs {ref} {'EXACT' if ok else 'MISMATCH'}"]
        for f in files:
            same = sha(new / f) == sha(OUT_ROOT / sig / byte_ref / f)
            ok &= same
            parts.append(f"{f} {'identical' if same else 'DIFFERS'} to {byte_ref}")
        P(f"  {sig:<21} {new.name}: " + "; ".join(parts) + f" -> {'✓' if ok else '✗'}")
        ok_all &= ok
    return ok_all


# ------------------------------------------------------------- G1

def gate_g1() -> bool:
    res = json.loads(BIAS_JSON.read_text(encoding="utf-8"))
    rows = {(r["tf"], r["direction"], r["funding"], r["period"], r["design"], r["horizon"]): r
            for r in res["rows"]}
    P("G1 — exact design bias under random entry (backtest/baseline_bias.py; every eligible bar, "
      "full band means; no sampling).")
    P("     gate: |bias_buffered| < 0.05% in every cell; legacy shown for comparison, not gating.")
    from backtest.event_study import HORIZON_SETS
    ok_all, n_cells, n_bad = True, 0, 0
    for tf, (variants, d_list, periods) in CONFIGS.items():
        for direction, funding in variants:
            for pname in periods:
                hs = HORIZON_SETS[tf]
                leg = [rows.get((tf, direction, funding, pname, "legacy", h)) for h in hs]
                assert all(leg), (tf, direction, pname)
                P(f"  {tf:>3} {direction:<5}{' +funding' if funding else '         '} {pname:<5} "
                  f"legacy      " + "  ".join(f"{h} {pct(x['bias'])} (n {x['n_bars']:,})"
                                              for h, x in zip(hs, leg)))
                for d in d_list:
                    cells = [rows.get((tf, direction, funding, pname, f"buffered:D{d}h", h))
                             for h in hs]
                    assert all(cells), (tf, direction, pname, d)
                    parts = []
                    for h, x in zip(hs, cells):
                        n_cells += 1
                        good = x["bias"] is not None and abs(x["bias"]) < GATE_ABS
                        ok_all &= good
                        n_bad += 0 if good else 1
                        parts.append(f"{h} {pct(x['bias'])} (n {x['n_bars']:,}){'' if good else ' ✗'}")
                    P(f"  {'':>3} {'':<5}{'':9} {'':<5} buffered D{d:<4} " + "  ".join(parts))
    P(f"  G1: {'PASS' if ok_all else 'FAIL'} ({n_bad} of {n_cells} buffered cells at or above "
      f"0.05%)")
    return ok_all


# ------------------------------------------------------------- G2

NULL_SPECS = [  # (label, signal, dedup, extra, D values run buffered)
    ("null_random (5m)", "null_random", 0, None, [0]),
    ("null_random_15m", "null_random_15m", 6, [0.0009], [0]),
    ("null_random_4h --dedup-hours 72 (exp 4 flags)", "null_random_4h", 72, None, [0, 200]),
    ("null_random_4h --dedup-hours 48 (exp 7 flags)", "null_random_4h", 48, [0.0009], [0, 768]),
    ("null_random_1h_long", "null_random_1h_long", 72, [0.0009], [0, 72]),
    ("null_random_1h_short", "null_random_1h_short", 72, [0.0009], [0, 72]),
]


def gate_g2() -> bool:
    P("G2 — named nulls: hour-clustered CI95 of the TOTAL diff must straddle 0 at every horizon "
      "(buffered); |mean| vs 0.1% shown, not gating.")
    P("     change = buffered − legacy on the SAME events (event noise cancels), "
      "hour-clustered CI95, descriptive.")
    ok_all = True
    for label, sig, dedup, extra, d_list in NULL_SPECS:
        ld = legacy_run(sig, dedup=dedup, extra=extra)
        lr = read_json(ld)
        lev = paired(ld, lr)
        hs = lr["meta"]["horizons"]
        P(f"  {label}: {lr['diag']['n_events_final']:,} events | legacy {ld.name}")
        for h_ord, h in enumerate(hs):
            v = lev[f"dret_{h}"].to_numpy(float)
            c = hci(v, lev["k_hour"].to_numpy(), h_ord)
            P(f"    {h:>3} legacy        diff {pct(np.nanmean(v)):>9} CI95 hour {ci_s(c):<22}"
              f" ({'straddles' if straddles(c) else 'EXCLUDES 0'}; legacy is not gating)")
        for dh in d_list:
            bdir = find_run(sig, mode="buffered", dedup=dedup, extra=extra, d_hours=dh)
            br = read_json(bdir)
            bev = paired(bdir, br)
            same_events = (lev[["coin", "signal_time"]].reset_index(drop=True)
                           .equals(bev[["coin", "signal_time"]].reset_index(drop=True)))
            assert same_events, f"{sig}: event sets differ between modes"
            bb = br["meta"]["baseline_buffered"]
            nb = br["diag"]["n_events_no_baseline"]
            P(f"    buffered D = {dh:g}h (B = {bb['buffer_hours']:g}h, bands {bb['band_hours']:g}h) "
              f"{bdir.name}: events without a baseline {nb:,} (legacy "
              f"{lr['diag']['n_events_no_baseline']:,}), bands truncated "
              f"{br['diag'].get('n_events_band_truncated', 0):,}")
            for h_ord, h in enumerate(hs):
                v = bev[f"dret_{h}"].to_numpy(float)
                c = hci(v, bev["k_hour"].to_numpy(), h_ord)
                good = straddles(c)
                ok_all &= good
                ch = (bev[f"dret_{h}"] - lev[f"dret_{h}"]).to_numpy(float)
                cc = hci(ch, bev["k_hour"].to_numpy(), 50 + h_ord)
                m = np.nanmean(v)
                comp = ""
                if "dfund_" + h in bev.columns:
                    comp = (f" | price {pct(np.nanmean(bev[f'dpret_{h}']))} funding "
                            f"{pct(np.nanmean(bev[f'dfund_{h}']))}")
                P(f"    {h:>3} buffered D{dh:<4g} diff {pct(m):>9} CI95 hour {ci_s(c):<22} "
                  f"{'✓' if good else '✗ EXCLUDES 0'} | |mean| {'<' if abs(m) < NULL_MEAN_REF else '>='} "
                  f"0.1% | n {int((~np.isnan(v)).sum()):,} | change {pct(np.nanmean(ch))} "
                  f"{ci_s(cc)}{comp}")
    P(f"  G2: {'PASS' if ok_all else 'FAIL'}")
    return ok_all


# ------------------------------------------------------------- 10f re-measurement

def exp10_side(direction: str, dirs: dict) -> dict:
    res = {k: e10.load_results(d, direction, main_run=True) for k, d in dirs.items()}
    ev, _, integ = e10.paired(dirs["full"], res["full"], direction)
    rows = e10.horizon_rows(ev, e10.ALPHA_DECISION)
    v, checks = e10.decide({"res": res, "rows": rows})
    return {"dirs": dirs, "res": res, "rows": rows, "verdict": v, "checks": checks,
            "integ": integ}


def report_exp10():
    P("=== EXPERIMENT 10 (amendment 9b rule; hour-clustered CI97.5, Bonferroni 0.05/2) ===")
    out = {}
    for direction in ("long", "short"):
        sig = e10.SIGNALS[direction]
        leg = {"full": e10.newest(sig, ""), "half1": e10.newest(sig, "_half1"),
               "half2": e10.newest(sig, "_half2")}
        buf = {k: find_run(sig, mode="buffered", dedup=72, extra=[0.0009], d_hours=72,
                           sub=None if k == "full" else k) for k in ("full", "half1", "half2")}
        sides = {"legacy": exp10_side(direction, leg), "buffered": exp10_side(direction, buf)}
        out[direction] = sides
        P(f"  {sig}: legacy {', '.join(d.name for d in leg.values())}")
        P(f"  {'':<{len(sig)}}  buffered {', '.join(d.name for d in buf.values())}")
        for name, s in sides.items():
            ig = s["integ"]
            P(f"    integrity {name}: max|total-(price+funding)| {ig['max_sum_err']:.1e}, "
              f"max|accrual - independent| {ig['max_accrual_err']:.1e}, missing-count mismatches "
              f"{ig['miss_mismatch']}, NaN mismatches {ig['nan_mismatch']} -> "
              f"{'✓' if ig['ok'] else '✗'}")
        for h in e10.HORIZONS:
            for name, s in sides.items():
                t, f, p = s["rows"][h]["ret"], s["rows"][h]["fund"], s["rows"][h]["pret"]
                c = s["checks"][h]
                t1, t2, f1, f2 = c["halves"]
                passed = all(c["PASS"].values())
                P(f"    {h} {name:<8} n {t['n']:>5,} total {pct(t['diff'])} CI97.5 {ci_s(t['ci_hour'])} "
                  f"net@c1 {pct(t['diff'] - C1)} @c2 {pct(t['diff'] - C2)} | halves {pct(t1)} / {pct(t2)}"
                  f" | price {pct(p['diff'])} funding {pct(f['diff'])} {ci_s(f['ci_hour'])} | "
                  f"(i) {'✓' if c['PASS']['(i) total-c2>0 & CI lo>c2'] else '✗'} (ii) "
                  f"{'✓' if c['PASS']['(ii) total>0 both halves'] else '✗'} -> "
                  f"{'PASS' if passed else 'no'}")
        for name, s in sides.items():
            n = s["res"]["full"]["diag"]["n_events_final"]
            nb = s["res"]["full"]["diag"]["n_events_no_baseline"]
            P(f"    {name:<8} power gate {n:,} >= 300 {'✓' if n >= 300 else '✗'} (events without a "
              f"baseline {nb:,}) | VERDICT {s['verdict']}")
        changed = sides["legacy"]["verdict"] != sides["buffered"]["verdict"]
        P(f"    -> registered verdict {'CHANGES' if changed else 'unchanged'}: "
          f"{sides['legacy']['verdict']} -> {sides['buffered']['verdict']}")
        P()
    return out


def side_4h(dirs: dict, horizons: list, loader) -> dict:
    res = {k: loader(d) for k, d in dirs.items()}
    ev = paired(dirs["full"], res["full"])
    rows = {}
    for h_ord, h in enumerate(horizons):
        v = ev[f"dret_{h}"].to_numpy(float)
        hz = res["full"]["horizons"][h]
        rows[h] = {"n": hz["n_paired"], "diff": hz["mean_diff_paired"],
                   "ci_hour": hci(v, ev["k_hour"].to_numpy(), h_ord),
                   "ci_day": hci(v, ev["k_day"].to_numpy(), 10 + h_ord),
                   "ci_iid": tuple(hz["ci95_diff"]),
                   "ev": hz["mean_event"], "base": hz["mean_baseline"],
                   "h1": res["half1"]["horizons"][h]["mean_diff_paired"],
                   "h2": res["half2"]["horizons"][h]["mean_diff_paired"]}
    return {"dirs": dirs, "res": res, "rows": rows}


def verdict_4h(side: dict, decision_h: list) -> tuple[str, dict]:
    n = side["res"]["full"]["diag"]["n_events_final"]
    checks = {}
    for h in decision_h:
        x = side["rows"][h]
        checks[h] = {"(i) CI95 lo > c2": x["ci_hour"][0] > C2,
                     "(ii) both halves > 0": x["h1"] > 0 and x["h2"] > 0}
    if n < 300:
        return "UNDERPOWERED", checks
    passed = [h for h in decision_h if all(checks[h].values())]
    return ("PASS at " + "/".join(passed)) if passed else "FAIL", checks


def report_4h(title, signal, legacy_dirs, buffered_dirs, horizons, decision_h, loader):
    P(f"=== {title} ===")
    sides = {"legacy": side_4h(legacy_dirs, horizons, loader),
             "buffered": side_4h(buffered_dirs, horizons, loader)}
    for name, s in sides.items():
        P(f"  {name:<8} {', '.join(d.name for d in s['dirs'].values())}")
    for h in horizons:
        reg = "" if h in decision_h else "  (descriptive, not a decision horizon)"
        for name, s in sides.items():
            x = s["rows"][h]
            P(f"    {h} {name:<8} n {x['n']:>5,} diff {pct(x['diff'])} CI95 hour {ci_s(x['ci_hour'])}"
              f" iid {ci_s(x['ci_iid'])} day {ci_s(x['ci_day'])} net@c1 {pct(x['diff'] - C1)} "
              f"@c2 {pct(x['diff'] - C2)} | halves {pct(x['h1'])} / {pct(x['h2'])} | event "
              f"{pct(x['ev'])} base {pct(x['base'])}{reg}")
    out = {}
    for name, s in sides.items():
        v, checks = verdict_4h(s, decision_h)
        out[name] = (v, checks)
        n = s["res"]["full"]["diag"]["n_events_final"]
        nb = s["res"]["full"]["diag"]["n_events_no_baseline"]
        cs = " ".join(f"{h}: (i) {'✓' if c['(i) CI95 lo > c2'] else '✗'} (ii) "
                      f"{'✓' if c['(ii) both halves > 0'] else '✗'}" for h, c in checks.items())
        P(f"    {name:<8} power gate {n:,} >= 300 {'✓' if n >= 300 else '✗'} (without a baseline "
          f"{nb:,}) | {cs} | VERDICT {v}")
    changed = out["legacy"][0] != out["buffered"][0]
    P(f"    -> registered verdict {'CHANGES' if changed else 'unchanged'}: "
      f"{out['legacy'][0]} -> {out['buffered'][0]}")
    P()
    return sides, out


def load_exp4(d: Path) -> dict:
    r = read_json(d)
    a = r["meta"]["args"]
    assert not a.get("holdout") and not a.get("coins") and a["dedup_hours"] == 72.0, d
    assert a["k_baseline"] == 20 and a["seed"] == SEED and a["round_trip_cost"] == C2, d
    assert r["meta"]["timeframe"] == "4h" and r["meta"]["baseline_window_days"] == 7, d
    assert pd.Timestamp(r["meta"]["period_end_exclusive"]) <= HOLDOUT_START, d
    return r


# ------------------------------------------------------------- 10g

SHORT = [  # (experiment, signal, recorded full-train run, tf, decision horizons, kind)
    ("1 legacy_dipbuy (calibration)", "legacy_dipbuy", "20260728_151159Z", "5m",
     ["15m", "1h", "6h"], "dip"),
    ("2 breakout_24h", "breakout_24h", "20260728_101521Z", "5m", ["15m", "1h", "6h"], "up"),
    ("3 rel_strength_btc", "rel_strength_btc", "20260728_101806Z", "5m", ["15m", "1h", "6h"], "up"),
    ("5 extreme_dip_5m", "extreme_dip_5m", "20260728_110609Z", "5m", ["1h", "6h"], "dip"),
    ("6 extreme_dip_liq A", "extreme_dip_liq", "20260728_113928Z_A", "5m", ["1h", "6h"], "dip"),
    ("6 extreme_dip_liq B", "extreme_dip_liq", "20260728_114946Z_B", "5m", ["1h", "6h"], "dip"),
    ("8 legacy_dipbuy_loose", "legacy_dipbuy_loose", "20261027_041546Z", "5m", ["1h", "6h"], "dip"),
    ("9 ema_cross_15m", "ema_cross_15m", "20261104_092803Z", "15m", ["1h", "6h"], "up"),
]


def trailing_excess(signal: str, run: str, tf: str) -> tuple[float, int]:
    """M = mean over the run's events of [trailing log price change into entry over
    min(D, W)] minus the same change averaged over that event's legacy +/-W pool."""
    import importlib
    mod = importlib.import_module(f"backtest.signals.{signal}")
    w_ms = int(DEFAULT_BASELINE_WINDOW_DAYS[tf] * 86_400_000)
    m_ms = int(min(mod.DEFINING_LOOKBACK_HOURS * H_MS, w_ms))
    ev = pd.read_csv(OUT_ROOT / signal / run / "events.csv", usecols=["coin", "signal_time"])
    ev["t"] = pd.to_datetime(ev["signal_time"], utc=True).dt.as_unit("ms").astype("int64")
    start_ms = int(TRAIN_START.value // 10**6)
    tot, n = 0.0, 0
    for coin, g in ev.groupby("coin", sort=False):
        df5 = load_tf(coin, "5m", HOLDOUT_START)
        nat = df5 if tf == "5m" else load_tf(coin, tf, HOLDOUT_START)
        times = index_ms(nat.index)
        opens = nat["open"].to_numpy(dtype=float)
        bar = 300_000 if tf == "5m" else 900_000
        in_u = universe_mask(df5, nat.index, tf, 500_000.0)
        has = entry_executable(times, opens, bar, DEFAULT_ENTRY_GAP_MIN[tf] * 60_000)
        pool = np.flatnonzero(in_u & (times >= start_ms) & has)
        e_t = times[pool + 1]
        j = np.searchsorted(times, e_t - m_ms, side="right") - 1
        tr = np.where(j >= 0, np.log(opens[pool + 1] / opens[np.clip(j, 0, None)]), np.nan)
        pt = times[pool]
        ok = ~np.isnan(tr)
        cs = np.concatenate([[0.0], np.cumsum(np.where(ok, tr, 0.0))])
        cn = np.concatenate([[0], np.cumsum(ok)])
        k = np.searchsorted(pt, g["t"].to_numpy())
        assert (k < len(pt)).all() and (pt[np.clip(k, 0, len(pt) - 1)] == g["t"].to_numpy()).all(), coin
        lo = np.searchsorted(pt, pt[k] - w_ms, side="left")
        hi = np.searchsorted(pt, pt[k] + w_ms, side="right")
        cnt = cn[hi] - cn[lo]
        good = ok[k] & (cnt > 0)
        mean_pool = (cs[hi] - cs[lo])[good] / cnt[good]
        tot += float((tr[k][good] - mean_pool).sum())
        n += int(good.sum())
        del df5, nat
    return tot / n, n


def report_short():
    P("=== 10g — experiments NOT re-run (5m/15m modes): implied legacy correction M x H / (2W) "
      "(descriptive) ===")
    P("  M = events' trailing log price change into entry over min(D, W) minus its mean over the "
      "event's +/-W legacy pool.")
    P("  corrected diff ~= recorded diff + M x H/(2W): dip signals (M < 0) move DOWN, up-move "
      "signals (M > 0) move UP.")
    for label, sig, run, tf, hs, kind in SHORT:
        r = read_json(OUT_ROOT / sig / run)
        m, n = trailing_excess(sig, run, tf)
        w_h = DEFAULT_BASELINE_WINDOW_DAYS[tf] * 24
        parts = []
        for h in hs:
            f = HORIZONS_MS[h] / H_MS / (2 * w_h)
            hz = r["horizons"][h]
            corr = m * f
            parts.append(f"{h}: H/2W {f:.4f} correction {pct(corr, 3)} | recorded diff "
                         f"{pct(hz['mean_diff_paired'], 3)} iid CI95 lower bound "
                         f"{pct(hz['ci95_diff'][0], 3)} -> needs +{(C2 - hz['ci95_diff'][0]) * 100:.3f}"
                         f"pt to reach c2")
        P(f"  exp {label} [{kind}] ({run}, {n:,} events): M = {pct(m, 3)}")
        for p in parts:
            P(f"      {p}")
    P("  (iid lower bounds are the narrowest interval available for every run; a clustered "
      "bound is lower, so the distance to c2 shown is a minimum.)")


# ------------------------------------------------------------- main

SHORT_TXT = OUT_ROOT / "amend10_short.txt"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if "--short-only" in sys.argv[1:]:
        # 10g alone (descriptive): no gate recomputation, one coin in memory at a time
        P("AMENDMENT 10 — 10g only (descriptive). TRAIN only; holdout untouched.")
        P()
        report_short()
        SHORT_TXT.write_text("\n".join(_lines) + "\n", encoding="utf-8")
        print(f"\n10g report: {SHORT_TXT}")
        return
    gate_only = "--gate-only" in sys.argv[1:]
    P("AMENDMENT 10 — buffered two-sided baseline. TRAIN only; holdout untouched; nothing nominated.")
    P(f"CI = hour-clustered block bootstrap, {ITERS} iters, seed {SEED}.")
    P()
    repro_ok = check_reproduction()
    P()
    g1 = gate_g1()
    P()
    g2 = gate_g2()
    P()
    adopt = repro_ok and g1 and g2
    P(f"GATE (10e): G1 {'PASS' if g1 else 'FAIL'}, G2 {'PASS' if g2 else 'FAIL'}, amendment 1b "
      f"reproduction {'PASS' if repro_ok else 'FAIL'} -> "
      f"{'ADOPT the buffered baseline' if adopt else 'NOT ADOPTED — stop, no re-measurement'}")
    if gate_only:
        GATE_TXT.write_text("\n".join(_lines) + "\n", encoding="utf-8")
        print(f"\ngate report: {GATE_TXT}")
        return
    P()
    if adopt:
        report_remeasurement()
    else:
        P("10f NOT RUN: the gate did not pass, and amendment 10e forbids the re-measurement. "
          "Experiments 4, 7 and 10 keep their legacy-baseline verdicts; legacy stays the "
          "engine default.")
        P()
    report_short()        # 10g: descriptive, registered to be computed after the gate
    REPORT.write_text("\n".join(_lines) + "\n", encoding="utf-8")
    print(f"\nreport: {REPORT}")


def report_remeasurement():
    report_exp10()
    leg4 = {"full": find_run("trend_pullback_4h", mode="legacy", out_tag="a10legacy", dedup=72),
            **{k: find_run("trend_pullback_4h", mode="legacy", out_tag="a10legacy", dedup=72, sub=k)
               for k in ("half1", "half2")}}
    buf4 = {k: find_run("trend_pullback_4h", mode="buffered", dedup=72, d_hours=200,
                        sub=None if k == "full" else k) for k in ("full", "half1", "half2")}
    P("experiment 4 legacy re-runs reproduce the recorded runs: " + ", ".join(
        f"{k} {'EXACT' if same_run(leg4[k], OUT_ROOT / 'trend_pullback_4h' / ref) else 'MISMATCH'}"
        for k, ref in (("full", "20260728_104532Z"), ("half1", "20260728_104537Z_half1"),
                       ("half2", "20260728_104548Z_half2"))))
    report_4h("EXPERIMENT 4 trend_pullback_4h (amendment 1c rule at 48h/72h; CI95 read "
              "hour-clustered per 4c-bis)", "trend_pullback_4h", leg4, buf4,
              ["24h", "48h", "72h"], ["48h", "72h"], load_exp4)
    leg7 = {"full": e7.newest(e7.SIGNAL, ""), "half1": e7.newest(e7.SIGNAL, "_half1"),
            "half2": e7.newest(e7.SIGNAL, "_half2")}
    buf7 = {k: find_run("breakout_retest_4h", mode="buffered", dedup=48, extra=[0.0009],
                        d_hours=768, sub=None if k == "full" else k)
            for k in ("full", "half1", "half2")}
    report_4h("EXPERIMENT 7 breakout_retest_4h (amendment 7a rule at 24h/48h; hour-clustered CI95)",
              "breakout_retest_4h", leg7, buf7, ["24h", "48h"], ["24h", "48h"], e7.load_results)


if __name__ == "__main__":
    main()
