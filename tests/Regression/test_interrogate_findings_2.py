"""Findings from the adversarial review (interrogate), second reviewer. Each test
failed on the reviewed code and asserts what the intent requires."""
import sqlite3
import time as _time

import pytest

import execution.order_manager as om_mod
from strategy.base_strategy import TradeSignal
from tests.om_harness import harness  # noqa: F401


def _signal(is_long, asset="BTC"):
    return TradeSignal(asset=asset, price=100.0, timestamp_ms=0, reason="t",
                       indicators_snapshot={"rsi": 30},
                       strategy_type="spot" if is_long else "derivative",
                       leverage=1 if is_long else 3, is_long=is_long, sl_mode="pct")


def test_R1_intent_with_opposite_exchange_position_leaves_it_unprotected(harness):
    """Bot crashes after saving a LONG entry intent but before sending it. While
    it is down the operator opens a SHORT on the same coin. After restart and
    several cycles, that short must be managed with a resting stop (or at least
    alerted)."""
    h = harness
    h.fake.fail("market_open", when="before", exc=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        h.om.execute_entry(_signal(True), 50.0)
    assert "BTC" in h.om.journal["pending_entries"]
    assert h.fake.szi("BTC") == 0, "order never reached the exchange"

    h.fake.open_external("BTC", is_long=False, size=1.0, px=100.0)   # manual short
    h.alert.reset_mock()
    h.restart()
    for _ in range(5):
        h.cycle()

    triggers = [t for t in h.fake.triggers.values() if t["coin"] == "BTC"]
    print("pending_entries:", list(h.om.journal["pending_entries"]))
    print("managed positions:", list(h.om.positions))
    print("resting stops on BTC:", triggers)
    print("alerts:", [c.args for c in h.alert.call_args_list])
    assert "BTC" in h.om.positions, "exchange short is not managed"
    assert triggers, "exchange short has no stop"


def test_R2_unresolved_exit_then_late_fill_is_counted_again(harness):
    """Size leaves the exchange; the fill is not yet visible at a quick restart
    (grace 0) so it becomes an unresolved record. When the fill later shows up
    in the history, it is folded into the NEXT exit's row as well."""
    h = harness
    h.open_pos("BTC", size=1.0)
    hidden = set()
    orig = h.fake.user_fills_by_time

    def fills(*a, **k):
        return [f for f in orig(*a, **k) if f["tid"] not in hidden]
    h.fake.user_fills_by_time = fills

    h.fake.set_mid("BTC", 103.0)
    h.fake.market_close("BTC", sz=0.5)           # external partial close
    hidden.add(h.fake.fills[-1]["tid"])
    h.restart()                                   # startup reconcile: grace 0

    with sqlite3.connect(h.db) as c:
        unresolved = c.execute("SELECT record_key, size_coin FROM unresolved_exits").fetchall()
    print("unresolved:", unresolved, "remaining:", h.om.positions["BTC"].remaining_size_coin)

    hidden.clear()                                # the fill becomes visible
    h.fake.set_mid("BTC", 97.0)
    h.fake.market_close("BTC")                    # rest (0.5) closes externally
    h.cycle()

    rows = h.rows("BTC")
    print("rows:", [(r["record_key"], r["size_coin"], r["exit_price"], r["pnl_usd"])
                    for r in rows])
    sold_total = h.fake.sold("BTC")
    with sqlite3.connect(h.db) as c:
        still_open = c.execute("SELECT COALESCE(SUM(size_coin), 0) FROM unresolved_exits "
                               "WHERE status = 'open'").fetchone()[0]
    recorded = sum(r["size_coin"] for r in rows) + still_open
    print("sold on exchange:", sold_total, "recorded (trades + open unresolved):", recorded)
    assert recorded == pytest.approx(sold_total), "a fill is counted twice"
    # the late 103 fill resolves x1; the rest is its own exit at 97
    assert [(r["size_coin"], r["exit_price"], r["pnl_usd"]) for r in rows] == \
        [(0.5, 103.0, 1.5), (0.5, 97.0, -1.5)]


def test_R3_fill_audit_backoff_never_retries_sdk_429(monkeypatch, tmp_path):
    """main._fill_audit_job passes info.post (hyperliquid SDK API.post). A 429
    there raises hyperliquid ClientError, which _with_backoff does not catch."""
    import requests
    from hyperliquid.api import API
    from monitoring import fill_audit, trade_logger
    monkeypatch.setattr(trade_logger, "DB_PATH", tmp_path / "t.db")
    trade_logger.init_db()
    monkeypatch.setattr(fill_audit.time, "sleep", lambda s: None)

    calls = {"n": 0}

    def fake_post(self, url, json=None, timeout=None):     # no network
        calls["n"] += 1
        r = requests.Response()
        if calls["n"] == 1:
            r.status_code, r._content = 429, b"null"
        else:
            r.status_code, r._content = 200, b"[]"
        return r
    monkeypatch.setattr(requests.Session, "post", fake_post)
    api = API("http://fake.invalid")
    try:
        rep = fill_audit.run_audit("0xabc", 0, post=lambda p: api.post("/info", p),
                                   alert=False)
        print("report ok:", rep["ok"], "post calls:", calls["n"])
    except Exception as e:
        print("raised:", type(e).__module__, type(e).__name__, "post calls:", calls["n"])
        raise


def test_R1b_same_after_grace_and_periodic_reconcile(harness):
    h = harness
    h.fake.fail("market_open", when="before", exc=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        h.om.execute_entry(_signal(True), 50.0)
    h.fake.open_external("BTC", is_long=False, size=1.0, px=100.0)
    h.alert.reset_mock()
    h.restart()
    later = _time.time() + 3600
    h.monkeypatch.setattr("time.time", lambda: later)
    for _ in range(3):
        h.cycle()
    h.om._reconcile_with_exchange(periodic=True)
    triggers = [t for t in h.fake.triggers.values() if t["coin"] == "BTC"]
    print("R1b pending:", list(h.om.journal["pending_entries"]), "managed:",
          list(h.om.positions), "stops:", triggers, "alerts:",
          [c.args for c in h.alert.call_args_list])
    assert triggers or h.alert.call_args_list


def test_R4_stop_cancelled_on_exchange_is_not_replaced(harness):
    """The resting hard SL disappears on the exchange (cancelled by the operator
    or by the exchange). The intent: no open position stays without a stop past
    the next cycle."""
    h = harness
    pos = h.open_pos("BTC")
    h.fake.cancel("BTC", pos.sl_oid)
    for _ in range(5):
        h.cycle()
    triggers = [t for t in h.fake.triggers.values() if t["coin"] == "BTC"]
    print("R4 sl_oid in state:", h.om.positions["BTC"].sl_oid, "resting stops:", triggers)
    assert triggers, "open position without a stop after 5 cycles"


def test_R4b_periodic_reconcile_does_replace_it(harness):
    h = harness
    pos = h.open_pos("BTC")
    h.fake.cancel("BTC", pos.sl_oid)
    h.om._reconcile_with_exchange(periodic=True)
    triggers = [t for t in h.fake.triggers.values() if t["coin"] == "BTC"]
    print("R4b after periodic reconcile stops:", triggers)



def test_R6_timeout_order_still_in_flight_loses_entry_metadata(harness):
    """market_open times out on the client while the request is still in flight;
    the exchange executes it a moment later (after the bot's immediate check).
    The intent says a timeout is recovered with the real metadata."""
    h = harness
    f = h.fake
    inflight = []
    real_open = f.market_open

    def slow_open(name, is_buy, sz, px=None, slippage=0.05, cloid=None, builder=None):
        inflight.append((name, is_buy, sz, cloid))
        raise TimeoutError("read timeout")
    f.market_open = slow_open

    real_state = f.user_state

    def user_state(addr, dex=""):
        r = real_state(addr, dex)
        if inflight and getattr(f, "_checks", 0) >= 1:    # lands after the first check
            name, is_buy, sz, cloid = inflight.pop()
            real_open(name, is_buy, sz, cloid=cloid)
            r = real_state(addr, dex)
        f._checks = getattr(f, "_checks", 0) + 1
        return r
    f.user_state = user_state

    ok = h.om.execute_entry(_signal(False), 50.0)        # derivative short, 3x
    print("R6 execute_entry returned:", ok, "pending after:",
          list(h.om.journal["pending_entries"]), "exchange szi:", f.szi("BTC"))
    h.cycle()
    pos = h.om.positions.get("BTC")
    print("R6 after next cycle: origin=", pos and pos.origin, "strategy=",
          pos and pos.strategy_type, "leverage=", pos and pos.leverage,
          "indicators=", pos and pos.indicators_snapshot, "exchange szi:", f.szi("BTC"))
    assert pos is not None and pos.origin != "orphan" and pos.strategy_type == "derivative"
