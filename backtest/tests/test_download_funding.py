"""download_funding: holdout guard, paging, hour alignment, no filling.
Offline only — every network call is faked."""
import numpy as np
import pandas as pd
import pytest

from backtest import download_funding as dfm

H = dfm.HOUR_MS
START = dfm.day_ms("2025-07-31")
END = dfm.day_ms("2026-03-31") + 86_400_000 - 1


class FakeAPI:
    """Serves hourly records (76 ms after each hour) in pages of PAGE_CAP,
    honouring inclusive startTime/endTime like the real endpoint."""

    def __init__(self, times, cap=dfm.PAGE_CAP, coin="BTC", extra=()):
        self.times = sorted(times)
        self.cap, self.coin = cap, coin
        self.extra = list(extra)          # records returned regardless of window
        self.calls = []

    def __call__(self, session, body, throttle):
        self.calls.append(dict(body))
        sel = [t for t in self.times if body["startTime"] <= t <= body["endTime"]]
        page = [{"coin": self.coin, "fundingRate": "0.0000125", "premium": "0.0001",
                 "time": t} for t in sel[:self.cap]]
        if self.extra and len(self.calls) == 1:
            page += self.extra
        return page


def test_guard_fires_at_and_after_the_holdout_boundary():
    for end in (dfm.HOLDOUT_START_MS, dfm.HOLDOUT_START_MS + 1, dfm.HOLDOUT_START_MS + 99 * H):
        with pytest.raises(dfm.HoldoutSealError):
            dfm.guard_request_window(START, end)
    dfm.guard_request_window(START, dfm.HOLDOUT_START_MS - 1)          # last train ms is fine
    dfm.guard_request_window(START, dfm.HOLDOUT_START_MS, allow_holdout=True)


def test_guard_blocks_before_any_request_is_sent():
    api = FakeAPI([START + 76])
    with pytest.raises(dfm.HoldoutSealError):
        dfm.fetch_coin(None, "BTC", START, dfm.HOLDOUT_START_MS, None, post=api)
    assert api.calls == []                       # nothing went out


def test_cli_end_inside_holdout_aborts_without_network(monkeypatch):
    import requests

    def boom(*a, **k):
        raise AssertionError("network touched")
    monkeypatch.setattr(requests, "Session", boom)
    with pytest.raises(SystemExit) as e:
        dfm.main(["--end", "2026-04-01"])
    assert "HOLDOUT" in str(e.value)


def test_default_window_ends_before_the_holdout():
    assert END < dfm.HOLDOUT_START_MS and END == dfm.HOLDOUT_START_MS - 1


def test_paging_chains_last_time_plus_one_and_covers_window():
    times = [START + i * H + 76 for i in range(1234)]
    end = times[-1] + H - 77                     # window ends inside the last record's hour
    api = FakeAPI(times)
    recs, st = dfm.fetch_coin(None, "BTC", START, end, None, post=api)
    assert [r["time"] for r in recs] == times
    starts = [c["startTime"] for c in api.calls]
    assert starts == [START, times[499] + 1, times[999] + 1]
    assert all(c["endTime"] == end for c in api.calls)
    assert st["pages"] == 3                      # final hour reached: no extra request


def test_short_page_before_window_end_gets_one_confirming_request():
    times = [START + i * H + 76 for i in range(30)]   # e.g. a coin delisted early
    api = FakeAPI(times)
    recs, st = dfm.fetch_coin(None, "BTC", START, END, None, post=api)
    assert len(recs) == 30 and st["pages"] == 2 and api.calls[1]["startTime"] == times[-1] + 1


def test_records_outside_window_are_dropped_never_kept():
    times = [START + i * H + 76 for i in range(10)]
    leak = {"coin": "BTC", "fundingRate": "0.01", "premium": "0.01",
            "time": dfm.HOLDOUT_START_MS + 76}
    api = FakeAPI(times, extra=[leak])
    recs, st = dfm.fetch_coin(None, "BTC", START, END, None, post=api)
    assert all(r["time"] < dfm.HOLDOUT_START_MS for r in recs)
    assert st["dropped_outside_window"] == 1


def test_records_to_frame_rounds_to_hour_and_does_not_fill_gaps():
    hours = [START + k * H for k in (0, 1, 3)]       # hour 2 missing
    recs = [{"coin": "X", "fundingRate": r, "premium": "-0.0004", "time": h + off}
            for h, r, off in zip(hours, ("-0.00005", "0.0000125", "0.0002"), (76, 41, -12))]
    df, off = dfm.records_to_frame(recs)
    assert str(df["timestamp"].dtype) == "datetime64[ms, UTC]"
    assert list(df["timestamp"].astype("int64")) == hours      # no row invented for hour 2
    assert list(off) == [76, 41, -12]
    assert df["funding_rate"].tolist() == [-0.00005, 0.0000125, 0.0002]
    assert df["funding_rate"].dtype == np.float64 and not df.isna().any().any()


def test_throttle_respects_weight_budget():
    now = [0.0]
    slept = []

    def clock():
        return now[0]

    def sleep(s):
        slept.append(s)
        now[0] += s
    th = dfm.Throttle(min_spacing_s=0.25, limit_per_min=100, clock=clock, sleep=sleep)
    for _ in range(3):
        th.wait(45)
        th.record(45)
    # 45 + 45 fit in 100; the third must wait for the first to age out of 60 s
    assert now[0] >= 60.0 and any(s > 1 for s in slept)
    assert dfm.request_weight(500) == 45 and dfm.request_weight(0) == 20
