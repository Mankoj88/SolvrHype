"""a14_data: spell windows, holdout guard, pagination and late-row counting (offline)."""
import pandas as pd
import pytest

from backtest import a14_data as A
from backtest import download_binance as dbn


def _ms(s):
    return A.to_ms(pd.Timestamp(s, tz="UTC"))


def test_windows_clip_extend_cap_and_merge():
    uni = pd.DataFrame({"month": ["2020-07-01", "2020-08-01", "2020-09-01",       # clipped at E0
                                  "2021-01-01", "2021-03-01",                     # 2 spells, tails don't touch
                                  "2026-03-01"],                                  # capped at cutoff
                        "symbol": ["X"] * 3 + ["Y"] * 2 + ["Z"]})
    w = A.member_windows(uni)
    assert w["X"] == [(_ms("2020-09-01"), _ms("2020-10-08") - 1)]
    assert w["Y"] == [(_ms("2021-01-01"), _ms("2021-02-08") - 1),
                      (_ms("2021-03-01"), _ms("2021-04-08") - 1)]
    assert w["Z"] == [(_ms("2026-03-01"), _ms("2026-04-01") - 1)]
    uni2 = pd.DataFrame({"month": ["2021-01-01", "2021-02-01"], "symbol": ["Q", "Q"]})
    assert A.member_windows(uni2)["Q"] == [(_ms("2021-01-01"), _ms("2021-03-08") - 1)]
    only_pre = pd.DataFrame({"month": ["2020-03-01", "2020-08-01"], "symbol": ["P", "R"]})
    assert "P" not in A.member_windows(only_pre)


def test_real_get_refuses_holdout_end():
    with pytest.raises(dbn.HoldoutError):
        dbn.get(None, "/fapi/v1/klines", {"symbol": "BTCUSDT", "endTime": _ms("2026-04-01")})


def test_fetch_pages_and_counts_late_rows():
    start, end = _ms("2026-03-31 23:00"), _ms("2026-04-01") - 1
    calls = []

    def fake_get(session, path, params, log):
        assert params["endTime"] < _ms("2026-04-01")
        calls.append(params["startTime"])
        t0 = params["startTime"]
        bars = [t0 + k * A.STEP_MS for k in range(min(A.LIMIT, 14))]
        return [[t, "1", "2", "0.5", "1.5", "10", t + 299_999, "15", 3] for t in bars]

    rows, late, n = A.fetch_range(None, "X", start, end, get=fake_get)
    assert late == 2                      # 00:00 and 00:05 on 04-01 dropped unseen
    assert len(rows) == 12 and max(r[0] for r in rows) < _ms("2026-04-01")
    df = A.frame(rows)
    assert df["timestamp"].is_monotonic_increasing and df["timestamp"].max() < A.CUTOFF


def test_plan_counts():
    wins = {"X": [(0, 3 * A.STEP_MS - 1)]}
    assert A.plan(wins) == (3, 1)
