"""Amendment 11: same-time cross-sectional baseline machinery and the placebo's construction."""
from __future__ import annotations

import types

import numpy as np
import pandas as pd
import pytest

from backtest import amend11_placebo as ap
from backtest import event_study as es
from backtest import xs_baseline as xs

H = 3_600_000
HS = ["24h", "48h", "72h"]


def _frame(n_hours=24 * 40, seed=3, start="2025-09-01", vol=1e6):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=n_hours, freq="1h", tz="UTC")
    close = 50 * np.exp(np.cumsum(rng.normal(0, 0.01, n_hours)))
    open_ = np.r_[50.0, close[:-1]]
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) * 1.002,
                         "low": np.minimum(open_, close) * 0.998, "close": close,
                         "volume": 1.0, "volume_quote": vol}, index=idx)


def _df5(df1h):
    idx = pd.date_range(df1h.index[0], df1h.index[-1] + pd.Timedelta("55min"), freq="5min",
                        tz="UTC")
    return pd.DataFrame({"volume_quote": 1e5}, index=idx)      # 24h sum = 2.88e7 >= 5e5


def test_panel_returns_match_engine_forward_returns():
    df = _frame()
    lat = xs.lattice(df.index[0], df.index[-1] + pd.Timedelta("1h"), H)
    cols = xs.coin_columns(df, _df5(df), None, lat, H, 180 * 60_000, HS, 5e5, None, False)
    times = es.index_ms(df.index)
    rets, ok, et, _ = es.forward_return_arrays(
        times, df["open"].to_numpy(), df["close"].to_numpy(), np.arange(len(df)),
        180 * 60_000, H, HS)
    assert np.array_equal(cols.ent, ok)
    assert np.array_equal(cols.ent_ms[ok], et[ok])
    for h in HS:
        assert np.allclose(cols.logp[h], rets[h], equal_nan=True)


def test_delisting_settles_at_last_close_and_is_flagged():
    df = _frame(n_hours=24 * 10)
    lat = xs.lattice(df.index[0], df.index[-1] + pd.Timedelta(days=5), H)   # period runs on
    last = int(es.index_ms(df.index)[-1])
    d_ms = xs.delist_close_ms(last, H, pd.Timestamp("2026-04-01", tz="UTC"))
    assert d_ms == last + H
    cols = xs.coin_columns(df, _df5(df), None, lat, H, 180 * 60_000, HS, 5e5, d_ms, False)
    i = len(df) - 30                          # entry ~29h before the data stops
    assert cols.valid["72h"][i] and cols.dset["72h"][i]
    assert np.isclose(cols.logp["72h"][i], np.log(df["close"].iloc[-1] / df["open"].iloc[i + 1]))
    # without the delisting rule the same position has no valid 72h exit (gap > h/2)
    plain = xs.coin_columns(df, _df5(df), None, lat, H, 180 * 60_000, HS, 5e5, None, False)
    assert not plain.valid["72h"][i]


def test_delisting_rule_ignores_period_and_train_ends():
    end = pd.Timestamp("2026-04-01", tz="UTC")
    last_1h = int(pd.Timestamp("2026-03-31 23:00", tz="UTC").value // 10**6)
    last_4h = int(pd.Timestamp("2026-03-31 20:00", tz="UTC").value // 10**6)
    assert xs.delist_close_ms(last_1h, H, end) is None               # trades to train end
    assert xs.delist_close_ms(last_4h, 4 * H, end) is None           # 4h grid, same
    half1_end = pd.Timestamp("2025-12-01", tz="UTC")
    mid = int(pd.Timestamp("2026-01-06 08:00", tz="UTC").value // 10**6)
    assert xs.delist_close_ms(mid, H, half1_end) is None             # still trading at half1 end
    assert xs.delist_close_ms(mid, H, end) == mid + H


def _toy_panel(n_coins=30, L=200, seed=0):
    rng = np.random.default_rng(seed)
    lat = np.arange(L, dtype=np.int64) * H
    P = xs.Panel(lat, [f"C{j}" for j in range(n_coins)], ["24h"], H)
    P.uni[:] = True
    P.ent[:] = True
    P.vol24[:] = rng.uniform(1e6, 1e8, (L, n_coins))
    P.valid["24h"][:] = True
    P.logp["24h"][:] = rng.normal(0, 0.05, (L, n_coins))
    P.fund["24h"][:] = rng.normal(0, 0.001, (L, n_coins))
    return P


def test_xs_baseline_is_leave_one_out_mean_without_cofirers():
    P = _toy_panel()
    fire = np.zeros_like(P.uni)
    fire[50, [3, 7, 11]] = True               # three coins fire at row 50
    fire[40, 5] = True                        # coin 5 fired 10h earlier (inside the 24h window)
    res = xs.xs_readings(P, fire, np.array([50]), np.array([3]), "24h", "long", "log", True)
    r = xs.returns(P, "24h", "long", "log", True)
    others = [j for j in range(30) if j not in (3, 7, 11)]
    assert np.isclose(res.base[0], r[50, others].mean())
    assert res.n_base[0] == 27
    assert np.isclose(res.dil[0], 1 / 27)    # coin 5 is in the baseline and fired in (t-h, t)
    assert np.isclose(res.r_event[0], r[50, 3])


def test_too_few_baseline_coins_gives_no_baseline():
    P = _toy_panel(n_coins=22)
    fire = np.zeros_like(P.uni)
    fire[60, :5] = True                       # 5 co-firers leave 17 < 20
    res = xs.xs_readings(P, fire, np.array([60]), np.array([0]), "24h", "long", "log", False)
    assert np.isnan(res.base[0]) and res.n_base[0] == 17


def test_simple_and_log_return_spaces_and_directions():
    P = _toy_panel(n_coins=3, L=5)
    lp = P.logp["24h"]
    assert np.allclose(xs.returns(P, "24h", "short", "log", False), -lp)
    assert np.allclose(xs.returns(P, "24h", "long", "simple", False), np.exp(lp) - 1)
    assert np.allclose(xs.returns(P, "24h", "short", "simple", False), 1 - np.exp(lp))
    f = P.fund["24h"]
    assert np.allclose(xs.returns(P, "24h", "short", "simple", True), 1 - np.exp(lp) - f)


def test_g1_identity_leave_one_out_deviations_sum_to_zero():
    P = _toy_panel(n_coins=25, L=10)
    r = xs.returns(P, "24h", "long", "log", False)
    s = r.sum(axis=1, keepdims=True)
    loo = (s - r) / (r.shape[1] - 1)
    assert np.allclose((r - loo).sum(axis=1), 0.0)


def test_xs_event_selection_equals_engine(monkeypatch):
    df = _frame(n_hours=24 * 30)
    frames = {"5m": _df5(df), "1h": df, "4h": None}
    monkeypatch.setattr(es, "load_tf", lambda coin, tf, end: frames.get(tf))
    fire = np.zeros(len(df), bool)
    fire[[30, 50, 140, 200, 205, 400]] = True
    mod = types.SimpleNamespace(TIMEFRAME="1h",
                                compute=lambda d5, d1, d4: pd.Series(fire, index=d1.index))
    res = es.process_coin("SYN", mod, period_start=df.index[0], period_end_exclusive=None,
                          min_vol=5e5, k_baseline=20, seed=42, max_entry_gap_ms=180 * 60_000,
                          tf="1h", dedup_ms=72 * H, baseline_window_ms=7 * 86_400_000,
                          horizon_order=HS)
    lat = xs.lattice(df.index[0], df.index[-1] + pd.Timedelta("1h"), H)
    cols = xs.coin_columns(df, frames["5m"], None, lat, H, 180 * 60_000, HS, 5e5, None, False)
    raw = xs.firing_on_lattice(df, fire, lat)
    ev = xs.select_events(raw, cols, lat, int(lat[0]), 72 * H)
    assert np.array_equal(lat[ev], res["events"]["time_ms"])


def test_fallback_beta_recovers_slope_and_ignores_the_defining_window():
    days = np.arange(120, dtype=np.int64) * xs.DAY_MS
    rng = np.random.default_rng(5)
    C = 40
    mkt = rng.normal(0, 0.03, len(days))
    close = np.exp(np.cumsum(0.0 * mkt[:, None] + rng.normal(0, 0.01, (len(days), C)), axis=0))
    close[:, 0] = np.exp(np.cumsum(2.0 * mkt + rng.normal(0, 0.002, len(days))))
    close[:, 1:] = np.exp(np.cumsum(mkt[:, None] + rng.normal(0, 0.002, (len(days), C - 1)), axis=0))
    dp = xs.DailyPanel(days, [f"C{j}" for j in range(C)])
    for j in range(C):
        dp.put(j, close[:, j], np.ones(len(days), bool))
    dp.finish()
    t = np.array([100 * xs.DAY_MS], dtype=np.int64)
    D = 10 * xs.DAY_MS
    b, used = xs.fallback_beta(dp, t, np.array([0]), D)
    assert used[0] and abs(b[0] - (2 / 3 * 2.0 + 1 / 3)) < 0.1
    dp2 = xs.DailyPanel(days, dp.coins)
    c2 = close.copy()
    c2[91:, 0] *= np.linspace(1, 5, len(days) - 91)            # inside the defining window
    for j in range(C):
        dp2.put(j, c2[:, j], np.ones(len(days), bool))
    dp2.finish()
    b2, _ = xs.fallback_beta(dp2, t, np.array([0]), D)
    assert np.isclose(b[0], b2[0])


def test_h_block_keys():
    k = xs.h_block_keys(np.array([0, 1, 71, 72, 145]) * H, 0, "72h")
    assert list(k) == [0, 0, 0, 1, 2]


class _FakeSk:
    def __init__(self, t1, o1):
        self.lat1 = np.arange(0, 24 * 20, dtype=np.int64) * H
        self.lat4 = np.arange(0, 6 * 20, dtype=np.int64) * 4 * H
        self.days = np.arange(20, dtype=np.int64) * xs.DAY_MS
        self._d = {"t1": t1, "o1": o1, "t4": self.lat4[2:-2], "v4": np.ones(len(self.lat4) - 4)}

    def get(self, coin, key):
        return self._d.get(key)


def test_placebo_cv_identity_log_return_equals_beta_m_plus_shocks():
    t1 = np.r_[np.arange(5, 200), np.arange(210, 470)].astype(np.int64) * H   # one gap
    sk = _FakeSk(t1, np.full(len(t1), 10.0))
    F = types.SimpleNamespace(m=np.random.default_rng(1).normal(0, 0.004, len(sk.lat1)),
                              beta=np.array([1.7]), sigma=np.full((20, 1), 0.008))
    F.cumM = np.concatenate([[0.0], np.cumsum(F.m)])
    for world in ("log", "simple"):
        s = ap.synth_coin(0, "X", sk, F, world, 7, False)
        for df, tf, lat, bar in ((s.df1, "1h", sk.lat1, H), (s.df4, "4h", sk.lat4, 4 * H)):
            cols = xs.coin_columns(df, None, None, lat, bar, 240 * 60_000, HS, 0.0, None, False,
                                   vol_at_decision=np.ones(len(lat)))
            for h in HS:
                S, M = ap.window_terms(s, cols, h, tf, F.cumM)
                v = cols.valid[h]
                assert v.any()
                assert np.allclose(cols.logp[h][v], 1.7 * M[v] + S[v], atol=1e-10)
        assert (s.df1["high"] >= s.df1[["open", "close"]].max(axis=1) - 1e-12).all()
        assert (s.df1["low"] <= s.df1[["open", "close"]].min(axis=1) + 1e-12).all()


def test_simple_world_shocks_have_zero_mean_simple_return():
    t1 = np.arange(0, 24 * 20, dtype=np.int64) * H
    sk = _FakeSk(t1, np.full(len(t1), 10.0))
    F = types.SimpleNamespace(m=np.zeros(len(sk.lat1)), beta=np.array([1.0]),
                              sigma=np.full((20, 1), 0.02))
    F.cumM = np.concatenate([[0.0], np.cumsum(F.m)])
    g = []
    for seed in range(1, 400):
        s = ap.synth_coin(0, "X", sk, F, "simple", seed, False)
        g.append(np.exp(s.cumE[25] - s.cumE[1]) - 1.0)        # 24 hourly shocks
    assert abs(np.mean(g)) < 3 * np.std(g) / np.sqrt(len(g))


# ------------------------------------------------------------------ engine path (real-data runs)

def _world(n_coins=25, n_hours=24 * 30, seed=9):
    frames = {}
    for j in range(n_coins):
        df = _frame(n_hours=n_hours, seed=seed + j)
        frames[f"C{j:02d}"] = {"5m": _df5(df), "1h": df, "4h": None}
    return frames


def test_xs_engine_events_and_baseline_match_definitions(monkeypatch, tmp_path):
    frames = _world()
    coins = sorted(frames)
    monkeypatch.setattr(es, "load_tf", lambda coin, tf, end: frames[coin].get(tf))
    monkeypatch.setattr(es, "OUTPUT_ROOT", tmp_path)
    fires = {c: np.zeros(24 * 30, bool) for c in coins}
    fires["C00"][[30, 50, 140, 300]] = True
    fires["C01"][[50, 141]] = True                     # co-fires with C00 at bar 50
    fires["C02"][[200]] = True
    mod = types.SimpleNamespace(
        TIMEFRAME="1h", NEEDS_COIN=True,
        compute=lambda d5, d1, d4, coin: pd.Series(fires[coin], index=d1.index))
    args = types.SimpleNamespace(baseline_mode="xs", signal_variant=None, sub_period=None,
                                 out_tag=None, min_24h_vol=5e5, dedup_hours=72.0,
                                 bootstrap_iters=200, seed=42, round_trip_cost=0.0015,
                                 extra_cost=[0.0009])
    start = frames["C00"]["1h"].index[0]
    end = frames["C00"]["1h"].index[-1] + pd.Timedelta("1h")
    res = xs.run_xs_engine(mod, args, signal_name="toy", params={}, tf="1h", horizon_order=HS,
                           direction="long", funding=False, entry_gap_min=180,
                           period_start=start, period_end=end, period_label="toy",
                           coins=coins, d_hours=72.0)
    out = next((tmp_path / "toy").iterdir())
    ev = pd.read_csv(out / "events.csv")
    # events: the engine's own selection per coin (72h de-overlap keeps 30 then 140, not 50)
    want = {("C00", 30), ("C00", 140), ("C00", 300), ("C01", 50), ("C01", 141), ("C02", 200)}
    got = {(c, int((pd.Timestamp(t) - start) / pd.Timedelta("1h")))
           for c, t in zip(ev["coin"], ev["signal_time"])}
    assert got == want
    # baseline at C01's bar 50: every other coin with a valid 24h return, minus C00 (it fired
    # at bar 50 in-universe, before de-overlap, even though de-overlap suppressed its event)
    df = {c: frames[c]["1h"] for c in coins}
    t = 50
    others = [c for c in coins if c not in ("C00", "C01")]
    r = [np.log(df[c]["close"].iloc[t + 24] / df[c]["open"].iloc[t + 1]) for c in others]
    row = ev[(ev["coin"] == "C01") & (ev["signal_time"] == str(df["C01"].index[t]))]
    assert np.isclose(row["b_log_24h"].iloc[0], np.mean(r))
    assert int(row["n_base_24h"].iloc[0]) == len(others)
    assert res["diag"]["n_events_final"] == 6


@pytest.mark.parametrize("argv, needle", [
    (["--signal", "null_random_1h_long", "--baseline-mode", "xs-beta"], "not adopted"),
    (["--signal", "trend_pullback_4h_short"], "measured only under"),
    (["--signal", "null_random_4h", "--baseline-mode", "xs", "--baseline-exclusion-hours", "6"],
     "legacy-mode diagnostic"),
])
def test_engine_refuses_unadopted_or_unregistered_baseline_use(argv, needle, capsys):
    with pytest.raises(SystemExit):
        es.main(argv)
    assert needle in capsys.readouterr().err
