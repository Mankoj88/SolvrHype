"""Aggregate Reservoir 1s day-files into per-coin 5m/1h/4h parquet series.

Standalone backtest tooling — zero imports from bot modules. Input comes from
backtest/download_reservoir.py. All perp coins are kept (universe selection
happens at analysis time to avoid survivorship bias); asset_class is filtered
to 'perp' EXPLICITLY because the data contains an undocumented third value
'outcome' next to perp/spot (FINDINGS.md 6.3).

The 1s source is sparse (seconds without trades are absent), so aggregated
bins are only emitted where data exists: no forward-fill, no phantom candles.
Every UTC day is bin-aligned for 5m/1h/4h, so per-day aggregation is exact.

Usage:
  python backtest/aggregate_candles.py             # incremental: new dates only
  python backtest/aggregate_candles.py --rebuild   # reprocess everything
"""
import argparse
import datetime as dt
import hashlib
import json
import shutil
import sys
import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

TIMEFRAMES = {"5m": "5min", "1h": "1h", "4h": "4h"}
TF_DELTA = {tf: pd.Timedelta(rule) for tf, rule in TIMEFRAMES.items()}
FLOAT_COLS = ["open", "high", "low", "close", "volume", "volume_quote"]
OUT_COLS = ["timestamp"] + FLOAT_COLS + ["trade_count"]
FLUSH_EVERY_DAYS = 30                 # bounds memory; merge-writes per chunk
TARGETS = ["BTC", "SUI", "ENA", "NEAR", "kBONK"]
DATA_CONTRACT = (
    "series are time-indexed with GAPS for thin coins; indicators MUST be "
    "computed over time windows, not row positions; all joins on timestamp UTC")
WINDOWS_RESERVED = ({"CON", "PRN", "AUX", "NUL"}
                    | {f"COM{i}" for i in range(1, 10)}
                    | {f"LPT{i}" for i in range(1, 10)})

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data_local"
RAW_DIR = DATA_DIR / "reservoir"
AGG_DIR = DATA_DIR / "agg"
MANIFEST_PATH = DATA_DIR / "manifest.json"
VALIDATION_PATH = DATA_DIR / "validation.txt"


def load_manifest():
    if MANIFEST_PATH.exists():
        return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return {}


def save_manifest(manifest):
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = MANIFEST_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True),
                   encoding="utf-8")
    tmp.replace(MANIFEST_PATH)


def now_iso():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def coin_filename(coin, coin_map):
    """Deterministic filesystem-safe filename; mapping recorded in manifest.

    Percent-encoding covers pathological coins ('#5100' -> '%235100'); extra
    guards for Windows reserved device names and case-insensitive collisions.
    """
    if coin in coin_map:
        return coin_map[coin]
    stem = quote(coin, safe="")
    if stem.split(".")[0].upper() in WINDOWS_RESERVED:
        stem = "_" + stem
    fname = stem + ".parquet"
    taken = {v.lower() for v in coin_map.values()}
    if fname.lower() in taken:
        fname = f"{stem}.{hashlib.sha1(coin.encode()).hexdigest()[:8]}.parquet"
    coin_map[coin] = fname
    return fname


def read_day_perp(path):
    """Read one raw day-file: perp rows only, decimals cast to float64."""
    t = pq.read_table(path, columns=["coin", "asset_class", "timestamp",
                                     *FLOAT_COLS, "trade_count"])
    t = t.filter(pc.equal(t.column("asset_class"), "perp"))
    cols = {"coin": t.column("coin"), "timestamp": t.column("timestamp"),
            "trade_count": pc.cast(t.column("trade_count"), pa.int64())}
    for c in FLOAT_COLS:
        cols[c] = pc.cast(t.column(c), pa.float64())
    df = pa.table(cols).to_pandas()
    if len(df) and df["timestamp"].dt.tz is None:      # docs say UTC; enforce
        df["timestamp"] = df["timestamp"].dt.tz_localize("UTC")
    return df


def aggregate_day(df):
    """{tf: frame[coin, timestamp(bin open UTC), o,h,l,c,v,vq,tc]}.

    groupby over floored timestamps only ever sees bins that contain rows, so
    empty bins are structurally impossible here (no dropna needed).
    """
    df = df.sort_values("timestamp", kind="stable")    # first/last need order
    out = {}
    for tf, rule in TIMEFRAMES.items():
        bins = df["timestamp"].dt.floor(rule)
        g = df.groupby(["coin", bins], sort=False, observed=True).agg(
            open=("open", "first"), high=("high", "max"),
            low=("low", "min"), close=("close", "last"),
            volume=("volume", "sum"), volume_quote=("volume_quote", "sum"),
            trade_count=("trade_count", "sum"))
        out[tf] = g.reset_index()
    return out


def flush(acc, coin_map):
    """Merge accumulated per-coin frames into on-disk series (dedup keep last)."""
    for (tf, coin), frames in acc.items():
        path = AGG_DIR / tf / coin_filename(coin, coin_map)
        if path.exists():
            frames = [pd.read_parquet(path)] + frames
        merged = (pd.concat(frames, ignore_index=True)
                  .drop_duplicates(subset="timestamp", keep="last")
                  .sort_values("timestamp")
                  .reset_index(drop=True))[OUT_COLS]
        path.parent.mkdir(parents=True, exist_ok=True)
        merged.to_parquet(path, index=False)


def run_aggregation(rebuild):
    manifest = load_manifest()
    agg = manifest.setdefault("aggregation", {})
    agg["data_contract"] = DATA_CONTRACT
    coin_map = agg.setdefault("coin_filename_map", {})
    dates_done = agg.setdefault("dates_done", {})

    if rebuild:
        print("--rebuild: clearing aggregates and reprocessing all raw dates")
        for tf in TIMEFRAMES:
            shutil.rmtree(AGG_DIR / tf, ignore_errors=True)
        dates_done.clear()
        coin_map.clear()

    raw_dates = sorted(
        p.name.split("date=")[1] for p in RAW_DIR.glob("date=*")
        if (p / "candles.parquet").exists())
    todo = [d for d in raw_dates if d not in dates_done]
    print(f"raw day-files: {len(raw_dates)}"
          + (f" ({raw_dates[0]} .. {raw_dates[-1]})" if raw_dates else "")
          + f"; to aggregate: {len(todo)}")

    t0 = time.time()
    for c0 in range(0, len(todo), FLUSH_EVERY_DAYS):
        chunk = todo[c0:c0 + FLUSH_EVERY_DAYS]
        acc = defaultdict(list)
        chunk_rows = {}
        for date in chunk:
            df = read_day_perp(RAW_DIR / f"date={date}" / "candles.parquet")
            chunk_rows[date] = len(df)
            if not len(df):
                continue
            for tf, day_agg in aggregate_day(df).items():
                for coin, sub in day_agg.groupby("coin", sort=False):
                    acc[(tf, coin)].append(sub.drop(columns="coin"))
        flush(acc, coin_map)
        for date in chunk:
            dates_done[date] = {"rows_perp": chunk_rows[date],
                                "aggregated_at": now_iso()}
        save_manifest(manifest)
        done = c0 + len(chunk)
        print(f"  [{done}/{len(todo)}] through {chunk[-1]}  "
              f"({time.time() - t0:.1f} s elapsed)")
    if not todo:
        print("  nothing new to aggregate")
    save_manifest(manifest)
    return manifest, raw_dates


# ------------------------------------------------------------------ validation
def validate(manifest, raw_dates):
    lines = []

    def L(msg=""):
        print(msg)
        lines.append(str(msg))

    coin_map = manifest.get("aggregation", {}).get("coin_filename_map", {})
    fname_to_coin = {v: k for k, v in coin_map.items()}
    L("=" * 72)
    L(f"VALIDATION REPORT  generated {now_iso()}")
    L("=" * 72)

    # raw coverage + missing dates
    if raw_dates:
        span = list(pd.date_range(raw_dates[0], raw_dates[-1], freq="D")
                    .strftime("%Y-%m-%d"))
        gaps = sorted(set(span) - set(raw_dates))
        L(f"raw day-files: {len(raw_dates)}  span {raw_dates[0]} .. "
          f"{raw_dates[-1]}")
        L(f"dates missing from raws within span: {gaps if gaps else 'none'}")
    else:
        L("raw day-files: none")
    s3_missing = sorted(
        d for d, e in manifest.get("reservoir", {}).get("dates", {}).items()
        if e.get("status") == "missing_on_s3")
    L(f"dates recorded missing_on_s3 by downloader: "
      f"{s3_missing if s3_missing else 'none'}")

    total_viol = total_dups = total_nonmono = 0
    target_stats = {}
    L("\nper timeframe:")
    for tf in TIMEFRAMES:
        files = sorted((AGG_DIR / tf).glob("*.parquet")) \
            if (AGG_DIR / tf).exists() else []
        rows = 0
        ts_lo = ts_hi = None
        for f in files:
            df = pd.read_parquet(f)
            rows += len(df)
            ts = df["timestamp"]
            lo, hi = ts.iloc[0], ts.iloc[-1]
            ts_lo = lo if ts_lo is None else min(ts_lo, lo)
            ts_hi = hi if ts_hi is None else max(ts_hi, hi)
            dups = int(ts.duplicated().sum())
            mono = bool(ts.is_monotonic_increasing)
            viol = int(((df["high"] < df["low"])
                        | (df["high"] < df[["open", "close"]].max(axis=1))
                        | (df["low"] > df[["open", "close"]].min(axis=1))
                        ).sum())
            total_dups += dups
            total_viol += viol
            total_nonmono += (0 if mono else 1)
            if dups or viol or not mono:
                L(f"  !! {tf}/{f.name}: viol={viol} dups={dups} "
                  f"monotonic={mono}")
            coin = fname_to_coin.get(f.name)
            if coin in TARGETS:
                theo = int((hi - lo) / TF_DELTA[tf]) + 1 if len(df) else 0
                target_stats[(coin, tf)] = (len(df), theo, lo, hi)
        L(f"  {tf:>3}: coins={len(files)}  rows={rows:,}  "
          + (f"range {ts_lo} .. {ts_hi}" if rows else "range n/a"))

    L("\ntarget coins (% = share of theoretical bins in coin's own span):")
    for coin in TARGETS:
        for tf in TIMEFRAMES:
            if (coin, tf) in target_stats:
                n, theo, lo, hi = target_stats[(coin, tf)]
                L(f"  {coin:<6} {tf:>3}: {n:>7,} rows  "
                  f"{n / theo * 100 if theo else 0:5.1f}%  "
                  f"first={lo}  last={hi}")
            else:
                L(f"  {coin:<6} {tf:>3}: MISSING")

    L("\nsanity (across ALL coins and timeframes):")
    L(f"  OHLC violations:            {total_viol}")
    L(f"  duplicate timestamps:       {total_dups}")
    L(f"  non-monotonic series files: {total_nonmono}")
    ok = total_viol == 0 and total_dups == 0 and total_nonmono == 0
    L(f"  => {'PASS' if ok else 'FAIL'}")

    VALIDATION_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nsaved: {VALIDATION_PATH}")
    return ok


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rebuild", action="store_true",
                    help="discard aggregates + reprocess every raw day-file")
    args = ap.parse_args()
    manifest, raw_dates = run_aggregation(args.rebuild)
    ok = validate(manifest, raw_dates)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
