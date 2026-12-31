"""
Retroactive cost and completeness check (Part 3) — READ-ONLY.

OPERATIONAL REPORT ON THE LIVE BOT, NOT RESEARCH.
Its numbers must NOT be used as backtest costs without a new pre-registered
amendment, and then only to RAISE assumed costs, never to lower them.

What it does
  * opens the trades DB with SQLite mode=ro (never writes);
  * pulls the account's fill + funding history from the public Hyperliquid
    info API (userFillsByTime / userFunding), first checking how far back the
    fill history still goes (only the 10,000 most recent fills are served);
  * rebuilds exchange positions from fills, matches them to trades rows by
    (coin, direction, entry time ± 120 s);
  * per closed position: exit shortfall (bps, cost +) = exit fill VWAP across
    partial fills and retries vs the exit decision price (exit_decision_px;
    on rows older than schema v5 the logged exit_price, which was the mid),
    split by close reason and by coin liquidity (current 24h notional volume —
    an approximation for history);
  * counts exchange positions/fills with no trades row (slippage-guard
    rollbacks, reconcile ghosts) with their P&L, and DB positions with no
    exchange fill (dry-run / phantom);
  * totals: P&L as logged vs P&L from fills (gross, fees, funding).

Usage: run against a COPY of the trades DB, never the live file:
    python analysis/retro_cost_check.py --db /tmp/solvira-copy.db \
        --account 0xMAIN_ACCOUNT_ADDRESS --json /tmp/retro_cost.json
--account is required (typed in; no env fallback). Needs only `requests`.

Safety: imports only monitoring.fills and monitoring.costs (no config, no
trade_logger), opens the DB with SQLite mode=ro (cannot create or migrate),
refuses a path that does not exist, and refuses a DB sitting next to a
positions_state.json (that is the live bot's data folder).
"""
import argparse
import json
import sqlite3
import statistics
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from monitoring import fills as F           # noqa: E402  (no config import)
from monitoring.costs import shortfall_bps  # noqa: E402

LIQ_BUCKETS = ((100e6, "high (>=$100M/24h)"), (10e6, "mid ($10M-100M)"), (0, "low (<$10M)"))
DISCLAIMER = ("OPERATIONAL REPORT — not research. Do not use these numbers as backtest "
              "costs without a new amendment, and then only to raise costs, never lower.")


def reason_class(r) -> str:
    r = (r or "").lower()
    if r in ("sl", "be_stop", "structure_break"):
        return "stop-loss"
    if r.startswith("tp"):
        return "take-profit"
    if r.startswith("max_hold"):
        return "max-hold"
    return f"other:{r or 'none'}"


def liq_bucket(vlm) -> str:
    if vlm is None:
        return "unknown"
    for lo, name in LIQ_BUCKETS:
        if vlm >= lo:
            return name
    return LIQ_BUCKETS[-1][1]


def load_rows_ro(db: str) -> list:
    uri = f"file:{Path(db).resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM trades WHERE exit_time_utc IS NOT NULL").fetchall()]
    finally:
        conn.close()


def day_volumes(base_url) -> dict:
    meta, ctxs = F.post_info({"type": "metaAndAssetCtxs"}, base_url)
    return {u["name"]: float(c.get("dayNtlVlm") or 0) for u, c in zip(meta["universe"], ctxs)}


def ms_iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="seconds") if ms else None


def summarize(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "mean": statistics.fmean(xs), "median": statistics.median(xs),
            "p90": sorted(xs)[int(0.9 * (len(xs) - 1))], "max": max(xs)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--db", required=True, help="trades SQLite DB (opened read-only)")
    ap.add_argument("--account", required=True,
                    help="main account address (0x..., 42 chars) that holds the positions")
    ap.add_argument("--base-url", default=F.MAINNET_URL)
    ap.add_argument("--expect-from", default="2026-06-01",
                    help="date the fill history must reach back to (default 2026-06-01)")
    ap.add_argument("--config-since", default="2026-06-26",
                    help="date of the last strategy-config change (git 03d0d50)")
    ap.add_argument("--json", help="also write the full result as JSON here")
    a = ap.parse_args(argv)
    acct = a.account.strip()
    if not (acct.startswith("0x") and len(acct) == 42):
        ap.error("--account must be a 0x... address of 42 characters")
    a.account = acct
    db = Path(a.db)
    if not db.is_file():
        ap.error(f"--db {db} does not exist (nothing is created)")
    if (db.resolve().parent / "positions_state.json").exists():
        ap.error(f"--db {db} is in the live bot's data folder; make a copy first")

    now_ms = int(time.time() * 1000)
    out = {"disclaimer": DISCLAIMER, "generated_utc": ms_iso(now_ms)}
    print(DISCLAIMER, "\n")

    # 1. How far back does fill history go?
    fills = F.fetch_fills_by_time(a.account, 0, base_url=a.base_url)
    perp = [f for f in fills if F.is_perp_fill(f)]
    earliest = min((int(f["time"]) for f in fills), default=None)
    expect_ms = int(datetime.combine(date.fromisoformat(a.expect_from), datetime.min.time(),
                                     tzinfo=timezone.utc).timestamp() * 1000)
    capped = len(fills) >= F.FILLS_RETRIEVABLE_CAP
    hist = {"fills_returned": len(fills), "perp_fills": len(perp),
            "earliest_fill_utc": ms_iso(earliest), "at_10000_cap": capped,
            "reaches_expect_from": bool(earliest is not None and earliest <= expect_ms and not capped)}
    out["history"] = hist
    print(f"[1] Fill history: {len(fills)} fills ({len(perp)} perp), earliest {hist['earliest_fill_utc']}"
          f"{'  ** AT 10,000-FILL CAP: older fills are NOT retrievable **' if capped else ''}")
    if earliest is None or earliest > expect_ms:
        print(f"    NOTE: history does not reach {a.expect_from}; positions before "
              f"{hist['earliest_fill_utc']} cannot be checked against fills.")
    funding = F.fetch_funding(a.account, earliest or 0, base_url=a.base_url) if earliest else []
    print(f"    Funding events: {len(funding)}")

    # 2. Rebuild + match
    rows = load_rows_ro(a.db)
    exp = F.reconstruct_positions(fills)
    unmatched_funding = F.attribute_funding(exp, funding, now_ms)
    dbp = F.db_positions(rows)
    matched = F.match_positions(dbp, exp)
    try:
        vlm = day_volumes(a.base_url)
    except Exception as e:
        print(f"    (liquidity lookup failed: {e})")
        vlm = {}

    # rows from before the fill window cannot be judged
    in_window = [i for i, p in enumerate(dbp) if earliest and (p["entry_time_ms"] or 0) >= earliest]

    # 3. Exit shortfall vs the exit decision price, per row and per position.
    # From schema v5 on exit_price is the fill VWAP itself; the decision mid is
    # in exit_decision_px. Older rows have only exit_price (= the mid).
    per_row, per_pos, entry_check = [], [], []
    for i, p in enumerate(dbp):
        ex = matched.get(i)
        if ex is None or ex["close_time_ms"] is None:
            continue
        if ex["entry_vwap"] and p["rows"][0].get("entry_price"):
            entry_check.append(abs(float(p["rows"][0]["entry_price"]) / ex["entry_vwap"] - 1) * 1e4)
        is_buy_close = not ex["is_long"]
        assigned = F.assign_close_fills_to_rows(p, ex)
        w_num = w_den = 0.0
        for k, r in enumerate(p["rows"]):
            ref = r.get("exit_decision_px") or r.get("exit_price")
            if k not in assigned or not ref:
                continue
            vw, sz = assigned[k]
            bps = shortfall_bps(is_buy_close, vw, ref)
            per_row.append({"asset": p["asset"], "reason": reason_class(r.get("exit_reason")),
                            "liq": liq_bucket(vlm.get(p["asset"])), "bps": bps,
                            "usd": (bps or 0) / 1e4 * float(ref) * sz})
            w_num += (bps or 0) * sz
            w_den += sz
        final = p["rows"][-1]
        per_pos.append({"asset": p["asset"], "entry_utc": p["entry_time_utc"],
                        "reason": reason_class(final.get("exit_reason")),
                        "liq": liq_bucket(vlm.get(p["asset"])),
                        "exit_shortfall_bps": (w_num / w_den) if w_den else None})

    def group(recs, key):
        g = {}
        for r in recs:
            g.setdefault(r[key], []).append(r["bps"])
        return {k: summarize(v) for k, v in sorted(g.items())}

    out["exit_shortfall"] = {
        "per_position": summarize([p["exit_shortfall_bps"] for p in per_pos]),
        "per_close_row_by_reason": group(per_row, "reason"),
        "per_close_row_by_liquidity": group(per_row, "liq"),
        "total_usd": sum(r["usd"] for r in per_row),
        "entry_match_check_abs_bps": summarize(entry_check),
    }
    es = out["exit_shortfall"]
    print("\n[3] Exit shortfall, bps (cost +) = exit fill VWAP vs exit decision price")
    pp = es["per_position"]
    if pp["n"]:
        print(f"    per position: n={pp['n']} mean={pp['mean']:+.1f} median={pp['median']:+.1f} "
              f"p90={pp['p90']:+.1f} max={pp['max']:+.1f}   total ≈ ${es['total_usd']:+.2f}")
    for title, g in (("by close reason", es["per_close_row_by_reason"]),
                     ("by liquidity", es["per_close_row_by_liquidity"])):
        print(f"    {title}:")
        for k, s in g.items():
            if not s["n"]:
                continue
            print(f"      {k:24} n={s['n']:4d} mean={s['mean']:+7.1f} median={s['median']:+7.1f} p90={s['p90']:+7.1f}")
    ec = es["entry_match_check_abs_bps"]
    if ec["n"]:
        print(f"    match sanity: |logged entry_price vs exchange entry VWAP| median {ec['median']:.2f} bps "
              f"(should be ~0), max {ec['max']:.2f}")

    # 4. Completeness
    used = {id(e) for e in matched.values()}
    unlogged = [e for e in exp if id(e) not in used and not e["truncated"]]
    unlogged_closed = [e for e in unlogged if e["close_time_ms"] is not None]
    def net(e):
        return e["gross_pnl"] - e["fees"] + e["funding"]
    rollback_like = [e for e in unlogged_closed if e["close_time_ms"] - e["open_time_ms"] <= 120_000]
    db_unmatched = [dbp[i] for i in in_window if i not in matched]
    by_mode = {}
    for p in db_unmatched:
        m = "/".join(sorted(str(x) for x in p["run_modes"]))
        by_mode[m] = by_mode.get(m, 0) + 1
    out["completeness"] = {
        "exchange_positions_without_trades_row": len(unlogged_closed),
        "their_fills": sum(len(e["open_fills"]) + len(e["close_fills"]) for e in unlogged_closed),
        "their_net_pnl_usd": sum(net(e) for e in unlogged_closed),
        "of_which_held_le_120s_rollback_like": len(rollback_like),
        "rollback_like_net_pnl_usd": sum(net(e) for e in rollback_like),
        "still_open_on_exchange_without_row": len(unlogged) - len(unlogged_closed),
        "truncated_positions_open_before_window": sum(1 for e in exp if e["truncated"]),
        "db_positions_in_window_without_exchange_fill": len(db_unmatched),
        "db_unmatched_by_run_mode": by_mode,
        "unmatched_funding_usd": unmatched_funding,
        "unlogged_list": [{"coin": e["coin"], "long": e["is_long"], "open_utc": ms_iso(e["open_time_ms"]),
                           "hold_s": (e["close_time_ms"] - e["open_time_ms"]) / 1000,
                           "net_pnl_usd": round(net(e), 4)} for e in unlogged_closed],
    }
    c = out["completeness"]
    print("\n[4] Completeness")
    print(f"    exchange positions with NO trades row: {c['exchange_positions_without_trades_row']} "
          f"({c['their_fills']} fills), net P&L ${c['their_net_pnl_usd']:+.2f}")
    print(f"      of which held <=120 s (slippage-guard rollback-like): "
          f"{c['of_which_held_le_120s_rollback_like']}, ${c['rollback_like_net_pnl_usd']:+.2f}")
    print(f"    still open on exchange without a row: {c['still_open_on_exchange_without_row']}")
    print(f"    DB positions (inside fill window) with NO exchange fill: "
          f"{c['db_positions_in_window_without_exchange_fill']} by run_mode {c['db_unmatched_by_run_mode']}")

    # 5. Totals: logged vs fills, matched live positions + unlogged
    live = [(dbp[i], matched[i]) for i in matched
            if matched[i]["close_time_ms"] is not None and matched[i]["gross_pnl"] is not None]
    logged_gross = sum(float(r.get("pnl_usd") or 0) for p, _ in live for r in p["rows"])
    logged_fees = sum(float(r.get("fees_usd") or 0) for p, _ in live for r in p["rows"])
    fg = sum(e["gross_pnl"] for _, e in live)
    ff = sum(e["fees"] for _, e in live)
    fu = sum(e["funding"] for _, e in live)
    out["totals_matched_positions"] = {
        "positions": len(live), "logged_pnl_usd": logged_gross, "logged_fees_usd": logged_fees,
        "logged_net_usd": logged_gross - logged_fees,
        "fills_gross_usd": fg, "fills_fees_usd": ff, "funding_usd": fu,
        "fills_net_usd": fg - ff + fu,
        "gap_net_fills_minus_logged_usd": (fg - ff + fu) - (logged_gross - logged_fees),
    }
    t = out["totals_matched_positions"]
    print(f"\n[5] Totals over {t['positions']} matched closed positions")
    print(f"    as logged : pnl ${t['logged_pnl_usd']:+.2f}  fees ${t['logged_fees_usd']:.2f}  "
          f"net ${t['logged_net_usd']:+.2f}")
    print(f"    from fills: gross ${t['fills_gross_usd']:+.2f}  fees ${t['fills_fees_usd']:.2f}  "
          f"funding ${t['funding_usd']:+.2f}  net ${t['fills_net_usd']:+.2f}")
    print(f"    gap (fills − logged, net): ${t['gap_net_fills_minus_logged_usd']:+.2f}")
    print(f"    + unlogged exchange positions: ${c['their_net_pnl_usd']:+.2f}  → account-level net from fills "
          f"${t['fills_net_usd'] + c['their_net_pnl_usd']:+.2f}")

    # 5b. Entry notional per month (fixed capital base sanity check)
    since = date.fromisoformat(a.config_since)
    by_month: dict = {}
    for e in exp:
        if e["truncated"] or not e["entry_vwap"] or not e["open_time_ms"]:
            continue
        m = datetime.fromtimestamp(e["open_time_ms"] / 1000, tz=timezone.utc).strftime("%Y-%m")
        by_month.setdefault(m, []).append(e["entry_vwap"] * e["size"])
    months = {m: {"n": len(v), "median": statistics.median(v), "min": min(v), "max": max(v)}
              for m, v in sorted(by_month.items())}
    in_period = {m: s for m, s in months.items() if m >= since.strftime("%Y-%m")}
    meds = [s["median"] for s in in_period.values()]
    drift = (max(meds) / min(meds) - 1) if len(meds) >= 2 and min(meds) > 0 else None
    out["entry_notional_by_month"] = {"months": months, "period_from": a.config_since,
                                      "median_drift_in_period": drift,
                                      "flag_over_20pct": bool(drift is not None and drift > 0.20)}
    print("\n[5b] Entry notional per position, by month (USD)")
    for m, s in months.items():
        mark = "" if m in in_period else "  (before period)"
        print(f"    {m}: n={s['n']:3d} median={s['median']:8.2f} min={s['min']:8.2f} "
              f"max={s['max']:8.2f}{mark}")
    if drift is None:
        print("    drift: n/a (fewer than 2 months in the period)")
    else:
        print(f"    monthly-median drift within period: {drift:+.0%}"
              + ("  ** >20%: position size moved; a fixed capital base would distort "
                 "Sharpe/drawdown - consider splitting the report period **"
                 if drift > 0.20 else "  (within 20%)"))

    # 6. Proposed report-period start
    firsts = sorted(e["open_time_ms"] for _, e in live
                    if datetime.fromtimestamp(e["open_time_ms"] / 1000, tz=timezone.utc).date() >= since)
    first_any = sorted(e["open_time_ms"] for e in exp if e["open_time_ms"])
    out["period_start_proposal"] = {
        "config_since": a.config_since,
        "first_matched_live_fill_since_config_utc": ms_iso(firsts[0]) if firsts else None,
        "first_exchange_fill_any_utc": ms_iso(first_any[0]) if first_any else None,
    }
    ps = out["period_start_proposal"]
    print(f"\n[6] First matched live fill on/after {a.config_since}: "
          f"{ps['first_matched_live_fill_since_config_utc']}  (first exchange fill in window: "
          f"{ps['first_exchange_fill_any_utc']})")

    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=2, default=str))
        print(f"\nJSON written: {a.json}")
    return out


if __name__ == "__main__":
    main()
