"""
Trade-observability persistence (no trading-behavior change).

On every exit the trades row carries, end to end:
  * indicators_snapshot  captured at entry, persisted (NOT NULL)
  * fees_usd             actual fees from the exchange fills when they exist,
                         else the taker-rate estimate (DRY_RUN / no fills)
  * mfe_pct / mae_pct    max favorable / adverse excursion seen while open

Fee-attribution invariant: SUM(fees_usd) over a position's rows (partials +
final) equals its round-trip total, entry included, never double counted.
Each exit also logs one "FEE <asset>: source=actual|estimate" line.
"""
import json
from contextlib import contextmanager

import pytest
from loguru import logger

import execution.order_manager as om_mod
from config import TAKER_FEE_RATE
from tests.om_harness import build_om, harness  # noqa: F401  (fixture)
from tests.fake_hl import FakeHL

pytestmark = [pytest.mark.regression]


@contextmanager
def _capture_info():
    msgs = []
    sink_id = logger.add(lambda m: msgs.append(m.record["message"]), level="INFO")
    try:
        yield msgs
    finally:
        logger.remove(sink_id)


@pytest.fixture
def dry(harness, monkeypatch):
    """The same harness in DRY_RUN: no exchange call, no fills, estimate fees."""
    monkeypatch.setattr(om_mod, "DRY_RUN", True)
    return harness


def _dry_position(h, **overrides):
    from execution.order_manager import Position
    base = dict(asset="SOL", entry_price=150.0, entry_size_coin=0.27, entry_size_usd=40.5,
                entry_time_ms=1_746_612_000_000, tp_levels_remaining=[],
                indicators_snapshot={"rsi": 22.5, "macd_hist": -0.13, "ema_fast": 149.0},
                max_favorable_pct=3.4, max_adverse_pct=-1.2)
    base.update(overrides)
    pos = Position(**base)
    h.om.positions["SOL"] = pos
    return pos


def test_full_close_persists_indicators_fees_and_mfe_mae(dry):
    pos = _dry_position(dry)
    assert dry.om._close_full_position("SOL", "tp2", 155.0)
    [row] = dry.rows()
    assert json.loads(row["indicators_snapshot"])["rsi"] == 22.5
    expected_fee = 0.27 * 155.0 * TAKER_FEE_RATE + pos.entry_size_usd * TAKER_FEE_RATE
    assert row["fees_usd"] == pytest.approx(expected_fee)
    assert row["mfe_pct"] == pytest.approx(3.4)
    assert row["mae_pct"] == pytest.approx(-1.2)
    assert row["exit_price_source"] == "simulated"


def test_fee_attribution_sums_to_roundtrip_across_partial_and_full(dry):
    pos = _dry_position(dry, tp_levels_remaining=[(1.0, 0.5, None), (2.0, 1.0, None)])
    assert dry.om._execute_partial_tp("SOL", 0.5, 1.0, 153.0, is_last_tp=False)
    assert dry.om._close_full_position("SOL", "tp2", 155.0)
    rows = dry.rows()
    assert len(rows) == 2
    sold = [r["size_coin"] for r in rows]
    assert sum(sold) == pytest.approx(0.27)
    expected = (sold[0] * 153.0 + sold[1] * 155.0) * TAKER_FEE_RATE \
        + pos.entry_size_usd * TAKER_FEE_RATE
    assert sum(r["fees_usd"] for r in rows) == pytest.approx(expected)
    for r in rows:
        assert r["indicators_snapshot"] is not None
        assert r["mfe_pct"] == pytest.approx(3.4)


@pytest.mark.parametrize("is_long", [True, False])
def test_actual_fees_from_fills_sum_to_roundtrip(harness, is_long):
    """Live: every row's fee comes from the exchange fills; together they are
    exactly the entry fee plus every exit fee (other coins ignored)."""
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.open_pos("ETH", is_long=is_long)                   # other coin: must not count
    h.fake.set_mid("BTC", 102.5 if is_long else 97.5)    # TP1
    h.cycle()
    h.fake.set_mid("BTC", 98.0 if is_long else 102.0)    # stop the rest
    h.cycle()
    rows = h.rows("BTC")
    assert len(rows) == 2 and "BTC" not in h.om.positions
    fill_fees = sum(float(f["fee"]) for f in h.fake.fills if f["coin"] == "BTC")
    assert sum(r["fees_usd"] for r in rows) == pytest.approx(fill_fees)
    assert all(r["exit_price_source"] == "fills" for r in rows)


def test_no_fills_logs_source_estimate(dry):
    _dry_position(dry)
    with _capture_info() as msgs:
        dry.om._close_full_position("SOL", "tp2", 155.0)
    fee_logs = [m for m in msgs if m.startswith("FEE SOL:")]
    assert len(fee_logs) == 1, fee_logs
    assert "source=estimate" in fee_logs[0] and "kind=full" in fee_logs[0]
    assert "tp_hits=0" in fee_logs[0]


def test_fills_log_source_actual(harness):
    h = harness
    h.open_pos("BTC")
    h.fake.set_mid("BTC", 98.0)
    with _capture_info() as msgs:
        h.cycle()
    fee_logs = [m for m in msgs if m.startswith("FEE BTC:")]
    assert len(fee_logs) == 1, fee_logs
    assert "source=actual" in fee_logs[0]


def test_partial_logs_kind_partial_and_size(dry):
    _dry_position(dry, tp_levels_remaining=[(1.0, 0.5, None), (2.0, 1.0, None)])
    with _capture_info() as msgs:
        dry.om._execute_partial_tp("SOL", 0.5, 1.0, 153.0, is_last_tp=False)
    fee_logs = [m for m in msgs if m.startswith("FEE SOL:")]
    assert len(fee_logs) == 1, fee_logs
    assert "kind=partial" in fee_logs[0] and "size_sold=0.135" in fee_logs[0]
