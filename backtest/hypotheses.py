"""STAGE 2 — pre-registered entry-filter hypothesis experiment.

Protocol (LOCKED before any run; see the stage-2 task spec):
  TRAIN 2026-06-26T12:00Z -> 2026-07-03T00:00Z   (~6.5 days, tuning allowed)
  TEST  2026-07-03T00:00Z -> 2026-07-06T12:00Z   (~3.5 days, HELD OUT, one pass)
  H1 breadth threshold grid [35,40,45,50,55,60]; H2 BTC-24h grid
  [-3,-2,-1,0]; H3 skipped (only 12 of >=60 required 1h bars precede the
  first TRAIN signal — candles start 26 Jun 00:00Z); H4 = best-H1 AND best-H2.
  Selection on TRAIN: highest expectancy, tie-break lower SL-rate.
  TEST pass: expectancy > TEST baseline AND net PnL better AND >=3 trades.

Attribution: a trade belongs to the split its ENTRY falls in; exits may spill
past the split end (positions run to natural exits — no truncation bias).
Each split starts flat with capital from the live daily snapshot at its start
date. eod_forced closes (data end) are excluded from metrics and counted.

Run:  python -m backtest.hypotheses
"""
from __future__ import annotations

import math

import pandas as pd

from backtest.data import (
    load_all_candles, load_capital_at, load_ctx_snapshots, parse_iso_ms,
)
from backtest.filters import (
    CtxStore, bind, btc_trend_filter, combined_filter, regime_breadth_filter,
)
from backtest.replay import SpotReplay

TRAIN = ("2026-06-26T12:00:00Z", "2026-07-03T00:00:00Z")
TEST = ("2026-07-03T00:00:00Z", "2026-07-06T12:00:00Z")
FULL = (TRAIN[0], TEST[1])

H1_GRID = [35, 40, 45, 50, 55, 60]
H2_GRID = [-3.0, -2.0, -1.0, 0.0]

SL_REASONS = {"sl", "be_stop"}
MIN_TEST_TRADES = 3          # "improvement from 0-2 trades is not meaningful"
W = 100


# ----------------------------------------------------------------- run + stats

def compute_metrics(positions: pd.DataFrame, diag: dict) -> dict:
    scored = (positions[positions["exit_reason"] != "eod_forced"]
              if len(positions) else positions)
    n_forced = len(positions) - len(scored)
    m = {
        "n_signals": diag["gate_passes"],
        "n_rejected": diag["rejected_by_filter"],
        "n_entries": diag["entries"],
        "n_scored": len(scored),
        "n_eod_forced": n_forced,
    }
    if len(scored) == 0:
        m.update({"net": 0.0, "wr": float("nan"), "avg_win": float("nan"),
                  "avg_loss": float("nan"), "max_dd": 0.0,
                  "sl_rate": float("nan"), "expectancy": float("nan")})
        return m
    net = scored["pnl_net_usd"]
    wins, losses = net[net > 0], net[net <= 0]
    curve = scored.sort_values("exit_ts")["pnl_net_usd"].cumsum()
    max_dd = float((curve.cummax() - curve).max())
    m.update({
        "net": float(net.sum()),
        "wr": 100.0 * len(wins) / len(scored),
        "avg_win": float(wins.mean()) if len(wins) else 0.0,
        "avg_loss": float(losses.mean()) if len(losses) else 0.0,
        "max_dd": max_dd,
        "sl_rate": 100.0 * scored["exit_reason"].isin(SL_REASONS).mean(),
        "expectancy": float(net.sum()) / len(scored),
    })
    return m


def run_one(label: str, candles, snapshots, span: tuple[str, str],
            entry_filter, caches: dict, params: dict | None = None) -> dict:
    start_ms, end_ms = parse_iso_ms(span[0]), parse_iso_ms(span[1])
    capital = load_capital_at(span[0][:10]) or 100.0
    replay = SpotReplay(
        candles, snapshots, start_ms, end_ms, capital,
        entry_filter=entry_filter,
        gate_cache=caches["gate"], psar_cache=caches["psar"],
    )
    positions = replay.run()
    return {"label": label, "span": span, "params": params or {},
            "metrics": compute_metrics(positions, replay.diag),
            "positions": positions}


# --------------------------------------------------------------------- report

def _f(x, spec=".2f", na="   -"):
    return na if (x is None or (isinstance(x, float) and math.isnan(x))) else f"{x:{spec}}"


HEADER = (f"{'config':<26}{'sig':>5}{'rej':>5}{'ent':>5}{'WR%':>7}"
          f"{'net$':>8}{'avgW$':>7}{'avgL$':>7}{'maxDD$':>7}{'SL%':>6}{'exp$/tr':>9}")


def row(res: dict) -> str:
    m = res["metrics"]
    flag = "  <- over-filtered" if m["n_scored"] == 0 and m["n_rejected"] > 0 else ""
    return (f"{res['label']:<26}{m['n_signals']:>5}{m['n_rejected']:>5}"
            f"{m['n_entries']:>5}{_f(m['wr'], '.1f'):>7}{_f(m['net'], '+.2f'):>8}"
            f"{_f(m['avg_win'], '+.2f'):>7}{_f(m['avg_loss'], '+.2f'):>7}"
            f"{_f(m['max_dd'], '.2f'):>7}{_f(m['sl_rate'], '.0f'):>6}"
            f"{_f(m['expectancy'], '+.4f'):>9}{flag}")


def select_best(results: list[dict]) -> dict | None:
    """Highest expectancy, tie-break lower SL-rate; over-filtered (0 scored
    trades) configs are not selectable."""
    viable = [r for r in results if r["metrics"]["n_scored"] > 0]
    if not viable:
        return None
    return max(viable, key=lambda r: (r["metrics"]["expectancy"],
                                      -r["metrics"]["sl_rate"]))


# ----------------------------------------------------------------------- main

def main():
    print("=" * W)
    print("BACKTEST STAGE 2 — pre-registered entry-filter hypotheses (H1-H4)")
    print(f"TRAIN {TRAIN[0]} -> {TRAIN[1]}   |   TEST {TEST[0]} -> {TEST[1]} (held out)")
    print("H3 SKIPPED: candles start 2026-06-26 00:00Z -> only 12 of the >=60 "
          "required 1h bars precede the first TRAIN signal.")
    print("=" * W)

    print("\nLoading data ...")
    candles = load_all_candles()
    snapshots = load_ctx_snapshots(include_regime=True)
    ctx_store = CtxStore(snapshots)
    caches = {"gate": {}, "psar": {}}
    print(f"  {len(candles)} assets | {len(snapshots)} ctx snapshots "
          f"(regime attached)")

    # ---- STEP 1: baseline on both splits (+ full window for the verdict) ----
    print("\nRunning baselines (no filter) ...")
    base_train = run_one("baseline", candles, snapshots, TRAIN, None, caches)
    base_test = run_one("baseline", candles, snapshots, TEST, None, caches)
    base_full = run_one("baseline", candles, snapshots, FULL, None, caches)

    print("\nBASELINE (no filter)")
    print(HEADER)
    for span_name, res in (("TRAIN", base_train), ("TEST ", base_test),
                           ("FULL ", base_full)):
        res2 = dict(res); res2["label"] = f"baseline {span_name}"
        print(row(res2))

    # ---- STEP 3: grid search on TRAIN only --------------------------------
    print("\n" + "-" * W)
    print("STEP 3 — GRID SEARCH ON TRAIN (TEST untouched)")
    print("-" * W)

    h1_runs = []
    for t in H1_GRID:
        f = bind(regime_breadth_filter, ctx_store=ctx_store, threshold_pct=t)
        h1_runs.append(run_one(f"H1 breadth>{t} reject", candles, snapshots,
                               TRAIN, f, caches, params={"threshold_pct": t}))
    h2_runs = []
    for c in H2_GRID:
        f = bind(btc_trend_filter, ctx_store=ctx_store, min_btc_chg_pct=c)
        h2_runs.append(run_one(f"H2 btc24h<{c:+.1f} reject", candles,
                               snapshots, TRAIN, f, caches,
                               params={"min_btc_chg_pct": c}))

    best_h1, best_h2 = select_best(h1_runs), select_best(h2_runs)
    h1_params = best_h1["params"]["threshold_pct"] if best_h1 else None
    h2_params = best_h2["params"]["min_btc_chg_pct"] if best_h2 else None

    h4_run = None
    if best_h1 and best_h2:
        f = bind(combined_filter, ctx_store=ctx_store,
                 threshold_pct=h1_params, min_btc_chg_pct=h2_params)
        h4_run = run_one(f"H4 b>{h1_params} & btc<{h2_params:+.1f}", candles,
                         snapshots, TRAIN, f, caches)

    print(HEADER)
    bt = dict(base_train); bt["label"] = "baseline TRAIN"
    print(row(bt))
    for r in h1_runs + h2_runs + ([h4_run] if h4_run else []):
        marker = "  *best" if r in (best_h1, best_h2) else ""
        print(row(r) + marker)

    base_exp = base_train["metrics"]["expectancy"]
    candidates = {}
    for name, r in (("H1", best_h1), ("H2", best_h2), ("H4", h4_run)):
        if r is None:
            print(f"\n{name}: all configs over-filtered on TRAIN (0 trades) — "
                  f"not selectable")
            continue
        exp = r["metrics"]["expectancy"]
        beats = exp > base_exp
        print(f"\n{name} best on TRAIN: {r['label']}  "
              f"expectancy {_f(exp, '+.4f')} vs baseline {_f(base_exp, '+.4f')} "
              f"-> {'QUALIFIES for TEST' if beats else 'does NOT beat baseline'}")
        if beats:
            candidates[name] = r

    # ---- STEP 4: one-shot TEST validation ---------------------------------
    print("\n" + "-" * W)
    if not candidates:
        print("STEP 4 — SKIPPED: no filter config beat the baseline on TRAIN.")
        test_results, passes = {}, {}
    else:
        print("STEP 4 — TEST (held out, single pass, no iteration)")
        print("-" * W)
        test_results = {}
        for name, train_res in candidates.items():
            if name == "H1":
                f = bind(regime_breadth_filter, ctx_store=ctx_store,
                         threshold_pct=h1_params)
            elif name == "H2":
                f = bind(btc_trend_filter, ctx_store=ctx_store,
                         min_btc_chg_pct=h2_params)
            else:
                f = bind(combined_filter, ctx_store=ctx_store,
                         threshold_pct=h1_params, min_btc_chg_pct=h2_params)
            test_results[name] = run_one(train_res["label"], candles,
                                         snapshots, TEST, f, caches)

        print(HEADER)
        btr = dict(base_test); btr["label"] = "baseline TEST"
        print(row(btr))
        for r in test_results.values():
            print(row(r))

        bm = base_test["metrics"]
        passes = {}
        print()
        for name, r in test_results.items():
            m = r["metrics"]
            crit_exp = (not math.isnan(m["expectancy"])
                        and m["expectancy"] > bm["expectancy"])
            crit_net = m["net"] > bm["net"]
            crit_n = m["n_scored"] >= MIN_TEST_TRADES
            ok = crit_exp and crit_net and crit_n
            passes[name] = ok
            why = (f"expectancy {'>' if crit_exp else '<='} baseline, "
                   f"net {'better' if crit_net else 'not better'}, "
                   f"n={m['n_scored']} ({'ok' if crit_n else f'<{MIN_TEST_TRADES}, not meaningful'})")
            if m["n_scored"] == 0 and m["n_rejected"] > 0:
                why += " — OVER-FILTERED on TEST (rejected everything)"
            print(f"  {name} [{r['label']}]: {'PASS' if ok else 'FAIL'} ({why})")

    # ---- STEP 5: summary verdict -------------------------------------------
    print("\n" + "=" * W)
    print("STEP 5 — SUMMARY VERDICT")
    print("=" * W)
    bf = base_full["metrics"]
    print(f"BASELINE (full window): n={bf['n_scored']}  net=${bf['net']:+.2f}  "
          f"WR={_f(bf['wr'], '.1f')}%  exp=${_f(bf['expectancy'], '+.4f')}/trade  "
          f"SL-rate={_f(bf['sl_rate'], '.0f')}%  maxDD=${_f(bf['max_dd'], '.2f')}")

    passing = [n for n, ok in passes.items() if ok]
    near_miss = [n for n, ok in passes.items()
                 if not ok and test_results[n]["metrics"]["n_scored"] < MIN_TEST_TRADES
                 and test_results[n]["metrics"]["net"] >= base_test["metrics"]["net"]]

    if passing:
        # best passing filter by TEST expectancy; report its full-window run
        best_name = max(passing,
                        key=lambda n: test_results[n]["metrics"]["expectancy"])
        label = test_results[best_name]["label"]
        if best_name == "H1":
            f = bind(regime_breadth_filter, ctx_store=ctx_store,
                     threshold_pct=h1_params)
        elif best_name == "H2":
            f = bind(btc_trend_filter, ctx_store=ctx_store,
                     min_btc_chg_pct=h2_params)
        else:
            f = bind(combined_filter, ctx_store=ctx_store,
                     threshold_pct=h1_params, min_btc_chg_pct=h2_params)
        full_best = run_one(label, candles, snapshots, FULL, f, caches)
        fm, trm, tem = (full_best["metrics"], candidates[best_name]["metrics"],
                        test_results[best_name]["metrics"])
        print(f"BEST FILTER: {best_name} [{label}]")
        print(f"  full window: n={fm['n_scored']}  net=${fm['net']:+.2f}  "
              f"WR={_f(fm['wr'], '.1f')}%  exp=${_f(fm['expectancy'], '+.4f')}/trade  "
              f"SL-rate={_f(fm['sl_rate'], '.0f')}%")
        print(f"  train      : n={trm['n_scored']}  net=${trm['net']:+.2f}  "
              f"exp=${_f(trm['expectancy'], '+.4f')}/trade")
        print(f"  test       : n={tem['n_scored']}  net=${tem['net']:+.2f}  "
              f"exp=${_f(tem['expectancy'], '+.4f')}/trade")
        print("VERDICT: PROMISING")
        print(f"RECOMMENDATION: shadow-log {best_name} live (log allow/reject per "
              f"signal, no behavior change) and re-validate on the next 2-4 weeks "
              f"of captured data before wiring it into entries.")
    elif near_miss:
        print(f"BEST FILTER: none passed; {', '.join(near_miss)} improved net but "
              f"with <{MIN_TEST_TRADES} TEST trades")
        print("VERDICT: INCONCLUSIVE (too few test trades)")
        print("RECOMMENDATION: collect more capture data (2-4 weeks) and rerun the "
              "same locked protocol; do not deploy any filter yet.")
    else:
        print("BEST FILTER: none — no hypothesis beat the baseline out-of-sample"
              if candidates else
              "BEST FILTER: none — no config beat the baseline even in-sample (TRAIN)")
        print("VERDICT: NO EDGE FOUND")
        print("RECOMMENDATION: the tested contextual filters do not improve this "
              "entry gate in this window. Next: collect more data and revisit the "
              "entry gate itself (H3 needs >=5 days pre-window candles) rather "
              "than re-tuning these thresholds.")
    print("\nCAVEAT: 10-day window, results are suggestive not conclusive.")
    print("=" * W)


if __name__ == "__main__":
    main()
