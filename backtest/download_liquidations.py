"""Incremental downloader for Hydromancer Reservoir liquidation fill day-files.

Standalone backtest tooling — zero imports from bot modules. Source empirically
verified in analysis/reservoir_probe/FINDINGS.md section 7: requester-pays S3,
one small parquet per day under a DEDICATED liquidations-only prefix (~0.2-3 MiB
/day; the fills/perp/all/ files are ~1250x larger and are NOT needed).

HOLDOUT SEAL — READ BEFORE CHANGING THE DEFAULTS
The pre-registered holdout begins 2026-04-01 (docs/backtest_preregistration.md).
The seal covers AUXILIARY datasets, not just candles: downloading holdout-period
liquidation data would put holdout information on this machine where it can leak
into exploratory work. DEFAULT_END is therefore pinned to 2026-03-31 and the
script REFUSES to go past it unless --i-am-evaluating-the-holdout is passed,
which is the same single-use gate the event-study engine applies.

Usage:
  python backtest/download_liquidations.py                    # train + warmup
  python backtest/download_liquidations.py --start 2025-10-01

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
PREFIX_LIQ = "by_dex/hyperliquid/fills/perp/liquidations/"
RP = {"RequestPayer": "requester"}
EGRESS_PER_GB = 0.114
RUN_CAP_BYTES = 1 * 1024**3           # hard cap per invocation (task spec)
PROGRESS_EVERY = 25
SLEEP_BETWEEN_DOWNLOADS = 0.05

# Earliest liquidation partition on S3 (FINDINGS 7.1). Starts before the train
# window so trailing-window features at 2025-08-01 have warmup.
DEFAULT_START = "2025-07-28"
# Last date OUTSIDE the holdout. See the holdout-seal note above.
HOLDOUT_START = "2026-04-01"
DEFAULT_END = "2026-03-31"

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data_local"
RAW_DIR = DATA_DIR / "liquidations"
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
    """One LIST sweep -> {date: {key, size}} (LIST size == HeadObject size)."""
    out = {}
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=BUCKET, Prefix=PREFIX_LIQ, **RP):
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
    ap.add_argument("--start", default=DEFAULT_START,
                    help=f"YYYY-MM-DD (default {DEFAULT_START})")
    ap.add_argument("--end", default=DEFAULT_END,
                    help=f"YYYY-MM-DD (default {DEFAULT_END}, last pre-holdout day)")
    ap.add_argument("--i-am-evaluating-the-holdout", action="store_true",
                    help="REQUIRED to fetch any date >= 2026-04-01. Doing so "
                         "consumes the single-use holdout; see "
                         "docs/backtest_preregistration.md")
    args = ap.parse_args()

    if args.end >= HOLDOUT_START and not args.i_am_evaluating_the_holdout:
        sys.exit(
            f"ABORT: --end {args.end} reaches into the HOLDOUT (starts "
            f"{HOLDOUT_START}). The holdout seal covers auxiliary datasets too "
            f"— downloading it puts holdout information on this machine. Pass "
            f"--i-am-evaluating-the-holdout only when a final candidate is "
            f"being evaluated.")

    s3 = boto3.client("s3", region_name=REGION, config=Config(
        retries={"max_attempts": 4, "mode": "standard"}))
    print(f"listing s3://{BUCKET}/{PREFIX_LIQ} ...")
    available = list_available(s3)
    if not available:
        sys.exit("ABORT: LIST returned no day-files (bad credentials/region?)")
    print(f"S3 partitions: {len(available)} "
          f"({min(available)} .. {max(available)})")

    try:
        dates = list(daterange(args.start, args.end))
    except ValueError as e:
        sys.exit(f"ABORT: bad date argument: {e}")
    if not dates:
        sys.exit(f"ABORT: start {args.start} > end {args.end}")
    print(f"requested range: {args.start} .. {args.end}  ({len(dates)} days)")

    manifest = load_manifest()
    res = manifest.setdefault("liquidations", {})
    dates_m = res.setdefault("dates", {})
    res.setdefault("cumulative_bytes", 0)
    res["holdout_seal"] = (
        f"Downloads are capped at {DEFAULT_END}; dates >= {HOLDOUT_START} "
        f"require --i-am-evaluating-the-holdout. No holdout-period liquidation "
        f"data has been fetched.")

    run_bytes = 0
    counts = Counter()
    t0 = time.time()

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
            dest = RAW_DIR / f"date={date}" / "fills.parquet"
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
            print(f"  [{i}/{len(dates)}] {date}  "
                  f"dl={counts['downloaded']} skip={counts['skipped']} "
                  f"missing={counts['missing_on_s3']}  "
                  f"run={run_bytes / 1024**2:.1f} MiB")
            save_manifest(manifest)

    res["estimated_cost_usd"] = round(
        res["cumulative_bytes"] / 1024**3 * EGRESS_PER_GB, 4)
    res["last_run"] = {
        "at": now_iso(), "start": args.start, "end": args.end,
        "bytes": run_bytes, "counts": dict(counts),
        "seconds": round(time.time() - t0, 1)}
    save_manifest(manifest)

    print(f"\ndone in {time.time() - t0:.1f} s: "
          f"{counts['downloaded']} downloaded, "
          f"{counts['redownloaded']} redownloaded (size mismatch), "
          f"{counts['skipped']} skipped, "
          f"{counts['missing_on_s3']} missing on S3")
    if counts["missing_on_s3"]:
        missing = [d for d in dates if dates_m[d]["status"] == "missing_on_s3"]
        print(f"  missing dates ({len(missing)}): {missing[:20]}"
              f"{' ...' if len(missing) > 20 else ''}")
    print(f"this run: {run_bytes / 1024**2:.1f} MiB transferred")
    print(f"lifetime: {res['cumulative_bytes'] / 1024**3:.4f} GiB "
          f"~= ${res['estimated_cost_usd']:.4f} @ ${EGRESS_PER_GB}/GB")


if __name__ == "__main__":
    main()
