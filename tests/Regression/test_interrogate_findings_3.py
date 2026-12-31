"""Repros from the third adversarial review (partial TP, full close, multi-asset).

Each test failed on the reviewed diff and states the behaviour the spec needs:
fills are attributed to exits by order, never blended or counted twice."""
import sqlite3
import time as _time

import pytest

from tests.om_harness import harness  # noqa: F401

SIDES = [pytest.param(True, id="long"), pytest.param(False, id="short")]


def _tp1_mid(is_long):
    return 102.5 if is_long else 97.5


def _past_sl(is_long):
    return 98.0 if is_long else 102.0


def _cycle_safely(h):
    try:
        h.cycle()
    except Exception:
        pass


@pytest.mark.parametrize("is_long", SIDES)
def test_A_tp_unknown_then_hard_sl_are_two_records(harness, is_long):
    """Partial TP answer is lost (sold on exchange), then the hard SL fires
    before the next cycle. Two distinct exits: tp1 (0.5) and the stop (0.5)."""
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.set_mid("BTC", _tp1_mid(is_long))
    h.fake.fail("market_close", when="after")
    _cycle_safely(h)                              # TP1 sells 0.5, answer lost
    assert h.om.positions["BTC"].pending_exit is not None
    h.fake.set_mid("BTC", _past_sl(is_long))
    h.fake.trigger_stops("BTC")                   # hard SL sells the other 0.5
    h.fake.set_mid("BTC", 100.0)
    _cycle_safely(h)
    _cycle_safely(h)
    rows = h.rows("BTC")
    print("\nROWS:", [(r["exit_reason"], r["size_coin"], r["exit_price"], r["side"])
                      for r in rows])
    assert len(rows) == 2, "TP exit and stop exit merged into one record"
    by_reason = {r["exit_reason"]: r for r in rows}
    assert sorted(by_reason) == ["sl_exchange", "tp1"]
    assert by_reason["tp1"]["size_coin"] == pytest.approx(0.5)
    assert by_reason["sl_exchange"]["size_coin"] == pytest.approx(0.5)
    assert by_reason["tp1"]["exit_price"] == pytest.approx(_tp1_mid(is_long), rel=0.01)
    assert by_reason["sl_exchange"]["exit_price"] == pytest.approx(_past_sl(is_long), rel=0.01)
    assert all(r["exit_price_source"] == "fills" for r in rows)
    assert "BTC" not in h.om.positions


def test_D_late_fill_after_unresolved_is_folded_into_next_tp(harness, monkeypatch):
    """0.3 leaves the exchange (hard SL partial-like) but the fill history lags
    past the grace window -> unresolved record. The fill then shows up. TP1
    later sells 0.35 of the remaining 0.7. The TP1 record must be 0.35, and
    the position must keep 0.35 under management."""
    h = harness
    h.open_pos("BTC")
    real = h.fake.user_fills_by_time
    hidden = set()

    def lagging(addr, start, end=None, aggregate_by_time=False):
        return [f for f in real(addr, start, end) if f["tid"] not in hidden]
    monkeypatch.setattr(h.fake, "user_fills_by_time", lagging)

    # 0.3 sold by something the bot did not send (manual reduce on the exchange)
    h.fake.market_close("BTC", sz=0.3)
    hidden.add(h.fake.fills[-1]["tid"])
    h.cycle()
    later = _time.time() + 10 * 60
    monkeypatch.setattr("time.time", lambda: later)
    h.cycle()
    with sqlite3.connect(h.db) as c:
        print("\nUNRESOLVED:", c.execute("SELECT size_coin FROM unresolved_exits").fetchall())
    assert h.om.positions["BTC"].remaining_size_coin == pytest.approx(0.7)

    hidden.clear()                                # fill history catches up
    h.cycle()
    h.fake.set_mid("BTC", 102.5)
    h.cycle()                                      # TP1: sells 50% of 0.7
    rows = h.rows("BTC")
    print("ROWS:", [(r["exit_reason"], r["size_coin"], r["notes"]) for r in rows])
    print("exchange szi:", h.fake.szi("BTC"), "managed remaining:",
          h.om.positions.get("BTC") and h.om.positions["BTC"].remaining_size_coin)
    print("resting stops:", h.fake.triggers)
    h.cycle(); h.cycle()
    print("after 2 more cycles: managed", h.om.positions["BTC"].remaining_size_coin,
          "exchange", h.fake.szi("BTC"), "stops", h.fake.triggers)
    tp = [r for r in rows if r["exit_reason"] == "tp1"]
    late = [r for r in rows if r["exit_reason"] != "tp1"]
    assert len(tp) == 1 and tp[0]["size_coin"] == pytest.approx(0.35), \
        "TP1 record includes the old fill"
    assert len(late) == 1 and late[0]["size_coin"] == pytest.approx(0.3)
    with sqlite3.connect(h.db) as c:
        assert c.execute("SELECT status FROM unresolved_exits").fetchall() == [("resolved",)]
    assert h.om.positions["BTC"].remaining_size_coin == pytest.approx(h.fake.szi("BTC"))
    assert [t["sz"] for t in h.fake.triggers.values()] == [pytest.approx(0.35)]


def test_E_two_assets_hard_sl_and_tp_same_cycle(harness):
    h = harness
    h.open_pos("BTC", is_long=True)
    h.open_pos("ETH", is_long=False)
    h.fake.set_mid("BTC", 98.0)
    h.fake.trigger_stops("BTC")
    h.fake.set_mid("ETH", 97.5)
    h.cycle()
    h.cycle()
    rows = h.rows()
    print("\nROWS:", [(r["asset"], r["exit_reason"], r["size_coin"]) for r in rows])
    assert sorted((r["asset"], r["exit_reason"]) for r in rows) == \
        [("BTC", "sl_exchange"), ("ETH", "tp1")]


@pytest.mark.parametrize("is_long", SIDES)
def test_F_full_close_partial_fills_recorded_once(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.fill_fraction["BTC"] = 0.5
    h.fake.set_mid("BTC", _past_sl(is_long))
    _cycle_safely(h)
    _cycle_safely(h)
    _cycle_safely(h)
    rows = h.rows("BTC")
    sold = h.fake.sold("BTC", closing_long=is_long)
    print("\nROWS:", [(r["exit_reason"], r["size_coin"]) for r in rows], "sold", sold,
          "szi", h.fake.szi("BTC"))
    assert sum(r["size_coin"] for r in rows) == pytest.approx(sold)
    if "BTC" in h.om.positions:
        assert h.om.positions["BTC"].remaining_size_coin == pytest.approx(abs(h.fake.szi("BTC")))
