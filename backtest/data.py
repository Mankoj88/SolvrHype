"""Data loaders for the offline backtest harness.

Everything reads from backtest/data_local/ (gitignored, never committed):
  candles_5m/<ASSET>.json.gz  {"coin","interval","fields":["t","o","h","l","c","v","n"],"rows":[[...]]}
  ctx_snapshots/*.jsonl       one JSON object per universe refresh (~every 5min)
  solvira.db                  live trades DB (ground truth)

No network access. All timestamps are UTC epoch milliseconds unless suffixed
_iso/_utc.
"""
from __future__ import annotations

import gzip
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

DATA_DIR = Path(__file__).resolve().parent / "data_local"
BAR_MS = 300_000  # 5m

# Ctx fields the replay's stage-1 pre-filter reads (same keys scan() reads
# from the live universe ctx). Everything else in the snapshot is dropped to
# keep ~3k snapshots x ~175 assets in memory cheap.
CTX_FIELDS = ("markPx", "prevDayPx", "dayNtlVlm", "funding")


def parse_iso_ms(value: str) -> int:
    """ISO-8601 (with or without 'Z'/offset) -> epoch ms (UTC)."""
    s = value.replace("Z", "+00:00")
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def ms_to_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


# ---------------------------------------------------------------------- candles

def list_candle_assets(data_dir: Optional[Path] = None) -> list[str]:
    d = Path(data_dir or DATA_DIR) / "candles_5m"
    return sorted(p.name[: -len(".json.gz")] for p in d.glob("*.json.gz"))


def load_candles(asset: str, data_dir: Optional[Path] = None) -> pd.DataFrame:
    """Load one asset's 5m candles.

    Returns a DataFrame indexed by candle OPEN time (int ms, named 'time')
    with float columns open/high/low/close/volume — the same shape
    SpotStrategy._fetch_5m_candles produces. Sorted, de-duplicated on time.
    """
    path = Path(data_dir or DATA_DIR) / "candles_5m" / f"{asset}.json.gz"
    with gzip.open(path, "rt", encoding="utf-8") as f:
        payload = json.load(f)
    fields = payload["fields"]
    idx = {name: i for i, name in enumerate(fields)}
    rows = payload["rows"]
    df = pd.DataFrame(
        {
            "time": [int(r[idx["t"]]) for r in rows],
            "open": [float(r[idx["o"]]) for r in rows],
            "high": [float(r[idx["h"]]) for r in rows],
            "low": [float(r[idx["l"]]) for r in rows],
            "close": [float(r[idx["c"]]) for r in rows],
            "volume": [float(r[idx["v"]]) for r in rows],
        }
    )
    df = df.drop_duplicates(subset="time", keep="last").sort_values("time")
    return df.set_index("time")


def load_all_candles(
    data_dir: Optional[Path] = None, assets: Optional[list[str]] = None
) -> dict[str, pd.DataFrame]:
    names = assets or list_candle_assets(data_dir)
    return {a: load_candles(a, data_dir) for a in names}


# ------------------------------------------------------------------- ctx jsonl

def load_ctx_snapshots(
    data_dir: Optional[Path] = None,
    start_ms: Optional[int] = None,
    end_ms: Optional[int] = None,
    include_regime: bool = False,
) -> list[dict]:
    """Load ctx snapshots as [{'ts': ms, 'assets': {asset: ctx_dict}}, ...],
    sorted by ts. ctx_dict keeps only CTX_FIELDS (the keys the entry pipeline
    reads). With include_regime=True each snapshot also carries the recorded
    'regime' block (btc_chg_24h_pct, pct_assets_down, ...) for the stage-2
    filter hypotheses. Malformed lines are skipped (the live writer is
    best-effort)."""
    d = Path(data_dir or DATA_DIR) / "ctx_snapshots"
    if not d.is_dir():
        # every live ctx snapshot is dated >= 2026-04-01 (holdout) and was moved
        # to data_local/holdout_sealed/; fail loudly instead of returning [].
        raise FileNotFoundError(
            f"{d} does not exist: ctx snapshots are holdout data, sealed in "
            "backtest/data_local/holdout_sealed/ (docs/backtest_preregistration.md)")
    snapshots: list[dict] = []
    for path in sorted(d.glob("*.jsonl")):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    raw = json.loads(line)
                    ts = int(raw["ts"])
                except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                    continue
                if start_ms is not None and ts < start_ms:
                    continue
                if end_ms is not None and ts > end_ms:
                    continue
                assets = {}
                for name, ctx in (raw.get("assets") or {}).items():
                    assets[name] = {k: ctx.get(k) for k in CTX_FIELDS}
                snap = {"ts": ts, "assets": assets}
                if include_regime:
                    snap["regime"] = raw.get("regime") or {}
                snapshots.append(snap)
    snapshots.sort(key=lambda s: s["ts"])
    return snapshots


def find_ctx_gaps(
    snapshots: list[dict],
    start_ms: Optional[int] = None,
    end_ms: Optional[int] = None,
    max_gap_ms: int = 600_000,
) -> list[tuple[int, int]]:
    """Intervals (gap_start_ms, gap_end_ms) where >max_gap_ms passed between
    consecutive snapshots — periods where the bot demonstrably wasn't
    refreshing its universe (down or degraded), to be EXCLUDED from entry
    validation. If start_ms/end_ms are given, leading/trailing uncovered
    stretches count as gaps too."""
    ts = [s["ts"] for s in snapshots]
    gaps: list[tuple[int, int]] = []
    if not ts:
        if start_ms is not None and end_ms is not None:
            return [(start_ms, end_ms)]
        return []
    if start_ms is not None and ts[0] - start_ms > max_gap_ms:
        gaps.append((start_ms, ts[0]))
    for a, b in zip(ts, ts[1:]):
        if b - a > max_gap_ms:
            gaps.append((a, b))
    if end_ms is not None and end_ms - ts[-1] > max_gap_ms:
        gaps.append((ts[-1], end_ms))
    return gaps


def in_gaps(ts_ms: int, gaps: list[tuple[int, int]]) -> bool:
    return any(a < ts_ms < b for a, b in gaps)


# -------------------------------------------------------------------- trades DB

def _connect(db_path: Optional[Path]) -> sqlite3.Connection:
    path = Path(db_path or (DATA_DIR / "solvira.db"))
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    return con


def load_real_positions(
    db_path: Optional[Path] = None,
    entry_start_ms: Optional[int] = None,
    entry_end_ms: Optional[int] = None,
) -> pd.DataFrame:
    """Ground-truth closed positions: side='long_close' rows (one per
    position) with tp1 partial-leg pnl/fees folded in so pnl_net_usd is the
    whole position's net. Columns: asset, entry_ts, exit_ts (ms), entry_px,
    exit_px, exit_reason, pnl_gross_usd, fees_usd, pnl_net_usd, n_legs."""
    con = _connect(db_path)
    try:
        closes = [dict(r) for r in con.execute(
            "SELECT * FROM trades WHERE side='long_close' AND strategy_type='spot' "
            "ORDER BY entry_time_utc"
        )]
        partials = [dict(r) for r in con.execute(
            "SELECT * FROM trades WHERE side='long_partial_close' "
            "AND strategy_type='spot'"
        )]
    finally:
        con.close()

    # Partial legs belong to the position with the same (asset, entry_time).
    partial_by_key: dict[tuple, list[dict]] = {}
    for p in partials:
        partial_by_key.setdefault((p["asset"], p["entry_time_utc"]), []).append(p)

    records = []
    for row in closes:
        entry_ts = parse_iso_ms(row["entry_time_utc"])
        if entry_start_ms is not None and entry_ts < entry_start_ms:
            continue
        if entry_end_ms is not None and entry_ts > entry_end_ms:
            continue
        legs = partial_by_key.get((row["asset"], row["entry_time_utc"]), [])
        pnl_gross = (row["pnl_usd"] or 0.0) + sum(p["pnl_usd"] or 0.0 for p in legs)
        fees = (row["fees_usd"] or 0.0) + sum(p["fees_usd"] or 0.0 for p in legs)
        records.append({
            "asset": row["asset"],
            "entry_ts": entry_ts,
            "exit_ts": parse_iso_ms(row["exit_time_utc"]) if row["exit_time_utc"] else None,
            "entry_px": row["entry_price"],
            "exit_px": row["exit_price"],
            "exit_reason": row["exit_reason"],
            "pnl_gross_usd": pnl_gross,
            "fees_usd": fees,
            "pnl_net_usd": pnl_gross - fees,
            "n_legs": 1 + len(legs),
        })
    return pd.DataFrame(records)


def load_capital_at(
    date_iso: str, db_path: Optional[Path] = None
) -> Optional[float]:
    """Latest daily_snapshots.capital_usd at or before date_iso (YYYY-MM-DD)."""
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT capital_usd FROM daily_snapshots WHERE date <= ? "
            "ORDER BY date DESC LIMIT 1",
            (date_iso,),
        ).fetchone()
    finally:
        con.close()
    return float(row["capital_usd"]) if row and row["capital_usd"] is not None else None
