"""Smoke test for analysis/retro_cost_check.py with a fake info API — offline,
and it must never write to the trades DB."""
import hashlib
import importlib.util
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


def _load():
    spec = importlib.util.spec_from_file_location("retro_cost_check",
                                                  ROOT / "analysis" / "retro_cost_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ms(h, m=0):
    return int(datetime(2026, 7, 1, h, m, tzinfo=timezone.utc).timestamp() * 1000)


def _iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def _f(t, coin, side, px, sz, start):
    return {"time": t, "coin": coin, "side": side, "px": str(px), "sz": str(sz),
            "startPosition": str(start), "fee": "0.01", "feeToken": "USDC", "tid": t,
            "closedPnl": "0", "dir": "x", "hash": str(t), "oid": t}


def test_end_to_end_offline_and_read_only(tmp_path, monkeypatch, capsys):
    from monitoring import trade_logger
    db = tmp_path / "trades.db"
    monkeypatch.setattr(trade_logger, "DB_PATH", db)
    trade_logger.init_db()
    o, c = _ms(1), _ms(3)
    # logged long, exit logged at decision mid 100.0, real fill 99.8 → +20 bps cost
    trade_logger.log_trade("BTC", "long_close", 1.0, 100.0, entry_price=100.0,
                           exit_price=100.0, entry_time_ms=o + 1500, exit_time_ms=c + 900,
                           pnl_usd=0.0, fees_usd=0.02, exit_reason="sl")
    fills = [_f(o, "BTC", "B", 100, 1, 0), _f(c, "BTC", "A", 99.8, 1, 1),
             # unlogged rollback: opened and closed 20 s later
             _f(_ms(5), "ETH", "B", 50, 1, 0), _f(_ms(5) + 20_000, "ETH", "A", 49.9, 1, 1)]

    def fake_post(payload, base_url=None, timeout=None):
        t = payload["type"]
        if t == "userFillsByTime":
            return [f for f in fills if f["time"] >= payload["startTime"]]
        if t == "userFunding":
            return [{"time": _ms(2), "hash": "f", "delta": {"coin": "BTC", "usdc": "-0.05"}}]
        if t == "metaAndAssetCtxs":
            return [{"universe": [{"name": "BTC"}, {"name": "ETH"}]},
                    [{"dayNtlVlm": "5e8"}, {"dayNtlVlm": "5e6"}]]
        raise AssertionError(t)

    mod = _load()
    monkeypatch.setattr(mod.F, "post_info", fake_post)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    out = mod.main(["--db", str(db), "--account", "0xabc", "--expect-from", "2026-06-01",
                    "--config-since", "2026-06-26"])
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before, "DB must not be written"

    assert out["history"]["reaches_expect_from"] is False      # earliest fill is July
    es = out["exit_shortfall"]
    assert es["per_position"]["n"] == 1
    assert es["per_position"]["mean"] == pytest.approx(20.0)
    assert "stop-loss" in es["per_close_row_by_reason"]
    c_ = out["completeness"]
    assert c_["exchange_positions_without_trades_row"] == 1
    assert c_["of_which_held_le_120s_rollback_like"] == 1
    t = out["totals_matched_positions"]
    assert t["logged_net_usd"] == pytest.approx(-0.02)
    assert t["fills_net_usd"] == pytest.approx(-0.2 - 0.02 - 0.05)
    assert out["period_start_proposal"]["first_matched_live_fill_since_config_utc"].startswith("2026-07-01T01")
    assert "OPERATIONAL REPORT" in capsys.readouterr().out


def test_ro_connection_refuses_writes(tmp_path):
    db = tmp_path / "x.db"
    w = sqlite3.connect(db)
    w.execute("CREATE TABLE trades (exit_time_utc TEXT)")
    w.commit()
    w.close()
    uri = f"file:{db.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("INSERT INTO trades VALUES ('x')")
    conn.close()
