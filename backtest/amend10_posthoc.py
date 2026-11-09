"""Amendment 10 — POST-HOC DIAGNOSTIC of the G1 failure. NOT REGISTERED; adopts nothing.

Written 2026-11-09 after the amendment-10 gate had FAILED (backtest/output/amend10_gate.txt),
to explain why the buffered design's exact random-entry bias is far from zero
while the legacy design's is not. Two candidate mechanisms, named before this ran:

  EDGE WEIGHTING. Mirror truncation shrinks both bands of an event near a period
  edge (or a listing). Such an event's few draws all sit right at the edge and
  carry large per-draw weight, so the baseline over-weights the first and last
  days of every period. The events themselves can never sit within B of an edge.
  If the returns of those edge days differ from the middle, the design is biased.
  CURVATURE. Buffered draws sit B to B+L from the event (3 to 10 days for D = 0,
  up to 42 days for experiment 7), against 0 to 7 for legacy. A drift that is not
  linear over that scale does not cancel, however symmetric the bands are.

Measured exactly, as G1 is (every eligible bar, full band means). For each
configuration: the buffered bias over all eligible events, and over the subset
whose bands are NOT truncated (L' = L). Beside it, legacy over that same subset.
A bias that vanishes on the untruncated subset points to edge weighting; one that
persists points to curvature.
Output: backtest/output/amend10_posthoc.txt
"""
from __future__ import annotations

import sys

import numpy as np

from backtest.baseline_bias import PERIODS, coin_returns
from backtest.event_study import (DATA_ROOT, DEFAULT_BASELINE_WINDOW_DAYS, HOLDOUT_START,
                                  HORIZON_SETS, HORIZONS_MS, OUTPUT_ROOT, buffered_bands,
                                  load_funding, load_tf)

OUT = OUTPUT_ROOT / "amend10_posthoc.txt"
H_MS, DAY_MS = 3_600_000, 86_400_000
CASES = {"1h": ([("long", True)], [0, 72]), "4h": ([("long", False)], [0, 200, 768])}
_lines: list[str] = []


def P(s=""):
    print(s, flush=True)
    _lines.append(s)


def _means(t, r, lo, hi):
    ok = ~np.isnan(r)
    cs = np.concatenate([[0.0], np.cumsum(np.where(ok, r, 0.0))])
    cn = np.concatenate([[0], np.cumsum(ok)])
    n = cn[hi] - cn[lo]
    with np.errstate(invalid="ignore", divide="ignore"):
        return (cs[hi] - cs[lo]) / n, n


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    P("AMENDMENT 10 — POST-HOC DIAGNOSTIC of the G1 failure (NOT registered; adopts nothing).")
    P("bias = mean over eligible bars of [r(t) - E[b(t)]], exact; 'untruncated' = events "
      "whose two bands have full length L.")
    P()
    coins = sorted(p.stem for p in (DATA_ROOT / "5m").glob("*.parquet"))
    for tf, (variants, d_list) in CASES.items():
        L = int(DEFAULT_BASELINE_WINDOW_DAYS[tf] * DAY_MS)
        hs = HORIZON_SETS[tf]
        h_max = max(HORIZONS_MS[h] for h in hs)
        acc = {}
        for coin in coins:
            frames = {"5m": load_tf(coin, "5m", HOLDOUT_START)}
            frames[tf] = load_tf(coin, tf, HOLDOUT_START)
            if any(f for _, f in variants):
                frames["funding"] = load_funding(coin, HOLDOUT_START)
            for pname in ("full", "half1", "half2"):
                cr = coin_returns(coin, tf, variants, PERIODS[pname], frames)
                if cr is None:
                    continue
                t, r_all = cr["pool_times"], cr["r"][variants[0]]
                tb = t[cr["draw_ok"]]
                lo = np.searchsorted(t, t - L, side="left")
                hi = np.searchsorted(t, t + L, side="right")
                for d in d_list:
                    B = d * H_MS + h_max
                    b_lo, b_hi, a_lo, a_hi, le = buffered_bands(t, tb, B, L, cr["s0"], cr["s1"])
                    has = (b_hi > b_lo) & (a_hi > a_lo)
                    full = has & (le >= L)
                    for h in hs:
                        r = r_all[h]
                        mb, nb = _means(tb, r[cr["draw_ok"]], b_lo, b_hi)
                        ma, na = _means(tb, r[cr["draw_ok"]], a_lo, a_hi)
                        eb_buf = (mb + ma) / 2
                        eb_leg, nl = _means(t, r, lo, hi)
                        base = ~np.isnan(r) & has & (nb > 0) & (na > 0)
                        for sub, m in (("all", base), ("untruncated", base & full),
                                       ("truncated", base & ~full)):
                            a = acc.setdefault((pname, d, h, sub), [0.0, 0.0, 0])
                            a[0] += float((r[m] - eb_buf[m]).sum())
                            ml = m & (nl > 0)
                            a[1] += float((r[ml] - eb_leg[ml]).sum())
                            a[2] += int(m.sum())
            del frames
        P(f"=== {tf} {variants[0][0]}{' +funding' if variants[0][1] else ''} ===")
        for pname in ("full", "half1", "half2"):
            for d in d_list:
                parts = []
                for h in hs:
                    cells = []
                    for sub in ("all", "untruncated", "truncated"):
                        sb, sl, n = acc.get((pname, d, h, sub), [0.0, 0.0, 0])
                        cells.append(f"{sub} n {n:,} buf {sb / n * 100:+.3f}% leg {sl / n * 100:+.3f}%"
                                     if n else f"{sub} n 0")
                    parts.append(f"{h}: " + " | ".join(cells))
                P(f"  {pname:<5} D{d:<4} " + "\n               ".join(parts))
        P()
    OUT.write_text("\n".join(_lines) + "\n", encoding="utf-8")
    print(f"written: {OUT}")


if __name__ == "__main__":
    main()
