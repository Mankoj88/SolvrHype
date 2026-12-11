"""Weekly performance report math (monitoring.performance).

PSR / MinTRL are implemented in Solvira (no runtime dependency). The qtmath
cross-check below is DEV-ONLY: it runs when quant-trading-math is installed
from requirements-dev.txt and is skipped otherwise.
"""
import math
from datetime import date, datetime, timezone

import pytest

from monitoring import performance as P

pytestmark = pytest.mark.unit

FIXED = [0.012, -0.004, 0.0, 0.008, -0.015, 0.02, 0.0, 0.003, -0.002, 0.011,
         0.0, -0.007, 0.016, 0.004, 0.0, -0.01, 0.009, 0.0, 0.006, -0.003,
         0.025, -0.012, 0.0, 0.005, 0.001, -0.006, 0.014, 0.0, 0.002, -0.001]


class TestFormulas:
    def test_psr_and_mintrl_documented_values(self):
        # Values from the paper's normal case (also qtmath doctests).
        assert round(P.probabilistic_sharpe_ratio(0.1, 0.0, 100), 2) == 0.84
        assert round(P.min_track_record_length(0.1, 0.0)) == 273
        assert P.min_track_record_length(-0.1, 0.0) is None

    def test_fat_tails_and_negative_skew_lower_psr(self):
        base = P.probabilistic_sharpe_ratio(0.1, 0.0, 200)
        assert P.probabilistic_sharpe_ratio(0.1, 0.0, 200, skew=-1.0, kurtosis=8.0) < base

    def test_symmetric_series_has_zero_skew(self):
        mo = P.sample_moments([-2, -1, 0, 1, 2])
        assert mo["skew"] == pytest.approx(0.0)
        assert mo["std"] == pytest.approx(math.sqrt(2.5))

    def test_sharpe_annualised_with_365(self):
        st = P.series_stats(FIXED)
        mo = P.sample_moments(FIXED)
        assert st["sharpe_ann"] == pytest.approx(mo["mean"] / mo["std"] * math.sqrt(365))

    def test_undefined_when_too_short_or_flat(self):
        assert P.series_stats([0.0] * 10)["psr"] is None
        assert P.series_stats([0.01])["sharpe_ann"] is None


class TestDrawdownAndSeries:
    def test_drawdown_fixed_capital_and_underwater(self):
        dd = P.drawdown_stats([10, -5, -10, 3, 20, -1], capital_base=100)
        # equity 110,105,95,98,118,117 → max dd 15 from 110 (13.6%), 3 days under water
        assert dd["max_dd_usd"] == pytest.approx(15)
        assert dd["max_dd_pct"] == pytest.approx(15 / 110 * 100)
        assert dd["longest_underwater_days"] == 3

    def test_daily_series_zero_fills_days_without_closes(self):
        pos = [{"close_day": date(2026, 6, 2), "net_pnl": 2.0},
               {"close_day": date(2026, 6, 2), "net_pnl": -1.0},
               {"close_day": date(2026, 6, 5), "net_pnl": 4.0}]
        pnl, rets = P.daily_series(pos, date(2026, 6, 1), date(2026, 6, 5), 100.0)
        assert pnl == [0.0, 1.0, 0.0, 0.0, 4.0]
        assert rets == [0.0, 0.01, 0.0, 0.0, 0.04]


class TestVerdict:
    @pytest.mark.parametrize("psr,n,mintrl,expected", [
        (None, 0, None, "none"), (0.79, 100, 50, "none"),
        (0.80, 100, 50, "weak"), (0.974, 100, 50, "weak"),
        (0.975, 49, 50, "weak"), (0.975, 50, 50, "strong"), (0.99, 400, 300, "strong"),
    ])
    def test_fixed_thresholds(self, psr, n, mintrl, expected):
        assert P.edge_verdict(psr, n, mintrl) == expected


def _ms(y, m, d, h=0):
    return int(datetime(y, m, d, h, tzinfo=timezone.utc).timestamp() * 1000)


def _iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def _f(t, side, px, sz, start, fee=0.02):
    return {"time": t, "coin": "BTC", "side": side, "px": str(px), "sz": str(sz),
            "startPosition": str(start), "fee": str(fee), "feeToken": "USDC",
            "tid": t, "closedPnl": "0", "dir": "x", "hash": str(t), "oid": t}


class TestBuildReport:
    def _data(self):
        o1, c1 = _ms(2026, 6, 10, 1), _ms(2026, 6, 10, 5)
        o2, c2 = _ms(2026, 6, 12, 1), _ms(2026, 6, 12, 2)      # unlogged on exchange
        fills = [_f(o1, "B", 100, 1, 0), _f(c1, "A", 99, 1, 1),
                 _f(o2, "B", 100, 1, 0), _f(c2, "A", 98, 1, 1)]
        funding = [{"time": _ms(2026, 6, 10, 3), "delta": {"coin": "BTC", "usdc": "-0.1"}}]
        rows = [
            # NULL run_mode, matched → live; logged exit 100 (decision mid) vs fill 99
            {"asset": "BTC", "side": "long_close", "run_mode": None, "entry_price": 100,
             "exit_price": 100.0, "size_coin": 1, "pnl_usd": 0.0, "fees_usd": 0.04,
             "entry_time_utc": _iso(o1 + 2000), "exit_time_utc": _iso(c1 + 1000)},
            # dry-run row → excluded
            {"asset": "ETH", "side": "long_close", "run_mode": "dry_run", "entry_price": 1,
             "exit_price": 2, "size_coin": 1, "pnl_usd": 1.0, "fees_usd": 0,
             "entry_time_utc": _iso(o1), "exit_time_utc": _iso(c1)},
            # NULL run_mode, no exchange match → unverified, excluded
            {"asset": "SOL", "side": "long_close", "run_mode": None, "entry_price": 1,
             "exit_price": 2, "size_coin": 1, "pnl_usd": 5.0, "fees_usd": 0,
             "entry_time_utc": _iso(o1), "exit_time_utc": _iso(c1)},
        ]
        return rows, fills, funding

    def test_fills_based_pnl_vs_logged_and_exclusions(self):
        rows, fills, funding = self._data()
        r = P.build_report(rows, fills, funding, 100.0, date(2026, 6, 1), date(2026, 6, 14))
        w = r["windows"]["whole"]
        assert w["round_trips"] == 2                       # 1 logged + 1 unlogged
        assert w["round_trips_unlogged_on_exchange"] == 1
        # pos1: -1 gross -0.04 fees -0.1 funding; pos2: -2 -0.04
        assert w["net_pnl_usd"] == pytest.approx(-1.14 - 2.04)
        assert w["logged_net_pnl_usd"] == pytest.approx(-0.04)
        assert w["share_on_logged_pnl"] == 0
        assert r["positions_dry_run_excluded"] == 1
        assert r["positions_unverified_excluded"] == 1
        assert w["n_days"] == 14
        assert "Evidence of edge:" in P.format_report(r)

    def test_without_exchange_history_null_rows_excluded_and_flagged(self):
        rows, _, _ = self._data()
        rows.append(dict(rows[0], run_mode="live", asset="ARB"))
        r = P.build_report(rows, None, None, 100.0, date(2026, 6, 1), date(2026, 6, 14))
        w = r["windows"]["whole"]
        assert w["round_trips"] == 1 and w["share_on_logged_pnl"] == 1.0
        assert any("unavailable" in n for n in r["notes"])

    def test_unset_period_start_is_flagged_unconfirmed(self):
        rows, fills, funding = self._data()
        r = P.build_report(rows, fills, funding, 100.0, None, date(2026, 6, 14))
        assert r["period_start"] == "2026-06-10" and not r["period_confirmed"]
        assert "UNCONFIRMED" in P.format_report(r)

    def test_shortfall_summary_separates_stop_after_send(self):
        rows, fills, funding = self._data()
        rows[0].update(entry_is_decision_bps=4.0, exit_is_decision_bps=12.0,
                       exit_book_timing="after_send", exit_is_book_bps=1.0,
                       exit_half_spread_bps=0.5)
        r = P.build_report(rows, fills, funding, 100.0, date(2026, 6, 1), date(2026, 6, 14))
        s = r["shortfall"]["exit"]
        assert s["n_stop_after_send"] == 1 and s["n_execution"] == 0
        assert r["shortfall"]["entry"]["total_vs_decision_bps"] == pytest.approx(4.0)


class TestPeriodState:
    def test_capital_change_without_new_period_refuses(self, tmp_path):
        sp = tmp_path / "s.json"
        assert P._check_period_state(sp, date(2026, 6, 1), 100.0) is None
        assert "capital base changed" in P._check_period_state(sp, date(2026, 6, 1), 150.0)
        assert P._check_period_state(sp, date(2026, 7, 1), 150.0) is None


# ---------------------------------------------------- dev-only cross-checks
class TestAgainstScipy:
    def test_moments_match_scipy_unbiased(self):
        stats = pytest.importorskip("scipy.stats")
        mo = P.sample_moments(FIXED)
        assert mo["skew"] == pytest.approx(stats.skew(FIXED, bias=False))
        assert mo["kurt"] == pytest.approx(stats.kurtosis(FIXED, fisher=False, bias=False))


class TestAgainstQtmath:
    """github.com/51bodila/quant-trading-math @ 19e5237 (requirements-dev.txt)."""

    @pytest.mark.parametrize("sr,bench,n,skew,kurt", [
        (0.1, 0.0, 100, 0.0, 3.0), (0.05, 0.0, 365, -0.8, 7.5),
        (0.2, 0.05, 60, 0.4, 4.2), (-0.03, 0.0, 250, 1.1, 12.0),
    ])
    def test_psr(self, sr, bench, n, skew, kurt):
        q = pytest.importorskip("qtmath.level10_research_ml")
        assert P.probabilistic_sharpe_ratio(sr, bench, n, skew, kurt) == \
            pytest.approx(q.probabilistic_sharpe_ratio(sr, bench, n, skew, kurt), abs=1e-12)

    @pytest.mark.parametrize("sr,bench,skew,kurt", [
        (0.1, 0.0, 0.0, 3.0), (0.05, 0.0, -0.8, 7.5), (0.2, 0.05, 0.4, 4.2), (-0.1, 0.0, 0.0, 3.0),
    ])
    def test_min_track_record_length(self, sr, bench, skew, kurt):
        q = pytest.importorskip("qtmath.check")
        ours = P.min_track_record_length(sr, bench, skew, kurt)
        theirs = q.min_track_record_length(sr, bench, skew, kurt)
        assert (ours is None) == (theirs is None)
        if ours is not None:
            assert ours == pytest.approx(theirs, rel=1e-12)

    def test_full_series_matches_check_strategy(self):
        q = pytest.importorskip("qtmath.check")
        st = P.series_stats(FIXED)
        ref = q.check_strategy(FIXED, periods_per_year=365)
        assert st["sharpe_ann"] == pytest.approx(ref["sharpe"], rel=1e-9)
        assert st["psr"] == pytest.approx(ref["psr"], rel=1e-9)
        assert st["skew"] == pytest.approx(ref["skew"], rel=1e-9)
        assert st["kurtosis"] == pytest.approx(ref["kurtosis"], rel=1e-9)
        assert st["min_trl_days"] == pytest.approx(ref["min_track_record"], rel=1e-9)
