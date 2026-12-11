"""
Account-level P&L reconciliation from the PUBLIC Hyperliquid info API only.

OPERATIONAL REPORT ON THE LIVE ACCOUNT, NOT RESEARCH. No database, no keys,
no bot modules beyond monitoring.fills / monitoring.performance (pure helpers);
nothing is written except the optional --json file.

Answers: which P&L figure is true? It reconciles
    change in account value (perp + spot) - net external flows
against
    sum(closedPnl) - sum(fees) + sum(funding)  (+ change in unrealized P&L)
and cross-checks both against the exchange's own allTime pnlHistory.

It also finds when the per-position entry notional changed (report periods)
and computes per-period daily-return stats on a fixed capital base.

Usage (on the PC; the address is typed in, no env fallback):
    python analysis/account_reconcile.py --account 0xMAIN_ACCOUNT_ADDRESS \
        [--since 2026-05-01] [--period 2026-06-26] [--period 2026-11-XX] [--json out.json]
"""
import argparse
import json
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from monitoring import fills as F           # noqa: E402  (no config import)
from monitoring import performance as P     # noqa: E402  (pure math helpers)

DAY_MS = 86_400_000


def _ms(d: str) -> int:
    return int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp() * 1000)


def _day(ms: int) -> date:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()


def _iso(ms) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="seconds") if ms else "-"


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def fetch_ledger(user, start_ms, post):
    """userNonFundingLedgerUpdates, paged by time (deduped on hash+time+type)."""
    def payload(s, e):
        return {"type": "userNonFundingLedgerUpdates", "user": user, "startTime": int(s)}
    return F._paged(payload,
                    lambda x: (x.get("hash"), x.get("time"), (x.get("delta") or {}).get("type")),
                    lambda x: int(x["time"]), 500, start_ms, None, post)


def classify_flow(ev, me):
    """Signed USD effect of one ledger event on TOTAL equity (perp + spot).
    Returns (kind, usd, note). Internal perp<->spot moves are 0."""
    d = ev.get("delta") or {}
    t = d.get("type", "?")
    me = me.lower()
    if t == "deposit":
        return t, _f(d.get("usdc")), ""
    if t == "withdraw":
        return t, -(_f(d.get("usdc")) + _f(d.get("fee"))), f"fee {_f(d.get('fee')):.2f}"
    if t == "accountClassTransfer":
        return t, 0.0, f"internal {'spot->perp' if d.get('toPerp') else 'perp->spot'} {_f(d.get('usdc')):.2f}"
    if t in ("internalTransfer", "subAccountTransfer", "spotTransfer", "send"):
        amt = _f(d.get("usdc", d.get("usdcValue", d.get("amount"))))
        fee = _f(d.get("fee"))
        src = str(d.get("user", "")).lower()
        dst = str(d.get("destination", "")).lower()
        if src == me and dst != me:
            return t, -(amt + fee), f"to {dst[:10]}.. token={d.get('token', 'USDC')}"
        if dst == me and src != me:
            return t, amt, f"from {src[:10]}.. token={d.get('token', 'USDC')}"
        return t, 0.0, "self/internal"
    if t in ("vaultDeposit", "vaultCreate"):
        return t, -_f(d.get("usdc")), "into vault (left account equity)"
    if t in ("vaultWithdraw", "vaultDistribution"):
        return t, _f(d.get("netWithdrawnUsd", d.get("usdc"))), "from vault"
    if t == "rewardsClaim":
        return t, _f(d.get("amount")), ""
    if t == "liquidation":
        return t, 0.0, "liquidation (P&L already in fills)"
    return t, None, json.dumps(d)[:160]


def spot_value(spot_state, spot_ctx):
    """USDC at 1.0, other tokens at their spot mark price where available."""
    px = {}
    try:
        meta, ctxs = spot_ctx
        tokens = {t["index"]: t["name"] for t in meta.get("tokens", [])}
        for u, c in zip(meta.get("universe", []), ctxs):
            base = tokens.get(u["tokens"][0])
            if base and _f(c.get("markPx")) > 0:
                px.setdefault(base, _f(c.get("markPx")))
    except Exception:
        pass
    total, rows = 0.0, []
    for b in (spot_state or {}).get("balances", []):
        coin, amt = b.get("coin"), _f(b.get("total"))
        if abs(amt) < 1e-12:
            continue
        p = 1.0 if coin in ("USDC",) else px.get(coin)
        v = amt * p if p is not None else None
        rows.append((coin, amt, v))
        total += v or 0.0
    return total, rows


def size_change(positions, min_days=3):
    """Daily median entry notional and the first day the 7-day rolling median
    moves >30% vs the previous 7 days (per-position notional = entry VWAP x size)."""
    by_day = defaultdict(list)
    for p in positions:
        if p["truncated"] or not p["open_time_ms"] or not p["entry_vwap"]:
            continue
        by_day[_day(p["open_time_ms"])].append(p["entry_vwap"] * p["size"])
    days = sorted(by_day)
    med = {d: statistics.median(v) for d, v in by_day.items()}
    jumps = []
    for i, d in enumerate(days):
        prev = [x for x in days if d - timedelta(days=7) <= x < d]
        nxt = [x for x in days if d <= x < d + timedelta(days=7)]
        if len(prev) >= min_days and len(nxt) >= min_days:
            a = statistics.median([med[x] for x in prev])
            b = statistics.median([med[x] for x in nxt])
            if a > 0 and abs(b / a - 1) > 0.30:
                jumps.append((d, a, b))
    return med, by_day, jumps


def period_stats(positions, start: date, end: date, capital):
    closed = [{"close_day": _day(p["close_time_ms"]),
               "net_pnl": p["gross_pnl"] - p["fees"] + p.get("funding", 0.0)}
              for p in positions if p["close_time_ms"] and not p["truncated"]
              and start <= _day(p["close_time_ms"]) <= end]
    pnl, rets = P.daily_series(closed, start, end, capital)
    st = P.series_stats(rets)
    dd = P.drawdown_stats(pnl, capital)
    return {"start": start.isoformat(), "end": end.isoformat(), "capital_base": capital,
            "round_trips": len(closed), "net_pnl": sum(pnl), "n_days": len(pnl),
            **{k: st.get(k) for k in ("sharpe_ann", "psr", "min_trl_days", "skew", "kurtosis")},
            "max_dd_usd": dd["max_dd_usd"], "max_dd_pct": dd["max_dd_pct"],
            "longest_underwater_days": dd["longest_underwater_days"],
            "verdict": P.edge_verdict(st.get("psr"), len(pnl), st.get("min_trl_days"))}


def equity_at(av_hist, ms):
    """Account value from the exchange's allTime accountValueHistory at or before ms."""
    pts = [(int(t), _f(v)) for t, v in av_hist if int(t) <= ms]
    return pts[-1] if pts else None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--account", required=True, help="main account address (0x..., 42 chars)")
    ap.add_argument("--since", default="2026-05-01")
    ap.add_argument("--period", action="append", default=[],
                    help="report-period start (repeatable); default 2026-06-26 + detected size change")
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    acct = a.account.strip()
    if not (acct.startswith("0x") and len(acct) == 42):
        ap.error("--account must be a 0x... address of 42 characters")
    post = lambda p: F.post_info(p, timeout=30)  # noqa: E731
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    out = {"account": acct, "run_at": _iso(now_ms)}

    # ---- current state
    ch = post({"type": "clearinghouseState", "user": acct})
    spot = post({"type": "spotClearinghouseState", "user": acct})
    try:
        spot_ctx = post({"type": "spotMetaAndAssetCtxs"})
    except Exception:
        spot_ctx = None
    perp_av = _f((ch.get("marginSummary") or {}).get("accountValue"))
    upnl = sum(_f(p["position"].get("unrealizedPnl")) for p in ch.get("assetPositions", []))
    open_pos = [(p["position"]["coin"], p["position"]["szi"]) for p in ch.get("assetPositions", [])]
    sv, spot_rows = spot_value(spot, spot_ctx)
    equity_now = perp_av + sv
    print("ACCOUNT RECONCILIATION — operational, public API only\n")
    print(f"[A] Now ({out['run_at']})")
    print(f"    perp account value  ${perp_av:,.2f}   unrealized ${upnl:+,.2f}   open positions: {open_pos or 'none'}")
    for coin, amt, v in spot_rows:
        print(f"    spot {coin:<8} {amt:,.6f}  = " + (f"${v:,.2f}" if v is not None else "no price"))
    print(f"    TOTAL equity        ${equity_now:,.2f}")

    # ---- full history (from 0, so nothing before --since is missed)
    ledger = fetch_ledger(acct, 0, post)
    fills = F.fetch_fills_by_time(acct, 0, post=post)
    funding = F.fetch_funding(acct, 0, post=post)
    since_ms = _ms(a.since)
    early = [x for x in ledger + fills + funding if int(x["time"]) < since_ms]

    print(f"\n[B] External flows (ledger: {len(ledger)} events; {len(early)} fills/ledger/funding "
          f"records before {a.since})")
    flows = 0.0
    by_kind = Counter()
    unknown = []
    for ev in ledger:
        kind, usd, note = classify_flow(ev, acct)
        if usd is None:
            unknown.append((ev, note))
            continue
        flows += usd
        by_kind[kind] += usd
        if usd != 0 or kind == "accountClassTransfer":
            print(f"    {_iso(int(ev['time']))}  {kind:<22} {usd:+10.2f}  {note}")
    for ev, note in unknown:
        print(f"    {_iso(int(ev['time']))}  UNCLASSIFIED {note}")
    print(f"    net external flows: ${flows:+,.2f}  {dict((k, round(v, 2)) for k, v in by_kind.items())}")

    # ---- trading P&L from fills and funding
    perp = [f for f in fills if F.is_perp_fill(f)]
    usdc_fee = sum(_f(f.get("fee")) for f in fills if f.get("feeToken", "USDC") == "USDC")
    other_fee = Counter()
    for f in fills:
        if f.get("feeToken", "USDC") != "USDC":
            other_fee[f["feeToken"]] += _f(f.get("fee"))
    closed_pnl = sum(_f(f.get("closedPnl")) for f in fills)
    fund = sum(_f((x.get("delta") or {}).get("usdc")) for x in funding)
    trading = closed_pnl - usdc_fee + fund
    print(f"\n[C] Trading P&L from the exchange ({len(fills)} fills, {len(perp)} perp; "
          f"{len(funding)} funding events)")
    print(f"    sum closedPnl ${closed_pnl:+,.2f}   fees ${usdc_fee:,.2f}"
          + (f" (+ non-USDC fees {dict(other_fee)})" if other_fee else "")
          + f"   funding ${fund:+,.2f}")
    print(f"    closedPnl - fees + funding = ${trading:+,.2f}   (+ unrealized now ${upnl:+,.2f})")

    # ---- the exchange's own view
    pf = {k: v for k, v in post({"type": "portfolio", "user": acct})}
    allt = pf.get("allTime", {})
    avh, pnlh = allt.get("accountValueHistory", []), allt.get("pnlHistory", [])
    hl_pnl = _f(pnlh[-1][1]) if pnlh else None
    start_eq = equity_at(avh, since_ms)
    start_equity = start_eq[1] if start_eq else 0.0

    print("\n[D] Reconciliation")
    implied = equity_now - start_equity - flows
    print(f"    equity at {a.since}: ${start_equity:,.2f} "
          + ("(exchange accountValueHistory)" if start_eq else "(no history point before; assumed 0)"))
    print(f"    equity now - equity start - net flows = ${implied:+,.2f}")
    print(f"    closedPnl - fees + funding + unrealized = ${trading + upnl:+,.2f}")
    print(f"    difference                             = ${implied - (trading + upnl):+,.2f}")
    if hl_pnl is not None:
        print(f"    exchange allTime pnlHistory (last)     = ${hl_pnl:+,.2f}  "
              "(perp+spot, all time; includes unrealized)")

    # ---- positions, size change, periods
    exp = F.reconstruct_positions(perp)
    F.attribute_funding(exp, funding, now_ms)
    med, by_day, jumps = size_change(exp)
    print("\n[E] Entry notional per position (weekly median of daily medians, USD)")
    wk = defaultdict(list)
    for d, m in med.items():
        wk[d - timedelta(days=d.weekday())].append((m, len(by_day[d])))
    for w in sorted(wk):
        if w >= date(2026, 9, 1):
            ms = [m for m, _ in wk[w]]
            print(f"    week of {w}: median {statistics.median(ms):7.2f}  positions {sum(n for _, n in wk[w])}")
    print("    detected >30% shifts in 7-day median: "
          + (", ".join(f"{d} ({x:.2f} -> {y:.2f})" for d, x, y in jumps) or "none"))
    flows_near = [(ev, classify_flow(ev, acct)) for ev in ledger]
    for d, _, _ in jumps[:3]:
        near = [(e, c) for e, c in flows_near if abs(_day(int(e["time"])) - d) <= timedelta(days=7)
                and c[1]]
        for e, c in near:
            print(f"      flow within 7 days of {d}: {_iso(int(e['time']))} {c[0]} {c[1]:+.2f}")

    starts = [date.fromisoformat(p) for p in a.period] or \
        [date(2026, 6, 26)] + ([jumps[-1][0]] if jumps else [])
    starts = sorted(set(starts))
    today = _day(now_ms)
    print("\n[F] Report periods (net P&L from fills; capital base = exchange account value at period start)")
    out["periods"] = []
    for i, s in enumerate(starts):
        e = (starts[i + 1] - timedelta(days=1)) if i + 1 < len(starts) else today
        eq = equity_at(avh, _ms(s.isoformat()))
        cap = eq[1] if eq and eq[1] > 0 else None
        if cap is None:
            print(f"    {s}..{e}: no account value point at the start; skipped")
            continue
        r = period_stats(exp, s, e, cap)
        out["periods"].append(r)
        print(f"    {s}..{e}  capital ${cap:,.2f}  round trips {r['round_trips']}  net ${r['net_pnl']:+,.2f}"
              f"  Sharpe {r['sharpe_ann'] if r['sharpe_ann'] is None else round(r['sharpe_ann'], 2)}"
              f"  PSR {r['psr'] if r['psr'] is None else round(r['psr'], 3)}"
              f"  maxDD {r['max_dd_pct']:.1f}%  underwater {r['longest_underwater_days']}d"
              f"  verdict {r['verdict']}")

    out.update(equity_now=equity_now, perp_account_value=perp_av, spot_value=sv,
               unrealized=upnl, net_flows=flows, flows_by_kind=dict(by_kind),
               equity_start=start_equity, implied_trading_pnl=implied,
               closed_pnl=closed_pnl, fees=usdc_fee, funding=fund,
               fills_trading_pnl=trading, hl_alltime_pnl=hl_pnl,
               size_change_days=[str(d) for d, _, _ in jumps], n_fills=len(fills),
               unclassified_ledger=len(unknown))
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
        print(f"\nJSON written: {a.json}")
    return out


if __name__ == "__main__":
    main()
