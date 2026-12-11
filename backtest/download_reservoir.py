"""Incremental downloader for Hydromancer Reservoir 1s candle day-files.

Standalone backtest tooling — zero imports from bot modules. Source empirically
verified in analysis/reservoir_probe/FINDINGS.md section 6: requester-pays S3,
one ~18 MiB parquet per day covering all Hyperliquid markets, earliest
partition 2025-07-31, uploads lag ~2 days behind today.

Usage:
  python backtest/download_reservoir.py                      # full default range
  python backtest/download_reservoir.py --start 2026-01-01 --end 2026-06-30

Incremental and resumable: a date is skipped when the local file exists and its
size matches the S3 object size; interrupt and re-run at any time.
"""
import argparse
import datetime as dt
import json
import sys
import time
from collections import Counter
from pathlib import Path

import boto3
from botocore.config import Config

BUCKET = "hydromancer-reservoir"
REGION = "ap-northeast-1"
PREFIX_1S = "by_dex/hyperliquid/candles/1s/"
RP = {"RequestPayer": "requester"}
EGRESS_PER_GB = 0.114
RUN_CAP_BYTES = 10 * 1024**3          # hard cap per invocation
PROGRESS_EVERY = 20
SLEEP_BETWEEN_DOWNLOADS = 0.1
DEFAULT_START = "2025-07-31"          # earliest partition on S3 (FINDINGS 6.1)
UPDATE_LAG_DAYS = 2
LAST_TRAIN_DAY = "2026-03-31"         # holdout (>= 2026-04-01) is sealed: never re-download it

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data_local"
RAW_DIR = DATA_DIR / "reservoir"
MANIFEST_PATH = DATA_DIR / "manifest.json"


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


def list_available(s3):
    """One LIST sweep -> {date: {key, size}}.

    The object size S3 returns in LIST is the same value as HeadObject
    content-length, so this replaces one HEAD per date with a single request.
    """
    out = {}
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=BUCKET, Prefix=PREFIX_1S, **RP):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if not key.endswith(".parquet") or "date=" not in key:
                continue
            date = key.split("date=")[1].split("/")[0]
            out[date] = {"key": key, "size": obj["Size"]}
    return out


def daterange(start, end):
    d = dt.date.fromisoformat(start)
    stop = dt.date.fromisoformat(end)
    while d <= stop:
        yield d.isoformat()
        d += dt.timedelta(days=1)


def download(s3, key, expected_size, dest):
    """Stream to a .part file, promote only on exact size match."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    body = s3.get_object(Bucket=BUCKET, Key=key, **RP)["Body"]
    n = 0
    with part.open("wb") as f:
        for chunk in iter(lambda: body.read(8 * 1024**2), b""):
            f.write(chunk)
            n += len(chunk)
    if n != expected_size:
        part.unlink(missing_ok=True)
        return n
    part.replace(dest)
    return n


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", default=DEFAULT_START, help="YYYY-MM-DD "
                    f"(default {DEFAULT_START}, earliest partition)")
    ap.add_argument("--end", default=None, help="YYYY-MM-DD (default: latest "
                    f"on S3, capped at today-{UPDATE_LAG_DAYS} — uploads lag)")
    args = ap.parse_args()

    s3 = boto3.client("s3", region_name=REGION, config=Config(
        retries={"max_attempts": 4, "mode": "standard"}))
    print(f"listing s3://{BUCKET}/{PREFIX_1S} ...")
    available = list_available(s3)
    if not available:
        sys.exit("ABORT: LIST returned no day-files (bad credentials/region?)")
    print(f"S3 partitions: {len(available)} "
          f"({min(available)} .. {max(available)})")

    today = dt.datetime.now(dt.timezone.utc).date()
    default_end = min(dt.date.fromisoformat(max(available)),
                      today - dt.timedelta(days=UPDATE_LAG_DAYS)).isoformat()
    end = min(args.end or default_end, LAST_TRAIN_DAY)
    if args.end and args.end > LAST_TRAIN_DAY:
        print(f"--end {args.end} capped at {LAST_TRAIN_DAY}: holdout days are sealed "
              "(data_local/holdout_sealed/) and never downloaded again")
    try:
        dates = list(daterange(args.start, end))
    except ValueError as e:
        sys.exit(f"ABORT: bad date argument: {e}")
    if not dates:
        sys.exit(f"ABORT: start {args.start} > end {end}")
    print(f"requested range: {args.start} .. {end}  ({len(dates)} days)")

    manifest = load_manifest()
    res = manifest.setdefault("reservoir", {})
    dates_m = res.setdefault("dates", {})
    res.setdefault("cumulative_bytes", 0)

    run_bytes = 0
    counts = Counter()
    t0 = time.time()

    def progress(i, date):
        print(f"  [{i}/{len(dates)}] {date}  "
              f"dl={counts['downloaded']} redl={counts['redownloaded']} "
              f"skip={counts['skipped']} missing={counts['missing_on_s3']}  "
              f"run={run_bytes / 1024**2:.1f} MiB")

    for i, date in enumerate(dates, 1):
        prev = dates_m.get(date, {})
        if date not in available:
            counts["missing_on_s3"] += 1
            dates_m[date] = {"size": None,
                             "downloaded_at": prev.get("downloaded_at"),
                             "status": "missing_on_s3"}
        else:
            key = available[date]["key"]
            size = available[date]["size"]
            dest = RAW_DIR / f"date={date}" / "candles.parquet"
            if dest.exists() and dest.stat().st_size == size:
                counts["skipped"] += 1
                status = prev.get("status")
                dates_m[date] = {
                    "size": size,
                    "downloaded_at": prev.get("downloaded_at"),
                    "status": status if status == "size_mismatch_redownloaded"
                              else "ok"}
            else:
                if run_bytes + size > RUN_CAP_BYTES:
                    save_manifest(manifest)
                    sys.exit(
                        f"ABORT: downloading {date} ({size:,} B) would exceed "
                        f"the {RUN_CAP_BYTES / 1024**3:.0f} GiB per-invocation "
                        f"hard cap (run total {run_bytes:,} B). Progress is "
                        f"saved — re-run to continue from here.")
                mismatch = dest.exists()
                n = download(s3, key, size, dest)
                run_bytes += n
                res["cumulative_bytes"] += n
                if n != size:
                    save_manifest(manifest)
                    sys.exit(f"ABORT: {date}: transferred {n:,} B != expected "
                             f"{size:,} B (file not kept); re-run to retry")
                counts["redownloaded" if mismatch else "downloaded"] += 1
                dates_m[date] = {
                    "size": size, "downloaded_at": now_iso(),
                    "status": ("size_mismatch_redownloaded" if mismatch
                               else "ok")}
                time.sleep(SLEEP_BETWEEN_DOWNLOADS)
        if i % PROGRESS_EVERY == 0 or i == len(dates):
            progress(i, date)
            save_manifest(manifest)

    res["estimated_cost_usd"] = round(
        res["cumulative_bytes"] / 1024**3 * EGRESS_PER_GB, 4)
    res["last_run"] = {
        "at": now_iso(), "start": args.start, "end": end,
        "bytes": run_bytes, "counts": dict(counts),
        "seconds": round(time.time() - t0, 1)}
    save_manifest(manifest)

    print(f"\ndone in {time.time() - t0:.1f} s: "
          f"{counts['downloaded']} downloaded, "
          f"{counts['redownloaded']} redownloaded (size mismatch), "
          f"{counts['skipped']} skipped (already present), "
          f"{counts['missing_on_s3']} missing on S3")
    if counts["missing_on_s3"]:
        missing = [d for d in dates if dates_m[d]["status"] == "missing_on_s3"]
        print(f"  missing dates: {missing}")
    print(f"this run: {run_bytes / 1024**2:.1f} MiB transferred")
    print(f"lifetime: {res['cumulative_bytes'] / 1024**3:.3f} GiB "
          f"~= ${res['estimated_cost_usd']:.2f} @ ${EGRESS_PER_GB}/GB")
    print(f"manifest: {MANIFEST_PATH}")


if __name__ == "__main__":
    main()
