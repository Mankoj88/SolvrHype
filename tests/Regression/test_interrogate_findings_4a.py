"""Repros from the adversarial review of 7c7824d, defect 1: a lagging exit
attributed to the next one, and a lagging TP merged with a stop."""
import sqlite3
import time as _time

import pytest

from monitoring.health import HealthMonitor
from tests.fake_hl import FEE_RATE
from tests.om_harness import harness  # noqa: F401

SIDES = [pytest.param(True, id="long"), pytest.param(False, id="short")]


def _tp1(is_long):
    return 102.5 if is_long else 97.5


def _later(h, minutes=10):
    base = _time.time()
    later = base + minutes * 60
    h.monkeypatch.setattr("time.time", lambda: later)


def _closes(h, coin, is_long):
    d = "Close Long" if is_long else "Close Short"
    return [f for f in h.fake.fills if f["coin"] == coin and f["dir"] == d]


def _summary(h, coin="BTC"):
    return [(r["exit_reason"], r["size_coin"], r["exit_price"], r["exit_price_source"],
             r["fees_usd"]) for r in h.rows(coin)]


def _size_ok(h, coin="BTC"):
    pos = h.om.positions.get(coin)
    exch = abs(h.fake.szi(coin))
    return (pos is None and exch == 0) or (pos is not None and
                                          abs(pos.remaining_size_coin - exch) < 1e-9)


def _reveal_one(h, coin):
    hid = sorted(t for t in h.fake.hidden
                 if any(f["tid"] == t and f["coin"] == coin for f in h.fake.fills))
    h.fake.hidden.discard(hid[0])


# 1. three fills, TP, revealed one at a time
@pytest.mark.parametrize("is_long", SIDES)
def test_tp_three_fills_progressive(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"], h.fake.lag["BTC"] = 3, 1
    h.fake.set_mid("BTC", _tp1(is_long))
    h.cycle()
    h.fake.split["BTC"] = 1
    assert _size_ok(h)
    _reveal_one(h, "BTC")
    h.cycle()
    _reveal_one(h, "BTC")
    h.cycle()
    h.cycle()
    rows = h.rows("BTC")
    assert len(rows) == 1, _summary(h)
    assert rows[0]["size_coin"] == pytest.approx(0.5)
    assert rows[0]["exit_price_source"] == "fills", _summary(h)
    assert _size_ok(h)


# 2. hard stop, three fills, revealed one at a time, price stays past the stop
@pytest.mark.parametrize("is_long", SIDES)
def test_hard_stop_three_fills_price_stays_past_stop(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"], h.fake.lag["BTC"] = 3, 1
    px = 98.0 if is_long else 102.0
    h.fake.set_mid("BTC", px)
    h.fake.trigger_stops("BTC")
    h.fake.split["BTC"] = 1
    h.cycle()
    _reveal_one(h, "BTC")
    h.cycle()
    _reveal_one(h, "BTC")
    h.cycle()
    _later(h)
    h.cycle()
    assert "BTC" not in h.om.positions
    rows = h.rows("BTC")
    assert len(rows) == 1, _summary(h)
    assert rows[0]["size_coin"] == pytest.approx(1.0)
    assert rows[0]["exit_reason"] == "sl_exchange", _summary(h)
    assert len(h.tax_rows()) == 1
    assert HealthMonitor().daily_pnl_usd == pytest.approx(rows[0]["pnl_usd"])
    assert h.fake.sold("BTC", closing_long=is_long) == pytest.approx(1.0)


# 3. TP lagging, then hard stop lagging, revealed together
@pytest.mark.parametrize("is_long", SIDES)
def test_tp_then_hard_stop_both_lagging(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 2
    h.fake.set_mid("BTC", _tp1(is_long))
    h.cycle()                                  # TP1 0.5, half visible; BE stop placed
    assert _size_ok(h)
    h.fake.set_mid("BTC", 99.0 if is_long else 101.0)
    h.fake.trigger_stops("BTC")                # BE stop fills 0.5, half visible
    h.cycle()
    h.fake.reveal()
    h.cycle()
    _later(h)
    h.cycle()
    assert "BTC" not in h.om.positions
    s = _summary(h)
    assert len(s) == 2, s
    assert sum(r[1] for r in s) == pytest.approx(1.0), s
    assert all(r[3] == "fills" for r in s), s
    assert len(h.tax_rows()) == 2
    closes = _closes(h, "BTC", is_long)
    rows = h.rows("BTC")
    exit_fees = sum(float(f["fee"]) for f in closes)
    assert sum(r["fees_usd"] for r in rows) >= exit_fees - 1e-9


# 4. two coins, hard stops both lagging, one cycle
@pytest.mark.parametrize("is_long", SIDES)
def test_two_coins_lagging_in_one_cycle(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.open_pos("ETH", is_long=is_long)
    for c in ("BTC", "ETH"):
        h.fake.split[c], h.fake.lag[c] = 2, 1
        h.fake.set_mid(c, 98.0 if is_long else 102.0)
        h.fake.trigger_stops(c)
        h.fake.set_mid(c, 100.0)
    h.cycle()
    h.fake.reveal()
    h.cycle()
    _later(h)
    h.cycle()
    for c in ("BTC", "ETH"):
        assert c not in h.om.positions
        rows = h.rows(c)
        assert len(rows) == 1 and rows[0]["size_coin"] == pytest.approx(1.0), _summary(h, c)
    assert len(h.tax_rows()) == 2
    assert HealthMonitor().daily_pnl_usd == pytest.approx(
        sum(r["pnl_usd"] for r in h.rows()))


# 5. provisional record, then crash/restart, then reveal
@pytest.mark.parametrize("is_long", SIDES)
def test_provisional_survives_restart(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
    h.fake.set_mid("BTC", _tp1(is_long))
    h.cycle()
    assert h.om.journal["provisional"], "expected a provisional record"
    h.restart()
    h.fake.reveal()
    h.cycle()
    h.cycle()
    rows = h.rows("BTC")
    assert len(rows) == 1, _summary(h)
    assert rows[0]["exit_price_source"] == "fills"
    assert rows[0]["fees_usd"] == pytest.approx(0.5 * _tp1(is_long) * FEE_RATE)
    assert _size_ok(h)
    assert h.fake.sold("BTC", closing_long=is_long) == pytest.approx(0.5)


# 6. finished unresolved exit, then a new position in the same coin closes
@pytest.mark.parametrize("is_long", SIDES)
def test_finished_unresolved_and_new_position_same_coin(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
    h.fake.set_mid("BTC", 98.0 if is_long else 102.0)
    h.fake.trigger_stops("BTC")
    h.fake.split["BTC"] = 1
    h.fake.set_mid("BTC", 100.0)
    h.cycle()
    _later(h)
    h.cycle()                                  # past grace: unresolved, position gone
    assert "BTC" not in h.om.positions
    assert h.om.journal["unresolved"], "expected a finished unresolved snapshot"
    _later(h, 60)
    h.om._cooldown_until = {}
    h.open_pos("BTC", is_long=is_long, tp_levels=[(2.5, 1.0)])
    h.fake.set_mid("BTC", _tp1(is_long))
    h.cycle()                                  # new position closes fully at TP
    h.fake.reveal()
    _later(h, 70)
    h.cycle()
    h.cycle()
    s = _summary(h)
    assert len(s) == 2, s
    assert sorted(r[1] for r in s) == [pytest.approx(1.0), pytest.approx(1.0)], s
    with sqlite3.connect(h.db) as c:
        st = c.execute("SELECT status FROM unresolved_exits").fetchall()
    assert st == [("resolved",)], st
    assert len(h.tax_rows()) == 2


def _quiet(fn):
    try:
        fn()
    except Exception:
        pass


# 7. TP answer lost, half visible past grace -> open unresolved; then the stop fills
@pytest.mark.parametrize("is_long", SIDES)
def test_unresolved_tp_half_visible_then_stop(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
    h.fake.set_mid("BTC", _tp1(is_long))
    h.fake.fail("market_close", when="after")   # TP sells 0.5; its answer is lost
    _quiet(h.cycle)
    h.fake.split["BTC"] = 1
    h.cycle()
    _later(h)
    h.cycle()                                   # past grace: TP kept as unresolved 0.5
    pos = h.om.positions["BTC"]
    assert pos.unresolved_key and pos.remaining_size_coin == pytest.approx(0.5)
    _later(h, 20)
    h.fake.set_mid("BTC", 98.0 if is_long else 102.0)
    h.fake.trigger_stops("BTC")                 # the stop closes the other 0.5
    h.fake.set_mid("BTC", 100.0)
    h.cycle()
    h.fake.reveal()                             # the TP's second fill shows
    _later(h, 30)
    h.cycle()
    h.cycle()
    s = _summary(h)
    with sqlite3.connect(h.db) as c:
        st = c.execute("SELECT status FROM unresolved_exits").fetchall()
    print(s, st)
    assert sum(r[1] for r in s) == pytest.approx(1.0), s
    assert st == [("resolved",)], (s, st)
    assert len(s) == 2, s


# 8. finished unresolved, restart, then reveal
@pytest.mark.parametrize("is_long", SIDES)
def test_finished_unresolved_restart_then_reveal(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
    h.fake.set_mid("BTC", 98.0 if is_long else 102.0)
    h.fake.trigger_stops("BTC")
    h.fake.set_mid("BTC", 100.0)
    h.cycle()
    _later(h)
    h.cycle()
    assert "BTC" not in h.om.positions
    h.restart()
    h.fake.reveal()
    h.cycle()
    rows = h.rows("BTC")
    assert len(rows) == 1 and rows[0]["size_coin"] == pytest.approx(1.0), _summary(h)
    assert rows[0]["exit_reason"] == "sl_exchange", _summary(h)
    assert HealthMonitor().daily_pnl_usd == pytest.approx(rows[0]["pnl_usd"])
    assert len(h.tax_rows()) == 1


# 9. TP1 answer lost + half visible past grace (open unresolved), then TP2 with its answer
@pytest.mark.parametrize("is_long", SIDES)
def test_unresolved_tp1_then_tp2(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long, tp_levels=[(2.5, 0.5), (5.0, 0.5)])
    h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
    h.fake.set_mid("BTC", _tp1(is_long))
    h.fake.fail("market_close", when="after")
    _quiet(h.cycle)
    h.fake.split["BTC"] = 1
    h.cycle()
    _later(h)
    h.cycle()
    pos = h.om.positions["BTC"]
    assert pos.unresolved_key and pos.remaining_size_coin == pytest.approx(0.5)
    _later(h, 20)
    h.fake.set_mid("BTC", 105.0 if is_long else 95.0)
    h.cycle()                                    # TP2 sells 0.25, answer known
    h.fake.reveal()
    _later(h, 30)
    h.cycle()
    h.cycle()
    s = _summary(h)
    with sqlite3.connect(h.db) as c:
        st = c.execute("SELECT status FROM unresolved_exits").fetchall()
    print(s, st, h.fake.sold("BTC", closing_long=is_long))
    assert sum(r[1] for r in s) == pytest.approx(h.fake.sold("BTC", closing_long=is_long)), (s, st)
    assert st == [("resolved",)], (s, st)


@pytest.mark.parametrize("is_long", SIDES)
def test_unresolved_tp1_then_tp2_size(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long, tp_levels=[(2.5, 0.5), (5.0, 0.5)])
    h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
    h.fake.set_mid("BTC", _tp1(is_long))
    h.fake.fail("market_close", when="after")
    _quiet(h.cycle)
    h.fake.split["BTC"] = 1
    h.cycle()
    _later(h)
    h.cycle()
    _later(h, 20)
    h.fake.set_mid("BTC", 105.0 if is_long else 95.0)
    h.cycle()
    h.fake.reveal()
    _later(h, 30)
    h.cycle()
    h.cycle()
    pos = h.om.positions.get("BTC")
    stops = {o: t["sz"] for o, t in h.fake.triggers.items() if t["coin"] == "BTC"}
    print("bot", pos and pos.remaining_size_coin, "exch", h.fake.szi("BTC"), "stops", stops)
    assert _size_ok(h)


@pytest.mark.parametrize("is_long", SIDES)
def test_lost_tp_answer_then_stop_before_grace(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
    h.fake.set_mid("BTC", _tp1(is_long))
    h.fake.fail("market_close", when="after")
    _quiet(h.cycle)
    h.fake.split["BTC"] = 1
    h.fake.set_mid("BTC", 98.0 if is_long else 102.0)
    h.fake.trigger_stops("BTC")                  # stop sells the other 0.5, visible
    h.fake.set_mid("BTC", 100.0)
    h.cycle()
    _later(h)
    h.cycle()                                    # past grace, TP still half visible
    h.fake.reveal()
    _later(h, 20)
    h.cycle()
    h.cycle()
    s = _summary(h)
    print(s)
    assert "BTC" not in h.om.positions
    assert sorted(r[0] for r in s) == ["sl_exchange", "tp1"], s


@pytest.mark.parametrize("is_long", SIDES)
def test_control_lost_tp_answer_then_stop_no_lag(harness, is_long):
    h = harness
    h.open_pos("BTC", is_long=is_long)
    h.fake.split["BTC"] = 2
    h.fake.set_mid("BTC", _tp1(is_long))
    h.fake.fail("market_close", when="after")
    _quiet(h.cycle)
    h.fake.split["BTC"] = 1
    h.fake.set_mid("BTC", 98.0 if is_long else 102.0)
    h.fake.trigger_stops("BTC")
    h.fake.set_mid("BTC", 100.0)
    h.cycle()
    _later(h)
    h.cycle()
    s = _summary(h)
    print(s)
    assert sorted(r[0] for r in s) == ["sl_exchange", "tp1"], s
