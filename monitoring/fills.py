"""
Exchange fill history → positions, funding attribution, and matching against
trades-table rows. Read-only; reporting only. Deliberately does NOT import
config, so the read-only analysis script can use it without bot secrets.

Hyperliquid info API (public, read-only, POST {base_url}/info):
  userFillsByTime : ≤2000 fills per response; only the 10000 most recent fills
                    are retrievable at all.
  userFunding     : ≤500 entries per response.
Both are paged by moving startTime forward; duplicates at the page boundary are
dropped by key.
"""
import time
from datetime import datetime
from typing import Optional

import requests

MAINNET_URL = "https://api.hyperliquid.xyz"
FILLS_PAGE = 2000
FILLS_RETRIEVABLE_CAP = 10000
FUNDING_PAGE = 500
_EPS = 1e-9


def post_info(payload: dict, base_url: str = MAINNET_URL, timeout: float = 10.0):
    r = requests.post(f"{base_url}/info", json=payload, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _paged(payload_fn, key_fn, time_fn, page_size, start_ms, end_ms, post, max_pages=200,
           pause_s=0.0):
    out, seen, start = [], set(), int(start_ms)
    for i in range(max_pages):
        if i and pause_s:
            time.sleep(pause_s)     # stay under the info API rate limit
        page = post(payload_fn(start, end_ms)) or []
        new = [x for x in page if key_fn(x) not in seen]
        for x in new:
            seen.add(key_fn(x))
        out.extend(new)
        if len(page) < page_size or not new:
            break
        start = max(time_fn(x) for x in page)  # same-ms tail is re-read, deduped
    return sorted(out, key=lambda x: (time_fn(x), str(key_fn(x))))


def fetch_fills_by_time(user: str, start_ms: int, end_ms: Optional[int] = None,
                        base_url: str = MAINNET_URL, post=None, pause_s: float = 0.0) -> list:
    post = post or (lambda p: post_info(p, base_url))

    def payload(s, e):
        p = {"type": "userFillsByTime", "user": user, "startTime": int(s),
             "aggregateByTime": False}
        if e is not None:
            p["endTime"] = int(e)
        return p
    return _paged(payload, lambda f: (f.get("tid"), f.get("hash"), f.get("time")),
                  lambda f: int(f["time"]), FILLS_PAGE, start_ms, end_ms, post,
                  pause_s=pause_s)


def fetch_funding(user: str, start_ms: int, end_ms: Optional[int] = None,
                  base_url: str = MAINNET_URL, post=None) -> list:
    post = post or (lambda p: post_info(p, base_url))

    def payload(s, e):
        p = {"type": "userFunding", "user": user, "startTime": int(s)}
        if e is not None:
            p["endTime"] = int(e)
        return p
    return _paged(payload,
                  lambda x: (x.get("hash"), x.get("time"), (x.get("delta") or {}).get("coin")),
                  lambda x: int(x["time"]), FUNDING_PAGE, start_ms, end_ms, post)


def is_perp_fill(f: dict) -> bool:
    coin = str(f.get("coin", ""))
    return not (coin.startswith("@") or "/" in coin or f.get("dir") in ("Buy", "Sell"))


def _new_pos(coin, is_long, truncated):
    return {"coin": coin, "is_long": is_long, "truncated": truncated,
            "open_fills": [], "close_fills": [], "fees": 0.0, "closed_pnl_exchange": 0.0,
            "non_usdc_fee": False, "open_time_ms": None, "close_time_ms": None,
            "funding": 0.0}


def _add(pos, kind, f, sz, frac):
    t = int(f["time"])
    pos[f"{kind}_fills"].append({"time": t, "px": float(f["px"]), "sz": sz,
                                 "oid": f.get("oid"), "tid": f.get("tid")})
    pos["fees"] += float(f.get("fee") or 0.0) * frac
    if kind == "close":
        pos["closed_pnl_exchange"] += float(f.get("closedPnl") or 0.0) * frac
    if (f.get("feeToken") or "USDC") != "USDC":
        pos["non_usdc_fee"] = True
    if pos["open_time_ms"] is None:
        pos["open_time_ms"] = t


def _finalize(pos):
    def vw(fs):
        den = sum(x["sz"] for x in fs)
        return sum(x["sz"] * x["px"] for x in fs) / den if den > _EPS else None
    pos["entry_vwap"] = vw(pos["open_fills"])
    pos["exit_vwap"] = vw(pos["close_fills"])
    pos["size"] = sum(x["sz"] for x in pos["open_fills"])
    sign = 1.0 if pos["is_long"] else -1.0
    gross = sum(x["sz"] * x["px"] for x in pos["close_fills"]) - \
        sum(x["sz"] * x["px"] for x in pos["open_fills"])
    pos["gross_pnl"] = sign * gross if pos["close_time_ms"] is not None and not pos["truncated"] else None
    return pos


def _signed_end(f) -> float:
    sz = float(f["sz"])
    return float(f.get("startPosition") or 0.0) + (sz if f.get("side") == "B" else -sz)


def _execution_order(fs: list) -> list:
    """Sort one coin's fills by time; fills sharing a millisecond are chained
    by startPosition (each starts where the previous one ended). tid is NOT
    execution order: sorting by it can put a 0.4 close before the 28.8 close
    that preceded it, splitting one position into a phantom pair."""
    fs = sorted(fs, key=lambda f: (int(f["time"]), int(f.get("tid") or 0)))
    out, i = [], 0
    while i < len(fs):
        j = i
        while j < len(fs) and int(fs[j]["time"]) == int(fs[i]["time"]):
            j += 1
        group = fs[i:j]
        if len(group) > 1:
            pos = _signed_end(out[-1]) if out else None
            if pos is None:
                ends = [_signed_end(f) for f in group]
                heads = [f for f in group
                         if not any(abs(float(f.get("startPosition") or 0) - e) <= _EPS for e in ends)]
                pos = float((heads or group)[0].get("startPosition") or 0.0)
            chained, rest = [], list(group)
            while rest:
                k = next((n for n, f in enumerate(rest)
                          if abs(float(f.get("startPosition") or 0.0) - pos) <= 1e-7 * max(1.0, abs(pos))), 0)
                f = rest.pop(k)
                chained.append(f)
                pos = _signed_end(f)
            group = chained
        out.extend(group)
        i = j
    return out


def reconstruct_positions(fills: list) -> list:
    """Split perp fills into flat→open→flat position cycles per coin, using each
    fill's startPosition (robust to gaps). A position already open at the start
    of the window is marked truncated (its P&L is not computed). A flip
    (long→short in one fill) is split pro rata into a close and a new open.
    Still-open positions have close_time_ms None."""
    by_coin: dict = {}
    for f in fills:
        if is_perp_fill(f):
            by_coin.setdefault(f["coin"], []).append(f)
    out = []
    for coin, fs in by_coin.items():
        fs = _execution_order(fs)
        cur = None
        for f in fs:
            sz = float(f["sz"])
            start = float(f.get("startPosition") or 0.0)
            signed = sz if f.get("side") == "B" else -sz
            end = start + signed
            if cur is None:
                if abs(start) > _EPS:
                    cur = _new_pos(coin, start > 0, truncated=True)
                else:
                    cur = _new_pos(coin, signed > 0, truncated=False)
            if abs(start) > _EPS and abs(end) > _EPS and (start > 0) != (end > 0):
                close_sz, open_sz = abs(start), abs(end)
                _add(cur, "close", f, close_sz, close_sz / sz)
                cur["close_time_ms"] = int(f["time"])
                out.append(_finalize(cur))
                cur = _new_pos(coin, end > 0, truncated=False)
                _add(cur, "open", f, open_sz, open_sz / sz)
                continue
            kind = "open" if abs(end) > abs(start) else "close"
            _add(cur, kind, f, sz, 1.0)
            if abs(end) <= _EPS:
                cur["close_time_ms"] = int(f["time"])
                out.append(_finalize(cur))
                cur = None
        if cur is not None:
            out.append(_finalize(cur))
    out.sort(key=lambda p: (p["open_time_ms"] or 0, p["coin"]))
    return out


def attribute_funding(positions: list, funding: list, now_ms: int) -> float:
    """Add each funding payment (usdc; + = received) to the position open on
    that coin at that time. Returns the total that matched no position."""
    unmatched = 0.0
    by_coin: dict = {}
    for p in positions:
        by_coin.setdefault(p["coin"], []).append(p)
    for ev in funding:
        d = ev.get("delta") or {}
        coin, t, usdc = d.get("coin"), int(ev.get("time", 0)), float(d.get("usdc") or 0.0)
        hit = None
        for p in by_coin.get(coin, []):
            end = p["close_time_ms"] if p["close_time_ms"] is not None else now_ms
            if p["open_time_ms"] is not None and p["open_time_ms"] <= t <= end:
                hit = p
                break
        if hit is not None:
            hit["funding"] += usdc
        else:
            unmatched += usdc
    return unmatched


def iso_to_ms(s) -> Optional[int]:
    if not s:
        return None
    try:
        return int(datetime.fromisoformat(str(s)).timestamp() * 1000)
    except ValueError:
        return None


def db_positions(rows: list) -> list:
    """Group trades rows into positions keyed by (asset, entry_time_utc)."""
    groups: dict = {}
    for r in rows:
        groups.setdefault((r["asset"], r["entry_time_utc"]), []).append(r)
    out = []
    for (asset, entry_iso), rs in groups.items():
        rs.sort(key=lambda r: r.get("exit_time_utc") or "")
        out.append({
            "asset": asset, "entry_time_utc": entry_iso,
            "entry_time_ms": iso_to_ms(entry_iso),
            "is_short": str(rs[0].get("side") or "").startswith("short"),
            "rows": rs,
            "run_modes": {r.get("run_mode") for r in rs},
            "close_time_ms": max((iso_to_ms(r.get("exit_time_utc")) or 0) for r in rs) or None,
        })
    out.sort(key=lambda p: (p["entry_time_ms"] or 0, p["asset"]))
    return out


def match_positions(dbp: list, exp: list, tol_ms: int = 120_000) -> dict:
    """Map id(db position) → exchange position. A DB position's entry_time is
    stamped right after the entry fill, so the exchange open must be within
    tol_ms of it, on the same coin and direction; nearest wins, one-to-one."""
    used, out = set(), {}
    cands = sorted(
        ((abs((e["open_time_ms"] or 0) - (d["entry_time_ms"] or 0)), i, j)
         for i, d in enumerate(dbp) for j, e in enumerate(exp)
         if d["entry_time_ms"] is not None and e["open_time_ms"] is not None
         and e["coin"] == d["asset"] and e["is_long"] == (not d["is_short"])
         and not e["truncated"]
         and abs(e["open_time_ms"] - d["entry_time_ms"]) <= tol_ms),
    )
    done_db = set()
    for _, i, j in cands:
        if i in done_db or j in used:
            continue
        out[i] = exp[j]
        done_db.add(i)
        used.add(j)
    return out


def assign_close_fills_to_rows(db_pos: dict, ex_pos: dict) -> dict:
    """Row-level exit VWAP: each exchange close fill goes to the first DB row
    whose exit_time is at/after the fill (rows are stamped after the close is
    confirmed). Returns {row index: (vwap, size)}; leftovers go to the last row."""
    rows = db_pos["rows"]
    row_ms = [iso_to_ms(r.get("exit_time_utc")) or 0 for r in rows]
    buckets = {i: [] for i in range(len(rows))}
    for f in ex_pos["close_fills"]:
        idx = next((i for i, t in enumerate(row_ms) if t >= f["time"]), len(rows) - 1)
        buckets[idx].append(f)
    out = {}
    for i, fs in buckets.items():
        den = sum(x["sz"] for x in fs)
        if den > _EPS:
            out[i] = (sum(x["sz"] * x["px"] for x in fs) / den, den)
    return out
