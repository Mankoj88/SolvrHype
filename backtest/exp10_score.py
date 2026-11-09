"""Experiment 10 scorer — funding_carry_long / funding_carry_short (amendment 9b).

Order of checks (each must pass before the next is read as a result):
  0. SIGN GATES, recomputed from the funding parquets: the modal funding_rate
     over all coin-hours is exactly +0.0000125 (the interest component, "paid
     to short"), and for |premium| >= 0.001 sign(rate) == sign(premium) in
     >= 99% of coin-hours.
  1. AMENDMENT 1b: null_random (5m), null_random_4h (--dedup-hours 72) and
     null_random_15m (exp-9 flags), re-run on the changed engine, reproduce
     their recorded runs EXACTLY (counts, paired diffs, iid CIs; for 15m also
     identical event and baseline-draw dumps).
  2. INTEGRITY (deterministic): price + funding = total for every event and
     baseline draw; every accrual and missing-hour count re-derived from the
     parquet by a sparse-record method (not the engine's dense grid) to 1e-12.
  3. 1h NULLS: null_random_1h_long and null_random_1h_short — hour-clustered
     CI95 of the TOTAL-return diff straddles 0 at 24h, 48h and 72h.
Then, per direction (CI = hour-clustered block bootstrap, 97.5% = Bonferroni
0.05/2, 2000 iters, seed 42):
  POWER GATE  n >= 300 post-dedup on full train, else UNDERPOWERED.
  PASS at h            total diff - c2 > 0 and CI lower bound of total diff > c2,
                       and total diff > 0 in both halves.
  CARRY-CONFIRMED at h funding diff - c2 > 0 and its CI lower bound > c2, funding
                       diff > 0 in both halves, price diff < 0  (only if not PASS).
  FAIL otherwise.

DESCRIPTIVE ONLY (never used for scoring): iid and UTC-day-clustered CIs, the
price/funding/total decomposition for events and baseline, entry-hour vs
realised funding and its decay profile, MFE/MAE at 72h (shorts: the adverse
tail), events/day, concentration, funding coverage.

Usage: python -m backtest.exp10_score [--controls-only]   (newest run of each
kind; --controls-only stops after steps 0-3, before any signal run is read)
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.event_study import FUNDING_ACCRUAL_SIGN, FUNDING_DIR, HOUR_MS
from backtest.execution_study import clustered_ci

HERE = Path(__file__).resolve().parent
OUT_ROOT = HERE / "output"
REPORT = OUT_ROOT / "exp10_report.txt"
HOLDOUT_START = pd.Timestamp("2026-04-01", tz="UTC")

SIGNALS = {"long": "funding_carry_long", "short": "funding_carry_short"}
NULLS = {"long": "null_random_1h_long", "short": "null_random_1h_short"}
HORIZONS = ["24h", "48h", "72h"]
C1, C2 = 0.0009, 0.0015
THRESHOLD = 0.00005
POWER_N = 300
ITERS, SEED = 2000, 42
ALPHA_DECISION = 0.05 / 2          # Bonferroni over the two directions
ALPHA_NULL = 0.05
DEDUP_H = 72.0
RECORDED = {"null_random": "20260728_151104Z", "null_random_4h": "20260728_113640Z",
            "null_random_15m": "20261104_092633Z"}
INTEREST = 0.0000125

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


def load_results(d: Path, direction: str, main_run: bool) -> dict:
    r = read_json(d)
    a, m = r["meta"]["args"], r["meta"]
    assert not a.get("holdout"), f"{d}: holdout run"
    assert a["round_trip_cost"] == C2 and list(a["extra_cost"] or []) == [C1], d
    assert a["k_baseline"] == 20 and a["seed"] == SEED and a["bootstrap_iters"] == ITERS, d
    assert a["dedup_hours"] == DEDUP_H and a["min_24h_vol"] == 500_000.0, d
    assert not a.get("baseline_exclusion_hours") and not a.get("coins"), d
    assert m["timeframe"] == "1h" and m["baseline_window_days"] == 7, d
    assert m["entry_gap_min"] == 180 and m["horizons"] == HORIZONS, d
    assert m["direction"] == direction and m["funding_accrual"] is True, d
    assert pd.Timestamp(m["period_end_exclusive"]) <= HOLDOUT_START, d
    if main_run:
        assert a["mfe_mae"] and a["mfe_mae_hours"] == 72.0, d
    return r


# ------------------------------------------------------------ funding data

_FUND: dict[tuple[str, str], tuple[np.ndarray, np.ndarray]] = {}


def funding_series(coin: str, end: pd.Timestamp) -> tuple[np.ndarray, np.ndarray]:
    """(hours ms, rates) truncated like the engine — read independently."""
    key = (coin, str(end))
    if key not in _FUND:
        p = FUNDING_DIR / f"{coin}.parquet"
        if not p.exists():
            _FUND[key] = (np.array([], dtype=np.int64), np.array([], dtype=float))
        else:
            f = pd.read_parquet(p)
            ts = f["timestamp"].astype("datetime64[ms, UTC]").astype("int64").to_numpy()
            ok = ts < end.value // 10**6
            o = np.argsort(ts[ok])
            _FUND[key] = (ts[ok][o], f["funding_rate"].to_numpy(dtype=float)[ok][o])
    return _FUND[key]


def sparse_accrual(coin, entry_ms, exit_ms, direction, end):
    """Independent re-derivation: records with E < ts <= X, summed directly
    from a cumulative sum over the PRESENT records only."""
    ts, rate = funding_series(coin, end)
    cs = np.concatenate([[0.0], np.cumsum(rate)])
    valid = exit_ms >= 0
    lo = np.searchsorted(ts, entry_ms, side="right")
    hi = np.searchsorted(ts, exit_ms, side="right")
    s = np.where(valid, cs[hi] - cs[lo], np.nan)
    have = np.where(valid, hi - lo, 0)
    expected = np.where(valid, exit_ms // HOUR_MS - entry_ms // HOUR_MS, 0)
    end_h = end.value // 10**6 // HOUR_MS
    beyond = np.where(valid, np.maximum(0, exit_ms // HOUR_MS
                                        - np.maximum(entry_ms // HOUR_MS, end_h - 1)), 0)
    return FUNDING_ACCRUAL_SIGN[direction] * s, expected - have, beyond


def to_ms(series: pd.Series) -> np.ndarray:
    out = np.full(len(series), -1, dtype=np.int64)
    ok = series.notna().to_numpy()
    out[ok] = (pd.to_datetime(series[ok], utc=True).dt.as_unit("ms")
               .astype("int64").to_numpy())
    return out


def sign_gates() -> bool:
    rates, prem = [], []
    for p in sorted(FUNDING_DIR.glob("*.parquet")):
        f = pd.read_parquet(p, columns=["timestamp", "funding_rate", "premium"])
        assert f["timestamp"].max() < HOLDOUT_START, p
        rates.append(f["funding_rate"].to_numpy(dtype=float))
        prem.append(f["premium"].to_numpy(dtype=float))
    r, pr = np.concatenate(rates), np.concatenate(prem)
    vals, cnt = np.unique(r, return_counts=True)
    mode = vals[np.argmax(cnt)]
    big = np.abs(pr) >= 0.001
    agree = (np.sign(r[big]) == np.sign(pr[big])).mean()
    ok1, ok2 = mode == INTEREST, agree >= 0.99
    P(f"SIGN GATES (funding data, {len(rates)} coins, {len(r):,} coin-hours):")
    P(f"  (1) modal rate {mode:+.8f} ({cnt.max() / len(r) * 100:.2f}% of coin-hours) "
      f"== +0.0000125 (interest component, docs: 'paid to short'): {'✓' if ok1 else '✗'}")
    P(f"  (2) |premium| >= 0.001 in {int(big.sum()):,} coin-hours; sign(rate) == "
      f"sign(premium) in {agree * 100:.3f}% (need >= 99%): {'✓' if ok2 else '✗'}")
    return bool(ok1 and ok2)


# ------------------------------------------------------------ paired diffs

def paired(d: Path, r: dict, direction: str) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """events.csv joined with per-event baseline means of total/price/funding,
    plus deterministic integrity checks. Returns (events, draws, integrity)."""
    ev = pd.read_csv(d / "events.csv")
    bd = pd.read_csv(d / "baseline_draws.csv")
    end = pd.Timestamp(r["meta"]["period_end_exclusive"])
    for df in (ev, bd):
        df["signal_time"] = pd.to_datetime(df["signal_time"], utc=True)
        df["entry_time"] = pd.to_datetime(df["entry_time"], utc=True)
    assert ev["signal_time"].max() < HOLDOUT_START and bd["signal_time"].max() < HOLDOUT_START
    ev["event_ord"] = ev.groupby("coin", sort=False).cumcount()
    cnt = bd.groupby(["coin", "event_ord"]).size().rename("n_dump")
    cols = [f"{k}_{h}" for k in ("ret", "pret", "fund") for h in HORIZONS]
    bm = bd.groupby(["coin", "event_ord"])[cols].mean()
    bm.columns = [f"b{c}" for c in cols]
    ev = ev.join(bm, on=["coin", "event_ord"]).join(cnt, on=["coin", "event_ord"])
    assert (ev["n_dump"].fillna(0).astype(int) == ev["n_baseline"]).all(), d
    integ = {"max_sum_err": 0.0, "max_accrual_err": 0.0, "miss_mismatch": 0,
             "nan_mismatch": 0, "beyond_end": {}, "inside_missing": {}}
    for h_ord, h in enumerate(HORIZONS):
        for k, comp in (("ret", "total"), ("pret", "price"), ("fund", "funding")):
            ev[f"d{k}_{h}"] = ev[f"{k}_{h}"] - ev[f"b{k}_{h}"]
            engine = (r["horizons"][h]["mean_diff_paired"] if k == "ret"
                      else r["components"][comp][h]["mean_diff_paired"])
            got = ev[f"d{k}_{h}"].dropna().mean()
            assert abs(got - engine) < 1e-9, f"{d} {h} {k}: rebuilt {got} != engine {engine}"
        for df in (ev, bd):
            tot = df[f"ret_{h}"].to_numpy(float)
            parts = (df[f"pret_{h}"] + df[f"fund_{h}"]).to_numpy(float)
            integ["nan_mismatch"] += int((np.isnan(tot) != np.isnan(parts)).sum())
            ok = ~np.isnan(tot)
            if ok.any():
                integ["max_sum_err"] = max(integ["max_sum_err"],
                                           float(np.abs(tot[ok] - parts[ok]).max()))
    # independent accrual re-derivation, events and every draw
    for name, df in (("events", ev), ("draws", bd)):
        for h in HORIZONS:
            beyond_tot, inside_tot = 0, 0
            for coin, g in df.groupby("coin", sort=False):
                e_ms = to_ms(g["entry_time"])
                x_ms = to_ms(g[f"exit_{h}"])
                acc, miss, beyond = sparse_accrual(coin, e_ms, x_ms, direction, end)
                eng = g[f"fund_{h}"].to_numpy(float)
                both = ~np.isnan(acc) & ~np.isnan(eng)
                integ["nan_mismatch"] += int((np.isnan(acc) != np.isnan(eng)).sum())
                if both.any():
                    integ["max_accrual_err"] = max(integ["max_accrual_err"],
                                                   float(np.abs(acc[both] - eng[both]).max()))
                integ["miss_mismatch"] += int((miss[x_ms >= 0]
                                               != g[f"fmiss_{h}"].to_numpy()[x_ms >= 0]).sum())
                beyond_tot += int(beyond.sum())
                inside_tot += int((miss - beyond)[x_ms >= 0].sum())
            integ["beyond_end"][f"{name}_{h}"] = beyond_tot
            integ["inside_missing"][f"{name}_{h}"] = inside_tot
    integ["ok"] = (integ["max_sum_err"] <= 1e-12 and integ["max_accrual_err"] <= 1e-12
                   and integ["miss_mismatch"] == 0 and integ["nan_mismatch"] == 0)
    st = ev["signal_time"].dt.as_unit("ms")
    ev["k_hour"] = st.dt.floor("h").astype("int64")
    ev["k_day"] = st.dt.floor("D").astype("int64")
    return ev, bd, integ


def ci(vals, keys, tag, alpha):
    """Decision interval: the program's whole-cluster bootstrap (amendment 4b)."""
    ok = ~np.isnan(vals)
    return clustered_ci(vals[ok], keys[ok], ITERS, SEED, tag, alpha=alpha)


def iid_ci(vals, tag, alpha, chunk=100):
    """Reference only: plain iid bootstrap of the mean at the same alpha."""
    v = vals[~np.isnan(vals)]
    rng = np.random.default_rng([SEED, 777, tag])
    means = np.empty(ITERS)
    for s in range(0, ITERS, chunk):
        c = min(chunk, ITERS - s)
        means[s:s + c] = v[rng.integers(0, len(v), size=(c, len(v)))].mean(axis=1)
    lo, hi = np.percentile(means, [100 * alpha / 2, 100 * (1 - alpha / 2)])
    return float(lo), float(hi)


def horizon_rows(ev: pd.DataFrame, alpha: float) -> dict:
    out = {}
    for h_ord, h in enumerate(HORIZONS):
        row = {}
        for k in ("ret", "pret", "fund"):
            v = ev[f"d{k}_{h}"].to_numpy(dtype=float)
            row[k] = {
                "n": int((~np.isnan(v)).sum()),
                "diff": float(np.nanmean(v)),
                "ev": float(ev[f"{k}_{h}"].mean()),
                "base": float(ev[f"b{k}_{h}"].mean()),
                "ci_hour": ci(v, ev["k_hour"].to_numpy(), h_ord, alpha),
                "ci_day": ci(v, ev["k_day"].to_numpy(), 10 + h_ord, alpha),
                "ci_iid": iid_ci(v, 20 + h_ord, alpha),
            }
        row["n_hours"] = int(ev["k_hour"].nunique())
        row["n_days"] = int(ev["k_day"].nunique())
        out[h] = row
    return out


# ---------------------------------------------------------------- controls

def check_reproduction() -> bool:
    ok_all = True
    for sig, ref_dir in RECORDED.items():
        ref = read_json(OUT_ROOT / sig / ref_dir)
        new_d = newest(sig, "", need_dump=False)
        assert new_d.name != ref_dir, f"{sig}: no re-run after the engine change"
        new = read_json(new_d)
        for k in ("dedup_hours", "round_trip_cost", "k_baseline", "seed", "extra_cost"):
            assert ref["meta"]["args"].get(k) == new["meta"]["args"].get(k), (sig, k)
        same = ref["diag"] == {k: v for k, v in new["diag"].items() if k in ref["diag"]}
        parts = [f"events {new['diag']['n_events_final']:,} "
                 f"(recorded {ref['diag']['n_events_final']:,})"]
        for h in ref["meta"]["horizons"]:
            a, b = ref["horizons"][h], new["horizons"][h]
            eq = all(a[k] == b[k] for k in a)
            same &= eq
            parts.append(f"{h} {pct(b['mean_diff_paired'])} {ci_s(b['ci95_diff'])}"
                         f"{'' if eq else ' ≠ recorded'}")
        if sig == "null_random_15m":
            for fn in ("events.csv", "baseline_draws.csv"):
                ha = hashlib.sha256((OUT_ROOT / sig / ref_dir / fn).read_bytes()).hexdigest()
                hb = hashlib.sha256((new_d / fn).read_bytes()).hexdigest()
                same &= ha == hb
                parts.append(f"{fn} {'identical' if ha == hb else 'DIFFERS'}")
        P(f"  {sig:<15} re-run {new_d.name}: " + "  ".join(parts)
          + f"  -> {'EXACT' if same else 'MISMATCH'}")
        ok_all &= same
    return ok_all


def report_integrity(tag: str, integ: dict) -> None:
    P(f"    integrity {tag}: max|total-(price+funding)| {integ['max_sum_err']:.1e}, "
      f"max|accrual - independent| {integ['max_accrual_err']:.1e}, missing-count "
      f"mismatches {integ['miss_mismatch']}, NaN-pattern mismatches "
      f"{integ['nan_mismatch']} -> {'✓' if integ['ok'] else '✗'}")


def null_control(direction: str) -> tuple[bool, bool]:
    d = newest(NULLS[direction], "")
    r = load_results(d, direction, main_run=False)
    ev, _, integ = paired(d, r, direction)
    rows = horizon_rows(ev, ALPHA_NULL)
    dg = r["diag"]
    P(f"  {NULLS[direction]} ({d.name}): fired {dg['n_signal_bars_raw']:,} → executable "
      f"{dg['n_pre_dedup']:,} → post-dedup {dg['n_events_final']:,}, "
      f"{r['concentration']['n_coins_with_events']} coins")
    report_integrity(direction, integ)
    ok = True
    for h in HORIZONS:
        t = rows[h]["ret"]
        straddle = t["ci_hour"][0] < 0 < t["ci_hour"][1]
        ok &= straddle
        pr, fu = rows[h]["pret"], rows[h]["fund"]
        P(f"    {h}: total ev {pct(t['ev'])} base {pct(t['base'])} diff {pct(t['diff'])} "
          f"CI95 hour {ci_s(t['ci_hour'])} {'✓' if straddle else '✗'} | price diff "
          f"{pct(pr['diff'])} {ci_s(pr['ci_hour'])}{'' if pr['ci_hour'][0] < 0 < pr['ci_hour'][1] else ' (excl 0)'}"
          f" | funding ev {pct(fu['ev'])} base {pct(fu['base'])} diff {pct(fu['diff'])} "
          f"{ci_s(fu['ci_hour'])}{'' if fu['ci_hour'][0] < 0 < fu['ci_hour'][1] else ' (excl 0)'}")
    cov = r["funding_coverage"]
    P(f"    funding coverage: events with any missing hour " + ", ".join(
        f"{h} {cov[h]['events']['share_any_missing'] * 100:.2f}%" for h in HORIZONS)
      + " | draws " + ", ".join(
        f"{h} {cov[h]['baseline']['share_any_missing'] * 100:.2f}%" for h in HORIZONS))
    return ok, integ["ok"]


# ------------------------------------------------------------- descriptive

def pctl(a, qs=(25, 50, 75, 90)):
    a = np.asarray(a, dtype=float)
    a = a[~np.isnan(a)]
    p = np.percentile(a, qs)
    return f"n={len(a):,} mean {pct(a.mean())} " + " ".join(
        f"p{q} {pct(v)}" for q, v in zip(qs, p))


def funding_decay(ev: pd.DataFrame, direction: str, end: pd.Timestamp) -> list[str]:
    """Entry-hour (signal) rate vs realised mean rate over the accrued 72h hold,
    plus the mean rate profile by hours after the signal hour."""
    out = []
    offs = [0, 1, 2, 3, 6, 12, 24, 48, 72]
    sig_rate, real_avg, prof = [], [], {k: [] for k in offs}
    for coin, g in ev.groupby("coin", sort=False):
        ts, rate = funding_series(coin, end)
        lut = pd.Series(rate, index=ts)
        t_ms = to_ms(g["signal_time"])
        e_ms = to_ms(g["entry_time"])
        x_ms = to_ms(g["exit_72h"])
        r0 = lut.reindex(t_ms).to_numpy()
        assert not np.isnan(r0).any(), f"{coin}: event without a signal-hour rate"
        sig_rate.extend(r0)
        for e, x in zip(e_ms, x_ms):
            if x < 0:
                real_avg.append(np.nan)
                continue
            m = (ts > e) & (ts <= x)
            real_avg.append(rate[m].mean() if m.any() else np.nan)
        for k in offs:
            prof[k].extend(lut.reindex(t_ms + k * HOUR_MS).to_numpy())
    sig_rate, real_avg = np.asarray(sig_rate), np.asarray(real_avg)
    qs = (10, 25, 50, 75, 90)

    def bp(a):
        a = a[~np.isnan(a)]
        return (f"n={len(a):,} mean {a.mean() * 1e4:+.3f}bp " + " ".join(
            f"p{q} {v * 1e4:+.3f}bp" for q, v in zip(qs, np.percentile(a, qs))))
    out.append(f"  signal-hour rate funding_rate[t]  : {bp(sig_rate)}")
    out.append(f"  realised mean rate over the hold  : {bp(real_avg)}")
    same = (real_avg <= -THRESHOLD) if direction == "long" else (real_avg >= THRESHOLD)
    ok = ~np.isnan(real_avg)
    ratio = np.nanmean(real_avg) / np.mean(sig_rate)
    out.append(f"  realised mean / signal mean = {ratio:.3f}; events whose realised "
               f"mean is still beyond the threshold: {same[ok].mean() * 100:.1f}%")
    out.append("  mean rate by hours after the signal hour t (k=1 is the entry hour, "
               "settled at entry, not accrued; accrual starts at k=2):")
    out.append("    " + "  ".join(f"k={k}: {np.nanmean(prof[k]) * 1e4:+.3f}bp"
                                  for k in offs))
    return out


def score_direction(direction: str) -> dict:
    sig = SIGNALS[direction]
    dirs = {"full": newest(sig, ""), "half1": newest(sig, "_half1"),
            "half2": newest(sig, "_half2")}
    res = {k: load_results(d, direction, main_run=True) for k, d in dirs.items()}
    full = res["full"]
    ev, bd, integ = paired(dirs["full"], full, direction)
    halves = {}
    for k in ("half1", "half2"):
        _, _, ih = paired(dirs[k], res[k], direction)
        halves[k] = ih
    rows = horizon_rows(ev, ALPHA_DECISION)
    return {"direction": direction, "signal": sig, "dirs": dirs, "res": res, "ev": ev,
            "bd": bd, "integ": integ, "integ_halves": halves, "rows": rows}


def decide(s: dict) -> tuple[str, dict]:
    full, h1, h2 = s["res"]["full"], s["res"]["half1"], s["res"]["half2"]
    n = full["diag"]["n_events_final"]
    checks = {}
    for h in HORIZONS:
        t, f, p = s["rows"][h]["ret"], s["rows"][h]["fund"], s["rows"][h]["pret"]
        t1, t2 = h1["horizons"][h]["mean_diff_paired"], h2["horizons"][h]["mean_diff_paired"]
        f1 = h1["components"]["funding"][h]["mean_diff_paired"]
        f2 = h2["components"]["funding"][h]["mean_diff_paired"]
        checks[h] = {
            "PASS": {"(i) total-c2>0 & CI lo>c2": t["diff"] - C2 > 0 and t["ci_hour"][0] > C2,
                     "(ii) total>0 both halves": t1 > 0 and t2 > 0},
            "CARRY": {"(i) fund-c2>0 & CI lo>c2": f["diff"] - C2 > 0 and f["ci_hour"][0] > C2,
                      "(ii) fund>0 both halves": f1 > 0 and f2 > 0,
                      "(iii) price diff<0": p["diff"] < 0},
            "halves": (t1, t2, f1, f2),
        }
    if n < POWER_N:
        return "UNDERPOWERED", checks
    passed = [h for h in HORIZONS if all(checks[h]["PASS"].values())]
    if passed:
        return "PASS at " + "/".join(passed), checks
    carry = [h for h in HORIZONS if all(checks[h]["CARRY"].values())]
    if carry:
        return "CARRY-CONFIRMED at " + "/".join(carry), checks
    return "FAIL", checks


def describe(s: dict) -> None:
    ev, full = s["ev"], s["res"]["full"]
    end = pd.Timestamp(full["meta"]["period_end_exclusive"])
    dg = full["diag"]
    days = dg["n_events_final"] / dg["events_per_day"]
    P(f"  (a) decomposition, full train — events vs matched baseline (same direction):")
    hdr = (f"      {'h':<4}{'':<9}{'price':>11}{'funding':>11}{'total':>11}")
    P(hdr)
    for h in HORIZONS:
        r = s["rows"][h]
        P(f"      {h:<4}{'events':<9}{pct(r['pret']['ev']):>11}{pct(r['fund']['ev']):>11}"
          f"{pct(r['ret']['ev']):>11}")
        P(f"      {'':<4}{'baseline':<9}{pct(r['pret']['base']):>11}{pct(r['fund']['base']):>11}"
          f"{pct(r['ret']['base']):>11}")
        P(f"      {'':<4}{'diff':<9}{pct(r['pret']['diff']):>11}{pct(r['fund']['diff']):>11}"
          f"{pct(r['ret']['diff']):>11}")
    for k in ("half1", "half2"):
        rr = s["res"][k]
        P(f"      {k}: " + "  ".join(
            f"{h} price {pct(rr['components']['price'][h]['mean_diff_paired'])} "
            f"funding {pct(rr['components']['funding'][h]['mean_diff_paired'])} "
            f"total {pct(rr['horizons'][h]['mean_diff_paired'])}" for h in HORIZONS))
    P("  (b) entry-hour funding vs realised average over the 72h hold (raw rates, "
      "1 bp = 0.0001/h):")
    for line in funding_decay(ev, s["direction"], end):
        P("  " + line)
    P(f"  (c) MFE/MAE within 72h of entry (price only, log returns, 1h bars, "
      f"{s['direction']}):")
    P(f"      MFE: {pctl(ev['mfe'])}")
    P(f"      MAE: {pctl(ev['mae'])}")
    P(f"      MAE tail (adverse; a short's loss is unbounded): "
      f"{pctl(ev['mae'], (10, 5, 1))}  worst {pct(np.nanmin(ev['mae']))}")
    P(f"  (d) events/day: before de-overlap {dg['n_pre_dedup'] / days:.2f} "
      f"({dg['n_pre_dedup']:,}), after {dg['events_per_day']:.2f} ({dg['n_events_final']:,}); "
      f"signal fired {dg['n_signal_bars_raw']:,}, in-universe {dg['n_in_universe']:,}")
    hc = ev["k_hour"].value_counts()
    top10 = hc.head(10)
    P(f"  (e) top-10 UTC-hours hold {top10.sum() / len(ev) * 100:.1f}% of events "
      f"({len(hc):,} distinct hours; largest {top10.iloc[0]} events at "
      f"{pd.Timestamp(top10.index[0], unit='ms', tz='UTC')}); top-5 coins hold "
      f"{full['concentration']['top5_share'] * 100:.1f}%: "
      + ", ".join(f"{c}({n})" for c, n in full["concentration"]["top_coins"]))
    cov = full["funding_coverage"]
    ig = s["integ"]
    P("  (f) funding coverage (missing hour = 0 accrual): events with any missing hour "
      + ", ".join(f"{h} {cov[h]['events']['share_any_missing'] * 100:.2f}%" for h in HORIZONS)
      + "; baseline draws " + ", ".join(
          f"{h} {cov[h]['baseline']['share_any_missing'] * 100:.2f}%" for h in HORIZONS))
    P("      missing hours inside the period / beyond its end (seal boundary): " + ", ".join(
        f"{h} ev {ig['inside_missing'][f'events_{h}']}/{ig['beyond_end'][f'events_{h}']}"
        f" draws {ig['inside_missing'][f'draws_{h}']}/{ig['beyond_end'][f'draws_{h}']}"
        for h in HORIZONS))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    P("EXPERIMENT 10 — funding_carry_long / funding_carry_short (amendment 9b). TRAIN only.")
    P("diff = mean(event return − mean of its matched same-direction baseline draws); "
      "total = log price return (sign-adjusted) + funding accrued hour by hour.")
    P("Decision CI = hour-clustered block bootstrap at 97.5% (Bonferroni 0.05/2), "
      "2000 iters, seed 42. iid and UTC-day CIs are DESCRIPTIVE ONLY.")
    P()
    gates_ok = sign_gates()
    P()
    P("ENGINE CONTROLS (amendment 1b — 1h mode, short side and funding accrual "
      "changed shared code):")
    repro_ok = check_reproduction()
    null_ok, null_integ = True, True
    for direction in ("long", "short"):
        ok, ig = null_control(direction)
        null_ok &= ok
        null_integ &= ig
    controls_ok = gates_ok and repro_ok and null_ok and null_integ
    P(f"  controls {'PASS' if controls_ok else 'FAIL — no verdict may be issued'}")
    P()
    if "--controls-only" in sys.argv[1:]:
        # amendment 9b order: the controls are read BEFORE either signal runs
        (OUT_ROOT / "exp10_controls.txt").write_text("\n".join(_lines) + "\n",
                                                     encoding="utf-8")
        print(f"\ncontrols report: {OUT_ROOT / 'exp10_controls.txt'}")
        return

    verdicts = {}
    for direction in ("long", "short"):
        s = score_direction(direction)
        full = s["res"]["full"]
        dg = full["diag"]
        P(f"=== {s['signal']} ({direction.upper()}) ===")
        for k, d in s["dirs"].items():
            P(f"  {k:<6} {d.relative_to(HERE.parent)}  n={s['res'][k]['diag']['n_events_final']:,}")
        report_integrity("full", s["integ"])
        for k, ih in s["integ_halves"].items():
            report_integrity(k, ih)
        integ_ok = s["integ"]["ok"] and all(v["ok"] for v in s["integ_halves"].values())
        n = dg["n_events_final"]
        P(f"  POWER GATE: {'passed' if n >= POWER_N else 'NOT passed'} ({n:,} vs {POWER_N}); "
          f"{full['concentration']['n_coins_with_events']} coins")
        hdr = (f"  {'h':<4}{'comp':<8}{'event':>10}{'base':>10}{'diff':>10}"
               f"{'CI97.5 hour (decision)':>26}{'CI97.5 iid (ref)':>24}{'CI97.5 day (ref)':>24}")
        P(hdr)
        for h in HORIZONS:
            for k, name in (("pret", "price"), ("fund", "funding"), ("ret", "total")):
                x = s["rows"][h][k]
                P(f"  {h if k == 'pret' else '':<4}{name:<8}{pct(x['ev']):>10}{pct(x['base']):>10}"
                  f"{pct(x['diff']):>10}{ci_s(x['ci_hour']):>26}{ci_s(x['ci_iid']):>24}"
                  f"{ci_s(x['ci_day']):>24}")
            t = s["rows"][h]["ret"]
            P(f"  {'':<4}net total: @c1 {pct(t['diff'] - C1)}  @c2 {pct(t['diff'] - C2)} "
              f"CI {ci_s((t['ci_hour'][0] - C2, t['ci_hour'][1] - C2))}  "
              f"({s['rows'][h]['n_hours']:,} hour / {s['rows'][h]['n_days']:,} day clusters)")
        v, checks = decide(s)
        P("  DECISION RULE (registered):")
        for h in HORIZONS:
            c = checks[h]
            t1, t2, f1, f2 = c["halves"]
            P(f"    {h}: PASS " + " ".join(f"{k} {'✓' if ok else '✗'}" for k, ok in c["PASS"].items())
              + f" | halves total {pct(t1)} / {pct(t2)}")
            P(f"        CARRY " + " ".join(f"{k} {'✓' if ok else '✗'}" for k, ok in c["CARRY"].items())
              + f" | halves funding {pct(f1)} / {pct(f2)}")
        if not controls_ok:
            v = "NO VERDICT — engine controls failed"
        elif not integ_ok:
            v = "NO VERDICT — integrity check failed"
        verdicts[direction] = v
        P(f"  VERDICT ({direction}): {v}")
        P()
        P(f"  DESCRIPTIVE ONLY — must not influence the verdict and did not:")
        describe(s)
        P()
    P("VERDICTS: " + "; ".join(f"{SIGNALS[d]} {v}" for d, v in verdicts.items()))
    REPORT.write_text("\n".join(_lines) + "\n", encoding="utf-8")
    print(f"\nreport: {REPORT}")


if __name__ == "__main__":
    main()
