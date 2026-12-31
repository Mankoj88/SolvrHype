"""Findings from the adversarial review (interrogate) of this branch, each a
repro that failed before its fix: SDK 429 backoff in the fill audit, the entry
fee when the last flat check fails, the audit keeping an entry-fee estimate
label, and a hard-SL fill labelled sl_exchange despite a pending TP."""

# ---- from adversary repro test_r1_backoff_sdk.py
import json
from unittest.mock import MagicMock
import pytest
import requests
from hyperliquid.api import API


def _resp(status, body):
    r = requests.Response()
    r.status_code = status
    r._content = json.dumps(body).encode() if body is not None else b"rate limited"
    return r


def test_audit_backs_off_on_sdk_429(monkeypatch, tmp_path):
    from monitoring import trade_logger, fill_audit
    monkeypatch.setattr(trade_logger, "DB_PATH", tmp_path / "t.db")
    trade_logger.init_db()
    monkeypatch.setattr(fill_audit.time, "sleep", lambda s: None)
    info = API("http://fake.invalid")
    # first call 429 (non-JSON body, as a rate limiter answers), then an empty page
    info.session = MagicMock()
    info.session.post.side_effect = [_resp(429, None), _resp(200, [])]
    post = lambda payload: info.post("/info", payload)     # exactly main.py's wiring
    report = fill_audit.run_audit("0x" + "ab" * 20, 0, post=post, now_ms=10**13, alert=False)
    assert info.session.post.call_count == 2
    assert report["ok"] is True

# ---- from adversary repro test_r2_entry_fee.py
import pytest
from tests.om_harness import harness  # noqa: F401


def _fees_on_exchange(fake, coin):
    return sum(float(f["fee"]) for f in fake.fills if f["coin"] == coin)


@pytest.mark.parametrize("flat_read_fails", [False, True])
def test_entry_fee_recorded_once(harness, flat_read_fails):
    h = harness
    h.open_pos("BTC", is_long=True)            # spot TPs: 1.75% x50% (BE), 2.75% x100%
    h.fake.set_mid("BTC", 102.0)
    h.cycle()                                  # TP1 partial
    h.fake.set_mid("BTC", 103.0)
    h.om.sync_with_exchange()
    if flat_read_fails:
        h.fake.fail("user_state")              # the flat check after the last TP
    h.om.manage_open_positions({"BTC": 103.0}, prices_time_ms=h.fake.now_ms())
    h.cycle()                                  # next sync: flat
    assert "BTC" not in h.om.positions
    rows = h.rows("BTC")
    logged = sum(r["fees_usd"] for r in rows)
    print([(r["side"], r["size_coin"], r["fees_usd"], r["notes"]) for r in rows])
    print("logged fees", logged, "exchange fees", _fees_on_exchange(h.fake, "BTC"))
    assert logged == pytest.approx(_fees_on_exchange(h.fake, "BTC"), rel=1e-6)

# ---- from adversary repro test_r3_audit_notes.py
from tests.om_harness import harness  # noqa: F401
from tests.Regression.test_fill_audit import _audit


def test_audit_keeps_entry_fee_estimate_label(harness):
    h = harness
    h.open_pos("BTC", is_long=True, tp_levels=[(50.0, 1.0)])
    h.fake.set_mid("BTC", 98.0)                 # soft SL below 99
    h.om.sync_with_exchange()
    h.fake.fail("user_fills_by_time", times=5)  # history unreadable at the exit
    h.om.manage_open_positions({"BTC": 98.0}, prices_time_ms=h.fake.now_ms())
    (row,) = h.rows("BTC")
    print("before:", row["exit_price_source"], row["fees_usd"], row["notes"])
    h.fake._faults.clear()
    report = _audit(h)
    (row,) = h.rows("BTC")
    entry_fee = float(h.fake.fills[0]["fee"])
    exit_fee = float(h.fake.fills[-1]["fee"])
    print("after:", row["exit_price_source"], row["fees_usd"], row["notes"])
    print("exchange entry fee", entry_fee, "exit fee", exit_fee, "corrected", report["corrected"])
    assert "entry_fee=estimate" in row["notes"]

# ---- from adversary repro test_r4_sl_reason.py
from tests.om_harness import harness  # noqa: F401


def test_hard_sl_fill_labelled_as_sl(harness):
    h = harness
    pos = h.open_pos("BTC", is_long=True)
    sl_oid = pos.sl_oid
    h.fake.set_mid("BTC", 102.0)
    h.om.sync_with_exchange()
    h.fake.fail("market_close", when="before")          # TP1 send: nothing reaches the exchange
    h.om.manage_open_positions({"BTC": 102.0}, prices_time_ms=h.fake.now_ms())
    assert h.fake.szi("BTC") == 1.0 and h.om.positions["BTC"].pending_exit
    h.fake.set_mid("BTC", 98.0)
    h.fake.trigger_stops("BTC")                         # hard SL fires between cycles
    assert h.fake.szi("BTC") == 0
    h.om.sync_with_exchange()
    rows = h.rows("BTC")
    print([(r["side"], r["size_coin"], r["exit_price"], r["exit_reason"], r["exit_oids"], r["pnl_usd"]) for r in rows])
    print("sl oid", sl_oid)
    assert len(rows) == 1
    assert rows[0]["exit_reason"] in ("sl_exchange", "sl")
