"""Amendment 15 data (docs/backtest_preregistration.md 15b, 15i). Stage 0 inputs only.

Downloads, all with endTime <= 2026-03-31T23:59:59.999Z (15b):
  - HL fundingHistory for HYPE, BTC, ETH, SOL from 2023-05-01 (chained pages, startTime = last + 1 ms);
  - b1: a second, independent pagination of the primary window by calendar month;
  - HL 1d candles (candleSnapshot) for the four perps and the four USDC spot pairs (Reservoir ids);
  - HLP vaultDetails, portfolio "allTime" accountValueHistory / pnlHistory, cut in memory;
  - DefiLlama yields: HLP pool chart if one exists, cut in memory.
Raw responses are never printed; only counts. After writing, every stored file is re-read and any
timestamp >= 2026-04-01T00:00Z fails the run (holdout assert). Reads no account data.

Usage: python -m backtest.a15_data            (download + assert)
       python -m backtest.a15_data --assert-only
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import json
import sys
import time
from pathlib import Path

import pandas as pd
import requests

OUT = Path(__file__).resolve().parent / "data_local" / "a15"
INFO = "https://api.hyperliquid.xyz/info"
CUT_MS = int(dt.datetime(2026, 3, 31, 23, 59, 59, 999000, tzinfo=dt.timezone.utc).timestamp() * 1000)
HOLDOUT = pd.Timestamp("2026-04-01T00:00:00Z")
FUND_START_MS = int(dt.datetime(2023, 5, 1, tzinfo=dt.timezone.utc).timestamp() * 1000)
WIN_START = dt.datetime(2025, 8, 1, tzinfo=dt.timezone.utc)
PERPS = ["HYPE", "BTC", "ETH", "SOL"]
# spot ids from Reservoir date=2025-08-01 (identity only), USDC quote
SPOT = {"HYPE": "@107", "UBTC": "@142", "UETH": "@151", "USOL": "@156"}
HLP_VAULT = "0xdfc24b077bc1425ad1dea75bcb6f8158e10df303"
FUND_PACE = 2.4  # s per fundingHistory page (~45 weight, 1200/min limit)
OTHER_PACE = 1.2


def log(msg: str) -> None:
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def guard(end_ms: int) -> None:
    if end_ms > CUT_MS:
        raise SystemExit(f"holdout guard: endTime {end_ms} after cut {CUT_MS}")


def post(body: dict, pace: float):
    if "endTime" in body:
        guard(body["endTime"])
    if "req" in body and "endTime" in body["req"]:
        guard(body["req"]["endTime"])
    for attempt in range(8):
        try:
            r = requests.post(INFO, json=body, timeout=30)
            if r.status_code == 200:
                time.sleep(pace)
                return r.json()
            wait = min(60, 2 ** attempt * 2)
            log(f"  http {r.status_code}, retry in {wait}s")
        except requests.RequestException as e:
            wait = min(60, 2 ** attempt * 2)
            log(f"  network error {type(e).__name__}, retry in {wait}s")
        time.sleep(wait)
    raise SystemExit("request failed after retries")


def funding_pages(coin: str, start_ms: int, end_ms: int) -> tuple[list[dict], int]:
    rows, cur, pages = [], start_ms, 0
    while cur <= end_ms:
        page = post({"type": "fundingHistory", "coin": coin, "startTime": cur, "endTime": end_ms}, FUND_PACE)
        pages += 1
        if not page:
            break
        page = [x for x in page if start_ms <= int(x["time"]) <= end_ms]
        if not page:
            break
        rows.extend(page)
        cur = max(int(x["time"]) for x in page) + 1
        if len(page) < 500:
            break
    return rows, pages


def to_funding_df(rows: list[dict]) -> pd.DataFrame:
    d = pd.DataFrame({
        "time_ms": [int(x["time"]) for x in rows],
        "rate_str": [str(x["fundingRate"]) for x in rows],
        "premium": [float(x["premium"]) for x in rows],
    })
    d["rate"] = d.rate_str.astype(float)
    d["hour"] = pd.to_datetime(d.time_ms, unit="ms", utc=True).dt.round("h")
    return d.sort_values("time_ms").reset_index(drop=True)


def month_edges(start: dt.datetime, end_ms: int):
    y, m = start.year, start.month
    while True:
        a = dt.datetime(y, m, 1, tzinfo=dt.timezone.utc)
        a_ms = int(a.timestamp() * 1000)
        if a_ms > end_ms:
            return
        last = calendar.monthrange(y, m)[1]
        b_ms = min(int(dt.datetime(y, m, last, 23, 59, 59, 999000, tzinfo=dt.timezone.utc).timestamp() * 1000), end_ms)
        yield a_ms, b_ms
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def candles(coin: str) -> pd.DataFrame:
    start = int(dt.datetime(2023, 1, 1, tzinfo=dt.timezone.utc).timestamp() * 1000)
    page = post({"type": "candleSnapshot", "req": {"coin": coin, "interval": "1d", "startTime": start, "endTime": CUT_MS}}, OTHER_PACE)
    d = pd.DataFrame({
        "open_time": pd.to_datetime([int(x["t"]) for x in page], unit="ms", utc=True),
        "close_time_ms": [int(x["T"]) for x in page],
        "open": [float(x["o"]) for x in page], "high": [float(x["h"]) for x in page],
        "low": [float(x["l"]) for x in page], "close": [float(x["c"]) for x in page],
        "volume": [float(x["v"]) for x in page],
    })
    n0 = len(d)
    d = d[d.close_time_ms <= CUT_MS].sort_values("open_time").reset_index(drop=True)
    log(f"  candles {coin}: {len(d)} days kept, {n0 - len(d)} dropped by the cut")
    return d


def hlp() -> pd.DataFrame:
    resp = post({"type": "vaultDetails", "vaultAddress": HLP_VAULT}, OTHER_PACE)
    name = resp.get("name", "")
    log(f"  vault name matches HLP: {'Hyperliquidity Provider' in name}")
    port = dict(resp["portfolio"])
    at = port["allTime"]
    av = {int(t): float(v) for t, v in at["accountValueHistory"]}
    pnl = {int(t): float(v) for t, v in at["pnlHistory"]}
    n_av, n_pnl = len(av), len(pnl)
    keys = sorted(set(av) | set(pnl))
    d = pd.DataFrame({"time_ms": keys,
                      "account_value": [av.get(k) for k in keys],
                      "pnl": [pnl.get(k) for k in keys]})
    n0 = len(d)
    d = d[d.time_ms <= CUT_MS].reset_index(drop=True)
    d["time"] = pd.to_datetime(d.time_ms, unit="ms", utc=True)
    log(f"  HLP allTime: {n_av} accountValue and {n_pnl} pnl points; {n0 - len(d)} rows dropped by the cut; {len(d)} kept")
    return d


def defillama() -> tuple[pd.DataFrame | None, str]:
    try:
        r = requests.get("https://yields.llama.fi/pools", timeout=60)
        r.raise_for_status()
        pools = r.json()["data"]
    except Exception as e:  # soft check only
        return None, f"pools request failed ({type(e).__name__})"
    cand = [p for p in pools if "hyperliquid" in str(p.get("project", "")).lower()
            and "HLP" in str(p.get("symbol", "")).upper()]
    if not cand:
        return None, "no DefiLlama pool with project ~hyperliquid and symbol HLP"
    # chosen without any current value: exact symbol HLP first, then pool id
    p = sorted(cand, key=lambda x: (str(x.get("symbol")).upper() != "HLP", str(x["pool"])))[0]
    desc = f"pool {p['pool']} project {p['project']} symbol {p['symbol']} ({len(cand)} candidates)"
    time.sleep(1)
    try:
        r = requests.get(f"https://yields.llama.fi/chart/{p['pool']}", timeout=60)
        r.raise_for_status()
        data = r.json()["data"]
    except Exception as e:
        return None, desc + f"; chart request failed ({type(e).__name__})"
    d = pd.DataFrame({"time": pd.to_datetime([x["timestamp"] for x in data], utc=True),
                      "apy": [x.get("apy") for x in data], "apy_base": [x.get("apyBase") for x in data],
                      "tvl_usd": [x.get("tvlUsd") for x in data]})
    n0 = len(d)
    d = d[d.time < HOLDOUT].reset_index(drop=True)
    return d, desc + f"; {len(d)} rows kept, {n0 - len(d)} dropped by the cut"


def holdout_assert() -> None:
    bad = []
    files = sorted(OUT.glob("*.parquet"))
    for f in files:
        d = pd.read_parquet(f)
        for c in d.columns:
            s = d[c]
            if pd.api.types.is_datetime64_any_dtype(s):
                if (s >= HOLDOUT).any():
                    bad.append(f"{f.name}:{c}")
            elif c.endswith("_ms") or c == "time_ms":
                if (s >= int(HOLDOUT.timestamp() * 1000)).any():
                    bad.append(f"{f.name}:{c}")
    if bad:
        raise SystemExit(f"HOLDOUT ASSERT FAILED: {bad}")
    log(f"holdout assert: PASS ({len(files)} files, no timestamp >= 2026-04-01T00:00Z)")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--assert-only", action="store_true")
    a = ap.parse_args()
    if a.assert_only:
        holdout_assert()
        return
    OUT.mkdir(parents=True, exist_ok=True)
    man = {"cut_ms": CUT_MS, "downloaded": dt.datetime.now(dt.timezone.utc).isoformat()}
    for c in PERPS:
        rows, pages = funding_pages(c, FUND_START_MS, CUT_MS)
        d = to_funding_df(rows)
        d.to_parquet(OUT / f"funding_{c}.parquet", index=False)
        log(f"funding {c}: {len(d)} rows, {pages} pages, {d.hour.min()} .. {d.hour.max()}")
        b1 = []
        for a_ms, b_ms in month_edges(WIN_START, CUT_MS):
            r, _ = funding_pages(c, a_ms, b_ms)
            b1.extend(r)
        db = to_funding_df(b1)
        db.to_parquet(OUT / f"funding_b1_{c}.parquet", index=False)
        log(f"funding b1 {c}: {len(db)} rows (monthly pagination of the primary window)")
    for c in PERPS:
        candles(c).to_parquet(OUT / f"candles_1d_perp_{c}.parquet", index=False)
    for base, cid in SPOT.items():
        candles(cid).to_parquet(OUT / f"candles_1d_spot_{base}.parquet", index=False)
    hlp().to_parquet(OUT / "hlp_alltime.parquet", index=False)
    d, desc = defillama()
    man["defillama"] = desc
    log(f"DefiLlama: {desc}")
    if d is not None:
        d.to_parquet(OUT / "defillama_hlp.parquet", index=False)
    (OUT / "manifest.json").write_text(json.dumps(man, indent=1))
    holdout_assert()


if __name__ == "__main__":
    sys.exit(main())
