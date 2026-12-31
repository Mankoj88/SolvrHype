"""
Periodic check of the trades table against the exchange fill history.

Reports, and alerts on:
  missing     a closing fill that no trades row accounts for
  duplicates  one exchange order claimed by more than one row
  mismatched  a row whose size or exit price disagrees with its own fills
  unresolved  exits kept open in unresolved_exits (no fill found when they left)

A row priced from an order answer (exit_price_source "response": the fill
history was unreadable at the exit) is corrected from its fills: exit price,
P&L and the estimated exit fee. Nothing else in the table is changed.

Reads the exchange only, through monitoring/fills.py (paged, with a pause
between pages and backoff on HTTP 429). It has no exchange client and cannot
send, cancel or modify an order.
"""
import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from typing import Optional

from loguru import logger

from monitoring import fills as _fills

GRACE_MS = 5 * 60 * 1000          # fills younger than this may not be recorded yet
LEGACY_MATCH_MS = 120_000         # rows without exit_oids: match fills by coin and time
PAGE_PAUSE_S = 0.5
RETRIES = 4
TAKER_FEE_RATE = 0.00045          # the bot's fee estimate for rows marked fee=estimate
_PX_TOL = 1e-4                    # relative
_SZ_TOL = 1e-6
_EXIT_FEE_ESTIMATE = re.compile(r"(?<!entry_)fee=estimate")


def _db_path():
    from monitoring import trade_logger
    return trade_logger.DB_PATH


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def _rows_since(since_ms: int) -> list:
    with sqlite3.connect(_db_path()) as c:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute(
            "SELECT * FROM trades WHERE exit_time_utc IS NOT NULL AND exit_time_utc >= ? "
            "ORDER BY id", (_iso(since_ms - LEGACY_MATCH_MS),))]


def _open_unresolved() -> list:
    with sqlite3.connect(_db_path()) as c:
        return [r[0] for r in c.execute(
            "SELECT record_key FROM unresolved_exits WHERE status = 'open' ORDER BY record_key")]


def _with_backoff(post):
    def call(payload):
        for attempt in range(RETRIES):
            try:
                return post(payload)
            except Exception as e:
                # requests.HTTPError carries .response; the SDK's ClientError
                # (info.post in main.py) carries .status_code.
                status = getattr(e, "status_code", None) or \
                    getattr(getattr(e, "response", None), "status_code", None)
                if status != 429 or attempt == RETRIES - 1:
                    raise
                time.sleep(2 ** attempt)
    return call


def _is_close(f: dict) -> bool:
    return _fills.is_perp_fill(f) and str(f.get("dir", "")).startswith("Close")


def _row_dir(row: dict) -> str:
    return "Close Short" if str(row.get("side") or "").startswith("short") else "Close Long"


def run_audit(account: str, since_ms: int, post=None, now_ms: Optional[int] = None,
              correct: bool = True, alert: bool = True) -> dict:
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    post = _with_backoff(post or (lambda p: _fills.post_info(p)))
    fills = _fills.fetch_fills_by_time(account, since_ms, post=post, pause_s=PAGE_PAUSE_S)
    closes = [f for f in fills if _is_close(f) and int(f["time"]) <= now_ms - GRACE_MS]
    by_oid: dict = {}
    for f in closes:
        by_oid.setdefault(f.get("oid"), []).append(f)

    rows = _rows_since(since_ms)
    claimed: dict = {}
    for r in rows:
        for oid in json.loads(r.get("exit_oids") or "[]"):
            claimed.setdefault(oid, []).append(r["id"])

    duplicates = [{"oid": oid, "rows": ids} for oid, ids in sorted(claimed.items())
                  if len(ids) > 1]

    legacy = [r for r in rows if not r.get("exit_oids")]
    missing = []
    for oid, fs in sorted(by_oid.items(), key=lambda kv: int(kv[1][0]["time"])):
        if oid in claimed:
            continue
        f = fs[0]
        t = int(f["time"])
        if any(r["asset"] == f["coin"] and _row_dir(r) == f["dir"]
               and abs((_fills.iso_to_ms(r["exit_time_utc"]) or 0) - t) <= LEGACY_MATCH_MS
               for r in legacy):
            continue
        missing.append({"oid": oid, "coin": f["coin"], "time_ms": t, "dir": f["dir"],
                        "sz": sum(float(x["sz"]) for x in fs)})

    mismatched, corrected = [], []
    for r in rows:
        oids = json.loads(r.get("exit_oids") or "[]")
        if not oids or any(o not in by_oid for o in oids):
            continue
        fs = [f for o in oids for f in by_oid[o]]
        sz = sum(float(f["sz"]) for f in fs)
        vwap = sum(float(f["sz"]) * float(f["px"]) for f in fs) / sz
        fee = sum(float(f.get("fee") or 0.0) for f in fs)
        if correct and r.get("exit_price_source") == "response" \
                and abs(sz - float(r["size_coin"])) <= _SZ_TOL * max(1.0, sz):
            _correct(r, vwap, fee)
            corrected.append(r["id"])
            continue
        if abs(sz - float(r["size_coin"])) > _SZ_TOL * max(1.0, sz):
            mismatched.append({"id": r["id"], "key": r.get("record_key"), "field": "size_coin",
                               "logged": r["size_coin"], "fills": sz})
        elif abs(vwap / float(r["exit_price"]) - 1) > _PX_TOL:
            mismatched.append({"id": r["id"], "key": r.get("record_key"), "field": "exit_price",
                               "logged": r["exit_price"], "fills": vwap})

    unresolved = _open_unresolved()
    report = {"since_ms": since_ms, "fills_read": len(fills), "rows_checked": len(rows),
              "missing": missing, "duplicates": duplicates, "mismatched": mismatched,
              "unresolved": unresolved, "corrected": corrected}
    report["ok"] = not (missing or duplicates or mismatched or unresolved)
    logger.info(f"Fill audit: {len(fills)} fills, {len(rows)} rows, missing={len(missing)} "
                f"duplicates={len(duplicates)} mismatched={len(mismatched)} "
                f"unresolved={len(unresolved)} corrected={len(corrected)}")
    if alert and not report["ok"]:
        _alert(report)
    return report


def _correct(row: dict, vwap: float, exit_fee: float):
    """Re-price one row from its own fills (exit price, P&L, estimated fee)."""
    size, entry = float(row["size_coin"]), float(row["entry_price"] or 0.0)
    sign = -1.0 if str(row.get("side") or "").startswith("short") else 1.0
    pnl = sign * (vwap - entry) * size
    pnl_pct = sign * (vwap / entry - 1) * 100 if entry > 0 else row.get("pnl_pct")
    notes = row.get("notes") or ""
    fees = float(row.get("fees_usd") or 0.0)
    if _EXIT_FEE_ESTIMATE.search(notes):        # the exit fee only; an entry fee
        fees += exit_fee - size * float(row["exit_price"]) * TAKER_FEE_RATE  # estimate stays
        notes = _EXIT_FEE_ESTIMATE.sub("fee from fills", notes)
    notes = "; ".join(x for x in (notes, "corrected from fills by audit") if x)
    with sqlite3.connect(_db_path()) as c:
        c.execute("UPDATE trades SET exit_price = ?, exit_fill_px = ?, size_usd = ?, "
                  "pnl_usd = ?, pnl_pct = ?, fees_usd = ?, notes = ?, "
                  "exit_price_source = 'fills' WHERE id = ? AND exit_price_source = 'response'",
                  (vwap, vwap, size * vwap, pnl, pnl_pct, fees, notes, row["id"]))
    logger.warning(f"Fill audit: row {row['id']} ({row.get('record_key')}) corrected from "
                   f"fills: exit {row['exit_price']} -> {vwap}")


def _alert(report: dict):
    parts = []
    if report["missing"]:
        parts.append(f"{len(report['missing'])} closing fill(s) missing from trades: "
                     + ", ".join(f"{m['coin']} oid {m['oid']}" for m in report["missing"][:5]))
    if report["duplicates"]:
        parts.append(f"{len(report['duplicates'])} order(s) in more than one row")
    if report["mismatched"]:
        parts.append(f"{len(report['mismatched'])} row(s) disagree with their fills")
    if report["unresolved"]:
        parts.append(f"{len(report['unresolved'])} unresolved exit(s): "
                     + ", ".join(report["unresolved"][:5]))
    try:
        from notifications.telegram import notify_critical_error
        notify_critical_error("Fill audit: " + "; ".join(parts), "fill_audit")
    except Exception as e:
        logger.warning(f"Fill audit alert could not be sent: {e}")
