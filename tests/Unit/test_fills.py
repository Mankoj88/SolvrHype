"""Exchange fill history → positions / funding / matching (monitoring.fills)."""
import pytest

from monitoring import fills as F

pytestmark = pytest.mark.unit


def fill(t, coin, side, px, sz, start, fee=0.01, tid=None, closed=0.0, dir_=None):
    return {"time": t, "coin": coin, "side": side, "px": str(px), "sz": str(sz),
            "startPosition": str(start), "fee": str(fee), "feeToken": "USDC",
            "tid": tid if tid is not None else t, "closedPnl": str(closed),
            "dir": dir_ or "Open Long", "hash": f"h{t}", "oid": t}


class TestReconstruct:
    def test_long_with_partial_closes(self):
        fs = [fill(1000, "BTC", "B", 100, 2, 0),
              fill(2000, "BTC", "A", 103, 1, 2),
              fill(3000, "BTC", "A", 99, 1, 1)]
        [p] = F.reconstruct_positions(fs)
        assert p["is_long"] and not p["truncated"]
        assert p["open_time_ms"] == 1000 and p["close_time_ms"] == 3000
        assert p["entry_vwap"] == 100 and p["exit_vwap"] == pytest.approx(101)
        assert p["gross_pnl"] == pytest.approx(3 - 1)
        assert p["fees"] == pytest.approx(0.03)

    def test_short_and_flip_split_pro_rata(self):
        fs = [fill(1000, "ETH", "A", 50, 1, 0),           # open short 1
              fill(2000, "ETH", "B", 48, 3, -1, fee=0.3)]  # close 1 @48, open long 2
        a, b = F.reconstruct_positions(fs)
        assert not a["is_long"] and a["gross_pnl"] == pytest.approx(2.0)
        assert a["fees"] == pytest.approx(0.01 + 0.1)
        assert b["is_long"] and b["close_time_ms"] is None and b["gross_pnl"] is None
        assert b["size"] == pytest.approx(2) and b["fees"] == pytest.approx(0.2)

    def test_position_open_before_window_is_truncated(self):
        [p] = F.reconstruct_positions([fill(5, "SOL", "A", 10, 1, 1)])
        assert p["truncated"] and p["gross_pnl"] is None

    def test_spot_fills_ignored(self):
        assert F.reconstruct_positions([fill(1, "@107", "B", 1, 1, 0, dir_="Buy")]) == []


class TestFundingAndMatching:
    def test_funding_goes_to_open_position_only(self):
        fs = [fill(1000, "BTC", "B", 100, 1, 0), fill(5000, "BTC", "A", 101, 1, 1)]
        pos = F.reconstruct_positions(fs)
        fund = [{"time": 3000, "delta": {"coin": "BTC", "usdc": "-0.05"}},
                {"time": 9000, "delta": {"coin": "BTC", "usdc": "-0.07"}}]
        unmatched = F.attribute_funding(pos, fund, now_ms=10_000)
        assert pos[0]["funding"] == pytest.approx(-0.05)
        assert unmatched == pytest.approx(-0.07)

    def test_match_by_coin_direction_and_time(self):
        ex = F.reconstruct_positions([
            fill(1_000_000, "BTC", "B", 100, 1, 0), fill(2_000_000, "BTC", "A", 101, 1, 1),
            fill(3_000_000, "BTC", "B", 100, 1, 0), fill(4_000_000, "BTC", "A", 99, 1, 1)])
        rows = [
            {"asset": "BTC", "side": "long_close", "run_mode": None,
             "entry_time_utc": "1970-01-01T00:50:01+00:00",   # 3_001_000 ms
             "exit_time_utc": "1970-01-01T01:06:41+00:00"},
            {"asset": "BTC", "side": "long_close", "run_mode": None,   # no exchange match
             "entry_time_utc": "1970-01-02T00:00:00+00:00",
             "exit_time_utc": "1970-01-02T01:00:00+00:00"},
        ]
        dbp = F.db_positions(rows)
        m = F.match_positions(dbp, ex)
        assert list(m) == [0] and m[0]["open_time_ms"] == 3_000_000

    def test_close_fills_assigned_to_rows_by_time(self):
        [ex] = F.reconstruct_positions([
            fill(1000, "BTC", "B", 100, 2, 0),
            fill(2000, "BTC", "A", 103, 1, 2), fill(5000, "BTC", "A", 98, 1, 1)])
        dbp = F.db_positions([
            {"asset": "BTC", "side": "long_partial_close", "entry_time_utc": "1970-01-01T00:00:01+00:00",
             "exit_time_utc": "1970-01-01T00:00:03+00:00"},
            {"asset": "BTC", "side": "long_close", "entry_time_utc": "1970-01-01T00:00:01+00:00",
             "exit_time_utc": "1970-01-01T00:00:06+00:00"}])
        got = F.assign_close_fills_to_rows(dbp[0], ex)
        assert got[0][0] == pytest.approx(103) and got[1][0] == pytest.approx(98)


class TestPaging:
    def test_pages_until_short_page_and_dedupes_boundary(self, monkeypatch):
        monkeypatch.setattr(F, "FILLS_PAGE", 3)
        data = [fill(t, "BTC", "B", 1, 1, 0, tid=t) for t in (1, 2, 3, 3, 4)]
        data[3] = dict(data[3], tid=33)
        calls = []

        def post(payload):
            calls.append(payload["startTime"])
            return [f for f in data if f["time"] >= payload["startTime"]][:3]
        out = F.fetch_fills_by_time("0xabc", 0, post=post)
        assert [f["tid"] for f in out] == [1, 2, 3, 33, 4]
        assert calls[0] == 0 and len(calls) >= 2


def test_same_millisecond_fills_follow_start_position_not_tid():
    """Real case (ZRO): the 28.8 close executed before the 0.4 close in the same
    ms but has the larger tid. Ordering by tid split one flat round trip into a
    phantom -$45 position."""
    from monitoring import fills as F
    base = {"coin": "ZRO", "feeToken": "USDC", "closedPnl": "0", "dir": "x", "hash": "h"}
    fs = [dict(base, time=1, side="B", px="1.5868", sz="29.2", startPosition="0.0", fee="0.02", tid=5, oid=1),
          dict(base, time=2, side="A", px="1.5869", sz="0.4", startPosition="0.4", fee="0", tid=1, oid=2),
          dict(base, time=2, side="A", px="1.587", sz="28.8", startPosition="29.2", fee="0.02", tid=9, oid=2)]
    ps = F.reconstruct_positions(fs)
    assert len(ps) == 1 and not ps[0]["truncated"]
    assert ps[0]["gross_pnl"] == pytest.approx(0.4 * 0.0001 + 28.8 * 0.0002)
