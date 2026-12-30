"""Amendment 14 data validation (14c QUALITY REPORT) — before any outcome is computed.

Per symbol, inside its registered windows: no timestamp at/after 2026-04-01, no duplicate
timestamps, missing 5m bars (count and the longest gap), OHLC violations, non-positive
prices; and 5m bars aggregated to 1h (hours with all 12 bars) against A12's 1h klines:
worst relative mismatch of open/high/low/close and of volume.
Reads train data only. Writes backtest/results/a14/a14_data_report.txt.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from backtest import a14_data as A

H1 = A.A12 / "binance_1h"
RESULTS = Path(__file__).resolve().parent / "output" / "a14"


def check_symbol(sym: str, wins) -> dict:
    df = pd.read_parquet(A.OUT / f"{sym}.parquet")
    t = df["timestamp"]
    out = {"symbol": sym, "rows": len(df),
           "late": int((t >= A.CUTOFF).sum()),
           "dupes": int(t.duplicated().sum())}
    ms = ((t - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(milliseconds=1)).to_numpy()
    missing, longest = 0, 0
    for s, e in wins:
        exp = np.arange(s, e + 1, A.STEP_MS)
        have = np.isin(exp, ms)
        missing += int((~have).sum())
        if (~have).any():
            runs = np.diff(np.flatnonzero(np.diff(np.r_[0, (~have).astype(int), 0]) != 0))[::2]
            longest = max(longest, int(runs.max()))
    out["missing_5m"] = missing
    out["longest_gap_min"] = longest * 5
    o, h, l, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    out["ohlc_violations"] = int(((h < np.maximum(o, c)) | (l > np.minimum(o, c)) | (h < l)).sum())
    out["nonpositive"] = int(((df[["open", "high", "low", "close"]] <= 0).any(axis=1)).sum())

    hr = df.set_index("timestamp").resample("1h", label="left", closed="left")
    agg = pd.DataFrame({"open": hr["open"].first(), "high": hr["high"].max(), "low": hr["low"].min(),
                        "close": hr["close"].last(), "volume": hr["volume"].sum(),
                        "n": hr["open"].count()})
    agg = agg[agg["n"] == 12]
    ref = pd.read_parquet(H1 / f"{sym}.parquet").set_index("timestamp")
    j = agg.join(ref[["open", "high", "low", "close", "volume"]], rsuffix="_1h", how="inner")
    out["hours_compared"] = len(j)
    out["hours_5m_only"] = int(len(agg) - len(j))
    worst_px, worst_at, worst_col = 0.0, None, None
    for k in ("open", "high", "low", "close"):
        rel = (j[k] - j[f"{k}_1h"]).abs() / j[f"{k}_1h"]
        if len(rel) and rel.max() > worst_px:
            worst_px, worst_at, worst_col = float(rel.max()), str(rel.idxmax()), k
    vol = ((j["volume"] - j["volume_1h"]).abs() / j["volume_1h"].where(j["volume_1h"] > 0)).dropna()
    out["worst_px_rel"] = worst_px
    out["worst_px_at"] = f"{worst_col} {worst_at}" if worst_at else None
    out["px_hours_mismatch_gt_1e-9"] = int(sum(
        ((j[k] - j[f"{k}_1h"]).abs() / j[f"{k}_1h"] > 1e-9).sum() for k in ("open", "high", "low", "close")))
    out["worst_vol_rel"] = float(vol.max()) if len(vol) else 0.0
    return out


def main() -> int:
    uni = pd.read_csv(A.A12 / "universe.csv")
    wins = A.member_windows(uni)
    man = A.load_manifest()
    bad = [s for s in wins if man.get(s, {}).get("status") != "complete"]
    if bad:
        sys.exit(f"incomplete symbols: {bad}")
    res = []
    for i, s in enumerate(sorted(wins), 1):
        res.append(check_symbol(s, wins[s]))
        if i % 10 == 0:
            print(f"  {i}/{len(wins)}", flush=True)
    r = pd.DataFrame(res)
    tot_exp = A.plan(wins)[0]
    L = ["AMENDMENT 14 — 5m DATA QUALITY REPORT (14c), before any outcome",
         f"symbols {len(r)}; rows {int(r.rows.sum()):,} of {tot_exp:,} planned",
         f"timestamps at/after 2026-04-01: {int(r.late.sum())}   duplicates: {int(r.dupes.sum())}",
         f"missing 5m bars inside windows: {int(r.missing_5m.sum()):,} "
         f"({100 * r.missing_5m.sum() / tot_exp:.3f}%); longest gap {int(r.longest_gap_min.max())} min "
         f"({r.loc[r.longest_gap_min.idxmax(), 'symbol']})",
         f"OHLC violations: {int(r.ohlc_violations.sum())}   non-positive prices: {int(r.nonpositive.sum())}",
         f"5m->1h vs A12 1h: {int(r.hours_compared.sum()):,} full hours compared; price cells differing "
         f"> 1e-9: {int(r['px_hours_mismatch_gt_1e-9'].sum())}; worst price mismatch "
         f"{r.worst_px_rel.max():.3e} ({r.loc[r.worst_px_rel.idxmax(), 'symbol']} "
         f"{r.loc[r.worst_px_rel.idxmax(), 'worst_px_at']}); worst volume mismatch {r.worst_vol_rel.max():.3e} "
         f"({r.loc[r.worst_vol_rel.idxmax(), 'symbol']})",
         "", "Symbols with gaps (missing bars > 0):",
         r[r.missing_5m > 0][["symbol", "rows", "missing_5m", "longest_gap_min"]].to_string(index=False)
         if (r.missing_5m > 0).any() else "  none"]
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "a14_data_report.txt").write_text("\n".join(L) + "\n", encoding="utf-8")
    r.to_csv(RESULTS / "a14_data_report.csv", index=False)
    print("\n".join(L))
    ok = r.late.sum() == 0 and r.dupes.sum() == 0
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
