"""Hyperliquid hourly funding history -> backtest/data_local/agg/funding_1h/.

Experiment 10 data pipeline (docs/backtest_preregistration.md amendment 9b,
part 1). Standalone backtest tooling — zero imports from bot modules.

SIGN CONVENTION — verified 2026-11-09 against the official Hyperliquid docs
------------------------------------------------------------------------
    POSITIVE fundingRate -> LONGS PAY SHORTS.
    NEGATIVE fundingRate -> SHORTS PAY LONGS.
  https://hyperliquid.gitbook.io/hyperliquid-docs/trading/funding :
    "If the contract's price is higher than the oracle price, the premium and
    hence the funding rate will be positive, and the long position will pay
    the short position. Conversely, if the contract's price is lower than the
    spot price, the funding rate will be negative, and the short position will
    pay the long position."
    The "interest rate component is predetermined at 0.01% every 8 hours,
    which is 0.00125% every hour, or 11.6% APR paid to short" (so a calm hour
    reads +0.0000125, received by shorts); "funding is paid every hour at one
    eighth of the computed rate for each hour"; the payment is
    "position_size * oracle_price * funding_rate".
  https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals ,
  userFunding examples: a LONG (szi "49.1477" ETH) at fundingRate "0.0000417"
  shows usdc "-3.625312" (it paid); a SHORT (szi "-15.0") at fundingRate
  "0.00000625" shows usdc "2.378343" (it received).
  => per settled hour a long accrues -rate and a short +rate (fraction of
  notional). The whole experiment-10 result's sign depends on this.
  Data sanity checks (registered gates, run by --validate-only): the modal
  rate over all coin-hours must be exactly +0.0000125 (the interest component,
  "paid to short"), and for |premium| >= 0.001 sign(rate) must equal
  sign(premium) in >= 99% of coin-hours.

SOURCE
  POST https://api.hyperliquid.xyz/info
  {"type": "fundingHistory", "coin": <coin>, "startTime": <ms>, "endTime": <ms>}
  (both bounds inclusive) -> [{coin, fundingRate, premium, time}], one record
  per hourly settlement, `time` a few ms after the hour. At most 500 records
  per response (operator-verified), so pages are chained with
  startTime = last returned time + 1 ms.

HOLDOUT SEAL — READ BEFORE CHANGING THE DEFAULTS
  The pre-registered holdout begins 2026-04-01 and the seal covers auxiliary
  datasets (amendment 3a). The window is pinned to 2025-07-31 .. 2026-03-31.
  EVERY request's endTime passes guard_request_window() before it is sent; an
  endTime at or after 2026-04-01 00:00:00.000 UTC aborts the run, mirroring
  download_liquidations.py — only --i-am-evaluating-the-holdout lifts it. Any
  record the API returns outside the requested window is dropped in memory and
  never written.

DATA CONTRACT
  funding_1h: one row per (coin, settlement hour). A MISSING HOUR MEANS NO DATA
  (unknown) — NOT ZERO FUNDING, the opposite of the liq_5m contract. Never
  zero-fill or forward-fill on load. (The event-study engine credits 0 for a
  missing hour of a held position and COUNTS it; that is a reported P&L rule,
  not a fill of this dataset.) Columns: timestamp (datetime64[ms, UTC], the
  settlement hour = raw time rounded to the nearest hour), funding_rate,
  premium (float64). Raw API records are kept verbatim in
  data_local/funding_raw/{coin}.json.gz for audit.

ETIQUETTE
  >= 0.25 s between requests, plus a client-side budget for the documented
  REST limit ("REST requests share an aggregated weight limit of 1200 per
  minute"; info requests weigh 20 and fundingHistory adds 1 per 20 items
  returned, so a full page weighs 45). Exponential backoff on 429 / 5xx /
  network errors. Resumable: manifest.json["funding"] records each coin; a
  coin complete for the same window with a matching parquet is skipped.

Usage:
  python -m backtest.download_funding                 # fetch + validate
  python -m backtest.download_funding --validate-only
  python -m backtest.download_funding --coins BTC ETH
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import gzip
import json
import math
import random
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

API_URL = "https://api.hyperliquid.xyz/info"
PAGE_CAP = 500
HOUR_MS = 3_600_000
INTEREST_RATE_HOURLY = 0.0000125          # 0.01% / 8h, "paid to short"
SIGN_CHECK_MIN_ABS_PREMIUM = 0.001
SIGN_CHECK_MIN_AGREEMENT = 0.99
MAX_HOUR_OFFSET_MS = 60_000

WINDOW_START = "2025-07-31"
WINDOW_END = "2026-03-31"                 # last day, inclusive
HOLDOUT_START = "2026-04-01"


def day_ms(day: str) -> int:
    d = dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc)
    return int(d.timestamp() * 1000)


HOLDOUT_START_MS = day_ms(HOLDOUT_START)

MIN_SPACING_S = 0.25
WEIGHT_LIMIT_PER_MIN = 1200
BASE_WEIGHT = 20
ITEMS_PER_EXTRA_WEIGHT = 20
MAX_ATTEMPTS = 8

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data_local"
AGG_1H_DIR = DATA_DIR / "agg" / "1h"
OUT_DIR = DATA_DIR / "agg" / "funding_1h"
RAW_DIR = DATA_DIR / "funding_raw"
MANIFEST_PATH = DATA_DIR / "manifest.json"
VALIDATION_PATH = DATA_DIR / "validation_funding.txt"

DATA_CONTRACT = (
    "funding_1h: one row per (coin, settlement hour); timestamp = raw API time "
    "rounded to the nearest UTC hour. A MISSING HOUR MEANS NO DATA (unknown), "
    "NOT ZERO FUNDING -- the opposite of liq_5m. Never zero-fill or "
    "forward-fill. Sign: positive funding_rate = longs pay shorts (docs-"
    "verified 2026-11-09). Train window only (2025-07-31..2026-03-31).")
HOLDOUT_SEAL = (
    f"Requests are capped at endTime < {HOLDOUT_START} 00:00:00.000 UTC; later "
    f"windows require --i-am-evaluating-the-holdout. No holdout-period funding "
    f"data has been fetched.")


class HoldoutSealError(RuntimeError):
    """A request would read funding at or after the holdout start."""


def guard_request_window(start_ms: int, end_ms: int,
                         allow_holdout: bool = False) -> None:
    """Called for EVERY request before it is sent."""
    if end_ms >= HOLDOUT_START_MS and not allow_holdout:
        raise HoldoutSealError(
            f"requested endTime {end_ms} ({pd.Timestamp(end_ms, unit='ms', tz='UTC')}) "
            f"reaches the HOLDOUT (starts {HOLDOUT_START}). The seal covers "
            f"auxiliary datasets (amendment 3a); pass "
            f"--i-am-evaluating-the-holdout only when a final candidate is "
            f"being evaluated.")
    if start_ms > end_ms:
        raise ValueError(f"startTime {start_ms} > endTime {end_ms}")


# ------------------------------------------------------------------ network

class Throttle:
    """Minimum spacing plus a rolling 60 s weight budget."""

    def __init__(self, min_spacing_s=MIN_SPACING_S,
                 limit_per_min=WEIGHT_LIMIT_PER_MIN, clock=time.monotonic,
                 sleep=time.sleep):
        self.min_spacing_s = min_spacing_s
        self.limit = limit_per_min
        self.clock, self.sleep = clock, sleep
        self.events: collections.deque = collections.deque()
        self.last = -math.inf

    def _used(self, now):
        while self.events and now - self.events[0][0] >= 60.0:
            self.events.popleft()
        return sum(w for _, w in self.events)

    def wait(self, expected_weight: int):
        while True:
            now = self.clock()
            gap = self.last + self.min_spacing_s - now
            if gap > 0:
                self.sleep(gap)
                continue
            if self._used(now) + expected_weight <= self.limit:
                return
            self.sleep(max(0.05, 60.0 - (now - self.events[0][0])))

    def record(self, weight: int):
        now = self.clock()
        self.last = now
        self.events.append((now, weight))


def request_weight(n_items: int) -> int:
    return BASE_WEIGHT + math.ceil(n_items / ITEMS_PER_EXTRA_WEIGHT)


def post_info(session, body: dict, throttle: Throttle, log=print,
              sleep=time.sleep) -> list:
    """POST with retry/backoff on 429, 5xx and network errors."""
    import requests  # local: keeps the module importable without it in tests

    for attempt in range(MAX_ATTEMPTS):
        throttle.wait(request_weight(PAGE_CAP))
        try:
            r = session.post(API_URL, json=body, timeout=30)
            status = r.status_code
        except requests.RequestException as e:
            throttle.record(BASE_WEIGHT)
            status, err = None, e
        else:
            if status == 200:
                data = r.json()
                throttle.record(request_weight(len(data)))
                if not isinstance(data, list):
                    raise RuntimeError(f"unexpected response for {body}: {data!r:.200}")
                return data
            throttle.record(BASE_WEIGHT)
            err = f"HTTP {status}: {r.text[:200]!r}"
            if status != 429 and status < 500:
                raise RuntimeError(f"{body['coin']}: {err}")
        back = min(60.0, 2.0 ** (attempt + 1)) * (1 + 0.25 * random.random())
        log(f"    retry {attempt + 1}/{MAX_ATTEMPTS} for {body['coin']} in "
            f"{back:.1f}s ({err})")
        sleep(back)
    raise RuntimeError(f"{body['coin']}: giving up after {MAX_ATTEMPTS} attempts")


def fetch_coin(session, coin: str, start_ms: int, end_ms: int,
               throttle: Throttle, allow_holdout: bool = False,
               post=post_info, log=print) -> tuple[list[dict], dict]:
    """All records of `coin` with start_ms <= time <= end_ms, paged by
    startTime = last returned time + 1. Stops on an empty page, or once the
    window's final hour is reached. Records outside the window are dropped."""
    records: dict[int, dict] = {}
    stats = {"pages": 0, "dropped_outside_window": 0, "foreign_coin": 0}
    cur = start_ms
    final_hour_start = end_ms - HOUR_MS + 1
    while cur <= end_ms:
        guard_request_window(cur, end_ms, allow_holdout)
        page = post(session, {"type": "fundingHistory", "coin": coin,
                              "startTime": cur, "endTime": end_ms}, throttle)
        stats["pages"] += 1
        if not page:
            break
        last = None
        for rec in page:
            t = int(rec["time"])
            if rec.get("coin", coin) != coin:
                stats["foreign_coin"] += 1
                continue
            if t < start_ms or t > end_ms:
                stats["dropped_outside_window"] += 1
                continue
            records[t] = rec
            last = t if last is None else max(last, t)
        if max(int(r["time"]) for r in page) < cur:
            raise RuntimeError(f"{coin}: API returned records before startTime")
        if last is None or last >= final_hour_start:
            break
        cur = last + 1          # advance from the last IN-WINDOW record only
    out = [records[t] for t in sorted(records)]
    return out, stats


# -------------------------------------------------------------------- shape

def records_to_frame(records: list[dict]) -> tuple[pd.DataFrame, np.ndarray]:
    """API records -> (frame, raw-minus-hour offsets in ms). No filling."""
    if not records:
        empty = pd.DataFrame({
            "timestamp": pd.Series([], dtype="datetime64[ms, UTC]"),
            "funding_rate": pd.Series([], dtype="float64"),
            "premium": pd.Series([], dtype="float64")})
        return empty, np.array([], dtype=np.int64)
    t = np.array([int(r["time"]) for r in records], dtype=np.int64)
    hour = (t + HOUR_MS // 2) // HOUR_MS * HOUR_MS       # nearest hour, exact int
    fr = np.array([float(r["fundingRate"]) for r in records], dtype=float)
    pr = np.array([float(r["premium"]) if r.get("premium") is not None
                   else np.nan for r in records], dtype=float)
    df = pd.DataFrame({
        "timestamp": pd.to_datetime(hour, unit="ms", utc=True).astype("datetime64[ms, UTC]"),
        "funding_rate": fr, "premium": pr})
    order = np.argsort(hour, kind="stable")
    return df.iloc[order].reset_index(drop=True), (t - hour)[order]


# ----------------------------------------------------------------- manifest

def load_manifest() -> dict:
    if MANIFEST_PATH.exists():
        return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return {}


def save_manifest(manifest: dict) -> None:
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = MANIFEST_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(MANIFEST_PATH)


def coin_names() -> dict[str, str]:
    """{file stem: API coin name} for every file in agg/1h (no filtering)."""
    stems = sorted(p.stem for p in AGG_1H_DIR.glob("*.parquet"))
    fmap = load_manifest().get("aggregation", {}).get("coin_filename_map", {})
    inv = {Path(f).stem: c for c, f in fmap.items()}
    return {s: inv.get(s, s) for s in stems}


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------- validation

def window_hours(start_ms: int, end_ms: int) -> np.ndarray:
    first = -(-start_ms // HOUR_MS) * HOUR_MS
    return np.arange(first, end_ms + 1, HOUR_MS, dtype=np.int64)


def validate(stems: list[str], start_ms: int, end_ms: int, manifest: dict) -> list[str]:
    L: list[str] = []

    def P(s=""):
        L.append(s)

    entries = manifest.get("funding", {}).get("coins", {})
    hours_all = window_hours(start_ms, end_ms)
    P(f"FUNDING VALIDATION — window {WINDOW_START} .. {WINDOW_END} UTC "
      f"({len(hours_all):,} theoretical hours), generated {now_iso()}")
    P("Train window only; nothing at or after 2026-04-01 was requested or kept.")
    P("")
    frames, offsets, per = {}, [], []
    empty = [s for s in stems if entries.get(s, {}).get("status") == "empty"]
    missing = [s for s in stems if s not in entries]
    for s in stems:
        p = OUT_DIR / f"{s}.parquet"
        if not p.exists():
            continue
        df = pd.read_parquet(p)
        frames[s] = df
        raw = RAW_DIR / f"{s}.json.gz"
        if raw.exists():
            recs = json.loads(gzip.decompress(raw.read_bytes()).decode("utf-8"))
            _, off = records_to_frame(recs)
            offsets.append(off)
        h = df["timestamp"].astype("datetime64[ms, UTC]").astype("int64").to_numpy()
        # filter at read time: no holdout-period candle row is materialised
        c1h = pd.read_parquet(
            AGG_1H_DIR / f"{s}.parquet", columns=["timestamp"],
            filters=[("timestamp", "<", pd.Timestamp(HOLDOUT_START, tz="UTC"))])["timestamp"]
        c1h = c1h.astype("datetime64[ms, UTC]").astype("int64").to_numpy()
        c1h = c1h[(c1h >= start_ms) & (c1h <= end_ms)]
        span = ((h.max() - h.min()) // HOUR_MS + 1) if len(h) else 0
        per.append({
            "coin": s, "rows": len(df),
            "first": pd.Timestamp(h.min(), unit="ms", tz="UTC") if len(h) else None,
            "last": pd.Timestamp(h.max(), unit="ms", tz="UTC") if len(h) else None,
            "pct_window": len(df) / len(hours_all),
            "candle_hours": len(c1h),
            "pct_candle_hours": (np.isin(c1h, h).mean() if len(c1h) else np.nan),
            "internal_gaps": int(span - len(np.unique(h))),
            "dup_hours": int(len(h) - len(np.unique(h))),
            "nan_rate": int(df["funding_rate"].isna().sum()),
            "nan_premium": int(df["premium"].isna().sum()),
            "floor_share": float((df["funding_rate"] == INTEREST_RATE_HOURLY).mean()) if len(df) else np.nan,
            "median_rate": float(df["funding_rate"].median()) if len(df) else np.nan,
        })
    per_df = pd.DataFrame(per)
    allf = (pd.concat([f.assign(coin=c) for c, f in frames.items()], ignore_index=True)
            if frames else pd.DataFrame(columns=["timestamp", "funding_rate", "premium", "coin"]))
    off = np.concatenate(offsets) if offsets else np.array([], dtype=np.int64)

    P(f"coins requested: {len(stems)}  | with data: {len(frames)}  | API returned "
      f"no records: {len(empty)} {empty}  | never fetched: {len(missing)} {missing[:10]}")
    if len(per_df):
        P(f"records: {len(allf):,} total; per coin min {per_df.rows.min():,} / median "
          f"{per_df.rows.median():,.0f} / max {per_df.rows.max():,}")
        P(f"% of the window's {len(hours_all):,} hours present: overall "
          f"{len(allf) / (len(hours_all) * len(stems)) * 100:.2f}% of coins x hours; "
          f"per coin min {per_df.pct_window.min() * 100:.1f}% / median "
          f"{per_df.pct_window.median() * 100:.1f}% / max {per_df.pct_window.max() * 100:.1f}%")
        pc = per_df.pct_candle_hours.dropna()
        P(f"% of each coin's own 1h-candle hours (train window) with a funding record: "
          f"min {pc.min() * 100:.2f}% / median {pc.median() * 100:.2f}% / max "
          f"{pc.max() * 100:.2f}%; coins below 99%: {int((pc < 0.99).sum())}")
        P(f"internal gaps (hours missing between a coin's first and last record): "
          f"total {int(per_df.internal_gaps.sum()):,}; coins with any: "
          f"{int((per_df.internal_gaps > 0).sum())}")
        fr = allf["funding_rate"]
        imin, imax = fr.idxmin(), fr.idxmax()
        P(f"funding_rate: min {fr.min():+.8f} ({allf.coin[imin]} {allf.timestamp[imin]}) / "
          f"median {fr.median():+.8f} / max {fr.max():+.8f} "
          f"({allf.coin[imax]} {allf.timestamp[imax]}); documented cap 0.5%/hour "
          f"-> |rate| > 0.005 in {int((fr.abs() > 0.005).sum())} coin-hours")
        P(f"per-coin median rate: min {per_df.median_rate.min():+.8f} / median "
          f"{per_df.median_rate.median():+.8f} / max {per_df.median_rate.max():+.8f}")
        fs = per_df.floor_share
        P(f"share of a coin's hours at exactly +0.0000125 (interest component, "
          f"'floor'): median {fs.median() * 100:.1f}%; coins pinned >= 50%: "
          f"{int((fs >= 0.5).sum())}, >= 90%: {int((fs >= 0.9).sum())}, 100%: "
          f"{int((fs == 1.0).sum())} (of {len(fs)})")
        P(f"all coin-hours at exactly +0.0000125: {(fr == INTEREST_RATE_HOURLY).mean() * 100:.2f}%; "
          f"at exactly -0.0000125: {(fr == -INTEREST_RATE_HOURLY).mean() * 100:.4f}%")
        P(f"NaNs: funding_rate {int(per_df.nan_rate.sum())}, premium "
          f"{int(per_df.nan_premium.sum())} (must be 0)")
        P(f"duplicate hours: {int(per_df.dup_hours.sum())} (must be 0)")
        if len(off):
            P(f"hour alignment: raw time - rounded hour, ms: min {off.min():+d} / median "
              f"{int(np.median(off)):+d} / max {off.max():+d}; records with |offset| >= "
              f"{MAX_HOUR_OFFSET_MS // 1000}s: {int((np.abs(off) >= MAX_HOUR_OFFSET_MS).sum())} "
              f"(must be 0); all stored timestamps on the hour: "
              f"{bool((allf.timestamp.astype('datetime64[ms, UTC]').astype('int64') % HOUR_MS == 0).all())}")
        P("")
        P("SIGN-CONVENTION SANITY CHECKS (registered gates, amendment 9b):")
        mode = fr.value_counts().index[0]
        ok1 = mode == INTEREST_RATE_HOURLY
        P(f"  (1) modal funding_rate over all coin-hours = {mode:+.8f} "
          f"({(fr == mode).mean() * 100:.2f}% of coin-hours); docs: the interest "
          f"component +0.0000125/h is 'paid to short' -> "
          f"{'PASS' if ok1 else 'FAIL'}")
        prem = allf["premium"]
        big = prem.abs() >= SIGN_CHECK_MIN_ABS_PREMIUM
        agree = (np.sign(fr[big]) == np.sign(prem[big])).mean() if big.any() else np.nan
        ok2 = bool(big.any() and agree >= SIGN_CHECK_MIN_AGREEMENT)
        P(f"  (2) coin-hours with |premium| >= {SIGN_CHECK_MIN_ABS_PREMIUM}: {int(big.sum()):,} "
          f"(premium > 0: {int((prem >= SIGN_CHECK_MIN_ABS_PREMIUM).sum()):,}, < 0: "
          f"{int((prem <= -SIGN_CHECK_MIN_ABS_PREMIUM).sum()):,}); sign(rate) == sign(premium) "
          f"in {agree * 100:.3f}% (need >= {SIGN_CHECK_MIN_AGREEMENT * 100:.0f}%) -> "
          f"{'PASS' if ok2 else 'FAIL'}")
        P(f"  sign convention gates: {'PASS' if ok1 and ok2 else 'FAIL'}")
        # descriptive: which reading of the documented formula the premium field follows
        p8 = (prem + np.clip(0.0001 - prem, -0.0005, 0.0005)) / 8
        p1 = prem + np.clip(INTEREST_RATE_HOURLY - prem, -0.0005, 0.0005)
        P(f"  descriptive: rate == (P + clamp(0.0001-P, +-0.0005)) / 8 within 1e-9 in "
          f"{(np.abs(fr - p8) <= 1e-9).mean() * 100:.2f}% of coin-hours; "
          f"rate == P + clamp(0.0000125-P, +-0.0005) in "
          f"{(np.abs(fr - p1) <= 1e-9).mean() * 100:.2f}%")
        P("")
        worst = per_df.sort_values("pct_candle_hours").head(8)
        P("lowest coverage of own candle hours (coin: rows, % window, % candle hours, gaps):")
        for _, r in worst.iterrows():
            P(f"  {r.coin}: {r.rows:,} rows, {r.pct_window * 100:.1f}%, "
              f"{r.pct_candle_hours * 100:.2f}%, gaps {r.internal_gaps}, "
              f"{r['first']} .. {r['last']}")
    return L


# --------------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", default=WINDOW_START)
    ap.add_argument("--end", default=WINDOW_END,
                    help=f"last day, inclusive (default {WINDOW_END})")
    ap.add_argument("--coins", nargs="*", default=None,
                    help="file stems from agg/1h (default: all)")
    ap.add_argument("--force", action="store_true", help="re-fetch complete coins")
    ap.add_argument("--validate-only", action="store_true")
    ap.add_argument("--i-am-evaluating-the-holdout", action="store_true",
                    help="REQUIRED for any endTime >= 2026-04-01; consumes the "
                         "single-use holdout (docs/backtest_preregistration.md)")
    args = ap.parse_args(argv)

    start_ms = day_ms(args.start)
    end_ms = day_ms(args.end) + 86_400_000 - 1          # end of the last day
    allow = args.i_am_evaluating_the_holdout
    try:
        guard_request_window(start_ms, end_ms, allow)
    except HoldoutSealError as e:
        sys.exit(f"ABORT: {e}")

    names = coin_names()
    if not names:
        sys.exit(f"ABORT: no 1h parquets under {AGG_1H_DIR}")
    stems = sorted(args.coins) if args.coins else sorted(names)
    unknown = [s for s in stems if s not in names]
    if unknown:
        sys.exit(f"ABORT: not in agg/1h: {unknown}")

    manifest = load_manifest()
    sec = manifest.setdefault("funding", {})
    sec["data_contract"] = DATA_CONTRACT
    sec["holdout_seal"] = HOLDOUT_SEAL
    sec["sign_convention"] = ("positive fundingRate = longs pay shorts; negative = "
                              "shorts pay longs (Hyperliquid docs, verified 2026-11-09)")
    coins_m = sec.setdefault("coins", {})
    window = {"start_ms": start_ms, "end_ms": end_ms}

    if not args.validate_only:
        import requests
        session = requests.Session()
        session.headers.update({"Content-Type": "application/json"})
        throttle = Throttle()
        counts = collections.Counter()
        t0 = time.time()
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        RAW_DIR.mkdir(parents=True, exist_ok=True)
        for i, stem in enumerate(stems, 1):
            prev = coins_m.get(stem, {})
            out = OUT_DIR / f"{stem}.parquet"
            if (not args.force and prev.get("window") == window
                    and (prev.get("status") == "empty"
                         or (prev.get("status") == "ok" and out.exists()
                             and len(pd.read_parquet(out, columns=["funding_rate"]))
                             == prev.get("rows")))):
                counts["skipped"] += 1
                continue
            try:
                recs, st = fetch_coin(session, names[stem], start_ms, end_ms,
                                      throttle, allow)
            except HoldoutSealError as e:
                save_manifest(manifest)
                sys.exit(f"ABORT: {e}")
            df, off = records_to_frame(recs)
            raw = RAW_DIR / f"{stem}.json.gz"
            raw.write_bytes(gzip.compress(json.dumps(recs).encode("utf-8")))
            if len(df):
                df.to_parquet(out, index=False)
            elif out.exists():
                out.unlink()
            h = df["timestamp"].astype("datetime64[ms, UTC]").astype("int64")
            coins_m[stem] = {
                "coin": names[stem], "window": window,
                "status": "ok" if len(df) else "empty",
                "rows": int(len(df)), "pages": st["pages"],
                "dropped_outside_window": st["dropped_outside_window"],
                "foreign_coin_records": st["foreign_coin"],
                "first_hour": str(pd.Timestamp(h.min(), unit="ms", tz="UTC")) if len(df) else None,
                "last_hour": str(pd.Timestamp(h.max(), unit="ms", tz="UTC")) if len(df) else None,
                "max_abs_offset_ms": int(np.abs(off).max()) if len(off) else None,
                "duplicate_hours": int(df["timestamp"].duplicated().sum()),
                "fetched_at": now_iso()}
            counts["ok" if len(df) else "empty"] += 1
            if i % 10 == 0 or i == len(stems):
                save_manifest(manifest)
                print(f"  [{i}/{len(stems)}] {stem}: {len(df)} rows, {st['pages']} pages "
                      f"| ok={counts['ok']} empty={counts['empty']} "
                      f"skip={counts['skipped']} | {time.time() - t0:.0f}s", flush=True)
        sec["last_run"] = {"at": now_iso(), "window": window, "counts": dict(counts),
                           "seconds": round(time.time() - t0, 1)}
        save_manifest(manifest)

    lines = validate(stems, start_ms, end_ms, manifest)
    VALIDATION_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\nvalidation: {VALIDATION_PATH}")


if __name__ == "__main__":
    main()
