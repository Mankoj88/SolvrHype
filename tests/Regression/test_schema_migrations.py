"""
Audit finding 8 (defect G): schema migrations must ignore ONLY "column already
exists". Any other failure stops startup loudly and leaves user_version
unchanged, with no half-applied columns. Upgrades are tested from every older
schema version, and no row may be lost.
"""
import sqlite3

import pytest

from monitoring import trade_logger as tl
from monitoring.costs import COST_COLUMNS

pytestmark = pytest.mark.regression

V0_COLS = [
    "id INTEGER PRIMARY KEY AUTOINCREMENT", "asset TEXT NOT NULL", "side TEXT NOT NULL",
    "entry_price REAL", "exit_price REAL", "size_coin REAL NOT NULL", "size_usd REAL NOT NULL",
    "entry_time_utc TEXT", "exit_time_utc TEXT", "hold_duration_seconds INTEGER",
    "pnl_usd REAL", "pnl_pct REAL", "fees_usd REAL DEFAULT 0", "exit_reason TEXT",
    "indicators_snapshot TEXT", "notes TEXT", "created_at TEXT DEFAULT CURRENT_TIMESTAMP",
]
ADDED_AT = {
    1: ["asset_class TEXT DEFAULT 'crypto'"],
    2: ["strategy_type TEXT DEFAULT 'spot'", "leverage INTEGER DEFAULT 1",
        "entry_swing_price REAL"],
    3: ["mfe_pct REAL", "mae_pct REAL"],
    4: ["run_mode TEXT"] + [f"{c} REAL" for c in COST_COLUMNS],
}


def _make_db(path, version: int, rows: int = 3):
    """A trades table exactly as schema `version` left it, with some rows."""
    cols = list(V0_COLS)
    for v in range(1, version + 1):
        cols += ADDED_AT[v]
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE trades ({', '.join(cols)})")
    for i in range(rows):
        conn.execute("INSERT INTO trades (asset, side, size_coin, size_usd, pnl_usd) "
                     "VALUES (?, 'long_close', 1.0, 100.0, ?)", (f"C{i}", float(i)))
    conn.execute(f"PRAGMA user_version = {version}")
    conn.commit()
    conn.close()


def _version(path):
    with sqlite3.connect(path) as c:
        return c.execute("PRAGMA user_version").fetchone()[0]


def _cols(path):
    with sqlite3.connect(path) as c:
        return {r[1] for r in c.execute("PRAGMA table_info(trades)")}


@pytest.mark.parametrize("version", [0, 1, 2, 3, 4])
def test_upgrade_from_every_older_version_keeps_rows(monkeypatch, tmp_path, version):
    db = tmp_path / f"v{version}.db"
    _make_db(db, version)
    monkeypatch.setattr(tl, "DB_PATH", db)

    tl.init_db()

    assert _version(db) == tl.SCHEMA_VERSION
    cols = _cols(db)
    for v in range(1, 5):
        for spec in ADDED_AT[v]:
            assert spec.split()[0] in cols
    with sqlite3.connect(db) as c:
        got = c.execute("SELECT asset, pnl_usd FROM trades ORDER BY id").fetchall()
    assert got == [("C0", 0.0), ("C1", 1.0), ("C2", 2.0)]


def test_init_db_is_idempotent(monkeypatch, tmp_path):
    db = tmp_path / "t.db"
    monkeypatch.setattr(tl, "DB_PATH", db)
    tl.init_db()
    tl.init_db()
    assert _version(db) == tl.SCHEMA_VERSION


def test_non_duplicate_migration_error_stops_startup_and_keeps_version(monkeypatch, tmp_path):
    """A v4 column that cannot be added (NOT NULL without a default is a real
    SQLite error, not "duplicate column") must raise, keep user_version at 3,
    and leave no v4 column half-applied."""
    db = tmp_path / "v3.db"
    _make_db(db, 3)
    monkeypatch.setattr(tl, "DB_PATH", db)
    monkeypatch.setitem(tl._V4_TYPES, COST_COLUMNS[-1], "REAL NOT NULL")

    with pytest.raises(sqlite3.OperationalError):
        tl.init_db()

    assert _version(db) == 3
    cols = _cols(db)
    assert "run_mode" not in cols, "migration half-applied: v4 columns left behind"
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 3

