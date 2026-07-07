"""Validation gate: does the replay reproduce the trades the live bot took?

Compares simulated positions against ground truth from solvira.db
(side='long_close'):
  A) ENTRY MATCH  — % of real entries matched by a sim entry on the same
                    asset within +/-2 candles (10 min). Matched/missed/extra.
  B) EXIT MIX     — exit_reason distribution, sim vs real.
  C) PNL SHAPE    — total net, win rate, avg win/loss, sim vs real.
Plus a per-day breakdown. Entries inside ctx GAP intervals (>10 min between
snapshots — bot demonstrably not scanning) are auto-excluded from A.

PASS gate: >=80% real-entry match AND exit mix qualitatively similar
(sl-dominant; tp2 and max_hold_psar_flip both present). On failure the first
10 missed entries are explained via SpotReplay.explain() — honestly, with no
tuning to force a match.

Run:  python -m backtest.validate
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone

import pandas as pd

from backtest.data import (
    BAR_MS, DATA_DIR, find_ctx_gaps, in_gaps, load_all_candles,
    load_capital_at, load_ctx_snapshots, load_real_positions,
    ms_to_iso, parse_iso_ms,
)
from backtest.replay import SpotReplay

DEFAULT_START = "2026-06-26T12:00:00Z"
DEFAULT_END = "2026-07-06T12:00:00Z"
MATCH_TOLERANCE_MS = 2 * BAR_MS          # +/-2 candles = 10 min
# Real entries logged a few minutes past the nominal end still belong to the
# window's last live scan cycles (ground truth = 107 rows).
REAL_ENTRY_END_SLACK_MS = 30 * 60_000
PASS_MATCH_PCT = 80.0


def _day(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def match_entries(
    real: pd.DataFrame, sim: pd.DataFrame, tolerance_ms: int = MATCH_TOLERANCE_MS
) -> tuple[list[tuple[int, int]], list[int], list[int]]:
    """Greedy 1-1 matching of real->sim entries on (asset, |dt|<=tolerance).
    Returns (pairs [(real_idx, sim_idx)], missed real idx, extra sim idx)."""
    pairs: list[tuple[int, int]] = []
    used_sim: set[int] = set()
    for ri in real.index:
        best, best_dt = None, None
        for si in sim.index:
            if si in used_sim or sim.at[si, "asset"] != real.at[ri, "asset"]:
                continue
            dt = abs(int(sim.at[si, "entry_ts"]) - int(real.at[ri, "entry_ts"]))
            if dt <= tolerance_ms and (best_dt is None or dt < best_dt):
                best, best_dt = si, dt
        if best is not None:
            used_sim.add(best)
            pairs.append((ri, best))
    missed = [ri for ri in real.index if ri not in {p[0] for p in pairs}]
    extra = [si for si in sim.index if si not in used_sim]
    return pairs, missed, extra


def _pnl_shape(df: pd.DataFrame) -> dict:
    if df.empty:
        return {"n": 0, "net": 0.0, "wr": float("nan"),
                "avg_win": float("nan"), "avg_loss": float("nan")}
    net = df["pnl_net_usd"]
    wins, losses = net[net > 0], net[net <= 0]
    return {
        "n": len(df),
        "net": float(net.sum()),
        "wr": 100.0 * len(wins) / len(df),
        "avg_win": float(wins.mean()) if len(wins) else float("nan"),
        "avg_loss": float(losses.mean()) if len(losses) else float("nan"),
    }


def _mix(reasons) -> Counter:
    return Counter(reasons)


def _fmt_mix(mix: Counter, total: int) -> str:
    parts = [f"{k}:{v} ({100*v/total:.0f}%)" for k, v in mix.most_common()] if total else []
    return "  ".join(parts) or "(none)"


def run_validation(
    start_iso: str = DEFAULT_START,
    end_iso: str = DEFAULT_END,
    data_dir=None,
) -> dict:
    start_ms, end_ms = parse_iso_ms(start_iso), parse_iso_ms(end_iso)
    data_dir = data_dir or DATA_DIR

    print(f"Loading data from {data_dir} ...")
    candles = load_all_candles(data_dir)
    snapshots = load_ctx_snapshots(data_dir)
    gaps = find_ctx_gaps(snapshots, start_ms=start_ms, end_ms=end_ms)
    capital = load_capital_at(start_iso[:10]) or 100.0
    real = load_real_positions(
        entry_start_ms=start_ms, entry_end_ms=end_ms + REAL_ENTRY_END_SLACK_MS
    )
    print(f"  candles: {len(candles)} assets | ctx snapshots: {len(snapshots)} "
          f"| ctx gaps >10min: {len(gaps)} | real closed positions: {len(real)} "
          f"| starting capital: ${capital:.2f}")

    replay = SpotReplay(candles, snapshots, start_ms, end_ms, capital)
    print(f"Replaying {start_iso} -> {end_iso} at 5m steps ...")
    sim_all = replay.run()
    sim = (sim_all[sim_all["exit_reason"] != "eod_forced"]
           if not sim_all.empty else sim_all)
    n_forced = len(sim_all) - len(sim)

    # ---- A) entry matching (ctx-gap entries excluded from scoring) ----------
    real_scored = real[~real["entry_ts"].apply(lambda t: in_gaps(int(t), gaps))]
    real_in_gap = real[real["entry_ts"].apply(lambda t: in_gaps(int(t), gaps))]
    pairs, missed, extra = match_entries(real_scored.reset_index(drop=True),
                                         sim.reset_index(drop=True))
    real_scored = real_scored.reset_index(drop=True)
    sim = sim.reset_index(drop=True)
    match_pct = 100.0 * len(pairs) / len(real_scored) if len(real_scored) else 0.0

    # ---------------------------------------------------------------- report
    W = 78
    print("\n" + "=" * W)
    print("BACKTEST STAGE-1 VALIDATION — replay vs live trades (solvira.db)")
    print(f"window: {start_iso} -> {end_iso}")
    print("=" * W)

    if gaps:
        print("\nCTX GAP intervals auto-excluded (>10min without snapshots):")
        for a, b in gaps:
            print(f"  {ms_to_iso(a)} -> {ms_to_iso(b)}  ({(b-a)/60000:.0f} min)")
        if len(real_in_gap):
            print(f"  ({len(real_in_gap)} real entries inside gaps excluded from A)")

    print(f"\nA) ENTRY MATCH (same asset, +/-{MATCH_TOLERANCE_MS//60000} min)")
    print(f"   real entries scored : {len(real_scored)}"
          + (f"  (+{len(real_in_gap)} in ctx gaps, excluded)" if len(real_in_gap) else ""))
    print(f"   sim entries         : {len(sim)}"
          + (f"  (+{n_forced} eod_forced, excluded)" if n_forced else ""))
    print(f"   matched             : {len(pairs)}  ({match_pct:.1f}%)")
    print(f"   missed (real only)  : {len(missed)}")
    print(f"   extra  (sim only)   : {len(extra)}")

    print("\nB) EXIT MIX")
    rm, sm = _mix(real_scored["exit_reason"]), _mix(sim["exit_reason"]) if len(sim) else Counter()
    print(f"   real: {_fmt_mix(rm, len(real_scored))}")
    print(f"   sim : {_fmt_mix(sm, len(sim))}")
    if pairs:
        agree = sum(
            1 for ri, si in pairs
            if real_scored.at[ri, "exit_reason"] == sim.at[si, "exit_reason"]
        )
        print(f"   exit-reason agreement on matched pairs: {agree}/{len(pairs)} "
              f"({100*agree/len(pairs):.0f}%)")

    print("\nC) PNL SHAPE (net of fees; real = pnl_usd - fees_usd incl tp1 legs)")
    rp, sp = _pnl_shape(real_scored), _pnl_shape(sim)
    for label, p in (("real", rp), ("sim ", sp)):
        print(f"   {label}: n={p['n']:3d}  net=${p['net']:+.2f}  WR={p['wr']:.1f}%  "
              f"avg_win=${p['avg_win']:+.3f}  avg_loss=${p['avg_loss']:+.3f}")

    print("\nPER-DAY BREAKDOWN (by entry date, scored real entries)")
    days = sorted({_day(int(t)) for t in real_scored["entry_ts"]}
                  | {_day(int(t)) for t in sim["entry_ts"]} if len(sim) else
                  {_day(int(t)) for t in real_scored["entry_ts"]})
    matched_real = {p[0] for p in pairs}
    print(f"   {'day':<12}{'real':>6}{'sim':>6}{'matched':>9}{'match%':>8}")
    for day in days:
        r_idx = [i for i in real_scored.index if _day(int(real_scored.at[i, 'entry_ts'])) == day]
        s_n = int(sum(1 for t in sim["entry_ts"] if _day(int(t)) == day)) if len(sim) else 0
        m_n = sum(1 for i in r_idx if i in matched_real)
        pct = f"{100*m_n/len(r_idx):.0f}%" if r_idx else "-"
        print(f"   {day:<12}{len(r_idx):>6}{s_n:>6}{m_n:>9}{pct:>8}")

    # ------------------------------------------------------------- PASS gate
    mix_ok = (
        len(sim) > 0
        and sm.most_common(1)[0][0] == "sl"
        and sm.get("tp2", 0) > 0
        and sm.get("max_hold_psar_flip", 0) > 0
    )
    passed = match_pct >= PASS_MATCH_PCT and mix_ok
    print("\n" + "=" * W)
    print(f"GATE: entry match {match_pct:.1f}% (need >={PASS_MATCH_PCT:.0f}%) | "
          f"exit mix {'OK (sl-dominant, tp2 & psar present)' if mix_ok else 'NOT similar'}")
    print(f"VERDICT: {'PASS' if passed else 'FAIL'}")
    print("=" * W)

    if not passed and missed:
        print("\nTOP MISMATCH CAUSES — first 10 missed real entries "
              "(gate details at nearest scan tick; no tuning applied):")
        for ri in missed[:10]:
            asset = real_scored.at[ri, "asset"]
            t_real = int(real_scored.at[ri, "entry_ts"])
            tick = (t_real // BAR_MS) * BAR_MS   # scan tick just before entry
            exp = replay.explain(asset, tick)
            alt = replay.explain(asset, tick + BAR_MS)
            print(f"  - {asset} @ {ms_to_iso(t_real)} (real)")
            print(f"      tick {ms_to_iso(tick)}: {exp.get('cause')}")
            print(f"      tick {ms_to_iso(tick + BAR_MS)}: {alt.get('cause')}")

    return {
        "passed": passed, "match_pct": match_pct,
        "pairs": pairs, "missed": missed, "extra": extra,
        "sim": sim, "sim_all": sim_all, "real": real_scored,
        "real_in_gap": real_in_gap, "gaps": gaps, "replay": replay,
        "diag": replay.diag,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    args = ap.parse_args()
    result = run_validation(args.start, args.end)
    print(f"\nreplay diagnostics: {result['diag']}")


if __name__ == "__main__":
    main()
