"""
OrderManager wired to the FakeHL exchange, a temp SQLite DB, a temp tax CSV,
a temp state file, a stubbed Telegram and a fresh HealthMonitor. Built with
object.__new__ (the established pattern here) so no keys are loaded and no
network client is created. `restart()` builds a new OrderManager from what is
on disk and runs the startup reconcile, as main.py does after a crash.
"""
import csv
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from config import SPOT, DERIVATIVE
from tests.fake_hl import FakeHL


def build_om(fake, state_file):
    from execution.order_manager import OrderManager
    om = object.__new__(OrderManager)
    om.info = fake
    om.exchange = fake
    om.STATE_FILE = state_file
    om._szDecimals_cache = {}
    om._cooldown_until = {}
    om.positions = om._load_state()
    om._snapshot_book = lambda *a, **k: None
    return om


def run_cycle(om, fake):
    """One position-management cycle, as main.position_management_loop runs it."""
    sync = getattr(om, "sync_with_exchange", None)
    if sync is not None:
        sync()
    if om.positions:
        om.manage_open_positions({c: float(p) for c, p in fake.all_mids().items()},
                                 prices_time_ms=fake.now_ms())


@pytest.fixture
def harness(monkeypatch, tmp_path):
    import execution.order_manager as om_mod
    from monitoring import trade_logger, tax_logger, health

    monkeypatch.setattr(om_mod, "DRY_RUN", False)
    db = tmp_path / "solvira.db"
    monkeypatch.setattr(trade_logger, "DB_PATH", db)
    trade_logger.init_db()
    tax = tmp_path / "tax.csv"
    monkeypatch.setattr(tax_logger, "TAX_LOG_PATH", tax)
    monkeypatch.setattr(tax_logger, "_fetch_usd_idr", lambda: 16000.0)
    alert = MagicMock()
    monkeypatch.setattr("notifications.telegram.notify_critical_error", alert)
    monkeypatch.setattr(health, "notify_circuit_breaker", MagicMock())
    monkeypatch.setattr(health.HealthMonitor, "_instance", None)
    monkeypatch.setattr("time.sleep", lambda s: None)

    fake = FakeHL(mids={"BTC": 100.0, "ETH": 100.0})
    state = tmp_path / "positions_state.json"
    h = SimpleNamespace(fake=fake, db=db, tax=tax, alert=alert, state=state,
                        tmp=tmp_path, monkeypatch=monkeypatch)
    h.om = build_om(fake, state)

    def rows(asset=None):
        with sqlite3.connect(db) as c:
            c.row_factory = sqlite3.Row
            q = "SELECT * FROM trades" + (" WHERE asset = ?" if asset else "") + " ORDER BY id"
            return [dict(r) for r in c.execute(q, (asset,) if asset else ())]

    def tax_rows():
        if not tax.exists():
            return []
        with open(tax, newline="") as f:
            return list(csv.DictReader(f))

    def restart():
        h.om = build_om(fake, state)
        h.om._reconcile_with_exchange()
        return h.om

    def cycle():
        run_cycle(h.om, fake)

    def open_pos(coin="BTC", is_long=True, size=1.0, px=100.0, strategy=None,
                 tp_levels=None, sl_pct=1.0):
        """Open on the fake exchange and hand the position to the manager, the
        way a successful execute_entry leaves it (hard SL resting)."""
        from execution.order_manager import Position, _normalize_tp_levels, _new_stop_cloid
        strategy = strategy or ("spot" if is_long else "derivative")
        fake.set_mid(coin, px)
        fake.market_open(coin, is_long, size)
        cfg = SPOT if strategy == "spot" else DERIVATIVE
        levels = _normalize_tp_levels(tp_levels if tp_levels is not None else cfg["take_profits"])
        sl = px * (1 - sl_pct / 100) if is_long else px * (1 + sl_pct / 100)
        pos = Position(asset=coin, entry_price=px, entry_size_coin=size,
                       entry_size_usd=size * px, entry_time_ms=fake.now_ms(),
                       tp_levels_remaining=levels, initial_sl_price=sl,
                       current_sl_price=sl, strategy_type=strategy,
                       leverage=1, is_long=is_long, sl_mode="pct")
        resp = fake.order(coin, not is_long, size, sl,
                          {"trigger": {"isMarket": True, "triggerPx": sl, "tpsl": "sl"}},
                          reduce_only=True, cloid=_new_stop_cloid())
        pos.sl_oid = resp["response"]["data"]["statuses"][0]["resting"]["oid"]
        h.om.positions[coin] = pos
        h.om._save_state()
        return pos

    h.rows, h.tax_rows, h.restart, h.cycle, h.open_pos = rows, tax_rows, restart, cycle, open_pos
    return h
