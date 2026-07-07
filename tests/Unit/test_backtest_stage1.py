"""Unit tests — backtest STAGE 1: data loaders + intrabar adverse-first rule."""
import gzip
import json
import sqlite3

import pytest

from backtest.data import (
    find_ctx_gaps, in_gaps, load_candles, load_capital_at,
    load_ctx_snapshots, load_real_positions, parse_iso_ms,
)
from backtest.replay import simulate_bar_exits

pytestmark = [pytest.mark.unit]

BAR = 300_000
T0 = 1_782_432_000_000


# ------------------------------------------------------------------- candles

def _write_candles(data_dir, asset="FAKE", rows=None):
    d = data_dir / "candles_5m"
    d.mkdir(parents=True, exist_ok=True)
    payload = {
        "coin": asset, "interval": "5m",
        "fields": ["t", "o", "h", "l", "c", "v", "n"],
        "rows": rows if rows is not None else [
            [T0, "100.0", "101.0", "99.0", "100.5", "1000.0", 10],
            [T0 + BAR, "100.5", "102.0", "100.0", "101.0", "1100.0", 12],
            # duplicate t (keep last) + out-of-order row:
            [T0 + BAR, "100.5", "102.5", "100.0", "101.5", "1200.0", 12],
            [T0 - BAR, "99.0", "100.0", "98.0", "100.0", "900.0", 9],
        ],
    }
    with gzip.open(d / f"{asset}.json.gz", "wt", encoding="utf-8") as f:
        json.dump(payload, f)


def test_load_candles_parses_sorts_dedupes(tmp_path):
    _write_candles(tmp_path)
    df = load_candles("FAKE", tmp_path)
    assert list(df.index) == [T0 - BAR, T0, T0 + BAR]      # sorted, deduped
    assert df.index.name == "time"
    assert list(df.columns) == ["open", "high", "low", "close", "volume"]
    assert df["close"].dtype == float
    assert df.at[T0 + BAR, "close"] == 101.5               # duplicate: last wins
    assert df.at[T0, "volume"] == 1000.0


# ----------------------------------------------------------------- ctx jsonl

def _write_snapshots(data_dir, ts_list):
    d = data_dir / "ctx_snapshots"
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "day.jsonl", "w", encoding="utf-8") as f:
        for ts in ts_list:
            f.write(json.dumps({
                "ts": ts, "iso": "x", "n_assets": 1,
                "regime": {},
                "assets": {"BTC": {"markPx": 100.0, "prevDayPx": 99.0,
                                   "dayNtlVlm": 1e9, "funding": 1e-5,
                                   "openInterest": 5.0}},
            }) + "\n")
        f.write("not json\n")                              # malformed line skipped


def test_load_ctx_snapshots_and_gap_detection(tmp_path):
    # 5-min cadence, then a 30-min hole, then one more snapshot
    ts = [T0, T0 + 300_000, T0 + 600_000, T0 + 600_000 + 1_800_000]
    _write_snapshots(tmp_path, ts)
    snaps = load_ctx_snapshots(tmp_path)
    assert [s["ts"] for s in snaps] == sorted(ts)
    assert snaps[0]["assets"]["BTC"]["markPx"] == 100.0
    assert "openInterest" not in snaps[0]["assets"]["BTC"]  # slimmed to CTX_FIELDS

    gaps = find_ctx_gaps(snaps)
    assert gaps == [(T0 + 600_000, T0 + 600_000 + 1_800_000)]
    inside = T0 + 600_000 + 900_000
    assert in_gaps(inside, gaps)
    assert not in_gaps(T0 + 300_000, gaps)

    # window edges uncovered by snapshots count as gaps too
    gaps2 = find_ctx_gaps(snaps, start_ms=T0 - 3_600_000, end_ms=ts[-1] + 3_600_000)
    assert (T0 - 3_600_000, T0) in gaps2
    assert (ts[-1], ts[-1] + 3_600_000) in gaps2


# ----------------------------------------------------------------- trades DB

def _make_db(path):
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE trades (
        id INTEGER PRIMARY KEY, asset TEXT, side TEXT,
        entry_price REAL, exit_price REAL, size_coin REAL, size_usd REAL,
        entry_time_utc TEXT, exit_time_utc TEXT,
        pnl_usd REAL, pnl_pct REAL, fees_usd REAL, exit_reason TEXT,
        strategy_type TEXT DEFAULT 'spot')""")
    con.execute("""CREATE TABLE daily_snapshots (
        date TEXT PRIMARY KEY, capital_usd REAL)""")
    rows = [
        # position 1: tp1 partial + tp2 final (same asset+entry_time)
        ("AAA", "long_partial_close", 10.0, 10.175, 5.0, 50.875,
         "2026-07-01T10:00:00+00:00", "2026-07-01T11:00:00+00:00",
         0.875, 1.75, 0.02, "tp1", "spot"),
        ("AAA", "long_close", 10.0, 10.275, 5.0, 51.375,
         "2026-07-01T10:00:00+00:00", "2026-07-01T12:00:00+00:00",
         1.375, 2.75, 0.03, "tp2", "spot"),
        # position 2: straight SL
        ("BBB", "long_close", 20.0, 19.8, 1.0, 19.8,
         "2026-07-01T15:00:00+00:00", "2026-07-01T16:00:00+00:00",
         -0.2, -1.0, 0.02, "sl", "spot"),
        # outside window
        ("CCC", "long_close", 5.0, 4.95, 1.0, 4.95,
         "2026-06-01T00:00:00+00:00", "2026-06-01T06:00:00+00:00",
         -0.05, -1.0, 0.0, "sl", "spot"),
    ]
    con.executemany(
        "INSERT INTO trades (asset, side, entry_price, exit_price, size_coin,"
        " size_usd, entry_time_utc, exit_time_utc, pnl_usd, pnl_pct, fees_usd,"
        " exit_reason, strategy_type) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.execute("INSERT INTO daily_snapshots VALUES ('2026-06-26', 113.91)")
    con.execute("INSERT INTO daily_snapshots VALUES ('2026-07-01', 110.59)")
    con.commit()
    con.close()


def test_load_real_positions_folds_partials(tmp_path):
    db = tmp_path / "t.db"
    _make_db(db)
    start = parse_iso_ms("2026-07-01T00:00:00Z")
    end = parse_iso_ms("2026-07-02T00:00:00Z")
    df = load_real_positions(db, start, end)
    assert len(df) == 2                                    # CCC filtered out
    aaa = df[df["asset"] == "AAA"].iloc[0]
    assert aaa["exit_reason"] == "tp2"
    assert aaa["n_legs"] == 2
    assert aaa["pnl_gross_usd"] == pytest.approx(0.875 + 1.375)
    assert aaa["fees_usd"] == pytest.approx(0.05)
    assert aaa["pnl_net_usd"] == pytest.approx(2.25 - 0.05)
    bbb = df[df["asset"] == "BBB"].iloc[0]
    assert bbb["n_legs"] == 1 and bbb["exit_reason"] == "sl"


def test_load_capital_at(tmp_path):
    db = tmp_path / "t.db"
    _make_db(db)
    assert load_capital_at("2026-06-30", db) == pytest.approx(113.91)
    assert load_capital_at("2026-07-05", db) == pytest.approx(110.59)
    assert load_capital_at("2026-06-01", db) is None


# ------------------------------------------- intrabar adverse-first mechanics

ENTRY = 100.0
SL = 99.0                          # -1%
TP1 = ENTRY * (1 + 1.75 / 100)     # +1.75% (same float expr as replay)
TP2 = ENTRY * (1 + 2.75 / 100)     # +2.75%


def test_bar_touches_both_sl_and_tp1_adverse_first():
    events = simulate_bar_exits(ENTRY, SL, 0, o=100.0, h=102.0, l=98.5, c=99.5)
    assert events == [("sl", SL, 1.0)]


def test_clean_tp1_only():
    events = simulate_bar_exits(ENTRY, SL, 0, o=100.0, h=102.0, l=100.2, c=101.9)
    assert events == [("tp1", TP1, 0.5)]


def test_tp1_then_breakeven_touch_same_bar_is_be_stop():
    # low is between SL and entry: pre-TP1 stop not hit, but after TP1 the
    # stop moves to breakeven and the adverse-first rule closes there.
    events = simulate_bar_exits(ENTRY, SL, 0, o=100.0, h=102.0, l=99.5, c=101.0)
    assert events == [("tp1", TP1, 0.5), ("be_stop", ENTRY, 1.0)]


def test_tp1_then_tp2_same_bar_when_low_safe():
    events = simulate_bar_exits(ENTRY, SL, 0, o=100.5, h=103.0, l=100.2, c=102.8)
    assert events == [("tp1", TP1, 0.5), ("tp2", TP2, 1.0)]


def test_state1_touches_both_breakeven_and_tp2_adverse_first():
    events = simulate_bar_exits(ENTRY, ENTRY, 1, o=101.0, h=103.0, l=99.9, c=102.9)
    assert events == [("be_stop", ENTRY, 1.0)]


def test_state1_clean_tp2():
    events = simulate_bar_exits(ENTRY, ENTRY, 1, o=101.0, h=103.0, l=100.5, c=102.9)
    assert events == [("tp2", TP2, 1.0)]


def test_no_levels_touched_no_events():
    assert simulate_bar_exits(ENTRY, SL, 0, o=100.0, h=100.5, l=99.5, c=100.2) == []
    assert simulate_bar_exits(ENTRY, ENTRY, 1, o=100.5, h=101.0, l=100.2, c=100.8) == []
