"""
Crash-injection matrix (audit findings 1-7). Each scenario (entry, partial TP,
full close, reconcile of a hard-SL exit), long and short, is run once cleanly
and then once per side effect k with the process "dying" (KeyboardInterrupt,
which no `except Exception` catches) just before or just after the k-th call
to the exchange, the trades DB, the tax CSV, HealthMonitor or the state-file
write. After each crash the bot restarts from disk and runs a few cycles at the
same prices. Then, compared with the clean run:

  * no extra sell        sold on the exchange == the clean run's
  * nothing unprotected  every open position has a resting hard stop
  * sold == recorded     sum of trades rows == every closing fill, each fill's
                         order in exactly one row, nothing left unresolved
  * one row per exit     rows (and tax lines) == the clean run's; HealthMonitor
                         counted the same loss once
  * no stale stop        a flat coin has no stop resting; an open one exactly one

Scenarios with a lagging fill history (an order filled in two pieces, the
second hidden until after the restart) and a full close by the last TP (whose
old stop must be cancelled) are included.
"""
import json
import sqlite3

import pytest

import execution.order_manager as om_mod
from monitoring import trade_logger, tax_logger
from monitoring.health import HealthMonitor
from strategy.base_strategy import TradeSignal
from tests.om_harness import harness  # noqa: F401  (fixture)

pytestmark = [pytest.mark.regression]


class Crash(KeyboardInterrupt):
    pass


def _targets(h):
    f = h.fake
    return [(f, "market_open"), (f, "market_close"), (f, "order"), (f, "cancel"),
            (f, "user_state"), (f, "user_fills_by_time"), (f, "query_order_by_cloid"),
            (trade_logger, "log_trade"), (trade_logger, "log_unresolved_exit"),
            (tax_logger, "log_taxable_event"), (HealthMonitor, "on_trade_close"),
            (om_mod, "_atomic_write")]


def _arm(h, mp, k, mode):
    state = {"n": 0, "armed": True, "fired": None}

    def wrap(obj, name):
        orig = getattr(obj, name)

        def w(*a, **kw):
            if not state["armed"]:
                return orig(*a, **kw)
            state["n"] += 1
            hit = state["n"] == k
            if hit and mode == "before":
                state["armed"], state["fired"] = False, name
                raise Crash(f"crash before {name} (#{k})")
            r = orig(*a, **kw)
            if hit:
                state["armed"], state["fired"] = False, name
                raise Crash(f"crash after {name} (#{k})")
            return r
        mp.setattr(obj, name, w)

    for obj, name in _targets(h):
        wrap(obj, name)
    return state


def _signal(is_long):
    return TradeSignal(asset="BTC", price=100.0, timestamp_ms=0, reason="t",
                       indicators_snapshot={"rsi": 30},
                       strategy_type="spot" if is_long else "derivative",
                       leverage=1 if is_long else 3, is_long=is_long, sl_mode="pct")


def _tp1(is_long):
    return 102.5 if is_long else 97.5


def _below_sl(is_long):
    return 98.5 if is_long else 101.5


# Each scenario: (setup, the action that may crash). Setup runs unarmed.
def _entry(h, is_long):
    return None, lambda: (h.om.execute_entry(_signal(is_long), 50.0), h.cycle())


def _partial_tp(h, is_long):
    def setup():
        h.open_pos("BTC", is_long=is_long)
        h.fake.set_mid("BTC", _tp1(is_long))
    return setup, h.cycle


def _full_close(h, is_long):
    def setup():
        h.open_pos("BTC", is_long=is_long)
        h.fake.set_mid("BTC", _below_sl(is_long))
    return setup, h.cycle


def _reconcile(h, is_long):
    def setup():
        h.open_pos("BTC", is_long=is_long)
        h.fake.set_mid("BTC", _below_sl(is_long))
        h.fake.trigger_stops("BTC")          # the hard SL fills while the bot is down
        h.fake.set_mid("BTC", 100.0)
    return setup, h.restart


def _partial_tp_lagging(h, is_long):
    def setup():
        h.open_pos("BTC", is_long=is_long)
        h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
        h.fake.set_mid("BTC", _tp1(is_long))
    return setup, h.cycle


def _reconcile_lagging(h, is_long):
    def setup():
        h.open_pos("BTC", is_long=is_long)
        h.fake.split["BTC"], h.fake.lag["BTC"] = 2, 1
        h.fake.set_mid("BTC", _below_sl(is_long))
        h.fake.trigger_stops("BTC")
        h.fake.set_mid("BTC", 100.0)
    return setup, h.restart


def _last_tp_close(h, is_long):
    def setup():
        h.open_pos("BTC", is_long=is_long, tp_levels=[(2.5, 1.0)])
        h.fake.set_mid("BTC", _tp1(is_long))
    return setup, h.cycle


SCENARIOS = {"entry": _entry, "partial_tp": _partial_tp, "full_close": _full_close,
             "reconcile": _reconcile, "partial_tp_lagging": _partial_tp_lagging,
             "reconcile_lagging": _reconcile_lagging, "last_tp_close": _last_tp_close}


def _recover(h):
    import time as _time
    h.restart()
    h.cycle()
    h.fake.reveal()                         # the lagging fills become visible
    for _ in range(2):
        h.cycle()
    later = _time.time() + 10 * 60          # past every grace period, then once more
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("time.time", lambda: later)
        h.cycle()


def _outcome(h, is_long):
    fake = h.fake
    closes = [f for f in fake.fills if f["coin"] == "BTC"
              and f["dir"] == ("Close Long" if is_long else "Close Short")]
    opens = [f for f in fake.fills if f["coin"] == "BTC" and f["dir"].startswith("Open")]
    rows = h.rows("BTC")
    with sqlite3.connect(h.db) as c:
        unresolved = c.execute("SELECT COUNT(*) FROM unresolved_exits").fetchone()[0]
    return {
        "opened": round(sum(float(f["sz"]) for f in opens), 8),
        "open_orders": len({f["oid"] for f in opens}),
        "sold": round(sum(float(f["sz"]) for f in closes), 8),
        "szi": round(fake.szi("BTC"), 8),
        "rows": len(rows),
        "recorded": round(sum(r["size_coin"] for r in rows), 8),
        "tax": len([t for t in h.tax_rows() if t["asset"] == "BTC"]),
        "health": round(HealthMonitor().daily_pnl_usd, 6),
        "unresolved": unresolved,
        "_closes": closes, "_rows": rows,
    }


def _check_invariants(h, out, base, label):
    if not any(c[0] == "market_open" for c in h.fake.calls) and base["open_orders"]:
        # Died before the entry order was sent: nothing may exist at all.
        assert out["opened"] == out["sold"] == out["szi"] == out["rows"] == 0, label
        assert "BTC" not in h.om.positions and not h.om.journal["pending_entries"], label
        return
    assert out["opened"] == base["opened"] and out["open_orders"] == base["open_orders"], \
        f"{label}: opened {out['opened']} in {out['open_orders']} orders"
    assert out["sold"] == base["sold"], f"{label}: sold {out['sold']} vs {base['sold']}"
    assert out["szi"] == base["szi"], label
    assert out["recorded"] == out["sold"], f"{label}: recorded {out['recorded']} != sold"
    assert out["rows"] == base["rows"] and out["tax"] == base["tax"], \
        f"{label}: rows {out['rows']} tax {out['tax']} vs {base['rows']}/{base['tax']}"
    assert out["unresolved"] == 0, label
    assert out["health"] == base["health"], f"{label}: health {out['health']} vs {base['health']}"
    claimed = [o for r in out["_rows"] for o in json.loads(r["exit_oids"] or "[]")]
    assert sorted(claimed) == sorted({f["oid"] for f in out["_closes"]}), \
        f"{label}: every exit order in exactly one row"
    stops = [o for o, t in h.fake.triggers.items() if t["coin"] == "BTC"]
    if not out["szi"]:
        assert stops == [], f"{label}: stale stop {stops} left on a flat coin"
    else:
        assert len(stops) == 1, f"{label}: {len(stops)} stops resting"
    if out["szi"]:
        pos = h.om.positions.get("BTC")
        assert pos is not None, f"{label}: open on the exchange but not managed"
        assert pos.sl_oid in h.fake.triggers, f"{label}: no resting hard stop"
        assert h.fake.triggers[pos.sl_oid]["sz"] >= abs(out["szi"]) - 1e-9, label
        assert pos.remaining_size_coin == pytest.approx(abs(out["szi"])), label
        if pos.origin != "orphan":
            assert pos.indicators_snapshot is not None or pos.origin == "bot", label


@pytest.mark.parametrize("is_long", [True, False], ids=["long", "short"])
@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_crash_at_every_step_then_restart(request, harness, is_long, scenario):
    from tests.fake_hl import FakeHL
    import tests.om_harness as H

    def fresh():
        """A new exchange, DB, tax file, state file and HealthMonitor."""
        h = harness
        h.fake.__dict__.clear()                    # the harness closures hold this object
        h.fake.__dict__.update(FakeHL(mids={"BTC": 100.0, "ETH": 100.0}).__dict__)
        for p in (h.state, h.state.with_name(h.state.name + ".bak"), h.tax):
            p.unlink(missing_ok=True)
        with sqlite3.connect(h.db) as c:
            c.execute("DELETE FROM trades")
            c.execute("DELETE FROM unresolved_exits")
        HealthMonitor._instance = None
        h.om = H.build_om(h.fake, h.state)
        return h

    h = fresh()
    setup, act = SCENARIOS[scenario](h, is_long)
    if setup:
        setup()
    act()
    _recover(h)
    base = _outcome(h, is_long)
    assert base["rows"] or scenario == "entry", "the clean run must record its exit"

    crashes = 0
    for mode in ("before", "after"):
        for k in range(1, 60):
            h = fresh()
            setup, act = SCENARIOS[scenario](h, is_long)
            if setup:
                setup()
            mp = pytest.MonkeyPatch()
            state = _arm(h, mp, k, mode)
            try:
                act()
            except Crash:
                pass
            finally:
                mp.undo()
            if state["fired"] is None:
                break                               # fewer than k side effects: done
            crashes += 1
            _recover(h)
            _check_invariants(h, _outcome(h, is_long), base,
                              f"{scenario}/{'long' if is_long else 'short'}: crash {mode} "
                              f"{state['fired']} (#{k})")
    assert crashes >= 4, f"only {crashes} crash points exercised"
