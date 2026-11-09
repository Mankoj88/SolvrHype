"""Amendment 10: buffered two-sided baseline, D declarations, exact design bias."""
from __future__ import annotations

import importlib
import pathlib
import types

import numpy as np
import pandas as pd
import pytest

from backtest import baseline_bias as bb
from backtest import event_study as es

H = 3_600_000
HORIZONS = ["24h", "48h", "72h"]


# ------------------------------------------------------------ band geometry

def test_bands_are_mirror_images_outside_the_buffer():
    pool = np.arange(0, 2000, dtype=np.int64) * H         # hourly pool, no gaps
    ev = np.array([400, 1500, 150], dtype=np.int64) * H
    B, L = 100 * H, 168 * H
    b_lo, b_hi, a_lo, a_hi, l_eff = es.buffered_bands(ev, pool, B, L, 0, 1999 * H)
    assert list(l_eff // H) == [168, 168, 50]              # t=150h: truncated to 50h
    for i, t in enumerate(ev):
        before, after = pool[b_lo[i]:b_hi[i]], pool[a_lo[i]:a_hi[i]]
        assert len(before) == len(after) == l_eff[i] // H
        assert (before < t - B).all() and (before >= t - B - l_eff[i]).all()
        assert (after > t + B).all() and (after <= t + B + l_eff[i]).all()
        # mirror images about t: same set of distances on both sides
        assert np.array_equal(np.sort(t - before), np.sort(after - t))


def test_no_room_before_or_after_gives_empty_bands():
    pool = np.arange(0, 600, dtype=np.int64) * H
    ev = np.array([90, 560], dtype=np.int64) * H           # inside B of an edge
    b_lo, b_hi, a_lo, a_hi, l_eff = es.buffered_bands(ev, pool, 100 * H, 168 * H, 0,
                                                       599 * H)
    assert (l_eff <= 0).all()
    assert (b_hi == b_lo).all() and (a_hi == a_lo).all()


# ------------------------------------------------------- engine, buffered mode

def _synthetic(monkeypatch, n_hours=24 * 60, seed=11):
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
    monkeypatch.setattr(es, "load_tf", lambda coin, tf, end: frames.get(tf))
    return frames


def _run(fire, **kw):
    mod = types.SimpleNamespace(
        TIMEFRAME="1h", compute=lambda d5, d1, d4: pd.Series(fire, index=d1.index))
    return es.process_coin(
        "SYN", mod, period_start=pd.Timestamp("2025-09-01", tz="UTC"),
        period_end_exclusive=None, min_vol=5e5, k_baseline=20, seed=42,
        max_entry_gap_ms=180 * 60_000, tf="1h", dedup_ms=72 * H,
        baseline_window_ms=7 * 86_400_000, horizon_order=HORIZONS, **kw)


def test_engine_buffered_draws_respect_buffer_bands_and_counts(monkeypatch):
    frames = _synthetic(monkeypatch)
    fire = np.zeros(len(frames["1h"]), dtype=bool)
    fire[[300, 700, 1000, 1300]] = True
    D = 24 * H
    buf = _run(fire, baseline_mode="buffered", defining_lookback_ms=D,
               allow_failed_baseline=True)
    leg = _run(fire)
    e_buf, e_leg = buf["events"], leg["events"]
    # identical event set and event returns in both modes
    assert np.array_equal(e_buf["time_ms"], e_leg["time_ms"])
    for h in HORIZONS:
        assert np.allclose(e_buf["ret"][h], e_leg["ret"][h], equal_nan=True)
    times = es.index_ms(frames["1h"].index)
    B = D + 72 * H
    s1 = times[-1] - 72 * H
    bd = e_buf["base_draws"]
    assert list(e_buf["n_base"]) == [20, 20, 20, 0]        # t=1300h: no room after
    for m, t in enumerate(e_buf["time_ms"]):
        sel = bd["event_ord"] == m
        s, side = bd["time_ms"][sel], bd["side"][sel]
        assert (side == -1).sum() == (side == 1).sum()
        assert (np.abs(s - t) > B).all() and (np.abs(s - t) <= B + 168 * H).all()
        assert (np.sign(s - t) == side).all()
        assert (s <= s1).all()                              # full 72h window fits
    assert buf["n_band_truncated"] == 0
    assert "side" not in e_leg["base_draws"] and "n_band_truncated" not in leg


# ------------------------------------------------------- D declarations

REGISTERED_D = {
    "null_random": 0, "null_random_15m": 0, "null_random_4h": 0,
    "null_random_1h_long": 0, "null_random_1h_short": 0,
    "funding_carry_long": 72, "funding_carry_short": 72,
    "trend_pullback_4h": 200, "breakout_retest_4h": 768, "breakout_24h": 24,
    "rel_strength_btc": 732, "extreme_dip_5m": 721, "extreme_dip_liq": 721,
    "legacy_dipbuy": 20, "legacy_dipbuy_loose": 20, "ema_cross_15m": 5,
    "trend_pullback_4h_short": 200, "breakout_retest_4h_short": 768,    # amendment 11g
}


def test_every_signal_module_declares_its_registered_d():
    root = pathlib.Path(es.__file__).parent / "signals"
    mods = sorted(p.stem for p in root.glob("*.py")
                  if p.stem not in ("__init__", "funding_carry"))
    assert sorted(REGISTERED_D) == mods
    for name in mods:
        m = importlib.import_module(f"backtest.signals.{name}")
        assert m.DEFINING_LOOKBACK_HOURS == REGISTERED_D[name], name


ACK = "--i-understand-buffered-failed-gate"


@pytest.mark.parametrize("argv, needle", [
    (["--signal", "trend_pullback_4h", "--baseline-mode", "buffered", ACK,
      "--defining-lookback-hours", "10"], "override D only"),    # override on a non-null
    (["--signal", "null_random_4h", "--defining-lookback-hours", "72"],
     "buffered only"),                                         # override in legacy mode
    (["--signal", "null_random_4h", "--baseline-mode", "buffered", ACK,
      "--baseline-exclusion-hours", "6"], "legacy-mode diagnostic"),
])
def test_cli_rejects_d_override_misuse(argv, needle, capsys):
    with pytest.raises(SystemExit):
        es.main(argv)
    assert needle in capsys.readouterr().err


# ------------------------------------------------------- failed-gate refusal

def test_cli_refuses_buffered_without_the_failed_gate_acknowledgement(capsys):
    with pytest.raises(SystemExit):
        es.main(["--signal", "null_random_4h", "--baseline-mode", "buffered"])
    err = capsys.readouterr().err
    assert "FAILED its validation gate" in err and ACK in err


def test_cli_rejects_the_acknowledgement_without_buffered_mode(capsys):
    with pytest.raises(SystemExit):
        es.main(["--signal", "null_random_4h", ACK])
    assert "buffered only" in capsys.readouterr().err


def test_amend10_runner_acknowledges_the_failed_gate_on_every_buffered_run(capsys):
    from backtest import amend10_runs as ar
    buffered = [flags for _, _, flags, _ in ar.RUNS if "buffered" in flags]
    legacy = [flags for _, _, flags, _ in ar.RUNS if "legacy" in flags]
    assert len(ar.RUNS) == 15 and len(buffered) == 10 and len(legacy) == 5
    assert all(ACK in f for f in buffered) and not any(ACK in f for f in legacy)
    assert ar.main(["--dry-run"]) == 0                     # prints, runs nothing
    assert capsys.readouterr().out.count(ACK) == 10


def test_process_coin_refuses_buffered_without_allow_flag(monkeypatch):
    frames = _synthetic(monkeypatch)
    fire = np.zeros(len(frames["1h"]), dtype=bool)
    fire[300] = True
    with pytest.raises(ValueError, match="FAILED its amendment-10 validation gate"):
        _run(fire, baseline_mode="buffered", defining_lookback_ms=24 * H)
    with pytest.raises(ValueError, match="not in"):
        _run(fire, baseline_mode="forward-only")


# ------------------------------------------------------- exact design bias

def test_bias_terms_match_brute_force():
    rng = np.random.default_rng(3)
    t = np.sort(rng.choice(np.arange(0, 3000), size=1800, replace=False)).astype(np.int64) * H
    r = {"24h": rng.normal(0, 0.02, len(t)), "72h": rng.normal(0.001, 0.03, len(t))}
    r["72h"][rng.random(len(t)) < 0.1] = np.nan
    s1 = t[-1] - 72 * H
    draw_ok = t <= s1
    W = L = 168 * H
    bufs = {"D0h": 72 * H, "D200h": 272 * H}
    got = bb.bias_terms(t, r, draw_ok, window_ms=W, band_ms=L, buffers_ms=bufs,
                        s0_ms=int(t[0]), s1_ms=int(s1))
    for h, v in r.items():
        # legacy
        tot, n = 0.0, 0
        for i in range(len(t)):
            w = (t >= t[i] - W) & (t <= t[i] + W) & ~np.isnan(v)
            if np.isnan(v[i]) or not w.any():
                continue
            tot += v[i] - v[w].mean()
            n += 1
        assert got["legacy"][h][1] == n and abs(got["legacy"][h][0] - tot) < 1e-9
        # buffered
        for label, B in bufs.items():
            tot, n = 0.0, 0
            for i in range(len(t)):
                le = min(L, (t[i] - B) - t[0], s1 - (t[i] + B))
                if le <= 0 or np.isnan(v[i]):
                    continue
                bm = draw_ok & (t >= t[i] - B - le) & (t < t[i] - B)
                am = draw_ok & (t > t[i] + B) & (t <= t[i] + B + le)
                if not bm.any() or not am.any():
                    continue
                bv, av = v[bm & ~np.isnan(v)], v[am & ~np.isnan(v)]
                if not len(bv) or not len(av):
                    continue
                tot += v[i] - (bv.mean() + av.mean()) / 2
                n += 1
            g = got[f"buffered:{label}"][h]
            assert g[1] == n and abs(g[0] - tot) < 1e-9, (h, label)
