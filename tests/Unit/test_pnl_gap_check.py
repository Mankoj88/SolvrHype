"""analysis/pnl_gap_check.py offline: decomposition, fee legs, unmatched rows,
read-only DB, and no import of anything that can create/migrate a DB."""
import hashlib
import importlib.util
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]
ACCT = "0x" + "ab" * 20


def _load():
    spec = importlib.util.spec_from_file_location("pnl_gap_check", ROOT / "analysis" / "pnl_gap_check.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _ms(h, m=0):
    return int(datetime(2026, 7, 1, h, m, tzinfo=timezone.utc).timestamp() * 1000)


def _f(t, coin, side, px, sz, start, fee):
    return {"time": t, "coin": coin, "side": side, "px": str(px), "sz": str(sz),
            "startPosition": str(start), "fee": str(fee), "feeToken": "USDC", "tid": t,
            "closedPnl": "0", "dir": "x", "hash": str(t), "oid": t}


def test_gap_decomposition_and_read_only(tmp_path, monkeypatch, capsys):
    from monitoring import trade_logger
    db = tmp_path / "trades.db"
    monkeypatch.setattr(trade_logger, "DB_PATH", db)
    trade_logger.init_db()
    o, c = _ms(1), _ms(3)
    # logged size 1, exchange size 2; logged fee = exit leg only
    trade_logger.log_trade("BTC", "long_close", 1.0, 100.0, entry_price=100.0, exit_price=99.0,
                           entry_time_ms=o + 1500, exit_time_ms=c + 900, pnl_usd=-1.0,
                           fees_usd=0.03, exit_reason="sl")
    # dry-run style row with no exchange fill
    trade_logger.log_trade("ETH", "long_close", 1.0, 50.0, entry_price=50.0, exit_price=51.0,
                           entry_time_ms=_ms(5), exit_time_ms=_ms(6), pnl_usd=1.0,
                           fees_usd=0.0, exit_reason="tp1")
    fills = [_f(o, "BTC", "B", 100, 2, 0, 0.05), _f(c, "BTC", "A", 99, 2, 2, 0.03)]

    def fake(payload, base_url=None, timeout=None):
        if payload["type"] == "userFillsByTime":
            return [f for f in fills if f["time"] >= payload["startTime"]]
        return []
    m = _load()
    monkeypatch.setattr(m.F, "post_info", fake)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    out = m.main(["--db", str(db), "--account", ACCT])
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    x = out["per_position"][0]
    assert x["size_ratio"] == pytest.approx(0.5)
    assert x["gap_gross"] == pytest.approx(-2.0 - -1.0)
    assert out["decomposition"]["size (exchange size vs logged size)"] == pytest.approx(-1.0)
    assert x["fee_entry_leg"] == pytest.approx(0.05) and x["fee_exit_leg"] == pytest.approx(0.03)
    assert [u["asset"] for u in out["unmatched_db"]] == ["ETH"]
    s = capsys.readouterr().out
    assert "exit leg only: 1" in s


def test_refusals(tmp_path):
    m = _load()
    with pytest.raises(SystemExit):
        m.main(["--db", str(tmp_path / "nope.db"), "--account", ACCT])
    assert not (tmp_path / "nope.db").exists()
    (tmp_path / "positions_state.json").write_text("{}")
    import sqlite3
    sqlite3.connect(tmp_path / "solvira.db").close()
    with pytest.raises(SystemExit):
        m.main(["--db", str(tmp_path / "solvira.db"), "--account", ACCT])


@pytest.mark.parametrize("script", ["pnl_gap_check.py", "account_reconcile.py"])
def test_imports_cannot_create_or_migrate_a_db(script):
    code = (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('r', r'{ROOT / 'analysis' / script}')\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        "bad = [n for n in sys.modules if n in ('config', 'monitoring.trade_logger',"
        " 'monitoring.tax_logger') or n.startswith(('execution', 'strategy'))]\n"
        "print('BAD=' + ','.join(sorted(bad)))\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       cwd=str(ROOT), timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "BAD=", r.stdout
    src = (ROOT / "analysis" / script).read_text(encoding="utf-8").upper()
    for word in ("INIT_DB", "EXECUTESCRIPT", "CREATE TABLE", "ALTER TABLE",
                 "INSERT INTO", "USER_VERSION", "MIGRATE_SCHEMA"):
        assert word not in src
