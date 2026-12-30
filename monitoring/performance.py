"""
Weekly performance report — deterministic, plain numbers, NO suggestions.

Replaces the LLM weekly review (row-counted win rate cannot support parameter
changes). Nothing here may feed an entry, exit, sizing or order decision.

Return series: one value per UTC calendar day =
    (net P&L of positions whose LAST close fell on that day) / C
with 0 on days without closes. C = INITIAL_CAPITAL_USD, fixed (no compounding).
Sharpe, PSR and MinTRL do not depend on C; only drawdown % does. A change of C
requires a new report period (REPORT_PERIOD_START) — enforced via
data/reports/period_state.json.

Statistics (Bailey & Lopez de Prado 2012), per-period (daily) Sharpe:
    SR   = mean / std(ddof=1)            annualised: SR * sqrt(365)
    PSR  = Phi( (SR - SR*) sqrt(n-1) / sqrt(1 - g3 SR + (g4-1)/4 SR^2) )
    MinTRL = 1 + (1 - g3 SR + (g4-1)/4 SR^2) (z_0.95 / (SR - SR*))^2
g3 = unbiased sample skew (G1), g4 = unbiased RAW kurtosis (3 = normal), the
same conventions as qtmath (scipy bias=False). If the variance term is <= 0
the normal case (g3=0, g4=3) is used and flagged, as qtmath does.
"""
import json
import math
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import NormalDist
from typing import Optional

from loguru import logger

from monitoring import fills as _fills
from monitoring.costs import BOOK_BEFORE_SEND, row_net_pnl

PERIODS_PER_YEAR = 365
PSR_WEAK = 0.80
PSR_STRONG = 0.975
MIN_TRL_CONFIDENCE = 0.95
_N = NormalDist()


# ----------------------------------------------------------------- statistics
def sample_moments(x: list) -> dict:
    n = len(x)
    if n < 2:
        return {"n": n, "mean": (x[0] if x else None), "std": None, "skew": None, "kurt": None}
    m = sum(x) / n
    d = [v - m for v in x]
    m2 = sum(v * v for v in d) / n
    std = math.sqrt(sum(v * v for v in d) / (n - 1))
    skew = kurt = None
    if m2 > 0 and n > 2:
        m3 = sum(v ** 3 for v in d) / n
        g1 = m3 / m2 ** 1.5
        skew = math.sqrt(n * (n - 1)) / (n - 2) * g1
    if m2 > 0 and n > 3:
        m4 = sum(v ** 4 for v in d) / n
        g2 = m4 / m2 ** 2 - 3.0
        excess = ((n + 1) * g2 + 6.0) * (n - 1) / ((n - 2) * (n - 3))
        kurt = excess + 3.0
    return {"n": n, "mean": m, "std": std, "skew": skew, "kurt": kurt}


def _var_term(sr, skew, kurt):
    return 1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr ** 2


def probabilistic_sharpe_ratio(sr: float, sr_benchmark: float, n_obs: int,
                               skew: float = 0.0, kurtosis: float = 3.0) -> float:
    """P(true per-period Sharpe > benchmark). kurtosis is RAW (3 = normal)."""
    if n_obs < 2:
        raise ValueError("n_obs must be at least 2")
    var = _var_term(sr, skew, kurtosis)
    if var <= 0:
        raise ValueError("invalid skew/kurtosis for this Sharpe")
    return _N.cdf((sr - sr_benchmark) * math.sqrt(n_obs - 1) / math.sqrt(var))


def min_track_record_length(sr: float, sr_benchmark: float, skew: float = 0.0,
                            kurtosis: float = 3.0,
                            confidence: float = MIN_TRL_CONFIDENCE) -> Optional[float]:
    """Observations needed for PSR to reach `confidence`. None if SR <= SR*."""
    if sr <= sr_benchmark:
        return None
    var = _var_term(sr, skew, kurtosis)
    if var <= 0:
        return None
    z = _N.inv_cdf(confidence)
    return 1.0 + var * (z / (sr - sr_benchmark)) ** 2


def series_stats(returns: list) -> dict:
    """Sharpe / PSR(0) / MinTRL(95%) on a daily return series."""
    mo = sample_moments(returns)
    out = {"n_days": mo["n"], "skew": mo["skew"], "kurtosis": mo["kurt"],
           "sharpe_daily": None, "sharpe_ann": None, "psr": None,
           "min_trl_days": None, "moments_fallback": False, "note": None}
    if mo["n"] < 2 or not mo["std"]:
        out["note"] = "fewer than 2 days or zero variance: Sharpe undefined"
        return out
    sr = mo["mean"] / mo["std"]
    out["sharpe_daily"] = sr
    out["sharpe_ann"] = sr * math.sqrt(PERIODS_PER_YEAR)
    skew = mo["skew"] if mo["skew"] is not None else 0.0
    kurt = mo["kurt"] if mo["kurt"] is not None else 3.0
    if _var_term(sr, skew, kurt) <= 0:
        skew, kurt, out["moments_fallback"] = 0.0, 3.0, True
    out["psr"] = probabilistic_sharpe_ratio(sr, 0.0, mo["n"], skew, kurt)
    out["min_trl_days"] = min_track_record_length(sr, 0.0, skew, kurt)
    return out


def drawdown_stats(daily_pnl: list, capital_base: float) -> dict:
    """Fixed-capital (non-compounding) equity C + cumsum(pnl)."""
    eq, peak = capital_base, capital_base
    mdd_usd = mdd_pct = 0.0
    run = longest = 0
    for p in daily_pnl:
        eq += p
        if eq >= peak:
            peak, run = eq, 0
        else:
            run += 1
            longest = max(longest, run)
            mdd_usd = max(mdd_usd, peak - eq)
            if peak > 0:
                mdd_pct = max(mdd_pct, (peak - eq) / peak * 100)
    return {"max_dd_usd": mdd_usd, "max_dd_pct": mdd_pct, "longest_underwater_days": longest}


def edge_verdict(psr: Optional[float], n_days: int, min_trl_days: Optional[float]) -> str:
    if psr is None or psr < PSR_WEAK:
        return "none"
    if psr >= PSR_STRONG and min_trl_days is not None and n_days >= min_trl_days:
        return "strong"
    return "weak"


def daily_series(positions: list, start: date, end: date, capital_base: float):
    """positions: [{close_day: date, net_pnl: float}] → (pnl list, return list)."""
    pnl_by_day: dict = {}
    for p in positions:
        d = p["close_day"]
        if start <= d <= end:
            pnl_by_day[d] = pnl_by_day.get(d, 0.0) + p["net_pnl"]
    days = (end - start).days + 1
    pnl = [pnl_by_day.get(start + timedelta(days=i), 0.0) for i in range(max(days, 0))]
    return pnl, [x / capital_base for x in pnl]


# ------------------------------------------------------------- shortfall avg
def _mean(xs):
    xs = [x for x in xs if x is not None]
    return (sum(xs) / len(xs), len(xs)) if xs else (None, 0)


def shortfall_summary(db_pos: list) -> dict:
    """Averages from the v4 cost columns. Entry legs once per position, exit
    legs once per close row. Execution cost / half-spread / slippage use only
    rows with a before_send book; stops have none (no snapshot by design) and
    their total cost vs decision is also shown on its own."""
    out = {}
    for leg in ("entry", "exit"):
        recs = []
        for p in db_pos:
            rows = p["rows"][:1] if leg == "entry" else p["rows"]
            recs.extend(rows)
        tot, n_tot = _mean([r.get(f"{leg}_is_decision_bps") for r in recs])
        pre = [r for r in recs if r.get(f"{leg}_book_timing") == BOOK_BEFORE_SEND]
        exe, n_exe = _mean([r.get(f"{leg}_is_book_bps") for r in pre])
        hs, n_hs = _mean([r.get(f"{leg}_half_spread_bps") for r in pre])
        slip, _ = _mean([(r[f"{leg}_is_book_bps"] - r[f"{leg}_half_spread_bps"])
                         for r in pre if r.get(f"{leg}_is_book_bps") is not None
                         and r.get(f"{leg}_half_spread_bps") is not None])
        stops = [r for r in recs if leg == "exit" and
                 r.get("exit_reason") in ("sl", "be_stop", "structure_break")]
        post_tot, n_post = _mean([r.get(f"{leg}_is_decision_bps") for r in stops])
        fetch, n_fetch = _mean([r.get(f"{leg}_book_fetch_ms") for r in recs])
        out[leg] = {"total_vs_decision_bps": tot, "n_total": n_tot,
                    "execution_vs_book_bps": exe, "n_execution": n_exe,
                    "half_spread_bps": hs, "slippage_bps": slip,
                    "stop_total_bps": post_tot, "n_stop": n_post,
                    "book_fetch_ms_avg": fetch, "n_book": n_fetch}
    return out


# ------------------------------------------------------------- position P&L
def position_pnl(db_pos: list, matched: dict) -> list:
    """Per-position net P&L (after fees, + funding where known) with source:
    'exchange_fills' > 'db_fills' > 'logged'. Also the logged value for the gap."""
    out = []
    for i, p in enumerate(db_pos):
        logged = sum(float(r.get("pnl_usd") or 0) - float(r.get("fees_usd") or 0)
                     for r in p["rows"])
        ex = matched.get(i)
        if ex is not None and ex["gross_pnl"] is not None:
            net = ex["gross_pnl"] - ex["fees"] + ex["funding"]
            src = "exchange_fills"
            close_ms = ex["close_time_ms"]
        else:
            vals = [row_net_pnl(r) for r in p["rows"]]
            if vals and all(s == "fills" for _, s in vals):
                net, src = sum(v for v, _ in vals), "db_fills"
            else:
                net, src = logged, "logged"
            close_ms = p["close_time_ms"]
        out.append({"asset": p["asset"], "entry_time_utc": p["entry_time_utc"],
                    "net_pnl": net, "logged_net_pnl": logged, "source": src,
                    "close_day": datetime.fromtimestamp((close_ms or 0) / 1000,
                                                        tz=timezone.utc).date()})
    return out


def unlogged_exchange_positions(exp: list, matched: dict) -> list:
    used = {id(e) for e in matched.values()}
    out = []
    for e in exp:
        if id(e) in used or e["close_time_ms"] is None or e["gross_pnl"] is None:
            continue
        out.append({"asset": e["coin"], "entry_time_utc": None,
                    "net_pnl": e["gross_pnl"] - e["fees"] + e["funding"],
                    "logged_net_pnl": 0.0, "source": "exchange_unlogged",
                    "close_day": datetime.fromtimestamp(e["close_time_ms"] / 1000,
                                                        tz=timezone.utc).date(),
                    "hold_s": (e["close_time_ms"] - e["open_time_ms"]) / 1000})
    return out


# ------------------------------------------------------------------- report
def build_report(rows: list, exchange_fills: Optional[list], funding: Optional[list],
                 capital_base: float, period_start: Optional[date], today: date,
                 now_ms: Optional[int] = None) -> dict:
    """Pure: rows = trades table dicts; exchange_fills/funding = API lists or
    None when unavailable."""
    now_ms = now_ms or int(time.time() * 1000)
    notes = []
    dbp_all = _fills.db_positions(rows)
    exp, matched = [], {}
    if exchange_fills is not None:
        exp = _fills.reconstruct_positions(exchange_fills)
        if funding is not None:
            _fills.attribute_funding(exp, funding, now_ms)
        else:
            notes.append("funding history unavailable: funding excluded")
        matched = _fills.match_positions(dbp_all, exp)
    else:
        notes.append("exchange fill history unavailable: rows without run_mode "
                     "cannot be verified as live and are excluded; funding excluded")

    # Live = run_mode 'live', or run_mode NULL and matched to a real fill.
    live_idx = [i for i, p in enumerate(dbp_all)
                if "dry_run" not in p["run_modes"]
                and ("live" in p["run_modes"] or i in matched)]
    n_dry = sum(1 for p in dbp_all if "dry_run" in p["run_modes"])
    n_unverified = sum(1 for i, p in enumerate(dbp_all)
                       if p["run_modes"] <= {None} and i not in matched)
    dbp = [dbp_all[i] for i in live_idx]
    m_live = {k: matched[i] for k, i in enumerate(live_idx) if i in matched}
    pos = position_pnl(dbp, m_live)
    unlogged = unlogged_exchange_positions(exp, matched)
    all_pos = pos + unlogged

    period_confirmed = period_start is not None
    if period_start is None:
        firsts = [p["close_day"] for p in all_pos]
        opens = [datetime.fromtimestamp(e["open_time_ms"] / 1000, tz=timezone.utc).date()
                 for e in matched.values() if e["open_time_ms"]]
        cand = opens or firsts
        period_start = min(cand) if cand else today
        notes.append(f"REPORT_PERIOD_START not set: using first matched live fill "
                     f"{period_start} (UNCONFIRMED)")

    in_period = [p for p in all_pos if p["close_day"] >= period_start]
    out = {"period_start": str(period_start), "period_confirmed": period_confirmed,
           "today": str(today), "capital_base_usd": capital_base,
           "positions_dry_run_excluded": n_dry, "positions_unverified_excluded": n_unverified,
           "notes": notes, "windows": {}}

    for label, start in (("whole", period_start),
                         ("last_90d", max(period_start, today - timedelta(days=89)))):
        win = [p for p in in_period if start <= p["close_day"] <= today]
        pnl, rets = daily_series(win, start, today, capital_base)
        st = series_stats(rets)
        dd = drawdown_stats(pnl, capital_base)
        n = len(win)
        n_logged = sum(1 for p in win if p["source"] == "logged")
        out["windows"][label] = {
            "start": str(start), "round_trips": n,
            "round_trips_unlogged_on_exchange": sum(1 for p in win if p["source"] == "exchange_unlogged"),
            "net_pnl_usd": sum(p["net_pnl"] for p in win),
            "logged_net_pnl_usd": sum(p["logged_net_pnl"] for p in win),
            "share_on_logged_pnl": (n_logged / n) if n else None,
            **st, **dd,
            "verdict": edge_verdict(st["psr"], st["n_days"], st["min_trl_days"]),
        }
    win_db = [p for p in dbp if (p["close_time_ms"] or 0) >= int(datetime.combine(
        period_start, datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000)]
    out["shortfall"] = shortfall_summary(win_db)
    return out


def _f(x, fmt="{:.2f}", na="n/a"):
    return na if x is None else fmt.format(x)


def format_report(r: dict) -> str:
    w, w90 = r["windows"]["whole"], r["windows"]["last_90d"]
    L = [f"Period: {r['period_start']} → {r['today']}"
         f"{'' if r['period_confirmed'] else ' (UNCONFIRMED)'}",
         f"Capital base (fixed): ${r['capital_base_usd']:.2f}  | daily returns, 0 on no-close days", ""]
    hdr = f"{'':26}{'whole':>12}{'last 90d':>12}"
    L.append(hdr)

    def row(name, key, fmt="{:.2f}"):
        L.append(f"{name:26}{_f(w.get(key), fmt):>12}{_f(w90.get(key), fmt):>12}")
    row("Round trips (positions)", "round_trips", "{:d}")
    row("  of which unlogged", "round_trips_unlogged_on_exchange", "{:d}")
    row("Net P&L $ (fills)", "net_pnl_usd", "{:+.2f}")
    row("Net P&L $ (as logged)", "logged_net_pnl_usd", "{:+.2f}")
    row("Share on logged P&L", "share_on_logged_pnl", "{:.0%}")
    row("Days", "n_days", "{:d}")
    row("Sharpe (ann., 365)", "sharpe_ann", "{:.2f}")
    row("PSR vs 0", "psr", "{:.3f}")
    row("MinTRL 95% (days)", "min_trl_days", "{:.0f}")
    row("Skew", "skew", "{:.2f}")
    row("Kurtosis (raw)", "kurtosis", "{:.2f}")
    row("Max drawdown $", "max_dd_usd", "{:.2f}")
    row("Max drawdown %", "max_dd_pct", "{:.1f}")
    row("Longest under water (d)", "longest_underwater_days", "{:d}")
    L.append("")
    for leg in ("entry", "exit"):
        s = r["shortfall"][leg]
        if not s["n_total"]:
            L.append(f"Shortfall {leg}: n/a (no decision-price data yet)")
            continue
        L.append(f"Shortfall {leg} (bps, cost +): total vs decision "
                 f"{_f(s['total_vs_decision_bps'], '{:+.1f}')} (n={s['n_total']}); "
                 f"execution vs book mid {_f(s['execution_vs_book_bps'], '{:+.1f}')} "
                 f"= half-spread {_f(s['half_spread_bps'], '{:.1f}')} + slippage "
                 f"{_f(s['slippage_bps'], '{:+.1f}')} (n={s['n_execution']})")
        if s["n_stop"]:
            L.append(f"  of which stops (no book snapshot by design): total vs decision "
                     f"{_f(s['stop_total_bps'], '{:+.1f}')} (n={s['n_stop']})")
    L.append("")
    if r["positions_dry_run_excluded"] or r["positions_unverified_excluded"]:
        L.append(f"Excluded: {r['positions_dry_run_excluded']} dry-run, "
                 f"{r['positions_unverified_excluded']} unverified positions")
    for n in r["notes"]:
        L.append(f"Note: {n}")
    if w["moments_fallback"]:
        L.append("Note: skew/kurtosis incompatible with Sharpe; PSR/MinTRL use normal moments")
    L.append(f"Evidence of edge: {w['verdict']}  (PSR<{PSR_WEAK}: none; "
             f"{PSR_WEAK}–{PSR_STRONG}: weak; ≥{PSR_STRONG} and days ≥ MinTRL: strong)")
    return "\n".join(L)


# --------------------------------------------------------- live entry point
def _load_rows(db_path) -> list:
    uri = f"file:{Path(db_path).as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM trades WHERE exit_time_utc IS NOT NULL").fetchall()]
    finally:
        conn.close()


def _check_period_state(state_path: Path, period_start: Optional[date],
                        capital_base: float) -> Optional[str]:
    """Error text if the capital base changed without a new period start."""
    try:
        prev = json.loads(state_path.read_text())
    except (OSError, ValueError):
        prev = None
    key = str(period_start) if period_start else None
    if prev and prev.get("period_start") == key and \
            abs(float(prev.get("capital_base_usd", capital_base)) - capital_base) > 1e-9:
        return (f"capital base changed ({prev['capital_base_usd']} → {capital_base}) "
                f"without a new REPORT_PERIOD_START — set a new period start; "
                f"report not computed")
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"period_start": key, "capital_base_usd": capital_base}))
    return None


def run_weekly_report() -> dict:
    from config import (DB_PATH, DATA_DIR, INITIAL_CAPITAL_USD, HYPERLIQUID_ACCOUNT,
                        REPORT_PERIOD_START, get_api_url)
    from notifications.telegram import notify_weekly_report, notify_critical_error

    try:
        period_start = (date.fromisoformat(REPORT_PERIOD_START)
                        if REPORT_PERIOD_START else None)
        reports = Path(DATA_DIR) / "reports"
        err = _check_period_state(reports / "period_state.json", period_start,
                                  INITIAL_CAPITAL_USD)
        if err:
            notify_weekly_report(err)
            return {"error": err}
        rows = _load_rows(DB_PATH)
        fills_ = funding = None
        try:
            start_ms = int(datetime.combine(period_start or date(2020, 1, 1),
                                            datetime.min.time(),
                                            tzinfo=timezone.utc).timestamp() * 1000)
            fills_ = _fills.fetch_fills_by_time(HYPERLIQUID_ACCOUNT, start_ms,
                                                base_url=get_api_url())
            funding = _fills.fetch_funding(HYPERLIQUID_ACCOUNT, start_ms,
                                           base_url=get_api_url())
        except Exception as e:
            logger.warning(f"Weekly report: exchange history fetch failed: {e}")
        today = datetime.now(timezone.utc).date()
        report = build_report(rows, fills_, funding, INITIAL_CAPITAL_USD, period_start, today)
        text = format_report(report)
        path = reports / f"report_{today.strftime('%Y%m%d')}.json"
        path.write_text(json.dumps(report, indent=2, default=str))
        notify_weekly_report(text)
        logger.info(f"Weekly report written: {path}")
        return report
    except Exception as e:
        logger.exception(f"Weekly report failed: {e}")
        notify_critical_error(f"Weekly report failed: {e}", "weekly_report")
        return {}
