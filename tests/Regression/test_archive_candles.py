"""
Regression — standalone candle archiver (scripts/archive_candles.py).

Proves the weekly archive is (a) day-partitioned on UTC boundaries with
today (incomplete) never written, (b) idempotent — an existing day file is
never rewritten, (c) alarmed — a missing past UTC day inside the 14-day
window triggers the gap WARNING, and (d) resilient — a failing asset is
skipped without aborting the run, with exit code 1 only when >10% of the
universe failed. All fetches are mocked; zero network.
"""
import gzip
import json
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from loguru import logger

from scripts.archive_candles import (
    DAY_MS,
    archive_5m_asset,
    exit_code,
    find_5m_gaps,
    run,
)

pytestmark = pytest.mark.regression

NOW_MS = int(datetime(2026, 7, 20, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
TODAY_START = (NOW_MS // DAY_MS) * DAY_MS
FIVE_MIN_MS = 300_000
NO_SLEEP = lambda s: None  # noqa: E731


def make_candles(coin, interval, start_ms, end_ms, step_ms=FIVE_MIN_MS):
    return [
        {"t": t, "T": t + step_ms, "s": coin, "i": interval,
         "o": "1.0", "h": "1.1", "l": "0.9", "c": "1.05", "v": "100.0", "n": 7}
        for t in range(start_ms, end_ms, step_ms)
    ]


def make_info(assets, bad_assets=()):
    """MagicMock Info: full universe + candle generator; bad assets always raise."""
    meta = {"universe": [{"name": a, "szDecimals": 1} for a in assets]}
    ctxs = [{"markPx": "1.0"} for _ in assets]
    info = MagicMock()
    info.meta_and_asset_ctxs = MagicMock(return_value=[meta, ctxs])

    def _snap(coin, interval, startTime, endTime):
        if coin in bad_assets:
            raise ConnectionError(f"simulated fetch failure for {coin}")
        step = FIVE_MIN_MS if interval == "5m" else 3_600_000
        return make_candles(coin, interval, startTime, endTime, step)

    info.candles_snapshot = MagicMock(side_effect=_snap)
    return info


def read_payload(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def day_dir(archive_dir, days_before_today):
    day = datetime.fromtimestamp(
        (TODAY_START - days_before_today * DAY_MS) / 1000, tz=timezone.utc
    ).strftime("%Y-%m-%d")
    return archive_dir / "5m" / day, day


# ---------------------------------------------------------------------------
# (a) Day partitioning: UTC boundaries, today skipped
# ---------------------------------------------------------------------------

def test_day_partitioning_utc_and_today_never_written(tmp_path):
    archive = tmp_path / "candle_archive"
    fetch = lambda c, i, s, e: make_candles(c, i, s, e)  # noqa: E731

    stats = archive_5m_asset(fetch, "BTC", archive, days=3, now_ms=NOW_MS)

    assert stats == {"days_written": 3, "days_skipped": 0}
    for i in (1, 2, 3):
        d, _ = day_dir(archive, i)
        assert (d / "BTC.json.gz").exists(), f"missing complete day -{i}"
    today, _ = day_dir(archive, 0)
    assert not today.exists(), "today is incomplete and must never be written"

    # Each day file holds exactly that UTC day: 288 rows, first at 00:00,
    # last at 23:55 — boundary candles land in the correct partition.
    d1, _ = day_dir(archive, 1)
    payload = read_payload(d1 / "BTC.json.gz")
    assert payload["coin"] == "BTC"
    assert payload["interval"] == "5m"
    assert payload["fields"] == ["t", "o", "h", "l", "c", "v", "n"]
    ts = [r[0] for r in payload["rows"]]
    assert len(ts) == 288
    assert ts[0] == TODAY_START - DAY_MS
    assert ts[-1] == TODAY_START - FIVE_MIN_MS
    assert ts == sorted(ts)


# ---------------------------------------------------------------------------
# (b) Idempotency: existing day file never rewritten
# ---------------------------------------------------------------------------

def test_existing_day_file_not_rewritten(tmp_path):
    archive = tmp_path / "candle_archive"
    d1, _ = day_dir(archive, 1)
    d1.mkdir(parents=True)
    sentinel = d1 / "BTC.json.gz"
    with gzip.open(sentinel, "wt", encoding="utf-8") as f:
        json.dump({"sentinel": "from-previous-run"}, f)
    before = sentinel.read_bytes()

    fetch = lambda c, i, s, e: make_candles(c, i, s, e)  # noqa: E731
    stats = archive_5m_asset(fetch, "BTC", archive, days=2, now_ms=NOW_MS)

    assert stats == {"days_written": 1, "days_skipped": 1}
    assert sentinel.read_bytes() == before, "existing day file was rewritten"
    d2, _ = day_dir(archive, 2)
    assert (d2 / "BTC.json.gz").exists(), "gap-healing write for the missing day"


# ---------------------------------------------------------------------------
# (c) Gap detection: missing past day inside the covered window warns
# ---------------------------------------------------------------------------

def test_gap_detection_flags_missing_past_day(tmp_path):
    archive = tmp_path / "candle_archive"
    missing_day = None
    for i in (5, 4, 2, 1):  # day -3 deliberately absent
        d, _ = day_dir(archive, i)
        d.mkdir(parents=True)
        (d / "BTC.json.gz").write_bytes(b"x")
    _, missing_day = day_dir(archive, 3)

    assert find_5m_gaps(archive, NOW_MS) == [missing_day]

    # An empty day DIRECTORY (zero files) is a gap too.
    d3, _ = day_dir(archive, 3)
    d3.mkdir(parents=True)
    assert find_5m_gaps(archive, NOW_MS) == [missing_day]


def test_gap_detection_new_archive_is_not_a_gap(tmp_path):
    archive = tmp_path / "candle_archive"
    assert find_5m_gaps(archive, NOW_MS) == []
    (archive / "5m").mkdir(parents=True)
    assert find_5m_gaps(archive, NOW_MS) == []


def test_run_logs_gap_warning(tmp_path):
    archive = tmp_path / "candle_archive"
    for i in (4, 1):  # days -3 and -2 missing after coverage started
        d, _ = day_dir(archive, i)
        d.mkdir(parents=True)
        (d / "BTC.json.gz").write_bytes(b"x")

    warnings = []
    sink_id = logger.add(lambda m: warnings.append(str(m)), level="WARNING")
    try:
        stats = run(make_info(["BTC"]), archive, days_5m=1, skip_1h=True,
                    now_ms=NOW_MS, sleep=NO_SLEEP)
    finally:
        logger.remove(sink_id)

    _, d3 = day_dir(archive, 3)
    _, d2 = day_dir(archive, 2)
    assert stats["gaps"] == [d3, d2]
    assert any("ARCHIVE ROTTING" in w for w in warnings)


# ---------------------------------------------------------------------------
# (d) Failed asset skipped without aborting; >10% failures -> exit code 1
# ---------------------------------------------------------------------------

def test_failed_asset_skipped_run_completes(tmp_path):
    archive = tmp_path / "candle_archive"
    assets = [f"A{i}" for i in range(9)] + ["BAD"]
    stats = run(make_info(assets, bad_assets={"BAD"}), archive, days_5m=2,
                skip_1h=False, now_ms=NOW_MS, sleep=NO_SLEEP)

    assert stats["assets_total"] == 10
    assert stats["assets_failed"] == ["BAD"]
    # Healthy assets fully archived despite the failure: 9 assets x 2 days.
    assert stats["days_written"] == 18
    d1, _ = day_dir(archive, 1)
    assert not (d1 / "BAD.json.gz").exists()
    assert (archive / "1h" / "A0.json.gz").exists()
    assert not (archive / "1h" / "BAD.json.gz").exists()
    # 1 of 10 failed (10%, not >10%) -> success.
    assert exit_code(stats) == 0


def test_over_ten_percent_failures_exits_nonzero(tmp_path):
    archive = tmp_path / "candle_archive"
    assets = [f"A{i}" for i in range(8)] + ["BAD1", "BAD2"]
    stats = run(make_info(assets, bad_assets={"BAD1", "BAD2"}), archive,
                days_5m=1, skip_1h=True, now_ms=NOW_MS, sleep=NO_SLEEP)

    assert stats["assets_failed"] == ["BAD1", "BAD2"]
    assert exit_code(stats) == 1


def test_empty_universe_exits_nonzero():
    assert exit_code({"assets_total": 0, "assets_failed": []}) == 1


# ---------------------------------------------------------------------------
# Bonus: 1h refresh is a true overwrite (self-healing)
# ---------------------------------------------------------------------------

def test_1h_refresh_overwrites(tmp_path):
    archive = tmp_path / "candle_archive"
    stale = archive / "1h" / "BTC.json.gz"
    stale.parent.mkdir(parents=True)
    with gzip.open(stale, "wt", encoding="utf-8") as f:
        json.dump({"sentinel": "stale"}, f)

    run(make_info(["BTC"]), archive, days_5m=1, skip_1h=False,
        now_ms=NOW_MS, sleep=NO_SLEEP)

    payload = read_payload(stale)
    assert "sentinel" not in payload
    assert payload["interval"] == "1h"
    assert len(payload["rows"]) == 5000
