"""Aggregate raw liquidation fills to per-(coin, 5m bar) notional series.

Standalone backtest tooling — zero imports from bot modules. Input is whatever
backtest/download_liquidations.py has fetched into data_local/liquidations/;
output is data_local/agg/liq_5m/{coin}.parquet with columns:

    timestamp            bin open, UTC
    long_liq_notional    sum of price*size for direction == 'Close Long'
    short_liq_notional   sum of price*size for direction == 'Close Short'
    long_liq_count       number of long-liquidation FILLS in the bin
    short_liq_count      number of short-liquidation FILLS in the bin
    liq_notional         long + short
    liq_count            long + short

*** ABSENT BAR == ZERO LIQUIDATIONS, NEVER NaN ***
This is the single most important semantic in this dataset and the opposite of
the candle rule. A bar missing from these files is a REAL OBSERVATION — that
coin had no liquidations in that 5-minute window — not missing data. Even BTC,
the most-liquidated coin, has liquidations in only ~9% of daily 5m bins
(FINDINGS 7.5). Any join onto the candle grid MUST fill absent bars with 0;
filling with NaN would silently drop those bars from every rolling window and
turn "calm market" into "unknown". Use join_liq_onto() below, which does this
correctly, rather than reindexing by hand.

A liquidation event is emitted as several fills as it walks the book (same
timestamp, same address). Counts here are therefore FILL counts, not event
counts — fine for notional aggregation, which is what downstream uses.

Usage:
  python backtest/aggregate_liquidations.py            # incremental
  python backtest/aggregate_liquidations.py --rebuild  # from scratch
"""
import argparse
import datetime as dt
import hashlib
import json
import shutil
import sys
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

BIN = "5min"
# Empirically the full value set over 2025-07-28..2026-03-31 (3,725,687 fills).
# 'Close *' are liquidation_method='market' (3,667,247); 'Liquidated *' are
# method='backstop' (58,440) — the counts match exactly. Both describe the SIDE
# OF THE LIQUIDATED POSITION, so both are classified the same way. Membership is
# asserted rather than pattern-matched: a value we have never seen must abort
# the build, not be silently bucketed.
LONG_DIRECTIONS = {"Close Long", "Liquidated Cross Long",
                   "Liquidated Isolated Long"}
SHORT_DIRECTIONS = {"Close Short", "Liquidated Cross Short",
                    "Liquidated Isolated Short"}
OUT_COLS = ["timestamp", "long_liq_notional", "short_liq_notional",
            "long_liq_count", "short_liq_count", "liq_notional", "liq_count"]
FLUSH_EVERY_DAYS = 60
LIQ_DATA_CONTRACT = (
    "liq_5m: ABSENT BAR MEANS ZERO LIQUIDATIONS (a real observation), NEVER "
    "NaN — fill 0 on every join onto the candle grid (use "
    "aggregate_liquidations.join_liq_onto); counts are FILL counts, one "
    "liquidation event spans several fills; notional = price*size in quote "
    "(USDC); train-window only, no holdout-period data was downloaded")
WINDOWS_RESERVED = ({"CON", "PRN", "AUX", "NUL"}
                    | {f"COM{i}" for i in range(1, 10)}
                    | {f"LPT{i}" for i in range(1, 10)})

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data_local"
RAW_DIR = DATA_DIR / "liquidations"
AGG_DIR = DATA_DIR / "agg"
LIQ_DIR = AGG_DIR / "liq_5m"
MANIFEST_PATH = DATA_DIR / "manifest.json"
VALIDATION_PATH = DATA_DIR / "validation_liq.txt"


def load_manifest():
    if MANIFEST_PATH.exists():
        return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return {}


def save_manifest(m):
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = MANIFEST_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(m, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(MANIFEST_PATH)


def now_iso():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def coin_filename(coin, coin_map):
    """Same deterministic fs-safe scheme aggregate_candles.py uses, sharing the
    manifest's coin_filename_map so liq_5m and 5m filenames stay in step."""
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


def read_day(path):
    """One raw liquidation day-file -> tidy frame. Perp-only by construction of
    the prefix, but asset_class is asserted rather than assumed."""
    t = pq.read_table(path, columns=["coin", "asset_class", "timestamp",
                                     "price", "size", "direction",
                                     "is_liquidation"])
    if t.num_rows == 0:
        return pd.DataFrame(columns=["coin", "timestamp", "notional", "is_long"])
    classes = set(pc.unique(t.column("asset_class")).to_pylist())
    if classes - {"perp"}:
        raise SystemExit(f"ABORT: {path} has non-perp asset_class {classes}")
    flags = set(pc.unique(t.column("is_liquidation")).to_pylist())
    if flags - {True}:
        raise SystemExit(f"ABORT: {path} has is_liquidation values {flags}; "
                         "the liquidations prefix must be pre-filtered")
    df = pa.table({
        "coin": t.column("coin"),
        "timestamp": t.column("timestamp"),
        "price": pc.cast(t.column("price"), pa.float64()),
        "size": pc.cast(t.column("size"), pa.float64()),
        "direction": t.column("direction"),
    }).to_pandas()
    if len(df) and df["timestamp"].dt.tz is None:
        df["timestamp"] = df["timestamp"].dt.tz_localize("UTC")
    df["notional"] = df["price"] * df["size"]
    unknown = set(df["direction"].unique()) - LONG_DIRECTIONS - SHORT_DIRECTIONS
    if unknown:
        raise SystemExit(
            f"ABORT: {path} has unrecognised direction {unknown}. Classify it "
            "explicitly in LONG_DIRECTIONS/SHORT_DIRECTIONS before rebuilding "
            "— do not guess.")
    df["is_long"] = df["direction"].isin(LONG_DIRECTIONS)
    return df[["coin", "timestamp", "notional", "is_long"]]


def aggregate_day(df):
    """Per-(coin, 5m bin) sums. groupby over floored timestamps only ever sees
    bins that contain fills, so 'empty bin' is structurally impossible here —
    which is exactly why absent bars must be read as ZERO downstream."""
    if not len(df):
        return pd.DataFrame(columns=["coin"] + OUT_COLS)
    bins = df["timestamp"].dt.floor(BIN)
    g = df.groupby(["coin", bins], sort=False, observed=True).agg(
        long_liq_notional=("notional", lambda s: s[df.loc[s.index, "is_long"]].sum()),
        short_liq_notional=("notional", lambda s: s[~df.loc[s.index, "is_long"]].sum()),
        long_liq_count=("is_long", "sum"),
        liq_count=("is_long", "size"),
    ).reset_index()
    g = g.rename(columns={g.columns[1]: "timestamp"})
    g["short_liq_count"] = g["liq_count"] - g["long_liq_count"]
    g["liq_notional"] = g["long_liq_notional"] + g["short_liq_notional"]
    return g[["coin"] + OUT_COLS]


def flush(acc, coin_map):
    for coin, frames in acc.items():
        path = LIQ_DIR / coin_filename(coin, coin_map)
        if path.exists():
            frames = [pd.read_parquet(path)] + frames
        df = pd.concat(frames, ignore_index=True)
        df = (df.sort_values("timestamp", kind="stable")
                .drop_duplicates("timestamp", keep="last")
                .reset_index(drop=True))
        path.parent.mkdir(parents=True, exist_ok=True)
        df[OUT_COLS].to_parquet(path, index=False)
    acc.clear()


def join_liq_onto(index, liq_df, cols=None):
    """Align a liq_5m frame onto a 5m candle index, FILLING ABSENT BARS WITH 0.

    `index` is a tz-aware DatetimeIndex of 5m bar OPEN times; `liq_df` is a
    liq_5m frame (or None when the coin has no liquidation file at all, which
    means it was never liquidated -> all zeros). Returns a frame on `index`.

    This helper exists so the zero-fill rule is applied in exactly one place.
    Do not reindex these series by hand.
    """
    cols = cols or ["long_liq_notional", "short_liq_notional",
                    "long_liq_count", "short_liq_count",
                    "liq_notional", "liq_count"]
    if liq_df is None or not len(liq_df):
        return pd.DataFrame(0.0, index=index, columns=cols)
    s = liq_df.set_index("timestamp")
    out = s.reindex(index)[cols]
    return out.fillna(0.0)          # absent bar == zero liquidations, not NaN


def validate(manifest, dates_done):
    lines = []
    coin_map = manifest.get("liq_aggregation", {}).get("coin_filename_map", {})
    files = sorted(LIQ_DIR.glob("*.parquet")) if LIQ_DIR.exists() else []
    lines.append(f"liquidation aggregation validation — {now_iso()}")
    lines.append(f"raw days aggregated: {len(dates_done)} "
                 f"({min(dates_done) if dates_done else '?'} .. "
                 f"{max(dates_done) if dates_done else '?'})")
    lines.append(f"coins with liq files: {len(files)}")

    total_rows = 0
    total_notional = 0.0
    neg = 0
    monthly = defaultdict(float)
    monthly_rows = defaultdict(int)
    biggest = []
    for p in files:
        df = pd.read_parquet(p)
        coin = next((c for c, f in coin_map.items() if f == p.name), p.stem)
        total_rows += len(df)
        total_notional += float(df["liq_notional"].sum())
        neg += int((df[["long_liq_notional", "short_liq_notional",
                        "liq_notional"]] < 0).to_numpy().sum())
        m = df["timestamp"].dt.strftime("%Y-%m")
        for k, v in df.groupby(m)["liq_notional"].sum().items():
            monthly[k] += float(v)
        for k, v in df.groupby(m).size().items():
            monthly_rows[k] += int(v)
        top = df.nlargest(3, "liq_notional")
        for _, r in top.iterrows():
            biggest.append((float(r["liq_notional"]), coin,
                            str(r["timestamp"]), float(r["long_liq_notional"]),
                            float(r["short_liq_notional"]), int(r["liq_count"])))

    lines.append(f"total (coin, 5m) bins: {total_rows:,}")
    lines.append(f"total liquidation notional: ${total_notional:,.0f}")
    lines.append(f"NEGATIVE notional values: {neg}   "
                 f"{'OK' if neg == 0 else '*** FAIL ***'}")
    lines.append("")
    lines.append("per-month totals:")
    lines.append(f"  {'month':<9}{'bins':>10}{'notional':>22}")
    for k in sorted(monthly):
        lines.append(f"  {k:<9}{monthly_rows[k]:>10,}{monthly[k]:>22,.0f}")
    lines.append("")
    lines.append("top-10 largest single-bar cascades (eyeball sanity):")
    lines.append(f"  {'coin':<10}{'bin (UTC)':<28}{'total':>16}{'long':>16}"
                 f"{'short':>16}{'fills':>7}")
    for n, coin, ts, lo, sh, cnt in sorted(biggest, reverse=True)[:10]:
        lines.append(f"  {coin:<10}{ts:<28}{n:>16,.0f}{lo:>16,.0f}"
                     f"{sh:>16,.0f}{cnt:>7}")
    txt = "\n".join(lines)
    VALIDATION_PATH.write_text(txt + "\n", encoding="utf-8")
    print(txt)
    return neg == 0


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rebuild", action="store_true",
                    help="delete existing liq_5m output and rebuild from raws")
    args = ap.parse_args()

    if not RAW_DIR.exists():
        sys.exit(f"ABORT: no raw liquidations at {RAW_DIR} — run "
                 "backtest/download_liquidations.py first")

    manifest = load_manifest()
    agg = manifest.setdefault("liq_aggregation", {})
    agg["data_contract"] = LIQ_DATA_CONTRACT
    coin_map = manifest.setdefault("coin_filename_map", {})
    agg["coin_filename_map"] = coin_map
    done = set(agg.get("dates_done", []))

    if args.rebuild:
        shutil.rmtree(LIQ_DIR, ignore_errors=True)
        done = set()

    day_dirs = sorted(RAW_DIR.glob("date=*"))
    todo = [d for d in day_dirs if d.name.split("=")[1] not in done]
    print(f"raw day-dirs: {len(day_dirs)}   to aggregate: {len(todo)}")

    acc = defaultdict(list)
    processed = []
    for i, d in enumerate(todo, 1):
        date = d.name.split("=")[1]
        f = d / "fills.parquet"
        if not f.exists():
            continue
        df = read_day(f)
        day = aggregate_day(df)
        for coin, sub in day.groupby("coin", sort=False):
            acc[coin].append(sub[OUT_COLS])
        processed.append(date)
        if i % FLUSH_EVERY_DAYS == 0 or i == len(todo):
            flush(acc, coin_map)
            done.update(processed)
            agg["dates_done"] = sorted(done)
            save_manifest(manifest)
            print(f"  [{i}/{len(todo)}] {date}  coins so far: "
                  f"{len(list(LIQ_DIR.glob('*.parquet')))}")
    flush(acc, coin_map)
    done.update(processed)
    agg["dates_done"] = sorted(done)
    agg["updated_at"] = now_iso()
    save_manifest(manifest)

    print()
    ok = validate(manifest, sorted(done))
    print(f"\nvalidation: {'PASS' if ok else 'FAIL'}   report: {VALIDATION_PATH}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
