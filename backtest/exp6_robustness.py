"""Experiment 6 robustness addendum — computes the amendment-4 resolution rule.

Amendment 4 of docs/backtest_preregistration.md resolves the experiment-6
PASS@1h / MECHANISM-FALSIFIED@6h conflict with an explicit, falsifiable rule.
This script computes every input to that rule and applies it mechanically.

IMPORTANT: amendment 4 was written AFTER the A-minus-B numbers were seen (and
before the analyses here were run). A CONTESTED PASS from this script is not
equivalent to a clean pre-registered PASS and must always carry the word
"contested". This script declares NO candidate and reads NO holdout data.

Sections:
  1. full verdict table — every registered sub-condition, per horizon/period
  2. temporal concentration of A events
  3. cluster-robust inference (block bootstrap by UTC-hour) + effective n
  4. execution-realism descriptives (bar range, MFE/MAE at 1h) — descriptive
  5. mechanical application of the amendment-4 rule

Engine code is NOT touched by this script (it reads events.csv/results.json
produced by earlier runs), so amendment 1b's null-control requirement is not
triggered: baseline sampling, universe filtering and return measurement are
all unchanged.

Usage: python -m backtest.exp6_robustness
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.aggregate_liquidations import LIQ_DIR
from backtest.compare_populations import clustered_bootstrap, two_sample_bootstrap
from backtest.event_study import DATA_ROOT, load_tf, index_ms, HOLDOUT_START

HERE = Path(__file__).resolve().parent
OUT_ROOT = HERE / "output" / "extreme_dip_liq"
REPORT = HERE / "output" / "exp6_robustness_addendum.txt"

# The registered configuration runs (dedup 6h). The 5-coin smoke test run is
# deliberately excluded.
RUNS = {
    "full train": ("20260728_113928Z_A", "20260728_114946Z_B"),
    "half1": ("20260728_114137Z_A_half1", "20260728_115132Z_B_half1"),
    "half2": ("20260728_114543Z_A_half2", "20260728_115442Z_B_half2"),
}
C1, C2 = 0.0009, 0.0015
ITERS, SEED = 2000, 42
L: list[str] = []


def P(s=""):
    print(s)
    L.append(str(s))


def pct(x, w=9):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return f"{'n/a':>{w}}"
    return f"{x * 100:+{w - 1}.4f}%"


def ci_s(ci):
    return f"[{pct(ci[0]).strip()}, {pct(ci[1]).strip()}]"


def load(tag):
    d = OUT_ROOT / tag
    res = json.loads((d / "results.json").read_text(encoding="utf-8"))
    ev = pd.read_csv(d / "events.csv", parse_dates=["signal_time", "entry_time"])
    return res, ev


def main():
    P("=" * 100)
    P("EXPERIMENT 6 — ROBUSTNESS ADDENDUM (amendment 4)")
    P("=" * 100)
    P("Amendment 4 was chosen AFTER A-minus-B was seen, BEFORE these analyses "
      "were computed.")
    P("No candidate is declared here. No holdout data is read.")

    data = {p: (load(a), load(b)) for p, (a, b) in RUNS.items()}

    # ---------------------------------------------------------------- 1
    P("\n" + "=" * 100)
    P("1. FULL VERDICT TABLE — every registered sub-condition")
    P("=" * 100)
    hdr = (f"{'period':<11}{'h':<4}{'n_A':>7}{'n_B':>8}{'A-B':>11}"
           f"{'CI95(A-B) iid':>26}{'A raw diff':>12}{'CI95(A vs base)':>26}"
           f"{'A net c1':>10}{'A net c2':>10}{'B raw diff':>12}")
    P(hdr)
    P("-" * len(hdr))
    verdict_inputs = {}
    for period, ((ra, ea), (rb, eb)) in data.items():
        for h in ("1h", "6h"):
            a = ea[f"ret_{h}"].dropna().to_numpy()
            b = eb[f"ret_{h}"].dropna().to_numpy()
            amb = a.mean() - b.mean()
            ci = two_sample_bootstrap(a, b, ITERS, SEED,
                                      {"15m": 0, "1h": 1, "6h": 2}[h])
            sa = ra["horizons"][h]
            sb = rb["horizons"][h]
            P(f"{period:<11}{h:<4}{len(a):>7,}{len(b):>8,}{pct(amb):>11}"
              f"{ci_s(ci):>26}{pct(sa['mean_diff_paired']):>12}"
              f"{ci_s(sa['ci95_diff']):>26}"
              f"{pct(sa['mean_diff_paired'] - C1):>10}"
              f"{pct(sa['mean_diff_paired'] - C2):>10}"
              f"{pct(sb['mean_diff_paired']):>12}")
            verdict_inputs[(period, h)] = {
                "a": a, "b": b, "a_minus_b": amb, "ci_iid": ci,
                "a_diff": sa["mean_diff_paired"], "a_ci": sa["ci95_diff"],
                "b_diff": sb["mean_diff_paired"]}
    P("\nA net cX = A's raw diff vs baseline minus the round-trip cost "
      f"(c1={C1}, c2={C2}). B rows use the same matched-baseline path.")

    # ---------------------------------------------------------------- 2
    P("\n" + "=" * 100)
    P("2. TEMPORAL CONCENTRATION OF A EVENTS (full train)")
    P("=" * 100)
    (ra, ea), (rb, eb) = data["full train"]
    ea = ea.copy()
    ea["hour"] = ea["signal_time"].dt.floor("h")
    ea["day"] = ea["signal_time"].dt.floor("D")
    n_a = len(ea)
    by_hour = ea.groupby("hour").size().sort_values(ascending=False)
    P(f"A events: {n_a:,}")
    P(f"distinct UTC-hours with A events: {ea['hour'].nunique():,}")
    P(f"distinct days with A events:      {ea['day'].nunique():,}")
    P(f"largest single-hour count:        {int(by_hour.iloc[0]):,} "
      f"({by_hour.index[0]})")
    top10 = int(by_hour.head(10).sum())
    top50 = int(by_hour.head(50).sum())
    P(f"top-10 hours hold: {top10:,} / {n_a:,} = {top10 / n_a * 100:.1f}%")
    P(f"top-50 hours hold: {top50:,} / {n_a:,} = {top50 / n_a * 100:.1f}%")

    # long-liq notional per UTC hour, across all coins
    liq_by_hour: dict = {}
    for p in sorted(LIQ_DIR.glob("*.parquet")):
        df = pd.read_parquet(p, columns=["timestamp", "long_liq_notional"])
        df = df[df["timestamp"] < HOLDOUT_START]
        g = df.groupby(df["timestamp"].dt.floor("h"))["long_liq_notional"].sum()
        for k, v in g.items():
            liq_by_hour[k] = liq_by_hour.get(k, 0.0) + float(v)

    P("\ntop-10 UTC-hours by A-event count:")
    P(f"  {'hour (UTC)':<26}{'A events':>10}{'coins':>7}{'share':>8}"
      f"{'market long-liq notional':>28}")
    for hr, cnt in by_hour.head(10).items():
        sub = ea[ea["hour"] == hr]
        P(f"  {str(hr):<26}{int(cnt):>10,}{sub['coin'].nunique():>7}"
          f"{cnt / n_a * 100:>7.2f}%{liq_by_hour.get(hr, 0.0):>28,.0f}")

    # ---------------------------------------------------------------- 3
    P("\n" + "=" * 100)
    P("3. CLUSTER-ROBUST INFERENCE — block bootstrap by UTC-hour")
    P("=" * 100)
    P("Whole UTC-hours are resampled with replacement; all coins in an hour "
      "move together.")
    P(f"{'period':<11}{'h':<4}{'A-B':>11}{'CI95 iid':>26}"
      f"{'CI95 CLUSTERED':>28}{'excl 0?':>10}")
    P("-" * 90)
    clustered = {}
    for period, ((ra_, ea_), (rb_, eb_)) in data.items():
        # Cluster keys only need to be consistent across A and B; pinned to ms
        # anyway so the value is a real epoch-ms hour stamp.
        ah = ea_["signal_time"].dt.floor("h").dt.as_unit("ms").astype("int64").to_numpy()
        bh = eb_["signal_time"].dt.floor("h").dt.as_unit("ms").astype("int64").to_numpy()
        for h in ("1h", "6h"):
            av = ea_[f"ret_{h}"].to_numpy()
            bv = eb_[f"ret_{h}"].to_numpy()
            ma, mb = ~np.isnan(av), ~np.isnan(bv)
            ci, nok = clustered_bootstrap(av[ma], ah[ma], bv[mb], bh[mb],
                                          ITERS, SEED,
                                          {"1h": 1, "6h": 2}[h])
            vi = verdict_inputs[(period, h)]
            excl = "yes" if (ci[0] > 0 or ci[1] < 0) else "NO"
            P(f"{period:<11}{h:<4}{pct(vi['a_minus_b']):>11}"
              f"{ci_s(vi['ci_iid']):>26}{ci_s(ci):>28}{excl:>10}")
            clustered[(period, h)] = ci

    hours_a = ea["hour"].nunique()
    avg_cluster = n_a / hours_a
    P(f"\nA events {n_a:,} across {hours_a:,} distinct UTC-hours")
    P(f"average cluster size: {avg_cluster:.2f} A events per active hour")
    P(f"effective sample size estimate (n_A / avg cluster size): "
      f"{n_a / avg_cluster:.0f}")
    P("i.e. the iid bootstrap's nominal n is ~{:.1f}x the number of genuinely "
      "independent time blocks.".format(avg_cluster))

    # ---------------------------------------------------------------- 4
    P("\n" + "=" * 100)
    P("4. EXECUTION-REALISM DESCRIPTIVES (A events, full train) — DESCRIPTIVE ONLY")
    P("=" * 100)
    rng_entry, rng_next, mfe1h, mae1h = [], [], [], []
    for coin, sub in ea.groupby("coin"):
        d5 = load_tf(coin, "5m", HOLDOUT_START)
        if d5 is None:
            continue
        t = index_ms(d5.index)
        hi = d5["high"].to_numpy(float)
        lo = d5["low"].to_numpy(float)
        cl = d5["close"].to_numpy(float)
        # UNIT-INDEPENDENT: pandas parses these as datetime64[us], so a bare
        # astype('int64')//10**6 yields SECONDS, not ms, and silently matches
        # nothing. Pin the unit before converting.
        et = sub["entry_time"].dt.as_unit("ms").astype("int64").to_numpy()
        px = sub["entry_px"].to_numpy(float)
        pos = np.searchsorted(t, et)
        for k, (p_, x_) in enumerate(zip(pos, px)):
            if p_ >= len(t) or t[p_] != et[k] or not x_ > 0:
                continue
            if cl[p_] > 0:
                rng_entry.append((hi[p_] - lo[p_]) / cl[p_])
            if p_ + 1 < len(t) and cl[p_ + 1] > 0:
                rng_next.append((hi[p_ + 1] - lo[p_ + 1]) / cl[p_ + 1])
            end = np.searchsorted(t + 300_000, et[k] + 3_600_000, "right") - 1
            end = min(end, len(t) - 1)
            if end >= p_:
                mfe1h.append(np.log(hi[p_:end + 1].max() / x_))
                mae1h.append(np.log(lo[p_:end + 1].min() / x_))

    def dist(name, arr, as_pct=True):
        a = np.asarray(arr, float)
        a = a[~np.isnan(a)]
        q = np.percentile(a, [25, 50, 75, 90])
        P(f"  {name:<28}{len(a):>8,}{pct(a.mean()):>11}{pct(q[0]):>11}"
          f"{pct(q[1]):>11}{pct(q[2]):>11}{pct(q[3]):>11}")

    P(f"  {'series':<28}{'n':>8}{'mean':>11}{'p25':>11}{'p50':>11}"
      f"{'p75':>11}{'p90':>11}")
    P("  " + "-" * 88)
    dist("bar range (h-l)/c  entry", rng_entry)
    dist("bar range (h-l)/c  next", rng_next)
    dist("MFE within 1h", mfe1h)
    dist("MAE within 1h", mae1h)
    P("\nThe entry bar's own range is the tape the fill has to cross; compare it "
      "against the A-B effect size before treating that effect as capturable.")

    # ---------------------------------------------------------------- 5
    P("\n" + "=" * 100)
    P("5. AMENDMENT-4 RESOLUTION RULE — mechanical application")
    P("=" * 100)
    ci_a = clustered[("full train", "1h")]
    cond_a = bool(ci_a[0] > 0 or ci_a[1] < 0)
    P(f"(a) A-B 1h CI95 excludes 0 under CLUSTERED block bootstrap")
    P(f"    A-B = {pct(verdict_inputs[('full train', '1h')]['a_minus_b']).strip()}"
      f"   clustered CI95 = {ci_s(ci_a)}")
    P(f"    -> {'PASS' if cond_a else 'FAIL'}")

    sa = data["full train"][0][0]["horizons"]["1h"]
    net_c2 = sa["mean_diff_paired"] - C2
    net_ci = (sa["ci95_diff"][0] - C2, sa["ci95_diff"][1] - C2)
    cond_b = bool(net_c2 > 0 and (net_ci[0] > 0 or net_ci[1] < 0))
    P(f"\n(b) A's own NET vs baseline at c2={C2} > 0 with CI95 excluding 0 at 1h")
    P(f"    net = {pct(net_c2).strip()}   CI95(net) = {ci_s(net_ci)}  (iid, as the rule is written)")
    P(f"    -> {'PASS' if cond_b else 'FAIL'}")

    share10 = top10 / n_a
    cond_c = bool(share10 < 0.40)
    P(f"\n(c) top-10 clustered UTC-hours contain < 40% of A events")
    P(f"    top-10 share = {share10 * 100:.2f}%")
    P(f"    -> {'PASS' if cond_c else 'FAIL'}")

    all_pass = cond_a and cond_b and cond_c
    P("\n" + "-" * 100)
    P(f"(a) {cond_a}   (b) {cond_b}   (c) {cond_c}")
    if all_pass:
        P("OUTCOME: CONTESTED PASS (eligible as single holdout candidate).")
        P("  'Contested' is permanent: amendment 4 was written after A-B was seen.")
        P("  This does NOT declare a candidate. Nominating one, and thereby")
        P("  consuming the single-use holdout, is a separate human decision.")
    else:
        P("OUTCOME: FAIL. The experiment-6 6h MECHANISM-FALSIFIED record stands.")
    P("-" * 100)

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"\nwritten: {REPORT}")


if __name__ == "__main__":
    main()
