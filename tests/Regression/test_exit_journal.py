"""
Audit findings 1, 2, 3 and 7 (defects A, D, F): the order of state changes and
side effects around an exit.

Rule under test: once the exchange acknowledges a sale, the position's state is
durable before any logging, and no failure in SQLite, the tax CSV or the state
file can cause another sale. Every exit lands in `trades` exactly once.
Driven end to end against FakeHL (real response shapes), longs and shorts.
"""
import sqlite3

import pytest

from tests.om_harness import harness  # noqa: F401  (fixture)

pytestmark = pytest.mark.regression

SIDES = [pytest.param(True, id="long"), pytest.param(False, id="short")]


def _tp1_mid(is_long):
    # spot TP1 is +1.75 %, derivative TP1 is +2.0 % in the position's direction
    return 102.5 if is_long else 97.5


def _flaky(monkeypatch, target, exc, times=1):
    """Make `target` (a module attribute path) raise `exc` for its first calls."""
    import importlib
    mod_name, attr = target.rsplit(".", 1)
    mod = importlib.import_module(mod_name)
    real = getattr(mod, attr)
    left = {"n": times}

    def wrapper(*a, **kw):
        if left["n"] > 0:
            left["n"] -= 1
            raise exc
        return real(*a, **kw)
    monkeypatch.setattr(mod, attr, wrapper)


def _cycle_safely(h):
    try:
        h.cycle()
    except Exception:
        pass  # the main loop logs and carries on; what matters is what happens next


# ----------------------------------------------------------------- defect A
@pytest.mark.parametrize("is_long", SIDES)
def test_db_failure_after_partial_tp_never_sells_twice(harness, monkeypatch, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", _tp1_mid(is_long))
    _flaky(monkeypatch, "monitoring.trade_logger.log_trade",
           sqlite3.OperationalError("database is locked"))

    _cycle_safely(h)
    _cycle_safely(h)
    _cycle_safely(h)

    assert h.fake.sold("BTC", closing_long=is_long) == pytest.approx(0.5), \
        "a logging failure caused a second sale"
    assert len(h.rows("BTC")) == 1, "the partial exit must be recorded exactly once"
    assert h.om.positions["BTC"].remaining_size_coin == pytest.approx(0.5)


@pytest.mark.parametrize("is_long", SIDES)
def test_tax_csv_failure_after_partial_tp_never_sells_twice(harness, monkeypatch, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", _tp1_mid(is_long))
    _flaky(monkeypatch, "monitoring.tax_logger.log_taxable_event",
           PermissionError("tax_log.csv is open in another program"))

    _cycle_safely(h)
    _cycle_safely(h)

    assert h.fake.sold("BTC", closing_long=is_long) == pytest.approx(0.5)
    assert len(h.rows("BTC")) == 1
    assert len(h.tax_rows()) == 1, "the tax record must be retried, not lost or doubled"


@pytest.mark.parametrize("is_long", SIDES)
def test_crash_after_partial_tp_then_restart_never_sells_twice(harness, monkeypatch, is_long):
    """The process dies inside logging, right after the sale. A restart from
    disk must know the sale happened."""
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", _tp1_mid(is_long))
    _flaky(monkeypatch, "monitoring.trade_logger.log_trade", KeyboardInterrupt())

    with pytest.raises(KeyboardInterrupt):
        h.cycle()
    h.restart()
    h.cycle()
    h.cycle()

    assert h.fake.sold("BTC", closing_long=is_long) == pytest.approx(0.5)
    assert len(h.rows("BTC")) == 1


@pytest.mark.parametrize("is_long", SIDES)
def test_inband_error_status_is_not_a_sale(harness, is_long):
    """Hyperliquid answers status "ok" with an in-band {"error": ...} when an
    IOC finds no liquidity. Nothing was sold."""
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", _tp1_mid(is_long))
    h.fake.reject_next["BTC"] = ("Order could not immediately match against any "
                                 "resting orders. asset=0")

    h.cycle()

    pos = h.om.positions["BTC"]
    assert h.fake.sold("BTC", closing_long=is_long) == 0
    assert h.rows("BTC") == []
    assert pos.remaining_size_coin == pytest.approx(1.0)
    assert pos.tp_hit_count == 0 and len(pos.tp_levels_remaining) == 2


@pytest.mark.parametrize("is_long", SIDES)
def test_partial_fill_uses_actual_filled_size(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", _tp1_mid(is_long))
    h.fake.fill_fraction["BTC"] = 0.5          # only half of the 0.5 TP sale fills

    h.cycle()

    pos = h.om.positions["BTC"]
    assert h.fake.sold("BTC", closing_long=is_long) == pytest.approx(0.25)
    assert pos.remaining_size_coin == pytest.approx(0.75)
    rows = h.rows("BTC")
    assert len(rows) == 1 and rows[0]["size_coin"] == pytest.approx(0.25)


@pytest.mark.parametrize("is_long", SIDES)
def test_timeout_after_fill_checks_exchange_before_selling_again(harness, is_long):
    """The sale goes through but the response is lost (timeout). The next cycle
    must find it on the exchange instead of selling again."""
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", _tp1_mid(is_long))
    h.fake.fail("market_close", when="after")

    _cycle_safely(h)
    h.cycle()
    h.cycle()

    assert h.fake.sold("BTC", closing_long=is_long) == pytest.approx(0.5)
    assert len(h.rows("BTC")) == 1
    assert h.om.positions["BTC"].remaining_size_coin == pytest.approx(0.5)


@pytest.mark.parametrize("is_long", SIDES)
def test_timeout_before_send_allows_retry(harness, is_long):
    """The request never left (timeout before send): the exchange has no such
    order, so selling on the next cycle is correct and happens once."""
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", _tp1_mid(is_long))
    h.fake.fail("market_close", when="before")

    _cycle_safely(h)
    h.cycle()
    h.cycle()

    assert h.fake.sold("BTC", closing_long=is_long) == pytest.approx(0.5)
    assert len(h.rows("BTC")) == 1


# ----------------------------------------------------------------- defect D
@pytest.mark.parametrize("is_long", SIDES)
def test_failure_on_one_asset_does_not_relog_another(harness, monkeypatch, is_long):
    """ETH's close is confirmed and logged, then BTC's logging raises in the
    same cycle. ETH must not be closed or logged again."""
    h = harness
    h.open_pos("ETH", is_long=is_long)
    h.open_pos("BTC", is_long=is_long)
    stop = 98.0 if is_long else 102.0                # through the 1 % soft SL
    h.fake.set_mid("ETH", stop)
    h.fake.set_mid("BTC", stop)
    from monitoring import trade_logger
    real = trade_logger.log_trade
    state = {"btc_failed": False}

    def log_trade(*a, **kw):
        if kw.get("asset") == "BTC" and not state["btc_failed"]:
            state["btc_failed"] = True
            raise sqlite3.OperationalError("database is locked")
        return real(*a, **kw)
    monkeypatch.setattr(trade_logger, "log_trade", log_trade)

    _cycle_safely(h)
    _cycle_safely(h)
    _cycle_safely(h)

    assert len(h.rows("ETH")) == 1, "ETH was logged twice"
    assert len(h.rows("BTC")) == 1, "BTC's record must be retried and land once"
    assert "ETH" not in h.om.positions and "BTC" not in h.om.positions


def test_db_rejects_a_second_row_for_the_same_exit(harness):
    """The stable key is enforced by the database itself."""
    from monitoring import trade_logger
    kw = dict(asset="BTC", side="long_close", size_coin=1.0, size_usd=100.0,
              entry_price=100.0, exit_price=101.0, record_key="BTC-1:x1")
    trade_logger.log_trade(**kw)
    trade_logger.log_trade(**kw)
    assert len(harness.rows("BTC")) == 1
    with sqlite3.connect(harness.db) as c, pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO trades (asset, side, size_coin, size_usd, record_key) "
                  "VALUES ('BTC', 'long_close', 1, 1, 'BTC-1:x1')")


def test_migration_keeps_existing_duplicate_rows(monkeypatch, tmp_path):
    """An existing DB that already holds duplicate rows migrates losslessly."""
    from monitoring import trade_logger
    db = tmp_path / "old.db"
    monkeypatch.setattr(trade_logger, "DB_PATH", db)
    trade_logger.init_db()
    with sqlite3.connect(db) as c:
        c.execute("PRAGMA user_version = 4")
        cols = {r[1] for r in c.execute("PRAGMA table_info(trades)")}
        for col in ("record_key", "exit_price_source", "exit_oids"):
            if col in cols:
                pytest.fail("test DB must start at v4")
        for _ in range(2):
            c.execute("INSERT INTO trades (asset, side, size_coin, size_usd, entry_time_utc, "
                      "exit_time_utc, pnl_usd) VALUES ('BTC', 'long_close', 1, 100, "
                      "'2026-01-01T00:00:00+00:00', '2026-01-01T01:00:00+00:00', 1.5)")
    trade_logger.init_db()
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 2
        idx = [r for r in c.execute("PRAGMA index_list(trades)") if r[2]]
        assert any("record_key" in [x[2] for x in c.execute(f"PRAGMA index_info('{r[1]}')")]
                   for r in idx), "record_key must carry a UNIQUE index"


# ----------------------------------------------------------------- defect F
@pytest.mark.parametrize("is_long", SIDES)
def test_last_tp_partial_fill_keeps_remainder_managed(harness, is_long):
    """The last TP sells 100 % of the remainder with an IOC. If only part
    fills, the rest is still open on the exchange and must stay managed."""
    h = harness
    last_tp = (2.75, 1.0, None) if is_long else (5.0, 1.0, None)
    h.open_pos("BTC", is_long=is_long, size=0.5, tp_levels=[last_tp])
    h.fake.set_mid("BTC", 103.0 if is_long else 94.0)
    h.fake.fill_fraction["BTC"] = 0.6

    h.cycle()

    assert abs(h.fake.szi("BTC")) == pytest.approx(0.2)
    assert "BTC" in h.om.positions, "remainder left open on the exchange, unmanaged"
    assert h.om.positions["BTC"].remaining_size_coin == pytest.approx(0.2)
    rows = h.rows("BTC")
    assert len(rows) == 1 and rows[0]["size_coin"] == pytest.approx(0.3)

    h.fake.fill_fraction["BTC"] = 1.0
    h.cycle()
    assert h.fake.szi("BTC") == 0
    assert "BTC" not in h.om.positions
    assert sum(r["size_coin"] for r in h.rows("BTC")) == pytest.approx(0.5)
