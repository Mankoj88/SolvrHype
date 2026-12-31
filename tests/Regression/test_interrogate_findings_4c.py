"""Repros from the adversarial review of 7c7824d: regressions and interplay
(double close count, stale exchange size blocking a stop, owner stop adopted)."""
import time as _time

import pytest

from monitoring.health import HealthMonitor
from tests.om_harness import harness  # noqa: F401

SIDES = [pytest.param(True, id="long"), pytest.param(False, id="short")]


def _later(h, minutes=10):
    later = _time.time() + minutes * 60
    h.monkeypatch.setattr("time.time", lambda: later)


def _hidden_external_reduce(h, coin, is_long, sz):
    n0 = len(h.fake.fills)
    h.fake._execute(coin, not is_long, sz, reduce_only=True, cloid=None)
    for f in h.fake.fills[n0:]:
        h.fake.hidden.add(f["tid"])


@pytest.mark.parametrize("is_long", SIDES)
def test_nonclosing_unresolved_then_normal_close_counts_close_once(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", 99.5 if is_long else 100.5)
    _hidden_external_reduce(h, "BTC", is_long, 0.5)   # 0.5 leaves at a loss, fill hidden
    h.cycle()                                          # grace starts
    _later(h, 10)
    h.cycle()                                          # -> unresolved x1 (0.5), pos open 0.5
    pos = h.om.positions["BTC"]
    assert pos.unresolved_key and pos.remaining_size_coin == pytest.approx(0.5)
    h.fake.set_mid("BTC", 98.5 if is_long else 101.5)
    h.cycle()                                          # soft SL closes the 0.5: whole exit
    assert "BTC" not in h.om.positions
    after_close = HealthMonitor().daily_pnl_usd
    h.fake.reveal()
    h.cycle()                                          # late fill of x1 resolves
    rows = h.rows("BTC")
    taxes = [t for t in h.tax_rows() if t["asset"] == "BTC"]
    print("ROWS", [(r["record_key"], r["side"], r["size_coin"], r["exit_reason"],
                    round(r["fees_usd"], 6), r["notes"]) for r in rows])
    print("TAX", [(t.get("event_type"), t.get("amount_usd"), t.get("notes")) for t in taxes])
    print("HEALTH close-only", after_close, "after resolve", HealthMonitor().daily_pnl_usd)
    closes = [t for t in taxes if t.get("event_type") == "trade_close"]
    assert len(closes) == 1, "one position, one trade_close event"
    assert HealthMonitor().daily_pnl_usd == pytest.approx(after_close), "health counted once"


@pytest.mark.parametrize("is_long", SIDES)
def test_orphan_after_closed_position_gets_stop_in_adopting_cycle(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", 98.0 if is_long else 102.0)
    h.fake.trigger_stops("BTC")                         # hard stop closes it
    h.fake.set_mid("BTC", 100.0)
    h.cycle()                                           # sync records it; _exch_seen[BTC] = 0
    assert "BTC" not in h.om.positions
    h.fake.open_external("BTC", is_long, 1.0, 100.0)    # owner opens a position by hand
    h.cycle()                                           # adopted as orphan
    pos = h.om.positions["BTC"]
    stops = {o: t for o, t in h.fake.triggers.items() if t["coin"] == "BTC"}
    print("ADOPTED sl_oid", pos.sl_oid, "triggers", stops,
          "_exch_seen", h.om.__dict__.get("_exch_seen"))
    assert pos.sl_oid is not None and stops, "adopted position left without a hard stop"


@pytest.mark.parametrize("is_long", SIDES)
def test_restart_with_owner_stop_listed_first(harness, is_long):
    """frontend_open_orders lists newest first on HL; the owner's own stop,
    placed after the bot's, is listed before it."""
    h = harness
    pos = h.open_pos("BTC", is_long=is_long)
    bot_stop = pos.sl_oid
    foreign = h.fake.place_foreign_stop("BTC", not is_long, 0.1, 90.0 if is_long else 110.0)
    h.fake.triggers = dict(sorted(h.fake.triggers.items(), reverse=True))  # newest first
    h.restart()
    print("after restart sl_oid", h.om.positions["BTC"].sl_oid, "bot", bot_stop, "foreign", foreign)
    h.fake.set_mid("BTC", 98.5 if is_long else 101.5)
    h.cycle()                                   # soft SL closes the position
    h.cycle()
    assert "BTC" not in h.om.positions
    cancelled = [c[1][1] for c in h.fake.calls if c[0] == "cancel"]
    print("cancelled", cancelled, "still resting", list(h.fake.triggers))
    assert foreign not in cancelled, "the owner's stop was cancelled"
    assert bot_stop not in h.fake.triggers, "the bot's own stop is left resting"


def _signal(is_long):
    from strategy.base_strategy import TradeSignal
    return TradeSignal(asset="BTC", price=100.0, timestamp_ms=0, reason="t",
                       indicators_snapshot={"rsi": 30},
                       strategy_type="spot" if is_long else "derivative",
                       leverage=1 if is_long else 3, is_long=is_long, sl_mode="pct")


@pytest.mark.parametrize("is_long", SIDES)
def test_unconfirmed_slippage_rollback_after_earlier_close_is_protected(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", 98.0 if is_long else 102.0)
    h.fake.trigger_stops("BTC")                      # earlier position: hard stop
    h.fake.set_mid("BTC", 100.0)
    h.cycle()                                        # recorded by sync; _exch_seen[BTC] = 0
    assert "BTC" not in h.om.positions
    h.om.__dict__["_cooldown_until"] = {}            # cooldown over
    h.fake.slippage["BTC"] = 0.02                    # bad fill -> rollback
    h.fake.fail("market_close", when="before", times=3)   # rollback close not confirmed
    assert h.om.execute_entry(_signal(is_long), 50.0) is False
    pos = h.om.positions.get("BTC")
    stops = {o: t for o, t in h.fake.triggers.items() if t["coin"] == "BTC"}
    print("szi", h.fake.szi("BTC"), "pos", pos and pos.remaining_size_coin,
          "sl_oid", pos and pos.sl_oid, "triggers", stops,
          "_exch_seen", h.om.__dict__.get("_exch_seen"))
    assert pos is not None and abs(h.fake.szi("BTC")) > 0
    assert pos.sl_oid is not None and stops, "kept in state but no hard stop"

