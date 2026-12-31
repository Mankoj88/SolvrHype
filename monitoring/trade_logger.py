"""
SQLite trade logger untuk audit trail, performance analytics, tax reporting.
"""
import sqlite3
import json
from datetime import datetime, timezone
from contextlib import contextmanager
from loguru import logger
from config import DB_PATH
from monitoring.costs import COST_COLUMNS, row_net_pnl

SCHEMA_VERSION = 5

_V4_TYPES = {"run_mode": "TEXT"}
_V4_TYPES.update({c: ("TEXT" if c.endswith(("_time_utc", "_timing")) else "REAL")
                  for c in COST_COLUMNS})


SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset TEXT NOT NULL,
    asset_class TEXT NOT NULL DEFAULT 'crypto',
    side TEXT NOT NULL,
    entry_price REAL,
    exit_price REAL,
    size_coin REAL NOT NULL,
    size_usd REAL NOT NULL,
    entry_time_utc TEXT,
    exit_time_utc TEXT,
    hold_duration_seconds INTEGER,
    pnl_usd REAL,
    pnl_pct REAL,
    fees_usd REAL DEFAULT 0,
    exit_reason TEXT,
    indicators_snapshot TEXT,
    notes TEXT,
    strategy_type TEXT DEFAULT 'spot',
    leverage INTEGER DEFAULT 1,
    entry_swing_price REAL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_trades_asset ON trades(asset);
CREATE INDEX IF NOT EXISTS idx_trades_entry_time ON trades(entry_time_utc);

CREATE TABLE IF NOT EXISTS daily_snapshots (
    date TEXT PRIMARY KEY,
    capital_usd REAL,
    open_positions_count INTEGER,
    open_positions_value_usd REAL,
    cumulative_usdt_wallet REAL,
    daily_pnl_usd REAL,
    daily_trades_count INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS unresolved_exits (
    record_key TEXT PRIMARY KEY,
    asset TEXT NOT NULL,
    position_id TEXT,
    side TEXT,
    size_coin REAL,
    entry_price REAL,
    entry_time_utc TEXT,
    detected_at_utc TEXT,
    reason TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    notes TEXT
);

CREATE TABLE IF NOT EXISTS withdrawals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    amount_usd REAL NOT NULL,
    tx_hash_hl TEXT,
    tx_hash_swap TEXT,
    tx_hash_send TEXT,
    status TEXT,
    error_message TEXT,
    initiated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    completed_at TEXT
);
"""


@contextmanager
def _conn():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _add_column(conn, sql: str):
    """Run one ALTER TABLE ... ADD COLUMN. Only "duplicate column name" (the
    column is already there) is ignored; every other error propagates."""
    try:
        conn.execute(sql)
    except sqlite3.OperationalError as e:
        if "duplicate column name" not in str(e).lower():
            raise


def _migrations() -> dict:
    """version -> statements that bring a DB at version-1 up to version.
    Built at call time so the v4 column types stay a single source."""
    return {
        1: ["ALTER TABLE trades ADD COLUMN asset_class TEXT DEFAULT 'crypto'"],
        2: ["ALTER TABLE trades ADD COLUMN strategy_type TEXT DEFAULT 'spot'",
            "ALTER TABLE trades ADD COLUMN leverage INTEGER DEFAULT 1",
            "ALTER TABLE trades ADD COLUMN entry_swing_price REAL"],
        3: ["ALTER TABLE trades ADD COLUMN mfe_pct REAL",
            "ALTER TABLE trades ADD COLUMN mae_pct REAL"],
        # v4: run_mode + decision-price / book / fill cost columns (all nullable).
        4: [f"ALTER TABLE trades ADD COLUMN {col} {_V4_TYPES[col]}"
            for col in ("run_mode",) + COST_COLUMNS],
        # v5: one row per exit, enforced by the DB. Legacy rows keep a NULL key
        # (a UNIQUE index allows many NULLs), so an old DB that already holds
        # duplicate rows migrates without losing any; the fill audit reports them.
        5: ["ALTER TABLE trades ADD COLUMN record_key TEXT",
            "ALTER TABLE trades ADD COLUMN exit_price_source TEXT",
            "ALTER TABLE trades ADD COLUMN exit_oids TEXT",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_trades_record_key ON trades(record_key)"],
    }


def init_db():
    """Create tables and migrate to SCHEMA_VERSION in ONE transaction: on any
    error other than "column already exists" nothing is applied, user_version
    is unchanged, and the error propagates so startup stops loudly."""
    conn = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for stmt in (x.strip() for x in SCHEMA.split(";")):
                if stmt:
                    conn.execute(stmt)
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            for v, stmts in sorted(_migrations().items()):
                if version < v:
                    for sql in stmts:
                        if sql.upper().startswith("ALTER TABLE"):
                            _add_column(conn, sql)
                        else:
                            conn.execute(sql)
            if version < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        final_version = conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()
    logger.info(f"Database initialized (schema v{final_version}): {DB_PATH}")


def migrate_schema(db_path: str):
    """Add missing columns to an existing trades table (safe to run on any version)."""
    migrations = [
        "ALTER TABLE trades ADD COLUMN tp1_hit INTEGER DEFAULT 0",
        "ALTER TABLE trades ADD COLUMN tp2_hit INTEGER DEFAULT 0",
        "ALTER TABLE trades ADD COLUMN sl_hit INTEGER DEFAULT 0",
        "ALTER TABLE trades ADD COLUMN close_reason TEXT",
    ]
    conn = sqlite3.connect(db_path)
    try:
        for sql in migrations:
            _add_column(conn, sql)
        conn.commit()
    finally:
        conn.close()


def log_trade(asset, side, size_coin, size_usd, entry_price=None, exit_price=None,
              entry_time_ms=None, exit_time_ms=None, pnl_usd=None, pnl_pct=None,
              fees_usd=0, exit_reason=None, indicators_snapshot=None, notes=None,
              strategy_type="spot", leverage=1, entry_swing_price=None,
              mfe_pct=None, mae_pct=None, run_mode=None, cost=None,
              record_key=None, exit_price_source=None, exit_oids=None):
    """`run_mode`: 'live' | 'dry_run'. `cost`: dict of v4 cost columns
    (see monitoring.costs.COST_COLUMNS); unknown keys are dropped, never
    interpolated into SQL.

    `record_key` identifies one exit. Writing the same key again is a no-op,
    except that a row whose price was not from fills ('response', 'estimate')
    is replaced by a later write whose `exit_price_source` is 'fills'.
    `exit_oids`: exchange order ids of the exit, used to correct it later."""
    entry_time = (datetime.fromtimestamp(entry_time_ms/1000, tz=timezone.utc).isoformat()
                  if entry_time_ms else None)
    exit_time = (datetime.fromtimestamp(exit_time_ms/1000, tz=timezone.utc).isoformat()
                 if exit_time_ms else None)
    duration = (int((exit_time_ms - entry_time_ms) / 1000)
                if (exit_time_ms and entry_time_ms) else None)

    cols = ["asset", "side", "entry_price", "exit_price", "size_coin", "size_usd",
            "entry_time_utc", "exit_time_utc", "hold_duration_seconds",
            "pnl_usd", "pnl_pct", "fees_usd", "exit_reason",
            "indicators_snapshot", "notes",
            "strategy_type", "leverage", "entry_swing_price",
            "mfe_pct", "mae_pct", "run_mode",
            "record_key", "exit_price_source", "exit_oids"]
    vals = [asset, side, entry_price, exit_price, size_coin, size_usd,
            entry_time, exit_time, duration, pnl_usd, pnl_pct, fees_usd, exit_reason,
            json.dumps(indicators_snapshot) if indicators_snapshot else None, notes,
            strategy_type, leverage, entry_swing_price,
            mfe_pct, mae_pct, run_mode,
            record_key, exit_price_source,
            json.dumps(list(exit_oids)) if exit_oids else None]
    for col in COST_COLUMNS:          # fixed whitelist order
        if cost and col in cost:
            cols.append(col)
            vals.append(cost[col])

    update = ", ".join(f"{c} = excluded.{c}" for c in cols if c != "record_key")
    with _conn() as conn:
        conn.execute(
            f"INSERT INTO trades ({', '.join(cols)}) "
            f"VALUES ({', '.join('?' * len(cols))}) "
            f"ON CONFLICT(record_key) DO UPDATE SET {update} "
            f"WHERE COALESCE(trades.exit_price_source, '') <> 'fills' "
            f"AND excluded.exit_price_source = 'fills'",
            vals,
        )


def log_unresolved_exit(record_key, asset, position_id=None, side=None, size_coin=None,
                        entry_price=None, entry_time_ms=None, detected_at_ms=None,
                        reason=None, notes=None):
    """A position left the exchange but no fill explains it: keep it visible
    (never invent an exit price). Idempotent on record_key."""
    def iso(ms):
        return (datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()
                if ms else None)
    with _conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO unresolved_exits (record_key, asset, position_id, side, "
            "size_coin, entry_price, entry_time_utc, detected_at_utc, reason, notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (record_key, asset, position_id, side, size_coin, entry_price,
             iso(entry_time_ms), iso(detected_at_ms), reason, notes))


def resolve_unresolved_exit(record_key, notes=None):
    """Its fill turned up: the exit now has a trades row with the same key."""
    with _conn() as conn:
        conn.execute("UPDATE unresolved_exits SET status = 'resolved', "
                     "notes = COALESCE(?, notes) WHERE record_key = ?", (notes, record_key))


def log_daily_snapshot(capital_usd, open_positions_count, open_positions_value_usd,
                       cumulative_usdt_wallet, daily_pnl_usd, daily_trades_count):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with _conn() as conn:
        conn.execute("""
            INSERT OR REPLACE INTO daily_snapshots
            (date, capital_usd, open_positions_count, open_positions_value_usd,
             cumulative_usdt_wallet, daily_pnl_usd, daily_trades_count)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (today, capital_usd, open_positions_count, open_positions_value_usd,
              cumulative_usdt_wallet, daily_pnl_usd, daily_trades_count))


def log_withdrawal_initiated(amount_usd: float, tx_hash_hl: str = None) -> int:
    with _conn() as conn:
        cursor = conn.execute("""
            INSERT INTO withdrawals (amount_usd, tx_hash_hl, status)
            VALUES (?, ?, 'pending')
        """, (amount_usd, tx_hash_hl))
        return cursor.lastrowid


def log_withdrawal_complete(withdrawal_id: int, tx_hash_swap: str = None, tx_hash_send: str = None):
    with _conn() as conn:
        conn.execute("""
            UPDATE withdrawals
            SET tx_hash_swap = ?, tx_hash_send = ?, status = 'complete', completed_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (tx_hash_swap, tx_hash_send, withdrawal_id))


def log_withdrawal_failed(withdrawal_id: int, error: str):
    with _conn() as conn:
        conn.execute("""
            UPDATE withdrawals
            SET status = 'failed', error_message = ?, completed_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (error, withdrawal_id))


def get_recent_trades(days_back: int = 7, strategy_type: str = None) -> list[dict]:
    cutoff = datetime.now(timezone.utc).timestamp() - days_back * 86400
    cutoff_iso = datetime.fromtimestamp(cutoff, tz=timezone.utc).isoformat()
    with _conn() as conn:
        if strategy_type:
            rows = conn.execute("""
                SELECT * FROM trades
                WHERE entry_time_utc >= ? AND strategy_type = ?
                ORDER BY entry_time_utc DESC
            """, (cutoff_iso, strategy_type)).fetchall()
        else:
            rows = conn.execute("""
                SELECT * FROM trades WHERE entry_time_utc >= ? ORDER BY entry_time_utc DESC
            """, (cutoff_iso,)).fetchall()
        return [dict(r) for r in rows]


def get_daily_stats(date_str: str = None) -> dict:
    if date_str is None:
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    
    with _conn() as conn:
        rows = conn.execute("""
            SELECT * FROM trades WHERE DATE(exit_time_utc) = ? AND exit_time_utc IS NOT NULL
        """, (date_str,)).fetchall()
        
    rows = [dict(r) for r in rows]
    # Per POSITION (asset, entry_time_utc), never per row: a position with
    # partial take-profits has several rows, and counting rows inflated the
    # old win rate.
    positions: dict = {}
    for r in rows:
        key = (r["asset"], r["entry_time_utc"])
        net, source = row_net_pnl(r)
        p = positions.setdefault(key, {"asset": r["asset"],
                                       "entry_time_utc": r["entry_time_utc"],
                                       "net_pnl_usd": 0.0, "logged_rows": 0})
        p["net_pnl_usd"] += net
        p["logged_rows"] += source == "logged"
    plist = sorted(positions.values(), key=lambda p: p["net_pnl_usd"], reverse=True)

    return {
        "date": date_str,
        # Row count / logged gross P&L kept for log_daily_snapshot (unchanged).
        "total_trades": len(rows),
        "pnl_usd": sum(r["pnl_usd"] or 0 for r in rows),
        "positions_count": len(plist),
        "net_pnl_usd": sum(p["net_pnl_usd"] for p in plist),
        "positions_on_logged_pnl": sum(1 for p in plist if p["logged_rows"]),
        "positions": plist,
    }


def get_total_pnl_since(start_date_iso: str) -> float:
    with _conn() as conn:
        row = conn.execute("""
            SELECT COALESCE(SUM(pnl_usd), 0) as total FROM trades WHERE entry_time_utc >= ?
        """, (start_date_iso,)).fetchone()
        return row["total"] or 0