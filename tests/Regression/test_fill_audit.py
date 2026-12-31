"""
Audit finding H: a periodic check that compares exchange fills with trades
rows and alerts on missing, duplicate or mismatched records (and on open
unresolved exits). It reads the exchange only, through monitoring/fills.py
(paged, paused between pages, backing off on HTTP 429), and never sends an
order. Rows priced from an order answer instead of the fill history are
corrected from the fills, once.
"""
import json
import sqlite3

import pytest
import requests

from tests.om_harness import harness  # noqa: F401  (fixture)

pytestmark = [pytest.mark.regression]

ACCT = "0x" + "ab" * 20
GRACE = 10 * 60 * 1000


def _post_for(fake):
    def post(payload):
        assert payload["type"] == "userFillsByTime"
        return fake.user_fills_by_time(ACCT, payload["startTime"], payload.get("endTime"))
    return post


def _audit(h, **kw):
    from monitoring import fill_audit
    now = h.fake.now_ms() + GRACE
    return fill_audit.run_audit(ACCT, since_ms=now - 24 * 3600 * 1000,
                                post=_post_for(h.fake), now_ms=now, **kw)


def _trade_round_trip(h, coin="BTC", is_long=True):
    h.open_pos(coin, is_long=is_long)
    h.fake.set_mid(coin, 102.5 if is_long else 97.5)      # TP1: a partial row
    h.cycle()
    h.fake.set_mid(coin, 98.0 if is_long else 102.0)      # the rest: a final row
    h.cycle()
    assert len(h.rows(coin)) == 2


@pytest.mark.parametrize("is_long", [True, False])
def test_bot_records_audit_clean_and_no_order_is_sent(harness, is_long):
    h = harness
    _trade_round_trip(h, "BTC", is_long)
    calls = list(h.fake.calls)
    h.alert.reset_mock()

    report = _audit(h)

    assert report["missing"] == [] and report["duplicates"] == []
    assert report["mismatched"] == [] and report["unresolved"] == []
    assert report["ok"] is True
    assert h.fake.calls == calls, "the audit must never send or cancel an order"
    h.alert.assert_not_called()


def test_close_fill_without_a_row_is_reported_missing(harness):
    h = harness
    h.fake.open_external("ETH", True, 1.0, 100.0)
    h.fake.market_close("ETH")                            # closed outside the bot
    close = h.fake.fills[-1]

    report = _audit(h)

    assert [m["oid"] for m in report["missing"]] == [close["oid"]]
    assert report["ok"] is False
    assert any("missing" in str(c.args[0]) for c in h.alert.call_args_list)


def test_one_fill_claimed_by_two_rows_is_reported_duplicate(harness):
    from monitoring import trade_logger
    h = harness
    _trade_round_trip(h)
    final = h.rows("BTC")[-1]
    trade_logger.log_trade("BTC", final["side"], final["size_coin"], final["size_usd"],
                           entry_price=final["entry_price"], exit_price=final["exit_price"],
                           exit_time_ms=h.fake.now_ms(), pnl_usd=final["pnl_usd"],
                           record_key="BTC-other:x1", exit_price_source="fills",
                           exit_oids=json.loads(final["exit_oids"]))

    report = _audit(h)

    assert [d["oid"] for d in report["duplicates"]] == json.loads(final["exit_oids"])
    assert report["ok"] is False


def test_row_whose_size_disagrees_with_its_fills_is_reported(harness):
    h = harness
    _trade_round_trip(h)
    final = h.rows("BTC")[-1]
    with sqlite3.connect(h.db) as c:
        c.execute("UPDATE trades SET size_coin = size_coin * 2 WHERE id = ?", (final["id"],))

    report = _audit(h)

    assert [(m["id"], m["field"]) for m in report["mismatched"]] == [(final["id"], "size_coin")]


def test_row_priced_from_the_order_answer_is_corrected_once(harness):
    h = harness
    h.open_pos("BTC")
    h.fake.set_mid("BTC", 98.5)
    h.fake.fail("user_fills_by_time", times=99)          # history unreadable at the exit
    h.cycle()
    h.fake._faults.clear()
    [before] = h.rows("BTC")
    assert before["exit_price_source"] == "response"
    exit_fills = [f for f in h.fake.fills if f["dir"] == "Close Long"]
    entry_fee = next(float(f["fee"]) for f in h.fake.fills if f["dir"] == "Open Long")

    first = _audit(h)
    second = _audit(h)

    [after] = h.rows("BTC")
    assert first["corrected"] == [before["id"]] and second["corrected"] == []
    assert after["exit_price_source"] == "fills"
    assert after["exit_price"] == pytest.approx(float(exit_fills[0]["px"]))
    real_fees = sum(float(f["fee"]) for f in exit_fills)
    assert after["fees_usd"] == pytest.approx(before["fees_usd"]
                                              - before["size_coin"] * before["exit_price"] * 0.00045
                                              + real_fees)
    notes = after["notes"] or ""
    assert "fee from fills" in notes                      # the exit fee is corrected
    assert "entry_fee=estimate" in notes                  # the entry fee still is not
    assert second["ok"] is True
    assert entry_fee > 0


def test_open_unresolved_exit_is_reported(harness):
    from monitoring import trade_logger
    h = harness
    trade_logger.log_unresolved_exit(record_key="BTC-1:x1", asset="BTC", position_id="BTC-1",
                                     side="long_close", size_coin=1.0, entry_price=100.0,
                                     entry_time_ms=1, detected_at_ms=2, reason="sl",
                                     notes="no fill")
    report = _audit(h)
    assert report["unresolved"] == ["BTC-1:x1"] and report["ok"] is False


def test_fresh_fills_inside_the_grace_window_are_not_judged(harness):
    from monitoring import fill_audit
    h = harness
    h.fake.open_external("ETH", True, 1.0, 100.0)
    h.fake.market_close("ETH")
    report = fill_audit.run_audit(ACCT, since_ms=0, post=_post_for(h.fake),
                                  now_ms=h.fake.now_ms())
    assert report["missing"] == []


def test_pages_are_paused_and_429_is_retried(monkeypatch):
    from monitoring import fill_audit, fills
    pages = [[{"coin": "BTC", "dir": "Open Long", "time": i, "tid": i, "hash": str(i),
               "oid": i, "sz": "1", "px": "1", "side": "B", "startPosition": "0"}
              for i in range(fills.FILLS_PAGE)], []]
    resp = requests.Response()
    resp.status_code = 429
    calls, sleeps = [], []

    def post(payload):
        calls.append(payload["startTime"])
        if len(calls) == 1:
            raise requests.HTTPError(response=resp)
        return pages[min(len(calls) - 2, 1)]

    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(fill_audit, "_open_unresolved", lambda: [])
    monkeypatch.setattr(fill_audit, "_rows_since", lambda since_ms: [])
    report = fill_audit.run_audit(ACCT, since_ms=0, post=post, now_ms=10 ** 13, alert=False)

    assert len(calls) == 3                        # 429, page 1, page 2
    assert sleeps and all(s > 0 for s in sleeps)  # a backoff and a page pause
    assert report["fills_read"] == fills.FILLS_PAGE
