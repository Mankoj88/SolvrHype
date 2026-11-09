"""Experiment 10 — POST-HOC DIAGNOSTIC. NOT REGISTERED; changes no verdict.

Written 2026-11-09 AFTER backtest/exp10_score.py had issued the registered verdicts
(funding_carry_long PASS at 72h, funding_carry_short FAIL), to test ONE mechanism,
named before this script was first run:

  LOOK-BACK CONTAMINATION OF THE SYMMETRIC BASELINE. Since amendment 1a the baseline
  pool is every in-universe bar of the coin within +/-7d — including bars BEFORE the
  event, whose forward windows cover the price move INTO the event (1a removed the
  old exclusion precisely because dropping those bars fabricated an edge for up-move
  signals). The pool is neutral for random entries (the nulls), but not for a signal
  that conditions on the pre-event move: those bars bias the baseline AGAINST a
  signal betting on CONTINUATION of the move (a breakout's run-up inflates its
  baseline: conservative) and IN FAVOUR of one betting AGAINST it. Both funding-carry
  signals are of the second kind — deep negative funding follows selloffs, deep
  positive funding follows rallies — so for them the contamination DEFLATES the
  baseline and INFLATES the paired diff, even with no predictive power.

Diagnostic: split each event's matched draws by entry time, BEFORE the event's entry
vs AT/AFTER it (and, stricter, at/after the end of the event's own window), and
recompute the paired diff against each subset. Draws entered at/after the event's
entry carry no pre-event information: with no predictability their diff is ~0 (a
real post-signal rebound partly shared by draws entered just after the event makes
that subset conservative, not anti-conservative). Run on the 1h nulls first — for
random entries every subset must read ~0. Also: each position's trailing 72h price
change into its entry, and leave-one-day-out sensitivity of the 72h diff.

Intervals: the decision machinery (hour-clustered, 97.5%, 2000 iters, seed 42), used
here for comparability only. DESCRIPTIVE. Output: backtest/output/exp10_posthoc.txt
"""
from __future__ import annotations

import json
import sys

import numpy as np
import pandas as pd

from backtest.event_study import load_tf
from backtest.execution_study import clustered_ci
from backtest.exp10_score import (HORIZONS, ITERS, NULLS, OUT_ROOT, SEED, SIGNALS,
                                  ci_s, newest, pct)

OUT = OUT_ROOT / "exp10_posthoc.txt"
ALPHA = 0.05 / 2
KEY = ["coin", "event_ord"]
H_HOURS = {h: int(h[:-1]) for h in HORIZONS}
_lines: list[str] = []


def P(s=""):
    print(s)
    _lines.append(s)


def load(signal: str):
    d = newest(signal, "")
    r = json.loads((d / "results.json").read_text(encoding="utf-8"))
    ev = pd.read_csv(d / "events.csv")
    bd = pd.read_csv(d / "baseline_draws.csv")
    for df in (ev, bd):
        for c in ("signal_time", "entry_time"):
            df[c] = pd.to_datetime(df[c], utc=True)
    ev["event_ord"] = ev.groupby("coin", sort=False).cumcount()
    bd = bd.merge(ev[KEY + ["entry_time"]].rename(columns={"entry_time": "ev_entry"}),
                  on=KEY, how="left", validate="many_to_one")
    assert bd["ev_entry"].notna().all(), d
    bd["off_h"] = (bd["entry_time"] - bd["ev_entry"]) / pd.Timedelta(hours=1)
    ev["k_hour"] = ev["signal_time"].dt.floor("h").dt.as_unit("ms").astype("int64")
    ev["day"] = ev["signal_time"].dt.floor("D")
    return d, r, ev, bd


def trailing_72h(df: pd.DataFrame, end: pd.Timestamp) -> np.ndarray:
    """log(entry-bar open / open 72h earlier) from the coin's 1h bars: the raw
    (not direction-adjusted) price change over the 72 hours INTO the entry."""
    out = np.full(len(df), np.nan)
    pos = {c: np.flatnonzero(df["coin"].to_numpy() == c) for c in df["coin"].unique()}
    for coin, idx in pos.items():
        bars = load_tf(coin, "1h", end)
        if bars is None:
            continue
        op = bars["open"]
        t = pd.DatetimeIndex(df["entry_time"].to_numpy()[idx])
        now = op.reindex(t).to_numpy(float)
        then = op.reindex(t - pd.Timedelta(hours=72)).to_numpy(float)
        out[idx] = np.log(now / then)
    return out


def subset_diffs(ev: pd.DataFrame, bd: pd.DataFrame, h: str, col: str) -> dict:
    """Per-event paired diff of `col` vs the mean of its draws in each subset."""
    hh = H_HOURS[h]
    masks = {"all": np.ones(len(bd), bool), "before": bd["off_h"].to_numpy() < 0,
             "at/after": bd["off_h"].to_numpy() >= 0,
             f"at/after +{h}": bd["off_h"].to_numpy() >= hh}
    out = {}
    for name, m in masks.items():
        means = bd.loc[m].groupby(KEY)[col].mean()
        out[name] = ev[col].to_numpy(float) - ev.join(means.rename("_b"), on=KEY)["_b"].to_numpy(float)
    return out


def analyse(label: str, signal: str, tag0: int) -> None:
    d, r, ev, bd = load(signal)
    end = pd.Timestamp(r["meta"]["period_end_exclusive"])
    P(f"=== {label}: {signal} ({d.name}), {len(ev):,} events, {len(bd):,} draws ===")
    share = (bd["off_h"] < 0).mean()
    P(f"  draws entered before the event's entry: {share * 100:.1f}% (at/after: "
      f"{(1 - share) * 100:.1f}%)")
    for h_ord, h in enumerate(HORIZONS):
        diffs = {c: subset_diffs(ev, bd, h, f"{c}_{h}") for c in ("ret", "pret", "fund")}
        # one common event set per horizon: events with a valid diff in every subset
        ok = np.ones(len(ev), bool)
        for v in diffs["ret"].values():
            ok &= ~np.isnan(v)
        P(f"  {h}: {int(ok.sum()):,} events with draws on both sides (common set)")
        for s_ord, name in enumerate(diffs["ret"]):
            t = diffs["ret"][name][ok]
            c = clustered_ci(t, ev["k_hour"].to_numpy()[ok], ITERS, SEED,
                             tag0 + 10 * s_ord + h_ord, alpha=ALPHA)
            P(f"    vs draws {name:<14} total diff {pct(t.mean()):>9} CI97.5 hour {ci_s(c):<20}"
              f" | price {pct(diffs['pret'][name][ok].mean()):>9}"
              f"  funding {pct(diffs['fund'][name][ok].mean()):>9}")
    # profile of the draws' 72h price return by entry offset (days) from the event
    b = bd.dropna(subset=["pret_72h"])
    bucket = np.floor(b["off_h"] / 24).astype(int).clip(-7, 6)
    prof = b.groupby(bucket)["pret_72h"].agg(["mean", "size"])
    P(f"  draws' 72h price return by entry offset from the event (days; event mean "
      f"{pct(ev['pret_72h'].mean())}):")
    P("    " + "  ".join(f"[{k:+d}d] {pct(row['mean'])}" for k, row in prof.iterrows()))
    # trailing 72h price change into entry (raw, not direction-adjusted)
    te = trailing_72h(ev, end)
    tb = trailing_72h(bd, end)
    P(f"  trailing 72h raw price change into entry: events mean {pct(np.nanmean(te))} "
      f"median {pct(np.nanmedian(te))} | all draws mean {pct(np.nanmean(tb))} "
      f"median {pct(np.nanmedian(tb))}")
    # leave-one-day-out sensitivity of the registered 72h total diff (all draws)
    full = subset_diffs(ev, bd, "72h", "ret_72h")["all"]
    okf = ~np.isnan(full)
    base = full[okf].mean()
    days = ev.loc[okf, "day"].to_numpy()
    vals = full[okf]
    contrib = pd.Series(vals).groupby(days).sum() / okf.sum()
    top = contrib.abs().sort_values(ascending=False).index[:3]
    parts = []
    for dday in top:
        keep = days != dday
        parts.append(f"{pd.Timestamp(dday).date()} ({int((~keep).sum())} ev): "
                     f"{pct(vals[keep].mean())}")
    P(f"  72h total diff {pct(base)}; dropping its 3 most influential UTC days one at a "
      f"time: " + "; ".join(parts))
    P()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    P("EXPERIMENT 10 — POST-HOC DIAGNOSTIC (NOT REGISTERED; changes no verdict). "
      "Mechanism under test:")
    P("look-back contamination of the +/-7d baseline for signals that bet AGAINST the "
      "pre-event move. See module docstring.")
    P("diff = event − mean of its matched draws in the named subset; TOTAL = price + "
      "funding; CI = hour-clustered 97.5%, 2000 iters, seed 42 (comparability only).")
    P()
    analyse("CONTROL (random, long)", NULLS["long"], 300)
    analyse("CONTROL (random, short)", NULLS["short"], 400)
    analyse("SIGNAL (long)", SIGNALS["long"], 500)
    analyse("SIGNAL (short)", SIGNALS["short"], 600)
    OUT.write_text("\n".join(_lines) + "\n", encoding="utf-8")
    print(f"\npost-hoc report: {OUT}")


if __name__ == "__main__":
    main()
