"""
Decision-price / implementation-shortfall logging (schema v4).

Logging only: these tests also pin that a failed or slow book fetch never
blocks an order, and that stops send before the book snapshot.
"""
import sqlite3
import time
from unittest.mock import MagicMock

import pytest

from monitoring import costs
from monitoring.costs import shortfall_bps, half_spread_bps
from execution import order_manager as om_mod
from execution.order_manager import OrderManager, Position
from strategy.base_strategy import TradeSignal

pytestmark = pytest.mark.unit

_REAL_SLEEP = time.sleep   # captured before any fixture patches time.sleep


# ----------------------------------------------------------------- migration
V3_TRADES = """
CREATE TABLE trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT, asset TEXT NOT NULL,
    asset_class TEXT NOT NULL DEFAULT 'crypto', side TEXT NOT NULL,
    entry_price REAL, exit_price REAL, size_coin REAL NOT NULL, size_usd REAL NOT NULL,
    entry_time_utc TEXT, exit_time_utc TEXT, hold_duration_seconds INTEGER,
    pnl_usd REAL, pnl_pct REAL, fees_usd REAL DEFAULT 0, exit_reason TEXT,
    indicators_snapshot TEXT, notes TEXT, strategy_type TEXT DEFAULT 'spot',
    leverage INTEGER DEFAULT 1, entry_swing_price REAL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP, mfe_pct REAL, mae_pct REAL
);
"""


@pytest.fixture
def tl(monkeypatch, tmp_path):
    from monitoring import trade_logger
    db = tmp_path / "t.db"
    monkeypatch.setattr(trade_logger, "DB_PATH", db)
    return trade_logger, db


def _cols(db):
    with sqlite3.connect(db) as c:
        return {r[1] for r in c.execute("PRAGMA table_info(trades)")}


def _ver(db):
    with sqlite3.connect(db) as c:
        return c.execute("PRAGMA user_version").fetchone()[0]


class TestMigrationV4:
    def test_v3_db_with_rows_migrates_and_old_rows_stay_valid(self, tl):
        trade_logger, db = tl
        with sqlite3.connect(db) as c:
            c.executescript(V3_TRADES)
            c.execute("INSERT INTO trades (asset, side, size_coin, size_usd, pnl_usd, "
                      "exit_time_utc) VALUES ('BTC','long_close',1,100,2.5,'2026-06-01T00:00:00+00:00')")
            c.execute("PRAGMA user_version = 3")
        trade_logger.init_db()
        assert _ver(db) == trade_logger.SCHEMA_VERSION >= 4
        assert {"run_mode", *costs.COST_COLUMNS} <= _cols(db)
        with sqlite3.connect(db) as c:
            c.row_factory = sqlite3.Row
            row = dict(c.execute("SELECT * FROM trades").fetchone())
        assert row["asset"] == "BTC" and row["pnl_usd"] == 2.5
        assert row["run_mode"] is None
        assert all(row[k] is None for k in costs.COST_COLUMNS)

    def test_migration_is_idempotent(self, tl):
        trade_logger, db = tl
        trade_logger.init_db()
        cols = _cols(db)
        trade_logger.init_db()
        assert _cols(db) == cols and _ver(db) == trade_logger.SCHEMA_VERSION

    def test_fresh_db_ends_at_v4(self, tl):
        trade_logger, db = tl
        trade_logger.init_db()
        assert _ver(db) == trade_logger.SCHEMA_VERSION >= 4

    def test_seeded_db_fixture_uses_real_schema(self, seeded_db):
        from monitoring import trade_logger
        assert _ver(seeded_db) == trade_logger.SCHEMA_VERSION >= 4
        assert {"asset", "size_coin", "run_mode", "exit_fill_px"} <= _cols(seeded_db)

    def test_log_trade_writes_run_mode_and_whitelisted_cost(self, tl):
        trade_logger, db = tl
        trade_logger.init_db()
        trade_logger.log_trade("BTC", "long_close", 1.0, 100.0, entry_price=100.0,
                               exit_price=101.0, run_mode="live",
                               cost={"exit_fill_px": 100.9, "exit_is_book_bps": 3.0,
                                     "evil; DROP TABLE trades": 1})
        with sqlite3.connect(db) as c:
            c.row_factory = sqlite3.Row
            row = dict(c.execute("SELECT * FROM trades").fetchone())
        assert row["run_mode"] == "live"
        assert row["exit_fill_px"] == 100.9 and row["exit_is_book_bps"] == 3.0


# --------------------------------------------------------------- sign rules
class TestShortfallSign:
    def test_buy_above_ref_is_positive_cost(self):
        assert shortfall_bps(True, 100.10, 100.0) == pytest.approx(10.0)

    def test_sell_below_ref_is_positive_cost(self):
        assert shortfall_bps(False, 99.90, 100.0) == pytest.approx(10.0)

    def test_better_than_ref_is_negative_for_both_sides(self):
        assert shortfall_bps(True, 99.95, 100.0) == pytest.approx(-5.0)
        assert shortfall_bps(False, 100.05, 100.0) == pytest.approx(-5.0)

    def test_missing_or_bad_prices_give_none(self):
        assert shortfall_bps(True, None, 100.0) is None
        assert shortfall_bps(True, 100.0, 0) is None

    def test_half_spread_and_split(self):
        hs = half_spread_bps(99.99, 100.01)          # mid 100, spread 2bp
        assert hs == pytest.approx(1.0)
        assert half_spread_bps(100.01, 99.99) is None  # crossed book
        # long exit (a sell) filled at 99.97 vs mid 100: cost 3bp = 1 spread + 2 slip
        leg = costs.exit_cost(True, 100.02, 1_000, 2_000,
                              {"bid": 99.99, "ask": 100.01, "mid": 100.0,
                               "time_ms": 2_000, "fetch_ms": 12.0,
                               "timing": costs.BOOK_BEFORE_SEND}, 99.97)
        assert leg["exit_is_book_bps"] == pytest.approx(3.0)
        assert leg["exit_half_spread_bps"] == pytest.approx(1.0)
        assert leg["exit_is_book_bps"] - leg["exit_half_spread_bps"] == pytest.approx(2.0)
        assert leg["exit_is_decision_bps"] == pytest.approx((100.02 - 99.97) / 100.02 * 1e4)
        assert leg["exit_book_timing"] == "before_send"

    def test_short_entry_is_a_sell_short_exit_is_a_buy(self):
        e = costs.entry_cost(False, 100.0, 1, 2, None, 99.9)        # sold lower = cost
        assert e["entry_is_decision_bps"] == pytest.approx(10.0)
        x = costs.exit_cost(False, 100.0, 1, 2, None, 100.1)        # bought higher = cost
        assert x["exit_is_decision_bps"] == pytest.approx(10.0)
        assert x["exit_book_timing"] is None and x["exit_half_spread_bps"] is None

    def test_vwap_and_response_parsing(self):
        assert costs.vwap([(1, 100.0), (3, 104.0)]) == pytest.approx(103.0)
        assert costs.vwap([]) is None
        resp = {"status": "ok", "response": {"data": {"statuses": [
            {"filled": {"totalSz": "2", "avgPx": "50.5"}}, {"error": "x"}]}}}
        assert costs.filled_from_response(resp) == [(2.0, 50.5)]
        assert costs.filled_from_response(None) == []

    def test_row_net_pnl_prefers_fills_for_live_rows(self):
        row = {"run_mode": "live", "side": "long_close", "entry_price": 100.0,
               "exit_fill_px": 99.0, "size_coin": 2.0, "pnl_usd": -1.0, "fees_usd": 0.1}
        assert costs.row_net_pnl(row) == (pytest.approx(-2.1), "fills")
        short = dict(row, side="short_close")
        assert costs.row_net_pnl(short)[0] == pytest.approx(1.9)
        old = dict(row, run_mode=None)
        assert costs.row_net_pnl(old) == (pytest.approx(-1.1), "logged")


# ------------------------------------------------------- order-path harness
def _fill(px="100.0", sz="1.0"):
    return {"status": "ok", "response": {"data": {"statuses": [
        {"filled": {"avgPx": px, "totalSz": sz, "oid": 1}}]}}}


@pytest.fixture
def om(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda *_a, **_k: None)
    monkeypatch.setattr(om_mod, "DRY_RUN", False)
    monkeypatch.setattr("notifications.telegram.notify_critical_error", MagicMock())
    o = object.__new__(OrderManager)
    o.exchange = MagicMock()
    o.exchange.update_leverage = MagicMock(return_value={"status": "ok"})
    o.exchange.order = MagicMock(return_value={"status": "ok", "response": {
        "data": {"statuses": [{"resting": {"oid": 7}}]}}})
    o.info = MagicMock()
    o.info.base_url = "https://api.invalid.example"
    o.info.name_to_coin = {"BTC": "BTC"}
    o.info.user_state = MagicMock(return_value={"assetPositions": []})  # flat
    o.positions = {}
    o._szDecimals_cache = {"BTC": 5}
    o._cooldown_until = {}
    o.STATE_FILE = tmp_path / "positions.json"
    o.CLOSE_RETRY_SLEEP_SEC = 0
    return o


def _signal(price=100.0, is_long=True):
    return TradeSignal(asset="BTC", price=price, timestamp_ms=1_700_000_000_000,
                       reason="t", indicators_snapshot={}, strategy_type="spot",
                       leverage=1, is_long=is_long, sl_mode="pct")


def _book(bid=99.99, ask=100.01):
    return {"bid": bid, "ask": ask, "mid": (bid + ask) / 2, "time_ms": 1}


class TestBookFetchNeverBlocks:
    @pytest.mark.parametrize("failure", ["raise", "empty", "slow"])
    def test_entry_goes_through_and_book_columns_stay_empty(self, om, monkeypatch, failure):
        def fetch(*_a, **_k):
            if failure == "raise":
                raise ConnectionError("down")
            if failure == "empty":
                raise IndexError("empty book")
            _REAL_SLEEP(1.0)
        monkeypatch.setattr(om_mod, "_fetch_l2_top", fetch)
        om.exchange.market_open = MagicMock(return_value=_fill("100.05"))
        t0 = time.perf_counter()
        assert om.execute_entry(_signal(), size_usd=100.0) is True
        assert time.perf_counter() - t0 < 0.9, "book fetch must be capped (250 ms)"
        om.exchange.market_open.assert_called_once()
        ec = om.positions["BTC"].entry_cost
        assert ec["entry_book_mid"] is None and ec["entry_book_timing"] is None
        assert ec["entry_decision_px"] == 100.0
        assert ec["entry_fill_px"] == 100.05
        assert ec["entry_is_decision_bps"] == pytest.approx(5.0)

    def test_successful_fetch_recorded_with_fetch_time(self, om, monkeypatch):
        monkeypatch.setattr(om_mod, "_fetch_l2_top", lambda *a, **k: _book())
        om.exchange.market_open = MagicMock(return_value=_fill("100.02"))
        assert om.execute_entry(_signal(), size_usd=100.0)
        ec = om.positions["BTC"].entry_cost
        assert ec["entry_book_timing"] == "before_send"
        assert ec["entry_book_fetch_ms"] is not None and ec["entry_book_fetch_ms"] >= 0
        assert ec["entry_is_book_bps"] == pytest.approx(2.0)
        assert ec["entry_half_spread_bps"] == pytest.approx(1.0)

    def test_no_live_info_client_skips_fetch(self, om, monkeypatch):
        called = MagicMock()
        monkeypatch.setattr(om_mod, "_fetch_l2_top", called)
        om.info.base_url = MagicMock()          # unit-test style mock → no network
        assert om._snapshot_book("BTC", "before_send") is None
        called.assert_not_called()


def _capture_rows(monkeypatch):
    """The trade row each exit writes (log_trade kwargs); tax and health stubbed."""
    log = MagicMock()
    monkeypatch.setattr("monitoring.trade_logger.log_trade", log)
    monkeypatch.setattr("monitoring.tax_logger.log_taxable_event", MagicMock())
    monkeypatch.setattr("monitoring.health.HealthMonitor", MagicMock())
    return log


def _open_pos(om, **kw):
    base = dict(asset="BTC", entry_price=100.0, entry_size_coin=1.0, entry_size_usd=100.0,
                entry_time_ms=int(time.time() * 1000) - 60_000, tp_levels_remaining=[],
                remaining_size_coin=1.0, current_sl_price=95.0, initial_sl_price=95.0,
                entry_cost={"entry_decision_px": 100.0, "entry_fill_px": 100.0})
    base.update(kw)
    om.positions["BTC"] = Position(**base)


class TestExitOrdering:
    def _record(self, om, monkeypatch):
        calls = []
        monkeypatch.setattr(om_mod, "_fetch_l2_top",
                            lambda *a, **k: (calls.append("book"), _book())[1])
        om.exchange.market_close = MagicMock(
            side_effect=lambda *a, **k: (calls.append("send"), _fill("99.90"))[1])
        self.rows = _capture_rows(monkeypatch)
        return calls

    @pytest.mark.parametrize("reason", ["sl", "be_stop", "structure_break"])
    def test_stop_never_fetches_book(self, om, monkeypatch, reason):
        calls = self._record(om, monkeypatch)
        _open_pos(om)
        assert om._close_full_position("BTC", reason, 100.0, decision_time_ms=123)
        assert calls == ["send"], "a stop must make no book request at all"
        ex = self.rows.call_args.kwargs["cost"]
        assert ex["exit_book_timing"] is None and ex["exit_book_mid"] is None
        assert ex["exit_fill_px"] == pytest.approx(99.90)
        assert ex["exit_is_decision_bps"] == pytest.approx(10.0)   # sold 99.90 vs 100

    def test_stop_retry_never_waits_for_book(self, om, monkeypatch):
        """First close attempt not flat → retry. No book fetch anywhere, and the
        fill VWAP spans both attempts."""
        fetch = MagicMock(side_effect=AssertionError("book fetched on a stop"))
        monkeypatch.setattr(om_mod, "_fetch_l2_top", fetch)
        om.exchange.market_close = MagicMock(side_effect=[_fill("99.9", "0.4"),
                                                          _fill("99.7", "0.6")])
        om.info.user_state = MagicMock(side_effect=[
            {"assetPositions": [{"position": {"coin": "BTC", "szi": "0.6"}}]},
            {"assetPositions": []}])
        rows = _capture_rows(monkeypatch)
        _open_pos(om)
        assert om._close_full_position("BTC", "sl", 100.0) is True
        assert om.exchange.market_close.call_count == 2
        fetch.assert_not_called()
        ex = rows.call_args.kwargs["cost"]
        assert ex["exit_fill_px"] == pytest.approx((0.4 * 99.9 + 0.6 * 99.7) / 1.0)

    def test_max_hold_snapshots_before_send(self, om, monkeypatch):
        calls = self._record(om, monkeypatch)
        _open_pos(om)
        assert om._close_full_position("BTC", "max_hold_ceiling", 100.0)
        assert calls == ["book", "send"]
        ex = self.rows.call_args.kwargs["cost"]
        assert ex["exit_book_timing"] == "before_send"

    def test_failed_book_on_max_hold_still_closes(self, om, monkeypatch):
        def boom(*a, **k):
            raise TimeoutError("slow")
        monkeypatch.setattr(om_mod, "_fetch_l2_top", boom)
        om.exchange.market_close = MagicMock(return_value=_fill("99.9"))
        self.rows = _capture_rows(monkeypatch)
        _open_pos(om)
        assert om._close_full_position("BTC", "max_hold_ceiling", 100.0) is True
        ex = self.rows.call_args.kwargs["cost"]
        assert ex["exit_book_mid"] is None and ex["exit_fill_px"] == pytest.approx(99.9)

    def test_partial_tp_records_fill_and_book(self, om, monkeypatch):
        monkeypatch.setattr(om_mod, "_fetch_l2_top", lambda *a, **k: _book())
        om.exchange.market_close = MagicMock(return_value=_fill("103.0", "0.5"))
        self.rows = _capture_rows(monkeypatch)
        _open_pos(om)
        assert om._execute_partial_tp("BTC", 0.5, 3.0, 103.1, is_last_tp=False,
                                      decision_time_ms=5)
        ex = self.rows.call_args.kwargs["cost"]
        assert ex["exit_fill_px"] == pytest.approx(103.0)
        assert ex["exit_decision_px"] == pytest.approx(103.1)
        assert ex["exit_book_timing"] == "before_send"


class TestRowWrittenEndToEnd:
    def test_full_close_row_has_entry_and_exit_cost(self, om, monkeypatch, tl):
        trade_logger, db = tl
        trade_logger.init_db()
        monkeypatch.setattr(om_mod, "_fetch_l2_top", lambda *a, **k: _book())
        monkeypatch.setattr("monitoring.tax_logger.log_taxable_event", MagicMock())
        monkeypatch.setattr("monitoring.health.HealthMonitor", MagicMock())
        om.info.user_fills = MagicMock(return_value=[])
        om.exchange.market_close = MagicMock(return_value=_fill("99.80"))
        _open_pos(om)
        assert om._close_full_position("BTC", "max_hold_ceiling", 100.0, decision_time_ms=1)
        with sqlite3.connect(db) as c:
            c.row_factory = sqlite3.Row
            row = dict(c.execute("SELECT * FROM trades").fetchone())
        assert row["run_mode"] == "live"
        # Audit finding 5: exit_price is the fill VWAP now; the decision mid
        # stays in exit_decision_px.
        assert row["exit_price"] == pytest.approx(99.80)
        assert row["exit_decision_px"] == 100.0
        assert row["exit_fill_px"] == pytest.approx(99.80)
        assert row["exit_is_decision_bps"] == pytest.approx(20.0)
        assert row["entry_decision_px"] == 100.0


# ------------------------------------------------- entry decision time (v4)
class TestEntryDecisionTime:
    def test_decision_time_is_wall_clock_and_candle_close_kept_apart(self, om, monkeypatch):
        monkeypatch.setattr(om_mod, "_fetch_l2_top", lambda *a, **k: _book())
        om.exchange.market_open = MagicMock(return_value=_fill("100.0"))
        sig = _signal()
        sig.timestamp_ms = 1_700_000_000_000             # candle OPEN time (spot)
        sig.decided_at_ms = 1_700_000_312_345            # wall clock at decision
        sig.price_candle_close_ms = 1_700_000_300_000    # open + 5m
        assert om.execute_entry(sig, size_usd=100.0)
        ec = om.positions["BTC"].entry_cost
        assert ec["entry_decision_time_utc"] == costs.ms_to_iso(1_700_000_312_345)
        assert ec["entry_price_candle_close_utc"] == costs.ms_to_iso(1_700_000_300_000)
        assert costs.ms_to_iso(1_700_000_000_000) not in (
            ec["entry_decision_time_utc"], ec["entry_price_candle_close_utc"])

    def test_signal_without_decision_time_falls_back_to_now(self, om, monkeypatch):
        monkeypatch.setattr(om_mod, "_fetch_l2_top", lambda *a, **k: _book())
        om.exchange.market_open = MagicMock(return_value=_fill("100.0"))
        before = int(time.time() * 1000)
        assert om.execute_entry(_signal(), size_usd=100.0)
        ec = om.positions["BTC"].entry_cost
        from monitoring.fills import iso_to_ms
        assert iso_to_ms(ec["entry_decision_time_utc"]) >= before - 1000
        assert ec["entry_price_candle_close_utc"] is None

    def test_spot_scan_sets_decision_clock_and_candle_close(self, monkeypatch):
        import pandas as pd
        from strategy import spot_strategy as ss
        strat = object.__new__(ss.SpotStrategy)
        strat._universe = MagicMock()
        strat._universe.iter_assets = MagicMock(return_value=iter([("BTC", {})]))
        strat._order_manager = None
        strat._passes_funding = lambda ctx: True
        strat._ctx_metrics = lambda ctx: (100.0, 1e9, -3.0)
        strat._passes_volume = lambda a, c: True
        n = ss.MIN_BARS_NEEDED
        strat._fetch_5m_candles = lambda a: pd.DataFrame({"close": [1.0] * n})
        open_ms = 1_700_000_000_000
        details = {"conds": {k: True for k in ("below_ema60", "ema_fast_below_slow", "green",
                                               "stoch_xover", "macd_turn", "vol_burst")},
                   "close": 99.5, "ema_fast": 1, "ema_slow": 2, "stoch_k": 10,
                   "stoch_d": 9, "macd_hist": 0.1, "drop_pct": -3, "vol_ratio": 3,
                   "ts_ms": open_ms}
        monkeypatch.setattr(ss, "evaluate_entry", lambda df: (True, details))
        monkeypatch.setattr(ss, "CANDLE_FETCH_INTER_CALL_SLEEP_SEC", 0)
        before = int(time.time() * 1000)
        [sig] = strat.scan()
        assert sig.price == 99.5 and sig.timestamp_ms == open_ms   # unchanged
        assert sig.price_candle_close_ms == open_ms + 300_000      # 5m candle close
        assert sig.decided_at_ms >= before
