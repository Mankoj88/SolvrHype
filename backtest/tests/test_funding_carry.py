"""Experiment 10 (amendment 9b): funding_carry signals, the engine's 1h mode,
short side and hour-by-hour funding accrual. Synthetic data only."""
import types

import numpy as np
import pandas as pd
import pytest

from backtest import event_study as es
from backtest.signals import funding_carry as fc
from backtest.signals import funding_carry_long, funding_carry_short
from backtest.signals import null_random_1h_long, null_random_1h_short

H = es.HOUR_MS
HORIZONS = es.HORIZON_SETS["1h"]


def _hours(n, start="2025-09-01"):
    return pd.date_range(start, periods=n, freq="1h", tz="UTC")


def _funding(idx, rates):
    return pd.DataFrame({"funding_rate": np.asarray(rates, dtype=float),
                         "premium": 0.0}, index=idx.rename("timestamp"))


def _bars1h(idx):
    c = np.linspace(100, 110, len(idx))
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                         "volume": 1.0, "volume_quote": 1e7}, index=idx)


# ------------------------------------------------------------------ signal

def test_thresholds_inclusive_and_direction_specific():
    idx = _hours(8)
    rates = [-0.0001, -0.00005, -0.0000499, 0.0000125, 0.00005, 0.0000499, 0.0003, -0.00005]
    df = _bars1h(idx)
    f = _funding(idx, rates)
    lo = funding_carry_long.compute(None, df, None, df_funding=f)
    sh = funding_carry_short.compute(None, df, None, df_funding=f)
    assert lo.tolist() == [True, True, False, False, False, False, False, True]
    assert sh.tolist() == [False, False, False, False, True, False, True, False]
    assert fc.PARAMS == {"funding_threshold": 0.00005}
    assert funding_carry_long.DIRECTION == "long" and funding_carry_short.DIRECTION == "short"
    assert funding_carry_long.TIMEFRAME == funding_carry_short.TIMEFRAME == "1h"
    assert funding_carry_long.NEEDS_FUNDING and funding_carry_short.NEEDS_FUNDING


def test_missing_hour_gives_no_signal_never_an_older_rate():
    idx = _hours(6)
    f = _funding(idx, [-0.001] * 6).drop(idx[3])          # hour 3 has no record
    s = funding_carry_long.compute(None, _bars1h(idx), None, df_funding=f)
    assert s.tolist() == [True, True, True, False, True, True]


def test_signal_at_t_uses_only_the_settlement_at_bar_open():
    rng = np.random.default_rng(4)
    idx = _hours(400)
    rates = rng.normal(0, 0.00008, len(idx))
    df = _bars1h(idx)
    full = funding_carry_short.compute(None, df, None, df_funding=_funding(idx, rates))
    for cut in (17, 150, 399):
        # truncating the funding history after t changes nothing up to t
        part = funding_carry_short.compute(None, df, None,
                                           df_funding=_funding(idx[:cut + 1], rates[:cut + 1]))
        assert (part.iloc[:cut + 1] == full.iloc[:cut + 1]).all()
        # rewriting every LATER settlement (incl. t + 1h, made at t's close) changes nothing at t
        r2 = rates.copy()
        r2[cut + 1:] = 1.0
        alt = funding_carry_short.compute(None, df, None, df_funding=_funding(idx, r2))
        assert (alt.iloc[:cut + 1] == full.iloc[:cut + 1]).all()
    # and the settlement AT t alone decides t
    r3 = np.zeros(len(idx))
    r3[200] = 0.00005
    s = funding_carry_short.compute(None, df, None, df_funding=_funding(idx, r3))
    assert np.flatnonzero(s.to_numpy()).tolist() == [200]


# ----------------------------------------------------------------- accrual

def test_accrual_sums_each_hours_own_rate_not_the_entry_rate_held_flat():
    """The registered guard against the flat-rate shortcut (amendment 9b)."""
    idx = _hours(200)
    hours = es.index_ms(idx)
    rates = np.zeros(len(idx))
    e = 10                                       # entry at the open of hour e
    rates[e] = -0.002                            # the extreme rate at entry ...
    rates[e + 1:e + 25] = -0.002 * 0.6 ** np.arange(1, 25)   # ... decays over the hold
    entry, exit_ = np.array([hours[e]]), np.array([hours[e] + 24 * H])
    acc_l, n_exp, n_miss = es.funding_accrual(entry, exit_, hours, rates, "long")
    acc_s, _, _ = es.funding_accrual(entry, exit_, hours, rates, "short")
    held = rates[e + 1:e + 25]                   # settlements E < H <= E + 24h
    assert np.isclose(acc_l[0], -held.sum(), rtol=0, atol=1e-15)
    assert np.isclose(acc_s[0], held.sum(), rtol=0, atol=1e-15)
    assert n_exp[0] == 24 and n_miss[0] == 0
    flat = -rates[e] * 24                        # what persistence would claim
    assert abs(acc_l[0] - flat) > 0.04 and abs(acc_l[0]) < 0.004
    # the settlement AT entry is not credited; the one AT exit is; the next is not
    for k, credited in ((e, False), (e + 24, True), (e + 25, False)):
        r2 = rates.copy()
        r2[k] += 0.5
        a2, _, _ = es.funding_accrual(entry, exit_, hours, r2, "long")
        assert (abs(a2[0] - acc_l[0]) > 0.4) == credited, k


def test_missing_hours_accrue_zero_and_are_counted():
    idx = _hours(100)
    hours = es.index_ms(idx)
    rates = np.full(len(idx), 0.0001)
    keep = np.ones(len(idx), dtype=bool)
    keep[[21, 22, 40]] = False                   # 21, 22 inside the hold; 40 outside
    entry, exit_ = np.array([hours[20]]), np.array([hours[20] + 10 * H])
    acc, n_exp, n_miss = es.funding_accrual(entry, exit_, hours[keep], rates[keep], "short")
    assert n_exp[0] == 10 and n_miss[0] == 2
    assert np.isclose(acc[0], 8 * 0.0001, rtol=0, atol=1e-15)


def test_accrual_edges_no_data_invalid_exit_and_off_hour_entry():
    hours = es.index_ms(_hours(50))
    rates = np.arange(50) * 1e-5
    # off-hour entry 12:05 -> first settlement 13:00
    e = hours[12] + 5 * 60_000
    acc, n_exp, _ = es.funding_accrual(np.array([e]), np.array([hours[12] + 2 * H]),
                                       hours, rates, "short")
    assert n_exp[0] == 2 and np.isclose(acc[0], rates[13] + rates[14])
    # invalid exit -> NaN, no counts; no funding file -> 0 accrued, all hours missing
    acc, n_exp, n_miss = es.funding_accrual(np.array([hours[0], hours[0]]),
                                            np.array([-1, hours[0] + 5 * H]),
                                            np.array([], dtype=np.int64), np.array([]), "long")
    assert np.isnan(acc[0]) and n_exp[0] == 0
    assert acc[1] == 0.0 and n_exp[1] == 5 and n_miss[1] == 5
    # hold partly beyond the last record: the beyond-data hours are missing
    acc, n_exp, n_miss = es.funding_accrual(np.array([hours[45]]), np.array([hours[45] + 10 * H]),
                                            hours, rates, "short")
    assert n_exp[0] == 10 and n_miss[0] == 6 and np.isclose(acc[0], rates[46:50].sum())


def test_funding_sign_convention_constants():
    # docs: positive rate -> longs pay shorts
    assert es.FUNDING_ACCRUAL_SIGN == {"long": -1.0, "short": 1.0}


# ------------------------------------------------------------ engine paths

def test_1h_entry_exit_and_universe_mapping():
    idx = _hours(120)
    df = _bars1h(idx)
    times = es.index_ms(idx)
    rets, ok, et, epx, ex = es.forward_return_arrays(
        times, df["open"].to_numpy(), df["close"].to_numpy(), np.array([5]),
        180 * 60_000, es.TF_MS["1h"], HORIZONS, return_exit=True)
    assert ok[0] and et[0] == times[6] and epx[0] == df["open"].iloc[6]
    # 24h after entry = close of the bar opening at entry + 23h (index 29)
    assert np.isclose(rets["24h"][0], np.log(df["close"].iloc[29] / epx[0]))
    assert ex["24h"][0] == times[6] + 24 * H and ex["72h"][0] == times[6] + 72 * H
    # the default call keeps its old 4-tuple shape
    assert len(es.forward_return_arrays(times, df["open"].to_numpy(),
                                        df["close"].to_numpy(), np.array([5]),
                                        180 * 60_000, es.TF_MS["1h"], HORIZONS)) == 4
    # universe: a 1h bar takes the 5m rolling value as of its CLOSE
    idx5 = pd.date_range("2025-09-01", periods=24 * 12 + 12, freq="5min", tz="UTC")
    vq = np.zeros(len(idx5))
    vq[-1] = 1e9                                 # lands only in the last 5m bar
    m = es.universe_mask(pd.DataFrame({"volume_quote": vq}, index=idx5),
                         pd.date_range(idx5[-24], periods=2, freq="1h", tz="UTC"), "1h", 5e5)
    assert list(m) == [False, True]
    assert es.DEFAULT_ENTRY_GAP_MIN["1h"] == 180 and es.DEFAULT_BASELINE_WINDOW_DAYS["1h"] == 7


def test_short_excursions_swap_and_negate():
    idx = _hours(30)
    df = _bars1h(idx)
    t = es.index_ms(idx)
    args = (t, df["high"].to_numpy(), df["low"].to_numpy(), np.array([3]),
            np.array([df["open"].iloc[3]]), np.array([t[3]]), 10 * H, H)
    mfe_l, mae_l = es.excursion_arrays(*args)
    mfe_s, mae_s = es.excursion_arrays(*args, direction="short")
    assert mfe_s[0] == -mae_l[0] and mae_s[0] == -mfe_l[0]
    assert mae_s[0] < 0 < mfe_s[0]


def _synthetic(monkeypatch, n_hours=24 * 60, seed=7):
    rng = np.random.default_rng(seed)
    idx5 = pd.date_range("2025-09-01", periods=n_hours * 12, freq="5min", tz="UTC")
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, len(idx5))))
    open_ = np.r_[100.0, close[:-1]]
    df5 = pd.DataFrame({"open": open_, "high": np.maximum(open_, close) * 1.001,
                        "low": np.minimum(open_, close) * 0.999, "close": close,
                        "volume": 1.0, "volume_quote": 1e6}, index=idx5)
    agg = {"open": "first", "high": "max", "low": "min", "close": "last",
           "volume": "sum", "volume_quote": "sum"}
    frames = {"5m": df5, "1h": df5.resample("1h").agg(agg), "4h": df5.resample("4h").agg(agg)}
    idx1h = frames["1h"].index
    rates = rng.normal(0.00001, 0.0001, len(idx1h))
    fund = _funding(idx1h, rates)
    monkeypatch.setattr(es, "load_tf", lambda coin, tf, end: frames.get(tf))
    monkeypatch.setattr(es, "load_funding", lambda coin, end: fund)
    return frames, fund


def _mod(direction, fire):
    return types.SimpleNamespace(
        TIMEFRAME="1h", NEEDS_FUNDING=True, DIRECTION=direction,
        compute=lambda d5, d1, d4, df_funding=None: pd.Series(fire, index=d1.index))


def _run(direction, fire, **kw):
    return es.process_coin(
        "SYN", _mod(direction, fire), period_start=pd.Timestamp("2025-09-01", tz="UTC"),
        period_end_exclusive=None, min_vol=5e5, k_baseline=20, seed=42,
        max_entry_gap_ms=180 * 60_000, tf="1h", dedup_ms=72 * H,
        baseline_window_ms=7 * 86_400_000, horizon_order=HORIZONS,
        direction=direction, funding=True, **kw)


def test_engine_short_mirrors_long_for_events_and_baseline(monkeypatch):
    frames, fund = _synthetic(monkeypatch)
    fire = np.zeros(len(frames["1h"]), dtype=bool)
    fire[[100, 300, 520, 800, 1100]] = True
    lo, sh = _run("long", fire)["events"], _run("short", fire)["events"]
    assert np.array_equal(lo["base_draws"]["time_ms"], sh["base_draws"]["time_ms"])
    for h in HORIZONS:
        for who in ("ev", "draws"):
            cl, cs = lo["components"][who], sh["components"][who]
            assert np.allclose(cs["pret"][h], -cl["pret"][h], equal_nan=True)
            assert np.allclose(cs["fund"][h], -cl["fund"][h], equal_nan=True)
        # total = price + funding, for events and every baseline draw
        for ev_ in (lo, sh):
            c = ev_["components"]
            assert np.allclose(ev_["ret"][h], c["ev"]["pret"][h] + c["ev"]["fund"][h],
                               equal_nan=True)
            assert np.allclose(ev_["base_draws"]["ret"][h],
                               c["draws"]["pret"][h] + c["draws"]["fund"][h], equal_nan=True)


def test_engine_accrual_matches_independent_sum_over_held_hours(monkeypatch):
    frames, fund = _synthetic(monkeypatch)
    fire = np.zeros(len(frames["1h"]), dtype=bool)
    fire[[200, 600, 1000]] = True
    ev = _run("short", fire)["events"]
    s = fund["funding_rate"]
    c = ev["components"]
    for who, entry in (("ev", ev["entry_time_ms"]), ("draws", ev["base_draws"]["entry_time_ms"])):
        for h in HORIZONS:
            for e, x, got in zip(entry, c[who]["exit"][h], c[who]["fund"][h]):
                if x < 0:
                    assert np.isnan(got)
                    continue
                held = s[(s.index > pd.Timestamp(e, unit="ms", tz="UTC"))
                         & (s.index <= pd.Timestamp(x, unit="ms", tz="UTC"))]
                assert abs(got - held.sum()) < 1e-12       # short: +rate


def test_engine_does_not_hold_the_signal_hours_rate_flat(monkeypatch):
    """Extreme rate at the signal hour t AND the entry hour t + 1h, zero from
    then on: a correct engine accrues exactly 0 for every event (its first
    settlement is t + 2h); holding either of those rates flat would accrue
    0.001 x h."""
    frames, fund = _synthetic(monkeypatch)
    fire = np.zeros(len(frames["1h"]), dtype=bool)
    sig_hours = np.array([150, 450, 750, 1050])
    fire[sig_hours] = True
    r = np.zeros(len(fund))
    r[sig_hours] = -0.001
    r[sig_hours + 1] = -0.001
    fund["funding_rate"] = r
    ev = _run("long", fire)["events"]
    assert len(ev["time_ms"]) == 4
    for h in HORIZONS:
        assert np.all(ev["components"]["ev"]["fund"][h] == 0.0), h


def test_null_controls_independent_and_at_registered_rate():
    idx = _hours(24 * 300)
    df = _bars1h(idx)
    a = null_random_1h_long.compute(None, df, None, coin="BTC")
    b = null_random_1h_short.compute(None, df, None, coin="BTC")
    assert null_random_1h_long.DIRECTION == "long" and null_random_1h_short.DIRECTION == "short"
    assert null_random_1h_long.NEEDS_FUNDING and null_random_1h_short.NEEDS_FUNDING
    assert 0.008 < a.mean() < 0.012 and 0.008 < b.mean() < 0.012
    assert (a & b).sum() < 0.05 * a.sum()          # independent, not mirror images


def test_bad_direction_rejected():
    with pytest.raises(ValueError):
        fc.fires(_bars1h(_hours(3)), _funding(_hours(3), [0, 0, 0]), "sideways")
