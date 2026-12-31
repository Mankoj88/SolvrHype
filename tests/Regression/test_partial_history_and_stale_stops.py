"""PR 5 follow-up defects, long and short, on the fake exchange.

1. Partially visible fill history: an order filled in two pieces, of which the
   history shows only the first for a while. The exit must be recorded once,
   at its full size, VWAP and fee, and the managed size must match the
   exchange. Covered for a partial TP, a full close, the hard stop, and a
   restart between the two fills becoming visible.

2. Stale stop: after a full close that the stop did not make (last TP, max
   hold, slippage rollback, soft SL) the position's own stop must be cancelled,
   retried from durable state when the cancel fails, never adopted by a new
   position in the same coin, and orders the bot did not place are left alone.
"""
import time as _time

import pytest

import execution.order_manager as om_mod
from monitoring.health import HealthMonitor
from strategy.base_strategy import TradeSignal
from tests.fake_hl import FEE_RATE
from tests.om_harness import harness  # noqa: F401  (fixture)

pytestmark = [pytest.mark.regression]

SIDES = [pytest.param(True, id="long"), pytest.param(False, id="short")]


def _tp1(is_long):
    return 102.5 if is_long else 97.5


def _past_sl(is_long):
    return 98.5 if is_long else 101.5


def _later(h, minutes=10):
    later = _time.time() + minutes * 60
    h.monkeypatch.setattr("time.time", lambda: later)


def _quiet(fn):
    try:
        fn()
    except Exception:
        pass


def _assert_one_complete_row(h, reason, size, px, is_long):
    rows = h.rows("BTC")
    assert len(rows) == 1, [(r["exit_reason"], r["size_coin"]) for r in rows]
    r = rows[0]
    assert r["exit_reason"] == reason
    assert r["size_coin"] == pytest.approx(size)
    assert r["exit_price"] == pytest.approx(px)
    closes = [f for f in h.fake.fills if f["coin"] == "BTC"
              and f["dir"] == ("Close Long" if is_long else "Close Short")]
    assert r["fees_usd"] >= sum(float(f["fee"]) for f in closes) - 1e-9
    assert r["exit_price_source"] == "fills"
    assert len([t for t in h.tax_rows() if t["asset"] == "BTC"]) == 1
    return r


def _assert_size_matches(h):
    pos = h.om.positions.get("BTC")
    exch = abs(h.fake.szi("BTC"))
    if pos is None:
        assert exch == 0
    else:
        assert pos.remaining_size_coin == pytest.approx(exch)


# ---------------------------------------------------------------- defect 1

@pytest.mark.parametrize("is_long", SIDES)
def test_tp_with_half_visible_history_is_one_full_row(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
    h.fake.set_mid("BTC", _tp1(is_long))
    h.cycle()                                   # TP1: 0.50 in two fills, one visible
    _assert_size_matches(h)
    h.fake.reveal()
    h.cycle()
    h.cycle()
    _assert_size_matches(h)
    r = _assert_one_complete_row(h, "tp1", 0.5, _tp1(is_long), is_long)
    assert r["fees_usd"] == pytest.approx(0.5 * _tp1(is_long) * FEE_RATE)
    assert HealthMonitor().daily_pnl_usd == 0           # a partial TP is not a close


@pytest.mark.parametrize("is_long", SIDES)
def test_full_close_with_half_visible_history_is_one_full_row(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
    h.fake.set_mid("BTC", _past_sl(is_long))
    h.cycle()                                   # soft SL: 1.0 in two fills, one visible
    h.fake.reveal()
    h.cycle()
    _later(h)
    h.cycle()
    assert "BTC" not in h.om.positions
    r = _assert_one_complete_row(h, "sl", 1.0, _past_sl(is_long), is_long)
    assert HealthMonitor().daily_pnl_usd == pytest.approx(r["pnl_usd"])


@pytest.mark.parametrize("is_long", SIDES)
def test_hard_stop_with_half_visible_history_is_one_full_row(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
    h.fake.set_mid("BTC", 98.0 if is_long else 102.0)
    h.fake.trigger_stops("BTC")
    h.fake.set_mid("BTC", 100.0)
    h.cycle()
    h.fake.reveal()
    h.cycle()
    _later(h)
    h.cycle()
    assert "BTC" not in h.om.positions
    r = _assert_one_complete_row(h, "sl_exchange", 1.0, 98.0 if is_long else 102.0, is_long)
    assert HealthMonitor().daily_pnl_usd == pytest.approx(r["pnl_usd"])
    import sqlite3
    with sqlite3.connect(h.db) as c:
        assert c.execute("SELECT COUNT(*) FROM unresolved_exits").fetchone()[0] == 0


@pytest.mark.parametrize("is_long", SIDES)
def test_restart_between_the_two_fills_is_one_full_row(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
    h.fake.set_mid("BTC", _tp1(is_long))
    h.fake.fail("market_close", when="after")   # the TP sells; its answer is lost
    _quiet(h.cycle)
    h.restart()                                  # only the first fill is visible
    h.cycle()                                    # no answer: wait for the rest, never resell
    assert h.fake.sold("BTC", closing_long=is_long) == pytest.approx(0.5)
    assert h.rows("BTC") == []                   # no partial row that would lose the rest
    h.fake.reveal()
    h.cycle()
    h.cycle()
    _assert_size_matches(h)
    assert h.fake.sold("BTC", closing_long=is_long) == pytest.approx(0.5)  # no second sale
    _assert_one_complete_row(h, "tp1", 0.5, _tp1(is_long), is_long)


@pytest.mark.parametrize("is_long", SIDES)
def test_late_fill_past_grace_completes_one_record(harness, is_long):
    """The second fill shows only after the unresolved grace: still one row
    for the exit, the unresolved record resolved, the size counted once."""
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
    h.fake.set_mid("BTC", 98.0 if is_long else 102.0)
    h.fake.trigger_stops("BTC")
    h.fake.set_mid("BTC", 100.0)
    h.cycle()
    _later(h)
    h.cycle()                                    # past grace, still half visible
    h.fake.reveal()
    _later(h, 20)
    h.cycle()
    rows = h.rows("BTC")
    assert len(rows) == 1 and rows[0]["size_coin"] == pytest.approx(1.0), \
        [(r["exit_reason"], r["size_coin"]) for r in rows]
    import sqlite3
    with sqlite3.connect(h.db) as c:
        assert c.execute("SELECT status FROM unresolved_exits").fetchall() in ([], [("resolved",)])


# ---------------------------------------------------------------- defect 2

def _btc_stops(h):
    return {o: t for o, t in h.fake.triggers.items() if t["coin"] == "BTC"}


@pytest.mark.parametrize("is_long", SIDES)
def test_last_tp_full_close_cancels_the_stop(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long, tp_levels=[(2.5, 1.0)])
    h.fake.set_mid("BTC", _tp1(is_long))
    h.cycle()
    assert "BTC" not in h.om.positions and h.fake.szi("BTC") == 0
    assert _btc_stops(h) == {}


@pytest.mark.parametrize("is_long", SIDES)
def test_max_hold_full_close_cancels_the_stop(harness, is_long):
    h = harness
    pos = h.open_pos("BTC", is_long=is_long)
    pos.entry_time_ms -= 1000 * 3600_000
    h.om._psar_favors_hold = lambda p: False
    h.cycle()
    assert "BTC" not in h.om.positions and h.fake.szi("BTC") == 0
    assert h.rows("BTC")[0]["exit_reason"].startswith("max_hold")
    assert _btc_stops(h) == {}


def _signal(is_long):
    return TradeSignal(asset="BTC", price=100.0, timestamp_ms=0, reason="t",
                       indicators_snapshot={"rsi": 30},
                       strategy_type="spot" if is_long else "derivative",
                       leverage=1 if is_long else 3, is_long=is_long, sl_mode="pct")


@pytest.mark.parametrize("is_long", SIDES)
def test_slippage_rollback_leaves_no_stop(harness, is_long):
    h = harness
    h.fake.slippage["BTC"] = 0.02
    assert h.om.execute_entry(_signal(is_long), 50.0) is False
    h.cycle()
    assert h.fake.szi("BTC") == 0 and "BTC" not in h.om.positions
    assert h.rows("BTC")[0]["exit_reason"] == "slippage_rollback"
    assert _btc_stops(h) == {}


@pytest.mark.parametrize("is_long", SIDES)
def test_failed_cancel_is_retried_from_disk_after_restart(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.fail("cancel", when="before", times=3)
    h.fake.set_mid("BTC", _past_sl(is_long))
    h.cycle()
    assert "BTC" not in h.om.positions
    h.restart()
    h.fake._faults.clear()
    h.cycle()
    assert _btc_stops(h) == {}
    h.cycle()
    assert [c for c in h.fake.calls if c[0] == "cancel"][-1][1][0] == "BTC"


@pytest.mark.parametrize("is_long", SIDES)
def test_stop_already_gone_counts_as_cancelled(harness, is_long):
    h = harness
    pos = h.open_pos("BTC", is_long=is_long)
    h.fake.triggers.pop(pos.sl_oid)               # gone on the exchange already
    h.fake.set_mid("BTC", _past_sl(is_long))
    h.cycle()
    n = len([c for c in h.fake.calls if c[0] == "cancel"])
    h.cycle()
    h.cycle()
    assert len([c for c in h.fake.calls if c[0] == "cancel"]) == n, "no endless retry"


@pytest.mark.parametrize("is_long", SIDES)
def test_stale_stop_is_never_the_stop_of_a_new_position(harness, is_long):
    h = harness
    old = h.open_pos("BTC", is_long=is_long).sl_oid
    h.fake.fail("cancel", when="before", times=99)
    h.fake.set_mid("BTC", _past_sl(is_long))
    h.cycle()
    assert old in h.fake.triggers                 # the cancel keeps failing
    h.fake.set_mid("BTC", 100.0)
    h.om._cooldown_until = {}
    h.om.execute_entry(_signal(is_long), 50.0)    # a new position in the same coin
    h.restart()
    h.cycle()
    if h.fake.szi("BTC") != 0:
        assert old not in h.fake.triggers, "a stale stop rests beside a new position"
        assert h.om.positions["BTC"].sl_oid != old
    assert old not in [f["oid"] for f in h.fake.fills]


@pytest.mark.parametrize("is_long", SIDES)
def test_orphan_in_same_coin_does_not_adopt_a_stale_stop(harness, is_long):
    h = harness
    old = h.open_pos("BTC", is_long=is_long).sl_oid
    h.fake.fail("cancel", when="before", times=99)
    h.fake.set_mid("BTC", _past_sl(is_long))
    h.cycle()
    assert old in h.fake.triggers
    h.fake.open_external("BTC", is_long, 1.0, 100.0)
    h.restart()
    pos = h.om.positions.get("BTC")
    assert pos is not None and pos.sl_oid != old


def test_stops_the_bot_did_not_place_are_never_cancelled(harness):
    h = harness
    h.open_pos("BTC", is_long=True)
    foreign_btc = h.fake.place_foreign_stop("BTC", False, 0.1, 90.0)
    foreign_eth = h.fake.place_foreign_stop("ETH", False, 0.1, 90.0)
    h.fake.set_mid("BTC", _past_sl(True))
    h.cycle()
    h.cycle()
    assert foreign_btc in h.fake.triggers and foreign_eth in h.fake.triggers
    cancelled = {c[1][1] for c in h.fake.calls if c[0] == "cancel"}
    assert foreign_btc not in cancelled and foreign_eth not in cancelled
