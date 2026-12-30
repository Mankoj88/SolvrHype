"""
P&L gap decomposition (logged trades rows vs exchange fills) — READ-ONLY.

OPERATIONAL REPORT ON THE LIVE BOT, NOT RESEARCH. Not for backtest costs.

Per matched position it compares logged size / prices / pnl_usd / fees_usd
with the exchange fills (entry and exit legs separately), decomposes the
total gap, lists the 20 largest gaps with their fills, checks partial-TP rows,
looks for rollback or extra fills inside logged positions, and lists the DB
positions with no exchange fill.

Usage: run against a COPY of the trades DB, never the live file:
    python analysis/pnl_gap_check.py --db /tmp/solvira-copy.db \
        --account 0xMAIN_ACCOUNT_ADDRESS --json /tmp/pnl_gap.json

Safety: imports only monitoring.fills (no config, no trade_logger), opens
the DB with SQLite mode=ro, refuses a path that does not exist and a DB next
to positions_state.json (the live bot's data folder).
"""
import argparse
import json
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from monitoring import fills as F  # noqa: E402

SIZE_TOL = 0.01      # 1% size mismatch counts as "different size"


def ms_iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="seconds") if ms else None


def fl(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def load_rows_ro(db):
    uri = f"file:{Path(db).resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM trades").fetchall()]
    finally:
        conn.close()


def analyse(rows, fills, funding, now_ms):
    fee_by_tid = {f.get("tid"): fl(f.get("fee")) for f in fills}
    exp = F.reconstruct_positions(fills)
    F.attribute_funding(exp, funding, now_ms)
    closed_rows = [r for r in rows if r.get("exit_time_utc")]
    dbp = F.db_positions(closed_rows)
    matched = F.match_positions(dbp, exp)
    earliest = min((int(f["time"]) for f in fills), default=None)

    per = []
    for i, p in enumerate(dbp):
        ex = matched.get(i)
        if ex is None or ex["close_time_ms"] is None or ex["gross_pnl"] is None:
            continue
        rs = p["rows"]
        lsz_rows = sum(fl(r.get("size_coin")) for r in rs)
        l_entry = fl(rs[0].get("entry_price"))
        l_exit = (sum(fl(r.get("exit_price")) * fl(r.get("size_coin")) for r in rs) / lsz_rows
                  if lsz_rows else None)
        l_pnl = sum(fl(r.get("pnl_usd")) for r in rs)
        l_fee = sum(fl(r.get("fees_usd")) for r in rs)
        fee_in = sum(fee_by_tid.get(x["tid"], 0.0) for x in ex["open_fills"])
        fee_out = sum(fee_by_tid.get(x["tid"], 0.0) for x in ex["close_fills"])
        close_sz = sum(x["sz"] for x in ex["close_fills"])
        first_open = ex["open_fills"][0]
        late_opens = [x for x in ex["open_fills"]
                      if x["oid"] != first_open["oid"] and x["time"] - first_open["time"] > 30_000]
        sign = 1 if ex["is_long"] else -1
        # what pnl_usd would be with the logged formula but exchange size/prices
        f_net = ex["gross_pnl"] - ex["fees"] + ex["funding"]
        per.append({
            "asset": p["asset"], "long": ex["is_long"], "entry_utc": p["entry_time_utc"],
            "n_rows": len(rs), "reasons": [r.get("exit_reason") for r in rs],
            "run_modes": sorted(str(m) for m in p["run_modes"]),
            "logged_size": lsz_rows, "ex_open_size": ex["size"], "ex_close_size": close_sz,
            "size_ratio": (lsz_rows / ex["size"]) if ex["size"] else None,
            "logged_entry": l_entry, "ex_entry": ex["entry_vwap"],
            "logged_exit_w": l_exit, "ex_exit": ex["exit_vwap"],
            "logged_pnl": l_pnl, "fill_gross": ex["gross_pnl"],
            "logged_pnl_recomputed": (sign * (l_exit - l_entry) * lsz_rows) if l_exit else None,
            "logged_fees": l_fee, "fee_entry_leg": fee_in, "fee_exit_leg": fee_out,
            "funding": ex["funding"], "logged_net": l_pnl - l_fee, "fill_net": f_net,
            "gap_net": f_net - (l_pnl - l_fee), "gap_gross": ex["gross_pnl"] - l_pnl,
            "hold_s": (ex["close_time_ms"] - ex["open_time_ms"]) / 1000,
            "open_offset_s": ((ex["open_time_ms"] or 0) - (p["entry_time_ms"] or 0)) / 1000,
            "late_open_fills": len(late_opens),
            "fills": [{"k": k, "t": ms_iso(x["time"]), "px": x["px"], "sz": x["sz"], "oid": x["oid"]}
                      for k in ("open", "close") for x in ex[f"{k}_fills"]],
            "rows": [{k: r.get(k) for k in ("side", "size_coin", "entry_price", "exit_price", "pnl_usd",
                                            "fees_usd", "exit_reason", "exit_time_utc")} for r in rs],
        })

    unmatched_db = [p for i, p in enumerate(dbp) if i not in matched
                    and earliest and (p["entry_time_ms"] or 0) >= earliest]
    return per, unmatched_db, dbp, matched, exp


def decompose(per):
    """Split the gross gap into size, entry-price and exit-price terms
    (sequential: logged -> exchange size -> exchange entry -> exchange exit)."""
    t = Counter()
    for x in per:
        s = 1 if x["long"] else -1
        if not x["logged_exit_w"] or not x["ex_exit"]:
            t["unexplained"] += x["gap_gross"]
            continue
        a = s * (x["logged_exit_w"] - x["logged_entry"]) * x["logged_size"]
        b = s * (x["logged_exit_w"] - x["logged_entry"]) * x["ex_open_size"]
        c = s * (x["logged_exit_w"] - x["ex_entry"]) * x["ex_open_size"]
        d = s * (x["ex_exit"] - x["ex_entry"]) * x["ex_open_size"]
        t["formula_vs_pnl_usd (logged pnl_usd - recomputed)"] += x["logged_pnl"] - a
        t["size (exchange size vs logged size)"] += b - a
        t["entry price"] += c - b
        t["exit price"] += d - c
        t["close size != open size"] += x["fill_gross"] - d
    return dict(t)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True)
    ap.add_argument("--account", required=True)
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    acct = a.account.strip()
    if not (acct.startswith("0x") and len(acct) == 42):
        ap.error("--account must be a 0x... address of 42 characters")
    db = Path(a.db)
    if not db.is_file():
        ap.error(f"--db {db} does not exist (nothing is created)")
    if (db.resolve().parent / "positions_state.json").exists():
        ap.error(f"--db {db} is in the live bot's data folder; make a copy first")

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    fills = F.fetch_fills_by_time(acct, 0)
    funding = F.fetch_funding(acct, 0)
    rows = load_rows_ro(a.db)
    per, unmatched_db, dbp, matched, exp = analyse(rows, fills, funding, now_ms)
    print("P&L GAP DECOMPOSITION — operational, read-only; not for backtest costs\n")

    tot = lambda k: sum(x[k] for x in per)  # noqa: E731
    print(f"[1] {len(per)} matched closed positions")
    print(f"    logged pnl_usd {tot('logged_pnl'):+.2f}  fills gross {tot('fill_gross'):+.2f}  "
          f"gross gap {tot('gap_gross'):+.2f}")
    print(f"    logged fees {tot('logged_fees'):.2f}  exchange fees: entry leg {tot('fee_entry_leg'):.2f} "
          f"+ exit leg {tot('fee_exit_leg'):.2f}  funding {tot('funding'):+.2f}")
    print(f"    net gap {tot('gap_net'):+.2f}")
    dec = decompose(per)
    print("    gross gap decomposition:")
    for k, v in dec.items():
        print(f"      {k:<52} {v:+10.2f}")

    print("\n[2] Size")
    diff = [x for x in per if x["size_ratio"] and abs(x["size_ratio"] - 1) > SIZE_TOL]
    ratios = Counter(round(x["size_ratio"], 2) for x in diff)
    print(f"    positions with logged size != exchange size (>1%): {len(diff)}; "
          f"their gross gap {sum(x['gap_gross'] for x in diff):+.2f}")
    print(f"    most common logged/exchange size ratios: {ratios.most_common(8)}")
    cl = [x for x in per if abs(x["ex_close_size"] - x["ex_open_size"]) > 1e-9]
    print(f"    exchange positions whose close size != open size: {len(cl)}")

    print("\n[3] Fees (is fees_usd one leg only?)")
    def close_to(a_, b_):
        return abs(a_ - b_) <= max(1e-6, 0.02 * abs(b_))
    eq_exit = sum(1 for x in per if close_to(x["logged_fees"], x["fee_exit_leg"]))
    eq_both = sum(1 for x in per if close_to(x["logged_fees"], x["fee_entry_leg"] + x["fee_exit_leg"]))
    zero = sum(1 for x in per if x["logged_fees"] == 0)
    print(f"    logged fees == exit leg only: {eq_exit}   == both legs: {eq_both}   == 0: {zero}   "
          f"of {len(per)}")

    print("\n[4] Partial take-profit rows")
    rows_hist = Counter(x["n_rows"] for x in per)
    print(f"    rows per matched position: {dict(sorted(rows_hist.items()))}  "
          f"(total rows {sum(x['n_rows'] for x in per)} — the retro's per-row counts use these)")
    multi = [x for x in per if x["n_rows"] > 1]
    print(f"    multi-row positions: {len(multi)}; logged size sums vs exchange: "
          f"{sum(1 for x in multi if x['size_ratio'] and abs(x['size_ratio'] - 1) <= SIZE_TOL)} match, "
          f"gross gap on them {sum(x['gap_gross'] for x in multi):+.2f}; "
          f"single-row gap {sum(x['gap_gross'] for x in per if x['n_rows'] == 1):+.2f}")

    print("\n[5] Rollback or extra fills inside logged positions")
    short = [x for x in per if x["hold_s"] <= 120]
    late = [x for x in per if x["late_open_fills"]]
    off = [x for x in per if abs(x["open_offset_s"]) > 30]
    print(f"    matched positions held <=120 s on exchange: {len(short)} (gap {sum(x['gap_gross'] for x in short):+.2f})")
    print(f"    matched positions with a later, separate open order (>30 s after the first): {len(late)} "
          f"(gap {sum(x['gap_gross'] for x in late):+.2f})")
    print(f"    matched with exchange open >30 s from the logged entry time: {len(off)}")

    print("\n[6] 20 largest |net gap| positions")
    for x in sorted(per, key=lambda x: -abs(x["gap_net"]))[:20]:
        print(f"  {x['asset']:<8} {'L' if x['long'] else 'S'} {x['entry_utc'][:19]} rows={x['n_rows']} "
              f"reasons={x['reasons']} size log/ex {x['logged_size']:.6g}/{x['ex_open_size']:.6g} "
              f"entry {x['logged_entry']:.6g}/{x['ex_entry']:.6g} exit {x['logged_exit_w'] or 0:.6g}/{x['ex_exit']:.6g} "
              f"pnl log/fill {x['logged_pnl']:+.2f}/{x['fill_gross']:+.2f} gap {x['gap_net']:+.2f} hold {x['hold_s']:.0f}s")
        for f in x["fills"]:
            print(f"        {f['k']:<5} {f['t']} px={f['px']:.6g} sz={f['sz']:.6g} oid={f['oid']}")

    print(f"\n[7] DB positions inside the fill window with NO exchange fill: {len(unmatched_db)}")
    for p in unmatched_db:
        for r in p["rows"]:
            print(f"    {p['asset']:<8} {r.get('side')} run_mode={r.get('run_mode')} entry={str(r.get('entry_time_utc'))[:19]} "
                  f"exit={str(r.get('exit_time_utc'))[:19]} size={r.get('size_coin')} px {r.get('entry_price')}->{r.get('exit_price')} "
                  f"pnl={r.get('pnl_usd')} fees={r.get('fees_usd')} reason={r.get('exit_reason')}")
    nearest = []
    for p in unmatched_db:
        same = [e for e in exp if e["coin"] == p["asset"] and e["open_time_ms"]]
        if same and p["entry_time_ms"]:
            e = min(same, key=lambda e: abs(e["open_time_ms"] - p["entry_time_ms"]))
            nearest.append((p["asset"], (e["open_time_ms"] - p["entry_time_ms"]) / 1000))
    if nearest:
        print("    nearest exchange open on the same coin (s from logged entry): "
              + ", ".join(f"{c} {s:+.0f}" for c, s in nearest))

    out = {"decomposition": dec, "per_position": per,
           "unmatched_db": [{"asset": p["asset"], "rows": p["rows"]} for p in unmatched_db]}
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
        print(f"\nJSON written: {a.json}")
    return out


if __name__ == "__main__":
    main()
