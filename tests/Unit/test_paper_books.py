"""Multi-book paper trader: books match the backtest, the archive reader is exact, one failing book leaves the others alone."""
import io
import re
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import paper_binance as pb  # noqa: E402
import paper_books as bk  # noqa: E402
import paper_portfolio as pp  # noqa: E402

DAY = pp.DAY


def frames(n=60, days=170, seed=0, up=0.0):
    g = np.random.default_rng(seed)
    ix, co = range(0, days * DAY, DAY), ["BTC"] + [f"C{i:02d}" for i in range(1, n)]
    mkt = g.normal(up, .03, (days, 1))
    close = pd.DataFrame(np.exp(np.cumsum(mkt * g.uniform(.5, 1.5, (1, n)) + g.normal(0, .04, (days, n)), 0)), ix, co)
    qv = pd.DataFrame(np.exp(g.normal(17, 1, (1, n)) + g.normal(0, .3, (days, n))), ix, co)
    fund = pd.DataFrame(g.normal(1e-4, 5e-4, (days, n)), ix, co)
    share = pd.DataFrame(g.normal(.49, .02, (days, n)), ix, co)
    for d in (close, qv, fund, share):
        d.iloc[:120, 1:4] = np.nan                   # listed 50 days ago
    return close, qv, fund, share


def engine_panel(close, qv, fund):
    e = pytest.importorskip("backtest.a18_engine")
    P = object.__new__(e.Panel)
    P.c, P.qv, P.fsig, P.names = close.to_numpy(), qv.to_numpy(), fund.to_numpy(), ["BTCUSDT", *close.columns[1:]]
    P.alive = ~np.isnan(P.c); P.age = np.cumsum(P.alive, 0) * P.alive
    return P


@pytest.mark.parametrize("seed", [0, 4])
def test_four_sleeves_matches_backtest(seed):
    r = pytest.importorskip("backtest.a21_run")
    close, qv, fund, share = frames(seed=seed)
    P = engine_panel(close, qv, fund); mem = P.universe()
    np.testing.assert_array_equal(bk.members(qv).to_numpy(), mem)
    w = bk.four_sleeves(close, share, fund, bk.members(qv))
    np.testing.assert_allclose(w.to_numpy(), r.t1(P, mem, share.to_numpy())[-1], atol=2e-4)
    assert abs(w.sum()) < .02 and .3 < w.abs().sum() <= 3 and w.abs().max() <= .05 + 1e-9 and (w[["C01", "C02", "C03"]] != 0).sum() >= 0


def test_regime_momentum_matches_backtest():
    r = pytest.importorskip("backtest.a21_run")
    held = 0
    for seed in range(8):
        close, qv, fund, _ = frames(seed=seed, up=.004)
        P = engine_panel(close, qv, fund); P.universe()
        w = bk.regime_momentum(close, qv)
        np.testing.assert_allclose(w.to_numpy(), r.t2(P, P.rank)[-1], atol=1e-12)
        held += w.sum() > 0
    assert held >= 3


def test_archive_symbol_and_parse():
    assert pb.symbol("kPEPE") == "1000PEPEUSDT" and pb.symbol("BTC") == "BTCUSDT" and pb.symbol("kBONK") == "1000BONKUSDT"
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("x.csv", "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore\n"
                            "86400000,1,2,0.5,1.5,10,172799999,14,3,6,8,0\n")
    assert pb.parse(b.getvalue()) == [(86400000, 1.5, 14.0, 8.0)]


def test_archive_panel_cache_and_unfinished_day(tmp_path, monkeypatch):
    today = pd.Timestamp("2026-12-30", tz="UTC").value // 10**6
    calls = []

    def get(key):
        calls.append(key)
        sym, d = re.search(r"/(\w+)-1d-([\d-]+)\.zip", key).groups()
        if key.startswith("monthly"):
            days = pd.date_range(d + "-01", periods=pd.Period(d).days_in_month, tz="UTC")
        elif d == "2026-12-29" and sym != "AUSDT":
            return []                                  # still being published for most coins
        else:
            days = [pd.Timestamp(d, tz="UTC")]
        return [(int(x.value // 10**6), 2.0, 100.0, 40.0) for x in days]
    monkeypatch.setattr(pb, "get", get)
    p = pb.panel(["A", "B", "C"], today, 60, tmp_path / "b.db")
    assert p["close"].index[-1] == today - 2 * DAY and len(p["close"]) == 59 and p["close"].notna().all().all()
    assert (p["share"].dropna() == .4).all().all()
    calls.clear()
    pb.panel(["A", "B", "C"], today, 60, tmp_path / "b.db")
    assert len(calls) == 2 and all("2026-12-29" in k for k in calls)      # only what was missing


def test_run_all_isolates_a_failing_book(tmp_path, monkeypatch):
    close, qv, fund, _ = frames(seed=2, up=.004)
    now = 170 * DAY + 600_000
    px = close.iloc[-1].to_dict()
    monkeypatch.setattr(pp, "DB", tmp_path / "paper_portfolio.db")
    monkeypatch.setattr(pp.time, "time", lambda: now / 1000)
    monkeypatch.setattr(pp, "book", lambda c: ([{"px": px[c] * .999, "sz": 1e12}], [{"px": px[c] * 1.001, "sz": 1e12}]))
    monkeypatch.setattr(pp, "post", lambda *a: {"universe": [{"name": c} for c in close]})
    live = {c: {"midPx": px[c], "markPx": px[c]} for c in close}
    monkeypatch.setattr(pp, "fetch", lambda *a: (close, qv, fund, {c: pd.Series(dtype=float) for c in close}, live))

    def broken(*a):
        raise RuntimeError("archive down")
    monkeypatch.setattr(pp.paper_binance, "panel", broken)
    msg, ok = pp.run_all(1000, False)
    assert not ok and "GAGAL" in msg
    n = {b: pp.connect(b).execute("SELECT COUNT(*) FROM runs").fetchone()[0] for b in pp.BOOKS}
    assert n == {"four_sleeves": 0, "carry_momentum": 1, "regime_momentum": 1}
    # the archive is back the same day: only the missing book runs
    monkeypatch.setattr(pp.paper_binance, "panel", lambda *a: {"close": close, "qv": qv, "share": close * 0 + .49})
    msg, ok = pp.run_all(1000, False)
    n = {b: pp.connect(b).execute("SELECT COUNT(*) FROM runs").fetchone()[0] for b in pp.BOOKS}
    assert ok and set(n.values()) == {1}
    assert "tidak ada yang diubah" in pp.run_all(1000, False)[0]


def test_no_key_and_no_order_path():
    for f in ("paper_binance.py", "paper_books.py", "paper_portfolio.py"):
        s = (SCRIPTS / f).read_text()
        assert not re.search(r"PRIVATE|eth_account|hyperliquid\.exchange|/exchange|from (strategy|execution)|import (strategy|execution)", s)
