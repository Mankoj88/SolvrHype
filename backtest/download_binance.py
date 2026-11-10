"""Binance USDT-M perpetual 1h klines + funding history -> backtest/data_local/a12/.

Amendment 12 data pipeline (docs/backtest_preregistration.md, amendment 12 — DRAFT
stage: run 2026-11-10 for the data-coverage report, before registration; no strategy
is computed here). Standalone backtest tooling — zero imports from bot modules.

SOURCE (public, no key)
  GET https://fapi.binance.com/fapi/v1/klines      symbol, interval=1h, startTime,
      endTime, limit<=1500 -> [[openTime, o, h, l, c, volume, closeTime, quoteVolume,
      trades, takerBuyBase, takerBuyQuote, ignore], ...] ascending by openTime.
  GET https://fapi.binance.com/fapi/v1/fundingRate symbol, startTime, endTime,
      limit<=1000 -> [{symbol, fundingTime, fundingRate, markPrice}, ...] ascending.
  Funding sign (Binance docs): positive rate -> longs pay shorts, the same convention
  as Hyperliquid's fundingRate.

HOLDOUT SEAL — READ BEFORE CHANGING THE DEFAULTS
  The holdout begins 2026-04-01 00:00:00.000 UTC and the seal covers every dataset
  keyed by time (amendment 3a). EVERY request's endTime passes guard() before it is
  sent; endTime >= the cutoff aborts the run (only --i-am-evaluating-the-holdout lifts
  it). Any row the server returns at/after the cutoff is dropped in memory, never
  written, and only COUNTED (the count must be 0; it is recorded in the manifest).

OUTPUT
  a12/binance_1h/{SYMBOL}.parquet       timestamp (open time, datetime64[ms, UTC]),
                                        open, high, low, close, volume, quote_volume,
                                        trades
  a12/binance_funding/{SYMBOL}.parquet  timestamp (fundingTime, ms precision, UTC),
                                        funding_rate
  a12/manifest_binance.json             per symbol: rows, first/last, dropped_late
  DATA CONTRACT: a missing hour means NO BAR (no trades or an exchange gap); nothing
  is filled here.

Usage:
  python -m backtest.download_binance --symbols BTCUSDT ETHUSDT ...
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data_local"
OUT_DIR = DATA_DIR / "a12"
MANIFEST_PATH = OUT_DIR / "manifest_binance.json"   # own file; the shared manifest is untouched

HOLDOUT_START = "2026-04-01"
CUTOFF_MS = int(dt.datetime.fromisoformat(HOLDOUT_START)
                .replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
END_MS = CUTOFF_MS - 1                     # 2026-03-31 23:59:59.999 UTC
START_MS = int(dt.datetime(2019, 1, 1, tzinfo=dt.timezone.utc).timestamp() * 1000)
HOUR_MS = 3_600_000
INTERVAL_MS = {"1h": HOUR_MS, "1d": 24 * HOUR_MS}
FAPI = "https://fapi.binance.com"
MIN_SPACING_S = 0.25
WEIGHT_SOFT_LIMIT = 1800          # of Binance's 2400/min request-weight budget


class HoldoutError(RuntimeError):
    pass


class BadSymbol(RuntimeError):
    """HTTP 400 from the REST API (e.g. -1121 invalid symbol): not retried."""


def guard(end_ms: int, allow_holdout: bool = False) -> None:
    if end_ms >= CUTOFF_MS and not allow_holdout:
        raise HoldoutError(
            f"request endTime {end_ms} reaches the HOLDOUT (starts {HOLDOUT_START}); "
            f"the seal covers auxiliary datasets (amendment 3a). Refusing to send.")


def get(session: requests.Session, path: str, params: dict, log=print, tries: int = 6):
    guard(int(params["endTime"]))
    for k in range(tries):
        try:
            r = session.get(FAPI + path, params=params, timeout=30)
            if r.status_code == 400:
                raise BadSymbol(f"{params.get('symbol')}: HTTP 400 {r.text[:160]}")
            if r.status_code == 429 or r.status_code >= 500:
                raise requests.HTTPError(f"HTTP {r.status_code}")
            r.raise_for_status()
            time.sleep(MIN_SPACING_S)
            used = r.headers.get("X-MBX-USED-WEIGHT-1M")
            if used is not None and int(used) > WEIGHT_SOFT_LIMIT:
                log(f"  request weight {used}/min: pausing 20 s")
                time.sleep(20)
            return r.json()
        except (requests.RequestException, ValueError) as e:
            wait = min(60.0, 2.0 ** k) + random.random()
            log(f"  retry {k + 1}/{tries} after {type(e).__name__}: {e} (sleep {wait:.1f}s)")
            time.sleep(wait)
    raise RuntimeError(f"giving up on {path} {params}")


def fetch_klines(session, symbol: str, log=print, interval: str = "1h") -> tuple[pd.DataFrame, int]:
    step = INTERVAL_MS[interval]
    rows, late, start = [], 0, START_MS
    while start <= END_MS:
        batch = get(session, "/fapi/v1/klines", {"symbol": symbol, "interval": interval,
                                                  "startTime": start, "endTime": END_MS,
                                                  "limit": 1500}, log)
        if not batch:
            break
        for x in batch:
            t = int(x[0])
            if t >= CUTOFF_MS:
                late += 1          # dropped unseen; must stay 0
                continue
            rows.append((t, float(x[1]), float(x[2]), float(x[3]), float(x[4]),
                         float(x[5]), float(x[7]), int(x[8])))
        nxt = int(batch[-1][0]) + step
        if nxt <= start:
            break
        start = nxt
    df = pd.DataFrame(rows, columns=["t", "open", "high", "low", "close", "volume",
                                     "quote_volume", "trades"])
    df = df.drop_duplicates("t", keep="last").sort_values("t")
    df.insert(0, "timestamp", pd.to_datetime(df.pop("t"), unit="ms", utc=True))
    return df.reset_index(drop=True), late


def fetch_funding(session, symbol: str, log=print) -> tuple[pd.DataFrame, int]:
    rows, late, start = [], 0, START_MS
    while start <= END_MS:
        batch = get(session, "/fapi/v1/fundingRate", {"symbol": symbol, "startTime": start,
                                                      "endTime": END_MS, "limit": 1000}, log)
        if not batch:
            break
        for x in batch:
            t = int(x["fundingTime"])
            if t >= CUTOFF_MS:
                late += 1
                continue
            rows.append((t, float(x["fundingRate"])))
        nxt = int(batch[-1]["fundingTime"]) + 1
        if nxt <= start or len(batch) < 1000:
            break
        start = nxt
    df = pd.DataFrame(rows, columns=["t", "funding_rate"]).drop_duplicates("t").sort_values("t")
    df.insert(0, "timestamp", pd.to_datetime(df.pop("t"), unit="ms", utc=True))
    return df.reset_index(drop=True), late


def load_manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8")) if MANIFEST_PATH.exists() else {}


def save_manifest(m: dict) -> None:
    tmp = MANIFEST_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(m, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(MANIFEST_PATH)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", nargs="+", required=True)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--i-am-evaluating-the-holdout", action="store_true",
                    help="not supported by this draft-stage tool; refuses")
    a = ap.parse_args(argv)
    if a.i_am_evaluating_the_holdout:
        sys.exit("ABORT: this tool fetches TRAIN only; holdout evaluation is a separate step")
    (OUT_DIR / "binance_1h").mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "binance_funding").mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers["User-Agent"] = "backtest-data/0.1"
    manifest = load_manifest()
    sec = manifest.setdefault("a12_binance", {})
    sec["holdout_seal"] = f"all requests endTime < {HOLDOUT_START} 00:00:00.000 UTC"
    for sym in a.symbols:
        rec = sec.get(sym, {})
        p1 = OUT_DIR / "binance_1h" / f"{sym}.parquet"
        pf = OUT_DIR / "binance_funding" / f"{sym}.parquet"
        if rec.get("status") == "complete" and p1.exists() and pf.exists() and not a.force:
            print(f"{sym}: complete, skipped")
            continue
        print(f"{sym}: klines ...", flush=True)
        k, late_k = fetch_klines(session, sym)
        assert (k["timestamp"] < pd.Timestamp(HOLDOUT_START, tz="UTC")).all()
        k.to_parquet(p1, index=False)
        print(f"{sym}: funding ...", flush=True)
        f, late_f = fetch_funding(session, sym)
        assert (f["timestamp"] < pd.Timestamp(HOLDOUT_START, tz="UTC")).all()
        f.to_parquet(pf, index=False)
        sec[sym] = {"status": "complete", "fetched_at": dt.datetime.now(dt.timezone.utc)
                    .isoformat(timespec="seconds"),
                    "klines_rows": int(len(k)), "funding_rows": int(len(f)),
                    "klines_first": str(k["timestamp"].iloc[0]) if len(k) else None,
                    "klines_last": str(k["timestamp"].iloc[-1]) if len(k) else None,
                    "funding_first": str(f["timestamp"].iloc[0]) if len(f) else None,
                    "funding_last": str(f["timestamp"].iloc[-1]) if len(f) else None,
                    "dropped_late_klines": late_k, "dropped_late_funding": late_f}
        save_manifest(manifest)
        print(f"{sym}: {len(k)} bars, {len(f)} funding rows, dropped-late {late_k}/{late_f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
