"""Repros from the adversarial review of 7c7824d, defect 2: stops the bot did
not place adopted and cancelled, its own stop left to close the next position."""
import pytest

from tests.om_harness import harness  # noqa: F401

SIDES = [pytest.param(True, id="long"), pytest.param(False, id="short")]


def _btc_stops(h):
    return {o: t for o, t in h.fake.triggers.items() if t["coin"] == "BTC"}


@pytest.mark.parametrize("is_long", SIDES)
def test_foreign_stop_adopted_after_be_then_cancelled_and_own_stop_left(harness, is_long):
    h = harness
    pos = h.open_pos("BTC", is_long=is_long)
    own_first = pos.sl_oid
    # The owner's own reduce-only stop on the same coin, closing side, far away.
    foreign = h.fake.place_foreign_stop("BTC", not is_long, 0.1, 80.0 if is_long else 120.0)
    h.fake.set_mid("BTC", 102.5 if is_long else 97.5)
    h.cycle()                                     # TP1 -> breakeven stop replaces own stop
    be = h.om.positions["BTC"].sl_oid
    print("own_first", own_first, "foreign", foreign, "be", be, "triggers", _btc_stops(h))
    h.restart()                                   # startup reconcile re-syncs stops
    print("after restart sl_oid", h.om.positions["BTC"].sl_oid)
    # close the rest with the soft stop (price back through breakeven)
    h.fake.set_mid("BTC", 99.5 if is_long else 100.5)
    h.cycle()
    h.cycle()
    cancelled = [c[1][1] for c in h.fake.calls if c[0] == "cancel"]
    print("flat:", h.fake.szi("BTC"), "positions:", list(h.om.positions),
          "cancelled:", cancelled, "resting:", _btc_stops(h))
    assert foreign not in cancelled, "a stop the bot did not place was cancelled"
    assert be not in _btc_stops(h), "the bot's own breakeven stop is left resting after flat"


@pytest.mark.parametrize("is_long", SIDES)
def test_be_with_failing_cancel_then_gap(harness, is_long):
    h = harness
    pos = h.open_pos("BTC", is_long=is_long)
    old = pos.sl_oid
    h.fake.fail("cancel", when="before", times=2)
    h.fake.set_mid("BTC", 102.5 if is_long else 97.5)
    h.cycle()
    be = h.om.positions["BTC"].sl_oid
    print("old", old, "be", be, "resting", _btc_stops(h), "stale", h.om.journal["stale_stops"])
    h.fake.set_mid("BTC", 95.0 if is_long else 105.0)
    h.fake.trigger_stops("BTC")
    h.fake.set_mid("BTC", 100.0)
    for _ in range(4):
        h.cycle()
    print("rows", [(r["exit_reason"], r["size_coin"]) for r in h.rows("BTC")])
    print("positions", list(h.om.positions), "szi", h.fake.szi("BTC"),
          "resting", _btc_stops(h), "stale", h.om.journal["stale_stops"])
    assert h.fake.szi("BTC") == 0 and "BTC" not in h.om.positions
    assert _btc_stops(h) == {}
    assert sum(r["size_coin"] for r in h.rows("BTC")) == pytest.approx(1.0)


@pytest.mark.parametrize("is_long", SIDES)
def test_be_stop_place_fails_leaves_no_stop(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", 102.5 if is_long else 97.5)
    h.fake.fail("order", when="before", times=5)
    h.cycle()
    print("positions", {a: (p.remaining_size_coin, p.sl_oid) for a, p in h.om.positions.items()},
          "szi", h.fake.szi("BTC"), "resting", _btc_stops(h))
    assert h.fake.szi("BTC") != 0
    assert _btc_stops(h), "open position with no stop on the exchange"


@pytest.mark.parametrize("is_long", SIDES)
def test_untracked_be_stop_closes_next_position(harness, is_long):
    from tests.Regression.test_partial_history_and_stale_stops import _signal
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.place_foreign_stop("BTC", not is_long, 0.1, 80.0 if is_long else 120.0)
    h.fake.set_mid("BTC", 102.5 if is_long else 97.5)
    h.cycle()                                     # TP1 + breakeven stop
    be = h.om.positions["BTC"].sl_oid
    h.restart()                                   # adopts the foreign stop instead
    h.fake.set_mid("BTC", 99.5 if is_long else 100.5)
    h.cycle(); h.cycle()                          # soft stop closes the rest
    assert "BTC" not in h.om.positions and h.fake.szi("BTC") == 0
    print("stale journal:", h.om.journal["stale_stops"], "resting:", _btc_stops(h))
    # new position, same coin and direction
    h.fake.set_mid("BTC", 100.0 if is_long else 100.0)
    h.om._cooldown_until = {}
    ok = h.om.execute_entry(_signal(is_long), 50.0)
    new = h.om.positions["BTC"]
    print("entered", ok, "new size", new.remaining_size_coin, "new sl_oid", new.sl_oid,
          "resting:", _btc_stops(h))
    # price ticks to the old breakeven level (well inside the new stop)
    h.fake.set_mid("BTC", 99.9 if is_long else 100.1)
    h.fake.trigger_stops("BTC")
    fired = [f for f in h.fake.fills if f.get("oid") == be]
    print("fills by old BE stop", be, ":", [(f["sz"], f["px"], f["dir"]) for f in fired],
          "szi now", h.fake.szi("BTC"))
    assert not fired, "the previous position's stop closed the new position"


@pytest.mark.parametrize("is_long", SIDES)
def test_orphan_with_owner_stop_cancels_owner_stop_on_close(harness, is_long):
    h = harness
    h.fake.open_external("BTC", is_long, 1.0, 100.0)
    owner = h.fake.place_foreign_stop("BTC", not is_long, 1.0, 90.0 if is_long else 110.0)
    h.restart()                                   # orphan adopted
    print("orphan sl_oid", h.om.positions["BTC"].sl_oid, "owner stop", owner)
    h.fake.set_mid("BTC", 50.0 if is_long else 150.0)   # far past the orphan's soft stop
    h.fake.set_mid("BTC", 95.0 if is_long else 105.0)
    h.cycle(); h.cycle()
    cancelled = [c[1][1] for c in h.fake.calls if c[0] == "cancel"]
    print("positions", list(h.om.positions), "szi", h.fake.szi("BTC"), "cancelled", cancelled)
    assert owner not in cancelled, "the owner's stop was cancelled by the bot"
