"""Exact design bias of the matched baseline under random entry (amendment 10e, G1).

For one configuration (timeframe, direction, funding accrual, horizons, D, period)
and one baseline design X:

    bias_X(h) = mean over eligible bars t of [ r_h(t) - E_X[ b_h(t) ] ]

  eligible t  every amendment-1a pool bar (in-universe at t, inside the period,
              executable entry) with a valid own return at h and a non-empty
              baseline under X: every bar a random-entry null could fire on
  r_h         the position's return at h as the engine measures it: the
              direction-adjusted log price return, plus funding accrued hour by
              hour where the configuration accrues it
  E_legacy    the mean of r_h over the pool bars within +/-W of t, which is
              what the engine's K uniform draws estimate
  E_buffered  (mean of r_h over the before band + mean over the after band) / 2,
              with the amendment-10c bands. The engine draws equal counts from
              each band.

Exact: there is no event sampling, no draw sampling and no de-overlap, so each
configuration, design and horizon gives one number with no noise. Built from the
engine's own functions (load_tf, load_funding, universe_mask, entry_executable,
forward_return_arrays, funding_accrual, buffered_bands), on TRAIN data only:
every period ends at or before 2026-04-01, applied by the engine's loaders.

Usage: python -m backtest.baseline_bias  ->  backtest/output/amend10_bias.json
"""
from __future__ import annotations

import json
import sys
import time

import numpy as np

from backtest.event_study import (DATA_ROOT, DEFAULT_BASELINE_WINDOW_DAYS,
                                  DEFAULT_ENTRY_GAP_MIN, HOLDOUT_START, HORIZON_SETS,
                                  HORIZONS_MS, OUTPUT_ROOT, SUB_PERIODS, TF_MS,
                                  TRAIN_START, buffered_bands, entry_executable,
                                  forward_return_arrays, funding_accrual, index_ms,
                                  load_funding, load_tf, universe_mask)

HOUR_MS = 3_600_000
DAY_MS = 86_400_000
MIN_VOL = 500_000.0
PERIODS = {"full": (TRAIN_START, HOLDOUT_START), **SUB_PERIODS}

# Amendment 10e, G1: the registered configurations.
#   tf -> (variants [(direction, funding)], D values in hours, periods)
CONFIGS = {
    "5m": ([("long", False)], [0], ["full"]),
    "15m": ([("long", False)], [0], ["full"]),
    "4h": ([("long", False)], [0, 200, 768], ["full", "half1", "half2"]),
    "1h": ([("long", True), ("short", True)], [0, 72], ["full", "half1", "half2"]),
}
GATE_ABS = 0.0005          # |bias_buffered| < 0.05% at every horizon (amendment 10e)


def _nan_prefix(v: np.ndarray):
    ok = ~np.isnan(v)
    cs = np.concatenate([[0.0], np.cumsum(np.where(ok, v, 0.0))])
    cn = np.concatenate([[0], np.cumsum(ok.astype(np.int64))])
    return cs, cn


def bias_terms(pool_times: np.ndarray, r_pool: dict, draw_ok: np.ndarray, *,
               window_ms: int, band_ms: int, buffers_ms: dict, s0_ms: int,
               s1_ms: int) -> dict:
    """Per-design sums over one coin's eligible bars.

    pool_times: sorted open times of the coin's pool bars; every pool bar is
      also a potential random event.
    r_pool: {h: return of each pool bar at h (NaN = no valid exit)}.
    draw_ok: pool bars usable as BUFFERED draws (full H-window inside the
      data). Legacy draws come from the whole pool, as in the engine.
    buffers_ms: {label: B = D + H}.
    Returns {design: {h: [sum(r - E[b]), n, sum(r), sum(E[b])]}} with design
    "legacy" or "buffered:<label>".
    """
    out = {}
    t = pool_times
    # legacy: the pool within [t - W, t + W], inclusive (engine searchsorted)
    lo = np.searchsorted(t, t - window_ms, side="left")
    hi = np.searchsorted(t, t + window_ms, side="right")
    leg = {}
    for h, r in r_pool.items():
        cs, cn = _nan_prefix(r)
        cnt = cn[hi] - cn[lo]
        with np.errstate(invalid="ignore", divide="ignore"):
            eb = (cs[hi] - cs[lo]) / cnt
        ok = ~np.isnan(r) & (cnt > 0)
        leg[h] = [float((r[ok] - eb[ok]).sum()), int(ok.sum()),
                  float(r[ok].sum()), float(eb[ok].sum())]
    out["legacy"] = leg
    # buffered: mirror bands over the draw-eligible part of the pool
    tb = t[draw_ok]
    for label, b_ms in buffers_ms.items():
        b_lo, b_hi, a_lo, a_hi, _ = buffered_bands(t, tb, b_ms, band_ms, s0_ms, s1_ms)
        has = (b_hi > b_lo) & (a_hi > a_lo)          # engine: k >= 1 per side
        res = {}
        for h, r in r_pool.items():
            cs, cn = _nan_prefix(r[draw_ok])
            nb, na = cn[b_hi] - cn[b_lo], cn[a_hi] - cn[a_lo]
            with np.errstate(invalid="ignore", divide="ignore"):
                mb = (cs[b_hi] - cs[b_lo]) / nb
                ma = (cs[a_hi] - cs[a_lo]) / na
            eb = (mb + ma) / 2
            ok = ~np.isnan(r) & has & (nb > 0) & (na > 0)
            res[h] = [float((r[ok] - eb[ok]).sum()), int(ok.sum()),
                      float(r[ok].sum()), float(eb[ok].sum())]
        out[f"buffered:{label}"] = res
    return out


def coin_returns(coin: str, tf: str, variants: list, period: tuple,
                 frames: dict) -> dict | None:
    """Pool bars of one coin in one period, with every variant's returns.
    `frames` holds the coin's full-TRAIN frames; a period is a slice of them,
    which is what the engine's load truncation gives for that period."""
    start, end = period
    df5 = frames["5m"]
    native = frames[tf]
    if df5 is None or native is None:
        return None
    df5 = df5[df5.index < end]
    native = native[native.index < end]
    if len(df5) < 100 or len(native) < 10:       # process_coin's own skip rules
        return None
    bar_ms = TF_MS[tf]
    horizons = HORIZON_SETS[tf]
    times = index_ms(native.index)
    opens = native["open"].to_numpy(dtype=float)
    closes = native["close"].to_numpy(dtype=float)
    in_univ = universe_mask(df5, native.index, tf, MIN_VOL)
    start_ms = int(start.value // 10**6)
    has_entry = entry_executable(times, opens, bar_ms, DEFAULT_ENTRY_GAP_MIN[tf] * 60_000)
    pool = np.flatnonzero(in_univ & (times >= start_ms) & has_entry)
    if not len(pool):
        return None
    rets, _, entry_t, _, exits = forward_return_arrays(
        times, opens, closes, pool, DEFAULT_ENTRY_GAP_MIN[tf] * 60_000, bar_ms,
        horizons, return_exit=True)
    h_max = max(HORIZONS_MS[h] for h in horizons)
    out = {"pool_times": times[pool], "s0": max(start_ms, int(times[0])),
           "s1": int(times[-1]) - h_max, "h_max": h_max, "r": {}}
    out["draw_ok"] = out["pool_times"] <= out["s1"]
    fund = frames.get("funding")
    f_hours = f_rates = None
    if fund is not None:
        fund = fund[fund.index < end]            # load_funding's truncation
        if len(fund):
            f_hours = index_ms(fund.index)
            f_rates = fund["funding_rate"].to_numpy(dtype=float)
    for direction, funding in variants:
        r = {}
        for h in horizons:
            price = -rets[h] if direction == "short" else rets[h]
            if funding:
                acc, _, _ = funding_accrual(entry_t, exits[h], f_hours, f_rates, direction)
                r[h] = price + acc
            else:
                r[h] = price
        out["r"][(direction, funding)] = r
    return out


def run(configs: dict = CONFIGS, coins: list | None = None, log=print) -> dict:
    coins = coins or sorted(p.stem for p in (DATA_ROOT / "5m").glob("*.parquet"))
    acc: dict = {}
    for tf, (variants, d_list, periods) in configs.items():
        t0 = time.time()
        window_ms = int(DEFAULT_BASELINE_WINDOW_DAYS[tf] * DAY_MS)
        h_max = max(HORIZONS_MS[h] for h in HORIZON_SETS[tf])
        buffers = {f"D{d}h": int(d * HOUR_MS) + h_max for d in d_list}
        needs_funding = any(f for _, f in variants)
        for coin in coins:
            frames = {"5m": load_tf(coin, "5m", HOLDOUT_START)}
            frames[tf] = frames["5m"] if tf == "5m" else load_tf(coin, tf, HOLDOUT_START)
            if needs_funding:
                frames["funding"] = load_funding(coin, HOLDOUT_START)
            for pname in periods:
                cr = coin_returns(coin, tf, variants, PERIODS[pname], frames)
                if cr is None:
                    continue
                for var, r in cr["r"].items():
                    terms = bias_terms(cr["pool_times"], r, cr["draw_ok"],
                                       window_ms=window_ms, band_ms=window_ms,
                                       buffers_ms=buffers, s0_ms=cr["s0"], s1_ms=cr["s1"])
                    for design, by_h in terms.items():
                        for h, v in by_h.items():
                            key = (tf, var[0], var[1], pname, design, h)
                            a = acc.setdefault(key, [0.0, 0, 0.0, 0.0, 0])
                            for i in range(4):
                                a[i] += v[i]
                            a[4] += 1 if v[1] else 0
            del frames
        log(f"  {tf}: {len(coins)} coins in {time.time() - t0:.0f}s")
    rows = []
    for (tf, direction, funding, pname, design, h), (s, n, sr, sb, nc) in sorted(acc.items()):
        rows.append({"tf": tf, "direction": direction, "funding": funding, "period": pname,
                     "design": design, "horizon": h, "n_bars": n, "n_coins": nc,
                     "mean_r": sr / n if n else None, "mean_eb": sb / n if n else None,
                     "bias": s / n if n else None})
    return {"gate_abs": GATE_ABS, "rows": rows}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    print("amendment 10e G1: exact design bias under random entry (TRAIN only)")
    res = run()
    out = OUTPUT_ROOT / "amend10_bias.json"
    out.write_text(json.dumps(res, indent=1), encoding="utf-8")
    bad = []
    for r in res["rows"]:
        flag = ""
        if r["design"].startswith("buffered") and (r["bias"] is None
                                                   or abs(r["bias"]) >= GATE_ABS):
            flag = "  <-- FAILS |bias| < 0.05%"
            bad.append(r)
        print(f"  {r['tf']:>3} {r['direction']:<5} {'fund' if r['funding'] else '    '} "
              f"{r['period']:<5} {r['design']:<15} {r['horizon']:>3}  n={r['n_bars']:>9,}  "
              f"bias {r['bias'] * 100:+.4f}%{flag}")
    print(f"G1: {'PASS' if not bad else 'FAIL'} ({len(bad)} buffered cells at or above 0.05%)")
    print(f"written: {out}")


if __name__ == "__main__":
    main()
