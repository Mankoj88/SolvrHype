"""
Standalone weekly candle archiver for Hyperliquid market data.

Why this exists: HL retains only ~2 weeks of 5m candles — anything not
archived weekly is lost forever, and every archive gap is a permanently
untestable backtest window. The 1h interval returns ~5000 bars (~208 days)
in a single request, so a weekly full refresh maintains deep history for
HTF-trend hypotheses.

Archive layout (under DATA_DIR/candle_archive/ — gitignored via data/):
  5m/YYYY-MM-DD/ASSET.json.gz   day-partitioned (UTC), complete days only,
                                existing files never rewritten — overlapping
                                weekly runs heal gaps without duplicating
  1h/ASSET.json.gz              full ~5000-bar history, overwritten each run
                                unless the new response holds <90% of the
                                existing rows (short-response guard — deep
                                history is unrecoverable past HL retention)

File format matches the Stage-1 archive read by backtest/data.py:
  {"coin","interval","fields":["t","o","h","l","c","v","n"],"rows":[[...]]}

Isolation guarantees: ZERO imports from strategy/ or execution/; own Info
client pinned to MAINNET (never affected by USE_TESTNET); read-only w.r.t.
bot state. Safe to run while the live bot is up.
"""
import argparse
import gzip
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from loguru import logger

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
MAX_1H_BARS = 5_000  # API cap per candleSnapshot request (~208 days of 1h)
FIELDS = ["t", "o", "h", "l", "c", "v", "n"]
RETRIES = 3
FAIL_THRESHOLD = 0.10  # >10% failed assets -> exit 1 so systemd marks failure
MIN_1H_REFRESH_RATIO = 0.90  # new 1h rows must be >=90% of existing — small shrink
                             # (delistings/API variance) ok, truncation blocked


def default_data_dir() -> Path:
    # Paths only — config has no network/secret side effects on import.
    repo_root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(repo_root))
    from config import DATA_DIR
    return DATA_DIR


def day_str(day_start_ms: int) -> str:
    return datetime.fromtimestamp(day_start_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def fetch_universe(info) -> list:
    """All currently listed perp assets (with ctx), delisted excluded."""
    meta, ctxs = info.meta_and_asset_ctxs()
    names = []
    for i, asset in enumerate(meta["universe"]):
        if asset.get("isDelisted"):
            continue
        if i < len(ctxs) and ctxs[i] is not None:
            names.append(asset["name"])
    return names


def fetch_with_retry(fetch, coin, interval, start_ms, end_ms, sleep=time.sleep):
    for attempt in range(RETRIES):
        try:
            return fetch(coin, interval, start_ms, end_ms)
        except Exception:
            if attempt == RETRIES - 1:
                raise
            sleep(2 ** attempt)


def compact_rows(candles) -> list:
    rows = [[int(c["t"]), c["o"], c["h"], c["l"], c["c"], c["v"], int(c["n"])] for c in candles]
    rows.sort(key=lambda r: r[0])
    return rows


def write_payload(path: Path, coin: str, interval: str, rows: list) -> None:
    """Atomic write: a crash mid-write must never leave a truncated .json.gz."""
    payload = {"coin": coin, "interval": interval, "fields": FIELDS, "rows": rows}
    tmp = path.with_name(path.name + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(payload, f, separators=(",", ":"))
    os.replace(tmp, path)


def archive_5m_asset(fetch, coin: str, archive_dir: Path, days: int, now_ms: int) -> dict:
    """Fetch last `days` days of 5m candles in one request and write one file
    per COMPLETE UTC day. Today is always skipped (incomplete); existing day
    files are never rewritten."""
    today_start = (now_ms // DAY_MS) * DAY_MS
    start_ms = today_start - days * DAY_MS
    candles = fetch(coin, "5m", start_ms, now_ms) or []

    by_day = defaultdict(list)
    for c in candles:
        day_start = (int(c["t"]) // DAY_MS) * DAY_MS
        if day_start >= today_start:
            continue
        by_day[day_start].append(c)

    written = skipped = 0
    for day_start, day_candles in sorted(by_day.items()):
        path = archive_dir / "5m" / day_str(day_start) / f"{coin}.json.gz"
        if path.exists():
            skipped += 1
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        write_payload(path, coin, "5m", compact_rows(day_candles))
        written += 1
    return {"days_written": written, "days_skipped": skipped}


def existing_row_count(path: Path) -> int:
    """Row count of an existing archive file; 0 when missing or unreadable so
    a corrupt file never blocks the self-healing overwrite."""
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return len(json.load(f).get("rows", []))
    except Exception:
        return 0


def refresh_1h_asset(fetch, coin: str, archive_dir: Path, now_ms: int) -> dict:
    """Fetch max 1h history (~5000 bars) and OVERWRITE the asset file —
    a full refresh is one request and self-heals any past corruption.
    Guard: a valid but SHORT response (<MIN_1H_REFRESH_RATIO of existing
    rows) is dropped and the existing file kept, otherwise one shallow API
    reply would silently destroy deep history."""
    candles = fetch(coin, "1h", now_ms - MAX_1H_BARS * HOUR_MS, now_ms) or []
    rows = compact_rows(candles)
    path = archive_dir / "1h" / f"{coin}.json.gz"
    existing = existing_row_count(path)
    if len(rows) < existing * MIN_1H_REFRESH_RATIO:
        logger.warning(
            f"{coin}: existing {existing} rows, got {len(rows)} — "
            f"1h refresh skipped (short response)"
        )
        return {"bars": 0, "skipped_short": 1}
    path.parent.mkdir(parents=True, exist_ok=True)
    write_payload(path, coin, "1h", rows)
    return {"bars": len(rows), "skipped_short": 0}


def find_5m_gaps(archive_dir: Path, now_ms: int, lookback_days: int = 14) -> list:
    """Past UTC days in the last `lookback_days` (today excluded) with zero
    archived files, counted only from the earliest day the archive has ever
    covered — a brand-new archive is not a gap, a hole after archiving
    started is. Gapped days older than HL's ~2-week 5m retention are lost
    forever."""
    five_dir = archive_dir / "5m"
    if not five_dir.is_dir():
        return []
    covered = sorted(
        d.name for d in five_dir.iterdir()
        if d.is_dir() and any(d.glob("*.json.gz"))
    )
    if not covered:
        return []
    earliest = covered[0]  # YYYY-MM-DD sorts chronologically
    have = set(covered)
    today_start = (now_ms // DAY_MS) * DAY_MS
    return [
        day for day in (day_str(today_start - i * DAY_MS) for i in range(lookback_days, 0, -1))
        if day >= earliest and day not in have
    ]


def run(info, archive_dir: Path, days_5m: int = 10, skip_1h: bool = False,
        rate_sleep_s: float = 0.15, now_ms: int = None, sleep=time.sleep) -> dict:
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    assets = fetch_universe(info)
    logger.info(f"Universe: {len(assets)} tradable perp assets")

    def fetch(coin, interval, s, e):
        return fetch_with_retry(info.candles_snapshot, coin, interval, s, e, sleep=sleep)

    failed = set()
    days_written = days_skipped = 0
    for coin in assets:
        try:
            stats = archive_5m_asset(fetch, coin, archive_dir, days_5m, now_ms)
            days_written += stats["days_written"]
            days_skipped += stats["days_skipped"]
        except Exception as e:
            logger.warning(f"5m archive failed for {coin}: {e} — asset skipped")
            failed.add(coin)
        sleep(rate_sleep_s)

    bars_1h = skipped_short_1h = 0
    if not skip_1h:
        for coin in assets:
            try:
                res = refresh_1h_asset(fetch, coin, archive_dir, now_ms)
                bars_1h += res["bars"]
                skipped_short_1h += res["skipped_short"]
            except Exception as e:
                logger.warning(f"1h refresh failed for {coin}: {e} — asset skipped")
                failed.add(coin)
            sleep(rate_sleep_s)

    gaps = find_5m_gaps(archive_dir, now_ms)
    if gaps:
        logger.warning(
            f"ARCHIVE ROTTING: {len(gaps)} day(s) with zero 5m files in the last 14 days: "
            f"{gaps} — days older than HL retention are permanently lost"
        )

    total_bytes = sum(f.stat().st_size for f in archive_dir.rglob("*.json.gz")) if archive_dir.is_dir() else 0
    logger.info(
        f"Summary: assets ok={len(assets) - len(failed)}/{len(assets)} failed={sorted(failed)} | "
        f"5m days written={days_written} skipped(existing)={days_skipped} | "
        f"1h bars={bars_1h} 1h_skipped_short={skipped_short_1h} | "
        f"archive size={total_bytes / 1e6:.1f} MB | gaps={gaps}"
    )
    return {
        "assets_total": len(assets),
        "assets_failed": sorted(failed),
        "days_written": days_written,
        "days_skipped": days_skipped,
        "bars_1h": bars_1h,
        "1h_skipped_short": skipped_short_1h,
        "gaps": gaps,
        "archive_bytes": total_bytes,
    }


def exit_code(stats: dict) -> int:
    total, n_failed = stats["assets_total"], len(stats["assets_failed"])
    if total == 0:
        logger.error("Empty universe — nothing archived")
        return 1
    if n_failed > FAIL_THRESHOLD * total:
        logger.error(f"{n_failed}/{total} assets failed (>{FAIL_THRESHOLD:.0%}) — marking run failed")
        return 1
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Archive HL 5m (rolling) + 1h (deep) candles")
    parser.add_argument("--days-5m", type=int, default=10,
                        help="days of 5m history to fetch (complete UTC days archived; default 10)")
    parser.add_argument("--skip-1h", action="store_true", help="skip the 1h deep refresh")
    parser.add_argument("--data-dir", type=Path, default=None,
                        help="override DATA_DIR (archive lands in <data-dir>/candle_archive)")
    args = parser.parse_args(argv)

    data_dir = args.data_dir if args.data_dir is not None else default_data_dir()
    archive_dir = Path(data_dir) / "candle_archive"
    logger.info(f"Archiving to {archive_dir} (mainnet)")

    from hyperliquid.info import Info
    from hyperliquid.utils import constants
    try:
        info = Info(constants.MAINNET_API_URL, skip_ws=True)
        stats = run(info, archive_dir, days_5m=args.days_5m, skip_1h=args.skip_1h)
    except Exception as e:
        logger.error(f"Archival run aborted: {e}")
        return 1
    return exit_code(stats)


if __name__ == "__main__":
    sys.exit(main())
