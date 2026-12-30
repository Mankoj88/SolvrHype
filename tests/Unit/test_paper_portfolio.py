"""Paper portfolio (scripts/paper_portfolio.py): rules match the backtest engine, accounting is exact, no order path exists."""
import importlib.util
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

SRC = Path(__file__).resolve().parents[2] / "scripts" / "paper_portfolio.py"
spec = importlib.util.spec_from_file_location("paper_portfolio", SRC)
pp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pp)
DAY = pp.DAY


def frames(n=60, days=100, seed=0):
    g = np.random.default_rng(seed)
    ix, co = range(0, days * DAY, DAY), [f"C{i:02d}" for i in range(n)]
    close = pd.DataFrame(np.exp(np.cumsum(g.normal(0, .05, (days, n)), 0)), ix, co)
    qv = pd.DataFrame(np.exp(g.normal(14, 1, (1, n)) + g.normal(0, .3, (days, n))), ix, co)
    fund = pd.DataFrame(g.normal(1e-4, 5e-4, (days, n)), ix, co)
    late = co[:5]                                    # listed 50 days ago: too young
    for d in (close, qv, fund):
        d.loc[: 49 * DAY, late] = np.nan
    return close, qv, fund


def test_target_is_neutral_and_bounded():
    t = pp.target(*frames())
    assert abs(t.sum()) < 1e-12 and 0.2 < t.abs().sum() <= 1 + 1e-9
    assert (t[["C00", "C01", "C02", "C03", "C04"]] == 0).all()


def test_target_matches_backtest_engine():
    e = pytest.importorskip("backtest.a18_engine")
    close, qv, fund = frames(seed=3)
    P = object.__new__(e.Panel)
    P.c, P.qv, P.fsig = close.to_numpy(), qv.to_numpy(), fund.to_numpy()
    P.alive = ~np.isnan(P.c)
    P.age = np.cumsum(P.alive, 0) * P.alive
    W = e.s1_target(P, P.universe(min_med=pp.MIN_VOL))
    np.testing.assert_allclose(pp.target(close, qv, fund).to_numpy(), W[-pp.SLEEVES:].mean(0), atol=1e-12)


def test_no_look_ahead_inside_target():
    close, qv, fund = frames(seed=1)
    a = pp.target(close.iloc[:-1], qv.iloc[:-1], fund.iloc[:-1])
    close.iloc[-1] *= 50
    pd.testing.assert_series_equal(a, pp.target(close.iloc[:-1], qv.iloc[:-1], fund.iloc[:-1]))


def test_orders_minimum_and_full_close():
    o = pp.orders({"A": 1.0, "B": 0.5}, pd.Series({"A": 0.105, "C": -0.02, "D": 0.005}), 1000, {"A": 100, "B": 10, "C": 1, "D": 1})
    assert o == {"B": -5.0, "C": -20.0}              # A differs by 5, D wants 5: skipped; B is closed although small


def test_fill_walks_the_book():
    lv = [{"px": "100", "sz": "1"}, {"px": "110", "sz": "5"}]
    assert pp.fill_price(lv, 100) == pytest.approx(100)
    assert pp.fill_price(lv, 210) == pytest.approx(210 / 2)
    with pytest.raises(RuntimeError):
        pp.fill_price(lv, 1e6)


def test_day_accounting_and_idempotence(tmp_path, monkeypatch):
    close, qv, fund = frames(seed=2)
    clock = {"t": 100 * DAY + 600_000}
    px = close.iloc[-1].to_dict()
    monkeypatch.setattr(pp, "DB", tmp_path / "p.db")
    monkeypatch.setattr(pp.time, "time", lambda: clock["t"] / 1000)
    monkeypatch.setattr(pp, "book", lambda c: ([{"px": px[c] * .999, "sz": 1e9}], [{"px": px[c] * 1.001, "sz": 1e9}]))
    rate = pd.Series({100 * DAY + 3_600_000: 1e-3})

    def fetch(today, held):
        return close, qv, fund, {c: rate for c in close}, {c: {"midPx": px[c], "markPx": px[c]} for c in close}
    monkeypatch.setattr(pp, "fetch", fetch)
    pp.run(1000, False)
    con = pp.connect()
    eq, cash, fees, spread = con.execute("SELECT equity, cash, fees, spread FROM runs").fetchone()
    assert eq == pytest.approx(1000 - fees - spread, abs=1e-6) and fees > 0 and spread > 0
    assert "Sudah dijalankan" in pp.run(1000, False)
    q = dict(con.execute("SELECT coin, qty FROM positions"))
    old = dict(px)
    for c in list(px)[::2]:
        px[c] *= 1.02
    clock["t"] += DAY
    pp.run(1000, False)
    e2, f2, s2, fp = con.execute("SELECT equity, fees, spread, funding FROM runs ORDER BY day DESC LIMIT 1").fetchone()
    want_f = -sum(v * px[c] * 1e-3 for c, v in q.items())
    assert fp == pytest.approx(want_f)
    assert e2 == pytest.approx(eq + sum(v * (px[c] - old[c]) for c, v in q.items()) + want_f - f2 - s2, abs=1e-6)


def test_no_key_and_no_order_path():
    s = SRC.read_text()
    assert not re.search(r"PRIVATE|eth_account|hyperliquid\.exchange|/exchange|from (strategy|execution)|import (strategy|execution)", s)
