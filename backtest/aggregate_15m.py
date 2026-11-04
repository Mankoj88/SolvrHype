"""Derive per-coin 15m bars from the existing 5m aggregates (amendment 8a, Part 1).

agg/5m/{coin}.parquet -> agg/15m/{coin}.parquet, same file names. 5m bins are
grouped by their floored 15m timestamp: open=first, high=max, low=min,
close=last, volume/volume_quote/trade_count=sum. Groupby only sees bins that
contain 5m rows, so empty 15m bins are never emitted (no forward-fill) — the
same gapped, time-indexed data contract as the other timeframes.

HOLDOUT SEAL: only bins opening before 2026-04-01 00:00 UTC are derived
(amendment 3a spirit: no new holdout-period aggregation). The holdout part can
be derived later by this script with --include-holdout, and only when a final
candidate is being evaluated.

Validation (--validate-day, default 2025-10-10): rebuilds that day's 15m bars
directly from the 1s raws and compares them with the 5m-derived bars for every
perp coin. Mismatches are reported, never patched. Also reports, per timeframe
(train window only), coin/row counts, date range, OHLC violations and
duplicate timestamps.

Usage:
  python -m backtest.aggregate_15m                 # derive + validate
  python -m backtest.aggregate_15m --validate-only
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.aggregate_candles import AGG_DIR, OUT_COLS, RAW_DIR, load_manifest, read_day_perp

HOLDOUT_START = pd.Timestamp("2026-04-01", tz="UTC")
OUT_DIR = AGG_DIR / "15m"
REPORT = AGG_DIR.parent / "validation_15m.txt"
AGG_SPEC = dict(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                close=("close", "last"), volume=("volume", "sum"),
                volume_quote=("volume_quote", "sum"),
                trade_count=("trade_count", "sum"))

_lines: list[str] = []


def P(s=""):
    print(s)
    _lines.append(str(s))


def to_15m(df: pd.DataFrame) -> pd.DataFrame:
    """Bars (sorted by timestamp) -> 15m bars; only non-empty bins."""
    df = df.sort_values("timestamp", kind="stable")
    g = df.groupby(df["timestamp"].dt.floor("15min"), sort=True).agg(**AGG_SPEC)
    g.index.name = "timestamp"
    return g.reset_index()[OUT_COLS]


def derive(include_holdout: bool) -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted((AGG_DIR / "5m").glob("*.parquet"))
    n = 0
    for f in files:
        df5 = pd.read_parquet(f)
        if not include_holdout:
            df5 = df5[df5["timestamp"] < HOLDOUT_START]
        out = OUT_DIR / f.name
        if not len(df5):
            out.unlink(missing_ok=True)
            continue
        to_15m(df5).to_parquet(out, index=False)
        n += 1
    return n


def validate_day(day: str) -> bool:
    """1s raws -> 15m directly, vs 5m-derived 15m, for every perp coin."""
    day_ts = pd.Timestamp(day, tz="UTC")
    assert day_ts < HOLDOUT_START, "validation day must be in TRAIN"
    raw = read_day_perp(RAW_DIR / f"date={day}" / "candles.parquet")
    coin_map = load_manifest()["aggregation"]["coin_filename_map"]
    P(f"sample-day validation {day}: 1s raws -> 15m directly vs 5m-derived 15m")
    n_coins = n_bins = 0
    bad_bins = bad_ohlc = bad_tc = bad_vol_exact = 0
    max_rel = 0.0
    problems = []
    for coin, sub in raw.groupby("coin", sort=True):
        direct = to_15m(sub.drop(columns="coin")).set_index("timestamp")
        path = OUT_DIR / coin_map[coin]
        d15 = pd.read_parquet(path).set_index("timestamp")
        derived = d15[(d15.index >= day_ts) & (d15.index < day_ts + pd.Timedelta(days=1))]
        n_coins += 1
        n_bins += len(direct)
        if not direct.index.equals(derived.index):
            bad_bins += 1
            problems.append(f"{coin}: bin sets differ ({len(direct)} direct vs "
                            f"{len(derived)} derived)")
            continue
        o = (direct[["open", "high", "low", "close"]].to_numpy()
             != derived[["open", "high", "low", "close"]].to_numpy()).any(axis=1)
        if o.any():
            bad_ohlc += int(o.sum())
            problems.append(f"{coin}: {int(o.sum())} bins with OHLC mismatch")
        t = direct["trade_count"].to_numpy() != derived["trade_count"].to_numpy()
        if t.any():
            bad_tc += int(t.sum())
            problems.append(f"{coin}: {int(t.sum())} bins with trade_count mismatch")
        for c in ("volume", "volume_quote"):
            a = direct[c].to_numpy()
            b = derived[c].to_numpy()
            ne = a != b
            bad_vol_exact += int(ne.sum())
            if ne.any():
                rel = np.abs(a[ne] - b[ne]) / np.maximum(np.abs(a[ne]), 1e-300)
                max_rel = max(max_rel, float(rel.max()))
    P(f"  coins {n_coins}, 15m bins {n_bins:,}")
    P(f"  coins with differing bin sets: {bad_bins}")
    P(f"  bins with OHLC mismatch:       {bad_ohlc}")
    P(f"  bins with trade_count mismatch:{bad_tc:>2}")
    P(f"  volume/volume_quote values not bit-identical: {bad_vol_exact} "
      f"(max relative diff {max_rel:.3e})")
    for p in problems[:30]:
        P(f"  !! {p}")
    # Float sums in a different grouping order may differ by ~1 ulp; anything
    # beyond 1e-12 relative is a real mismatch.
    ok = bad_bins == 0 and bad_ohlc == 0 and bad_tc == 0 and max_rel < 1e-12
    note = (" (volume differences <= 1e-12 relative: float summation order only)"
            if ok and bad_vol_exact else "")
    P(f"  => {'PASS' if ok else 'FAIL'}{note}")
    return ok


def tf_stats() -> bool:
    P("\nper timeframe (TRAIN window only: bars opening < 2026-04-01; holdout not summarised):")
    ok = True
    for tf in ("5m", "15m", "1h", "4h"):
        files = sorted((AGG_DIR / tf).glob("*.parquet"))
        rows = viol = dups = nonmono = coins = 0
        lo = hi = None
        for f in files:
            df = pd.read_parquet(f)
            df = df[df["timestamp"] < HOLDOUT_START]
            if not len(df):
                continue
            coins += 1
            ts = df["timestamp"]
            rows += len(df)
            lo = ts.iloc[0] if lo is None else min(lo, ts.iloc[0])
            hi = ts.iloc[-1] if hi is None else max(hi, ts.iloc[-1])
            dups += int(ts.duplicated().sum())
            nonmono += 0 if ts.is_monotonic_increasing else 1
            viol += int(((df["high"] < df["low"])
                         | (df["high"] < df[["open", "close"]].max(axis=1))
                         | (df["low"] > df[["open", "close"]].min(axis=1))).sum())
        P(f"  {tf:>3}: coins={coins}  rows={rows:,}  range {lo} .. {hi}  "
          f"OHLC violations={viol}  duplicate timestamps={dups}  non-monotonic files={nonmono}")
        ok &= viol == 0 and dups == 0 and nonmono == 0
    P(f"  => {'PASS' if ok else 'FAIL'}")
    return ok


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--validate-only", action="store_true")
    ap.add_argument("--validate-day", default="2025-10-10")
    ap.add_argument("--include-holdout", action="store_true",
                    help="ALSO derive holdout-period bars — only when a final "
                         "candidate is being evaluated")
    args = ap.parse_args(argv)
    if not args.validate_only:
        n = derive(args.include_holdout)
        P(f"derived 15m bars for {n} coins -> {OUT_DIR}"
          + ("" if args.include_holdout else " (train window only)"))
    ok = validate_day(args.validate_day)
    ok &= tf_stats()
    REPORT.write_text("\n".join(_lines) + "\n", encoding="utf-8")
    print(f"\nsaved: {REPORT}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
