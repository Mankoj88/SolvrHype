"""
Audit findings 4, 5 and 6 against the fake exchange (tests/fake_hl.py).

B (4)  An exit the bot did not send (a hard SL that filled between cycles or
       while the bot was down) is recorded from the exchange fill, promptly and
       once, and reaches HealthMonitor once. With no fill anywhere it becomes a
       visible unresolved record plus an alert, never an invented price.
C (5)  exit_price / pnl / tax / HealthMonitor use the fill VWAP, not the mid;
       the decision price stays in exit_decision_px. Entry fees are found even
       though entry_time_ms is stamped after the entry fill.
E (6)  Entry metadata survives a timeout or crash after market_open; a corrupt
       state file is preserved and the backup used; orphans are marked unknown
       with entry time from the fills; no position stays without a hard stop.
"""
import pytest

from monitoring.health import HealthMonitor
from strategy.base_strategy import TradeSignal
from tests.om_harness import harness  # noqa: F401  (fixture)

pytestmark = [pytest.mark.regression]

SIDES = [pytest.param(True, id="long"), pytest.param(False, id="short")]


def _past_sl(is_long):
    return 98.5 if is_long else 101.5


def _daily_pnl():
    return HealthMonitor().daily_pnl_usd


def _closes(fake):
    return [c for c in fake.calls if c[0] == "market_close"]


def _signal(is_long, asset="BTC"):
    return TradeSignal(asset=asset, price=100.0, timestamp_ms=0, reason="t",
                       indicators_snapshot={"rsi": 30},
                       strategy_type="spot" if is_long else "derivative",
                       leverage=1 if is_long else 3, is_long=is_long, sl_mode="pct")


# ----------------------------------------------------------------------- B

@pytest.mark.parametrize("is_long", SIDES)
def test_hard_sl_fill_between_cycles_is_recorded_on_the_next_cycle(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", _past_sl(is_long))
    h.fake.trigger_stops("BTC")                  # hard SL fills on the exchange
    h.fake.set_mid("BTC", 100.0)                 # a wick: back before the bot looks
    fill = h.fake.fills[-1]

    h.cycle()
    h.cycle()

    [row] = h.rows("BTC")
    assert row["exit_price"] == pytest.approx(float(fill["px"]))
    assert row["size_coin"] == pytest.approx(1.0)
    assert row["exit_price_source"] == "fills" and row["exit_reason"] == "sl_exchange"
    assert row["fees_usd"] == pytest.approx(
        sum(float(f["fee"]) for f in h.fake.fills if f["coin"] == "BTC"))
    assert _closes(h.fake) == [], "nothing to sell: the stop already closed it"
    assert "BTC" not in h.om.positions
    assert _daily_pnl() == pytest.approx(row["pnl_usd"])


@pytest.mark.parametrize("is_long", SIDES)
def test_sl_fill_while_bot_down_is_recorded_at_restart_once(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", _past_sl(is_long))
    h.fake.trigger_stops("BTC")                  # bot is down
    h.fake.set_mid("BTC", 100.0)

    h.restart()
    h.cycle()
    h.restart()

    [row] = h.rows("BTC")
    assert row["exit_price_source"] == "fills" and row["pnl_usd"] < 0
    assert len([t for t in h.tax_rows() if t["asset"] == "BTC"]) == 1
    assert _daily_pnl() == pytest.approx(row["pnl_usd"])


def test_vanished_without_fill_becomes_unresolved_after_grace(harness):
    import sqlite3
    import time as _time
    h = harness
    h.open_pos("BTC")
    h.fake.positions.pop("BTC")                  # gone, and no fill explains it

    h.cycle()
    assert "BTC" in h.om.positions and h.rows("BTC") == [], "waits for the fill first"

    later = _time.time() + 10 * 60                # ten minutes on, still no fill
    h.monkeypatch.setattr("time.time", lambda: later)
    h.cycle()

    assert "BTC" not in h.om.positions
    assert h.rows("BTC") == [], "no invented price"
    with sqlite3.connect(h.db) as c:
        assert c.execute("SELECT asset, status FROM unresolved_exits").fetchall() \
            == [("BTC", "open")]
    assert any("no matching exchange fill" in str(c.args[0]) or "unresolved" in
               str(c.args[0]).lower() for c in h.alert.call_args_list)
    assert _daily_pnl() == 0.0


# ----------------------------------------------------------------------- C

@pytest.mark.parametrize("is_long", SIDES)
def test_exit_price_pnl_tax_and_health_use_the_fill_vwap(harness, is_long):
    h = harness
    h.fake.slippage["BTC"] = 0.002
    h.open_pos("BTC", is_long=is_long)
    entry_px = float(h.fake.fills[-1]["px"])
    h.om.positions["BTC"].entry_price = entry_px
    mid = _past_sl(is_long)
    h.fake.set_mid("BTC", mid)

    h.cycle()                                     # soft SL closes at mid -/+ 0.2 %

    [row] = h.rows("BTC")
    vwap = float(h.fake.fills[-1]["px"])
    assert vwap != pytest.approx(mid)
    assert row["exit_price"] == pytest.approx(vwap)
    assert row["exit_decision_px"] == pytest.approx(mid)
    expected = (vwap - entry_px) * (1 if is_long else -1)
    assert row["pnl_usd"] == pytest.approx(expected)
    assert row["pnl_pct"] == pytest.approx(expected / entry_px * 100)
    [tax] = h.tax_rows()
    assert float(tax["pnl_usd"]) == pytest.approx(expected, abs=1e-4)
    assert float(tax["amount_usd"]) == pytest.approx(vwap, abs=1e-4)
    assert _daily_pnl() == pytest.approx(expected)


def test_fill_history_unreadable_uses_the_order_answer_and_says_so(harness):
    h = harness
    h.fake.slippage["BTC"] = 0.002
    h.open_pos("BTC")
    h.fake.set_mid("BTC", 98.5)
    h.fake.fail("user_fills_by_time", times=99)

    h.cycle()

    [row] = h.rows("BTC")
    assert row["exit_price"] == pytest.approx(float(h.fake.fills[-1]["px"]))
    assert row["exit_price_source"] == "response"
    assert "fee=estimate" in (row["notes"] or "")


def test_entry_fee_counted_though_entry_time_is_stamped_after_the_fill(harness):
    h = harness
    pos = h.open_pos("BTC")
    entry_fill = next(f for f in h.fake.fills if f["dir"] == "Open Long")
    entry_fill["time"] = pos.entry_time_ms - 1500  # fill lands before the stamp
    h.fake.set_mid("BTC", 98.5)

    h.cycle()

    [row] = h.rows("BTC")
    assert row["fees_usd"] == pytest.approx(
        sum(float(f["fee"]) for f in h.fake.fills if f["coin"] == "BTC"))
    assert "entry_fee=estimate" not in (row["notes"] or "")


# ----------------------------------------------------------------------- E

def _assert_protected(h, coin, is_long, size):
    pos = h.om.positions[coin]
    assert pos.sl_oid in h.fake.triggers, "position without a resting hard stop"
    t = h.fake.triggers[pos.sl_oid]
    assert t["coin"] == coin and t["is_buy"] is (not is_long)
    assert t["sz"] == pytest.approx(size)


@pytest.mark.parametrize("is_long", SIDES)
def test_timeout_after_market_open_fill_keeps_metadata_and_stop(harness, is_long):
    h = harness
    h.fake.fail("market_open", when="after")
    h.om.execute_entry(_signal(is_long), 50.0)
    h.cycle()

    size = abs(h.fake.szi("BTC"))
    pos = h.om.positions["BTC"]
    assert pos.strategy_type == ("spot" if is_long else "derivative")
    assert pos.leverage == (1 if is_long else 3) and pos.is_long is is_long
    assert pos.indicators_snapshot == {"rsi": 30} and pos.origin != "orphan"
    _assert_protected(h, "BTC", is_long, size)
    assert len([c for c in h.fake.calls if c[0] == "market_open"]) == 1


@pytest.mark.parametrize("is_long", SIDES)
def test_crash_after_market_open_fill_recovers_at_restart(harness, is_long):
    h = harness
    h.fake.fail("market_open", when="after", exc=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        h.om.execute_entry(_signal(is_long), 50.0)

    h.restart()

    size = abs(h.fake.szi("BTC"))
    pos = h.om.positions["BTC"]
    assert pos.indicators_snapshot == {"rsi": 30}, "entry metadata lost"
    assert pos.strategy_type == ("spot" if is_long else "derivative")
    assert pos.leverage == (1 if is_long else 3)
    assert pos.entry_price == pytest.approx(100.0) and pos.entry_size_coin == size
    _assert_protected(h, "BTC", is_long, size)
    assert len([c for c in h.fake.calls if c[0] == "market_open"]) == 1


def test_timeout_before_send_leaves_no_intent_behind(harness):
    h = harness
    h.fake.fail("market_open", when="before")
    assert h.om.execute_entry(_signal(True), 50.0) is False
    h.cycle()
    assert h.om.positions == {} and h.fake.szi("BTC") == 0
    # "never seen" right after a timeout may be an order still in flight: the
    # intent is kept through the grace period, then dropped.
    import time as _time
    later = _time.time() + 10 * 60
    h.monkeypatch.setattr("time.time", lambda: later)
    h.cycle()
    assert h.om.journal["pending_entries"] == {}
    assert h.om.execute_entry(_signal(True), 50.0) is True   # nothing left blocking it


def test_corrupt_state_is_preserved_and_backup_restored(harness):
    h = harness
    h.open_pos("BTC")
    h.state.write_text("{ not json", encoding="utf-8")

    om = h.restart()

    assert "BTC" in om.positions
    kept = list(h.tmp.glob("positions_state.json.corrupt-*"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "{ not json"
    assert any("unreadable" in str(c.args[0]) for c in h.alert.call_args_list)


@pytest.mark.parametrize("is_long", SIDES)
def test_orphan_is_marked_unknown_with_entry_time_from_its_fill(harness, is_long):
    h = harness
    fill = h.fake.open_external("ETH", is_long, 2.0, 100.0, leverage=3)
    fill["time"] -= 3_600_000                     # opened an hour ago

    h.restart()

    pos = h.om.positions["ETH"]
    assert pos.entry_time_ms == fill["time"], "entry time invented"
    assert pos.leverage == 3 and pos.is_long is is_long
    assert pos.origin == "orphan"
    _assert_protected(h, "ETH", is_long, 2.0)
    h.fake.set_mid("ETH", 90.0 if is_long else 110.0)
    h.cycle()
    [row] = h.rows("ETH")
    assert row["strategy_type"] == "unknown"


def test_stop_rejected_at_entry_is_placed_on_the_next_cycle(harness):
    h = harness
    h.fake.fail("order", when="before", times=99)  # every hard-SL try at entry fails
    assert h.om.execute_entry(_signal(True), 50.0) is True
    assert h.om.positions["BTC"].sl_oid is None
    h.fake._faults.clear()                          # the exchange accepts orders again

    h.cycle()

    _assert_protected(h, "BTC", True, abs(h.fake.szi("BTC")))
