"""Amendment 14 data: Binance USDT-M 5m klines for the A12 universe's member spells.

docs/backtest_preregistration.md, amendment 14c. Standalone backtest tooling, zero imports
from bot modules. Written after registration (2026-12-11).

WHAT IT FETCHES
  For every symbol in backtest/data_local/a12/universe.csv, each contiguous run of member
  months (a spell), clipped to start at E0 = 2020-09-01, from the spell start to the spell
  end + 7 days (the longest a position opened inside the spell can run), never past
  2026-03-31 23:59:59.999 UTC. Overlapping windows of one symbol are merged.

HOLDOUT SEAL
  Every request goes through download_binance.get(), whose guard() refuses any endTime at
  or after 2026-04-01 00:00:00.000 UTC. Rows the server returns at/after the cutoff are
  dropped in memory and counted (must be 0; recorded in the manifest). There is no flag to
  lift the seal here: stage 3 gets its own tool after the operator's approval.

OUTPUT
  a14/binance_5m/{SYMBOL}.parquet   timestamp (open, UTC ms), open, high, low, close,
                                    volume, quote_volume, trades
  a14/manifest_5m.json              per symbol: status, windows, rows, requests,
                                    dropped_late, empty windows
  Resumable: a symbol whose manifest status is "complete" and whose file exists is skipped.

Usage (from the repository root):
  python -m backtest.a14_data --plan        # no network: windows, expected rows/requests
  python -m backtest.a14_data               # download everything (resumable)
  python -m backtest.a14_data --symbols BTCUSDT ETHUSDT
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

import pandas as pd
import requests

from backtest import download_binance as dbn

HERE = Path(__file__).resolve().parent
A12 = HERE / "data_local" / "a12"
A14 = HERE / "data_local" / "a14"
OUT = A14 / "binance_5m"
MANIFEST = A14 / "manifest_5m.json"

E0 = pd.Timestamp("2020-09-01", tz="UTC")
CUTOFF = pd.Timestamp(dbn.HOLDOUT_START, tz="UTC")
TAIL = pd.Timedelta(days=7)
STEP_MS = 300_000
LIMIT = 1500


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def to_ms(t: pd.Timestamp) -> int:
    return int(t.value // 1_000_000)


def to_ms_series(ts) -> "np.ndarray":
    """UTC timestamps (Series / DatetimeIndex / array) -> int64 epoch milliseconds."""
    import numpy as np
    s = pd.Series(pd.DatetimeIndex(ts))
    return ((s - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(milliseconds=1)).to_numpy(np.int64)


def member_windows(universe: pd.DataFrame) -> dict[str, list[tuple[int, int]]]:
    """{symbol: [(start_ms, end_ms_inclusive), ...]} — spells clipped to E0, extended by
    7 days, capped at the cutoff, overlaps merged."""
    out: dict[str, list[tuple[int, int]]] = {}
    for sym, g in universe.groupby("symbol"):
        months = sorted(pd.Timestamp(m, tz="UTC") for m in g["month"])
        spells: list[list[pd.Timestamp]] = []
        for m in months:
            if spells and spells[-1][1] == m:
                spells[-1][1] = m + pd.offsets.MonthBegin(1)
            else:
                spells.append([m, m + pd.offsets.MonthBegin(1)])
        wins = []
        for s, e in spells:
            if e <= E0:                  # spell ended before E: no entry possible, no tail needed
                continue
            s = max(s, E0)
            e = min(e + TAIL, CUTOFF)
            if s >= e:
                continue
            if wins and to_ms(s) <= wins[-1][1] + 1:
                wins[-1] = (wins[-1][0], max(wins[-1][1], to_ms(e) - 1))
            else:
                wins.append((to_ms(s), to_ms(e) - 1))
        if wins:
            out[sym] = wins
    return out


def fetch_range(session, symbol: str, start_ms: int, end_ms: int, log=print, get=None):
    """5m klines in [start_ms, end_ms]; returns (rows, dropped_late, requests)."""
    get = get or dbn.get
    rows, late, n, start = [], 0, 0, start_ms
    while start <= end_ms:
        batch = get(session, "/fapi/v1/klines", {"symbol": symbol, "interval": "5m",
                                                  "startTime": start, "endTime": end_ms,
                                                  "limit": LIMIT}, log)
        n += 1
        if not batch:
            break
        for x in batch:
            t = int(x[0])
            if t >= to_ms(CUTOFF):
                late += 1          # dropped unseen; must stay 0
                continue
            if t > end_ms:
                continue
            rows.append((t, float(x[1]), float(x[2]), float(x[3]), float(x[4]),
                         float(x[5]), float(x[7]), int(x[8])))
        nxt = int(batch[-1][0]) + STEP_MS
        if nxt <= start:
            break
        start = nxt
    return rows, late, n


def fetch_archive(session, symbol: str, windows, log=print):
    """Fallback for a symbol REST refuses (HTTP 400): data.binance.vision monthly 5m zips,
    only the months the windows touch. a12_data.archive_keys drops names dated 2026-04 or
    later unseen; rows at/after the cutoff are dropped and counted; rows outside the windows
    are discarded. Returns (rows, dropped_late, files)."""
    from backtest import a12_data
    need = set()
    for s, e in windows:
        m = pd.Timestamp(s, unit="ms", tz="UTC").to_period("M")
        last = pd.Timestamp(e, unit="ms", tz="UTC").to_period("M")
        while m <= last:
            need.add(f"{m.year:04d}-{m.month:02d}")
            m += 1
    keys = [k for k in a12_data.archive_keys(session, symbol, "klines", "5m")
            if k[-11:-4] in need]
    rows, late = [], 0
    for k in keys:
        for r in a12_data.archive_rows(session, k):
            t = a12_data.to_ms(int(r[0]))
            if t >= to_ms(CUTOFF):
                late += 1
                continue
            if any(s <= t <= e for s, e in windows):
                rows.append((t, float(r[1]), float(r[2]), float(r[3]), float(r[4]),
                             float(r[5]), float(r[7]), int(float(r[8]))))
    log(f"  {symbol}: archive months needed {sorted(need)}, files found {len(keys)}")
    return rows, late, len(keys)


def frame(rows) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=["t", "open", "high", "low", "close", "volume",
                                     "quote_volume", "trades"])
    df = df.drop_duplicates("t", keep="last").sort_values("t")
    df.insert(0, "timestamp", pd.to_datetime(df.pop("t"), unit="ms", utc=True))
    return df.reset_index(drop=True)


def load_manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}


def save_manifest(m: dict) -> None:
    A14.mkdir(parents=True, exist_ok=True)
    tmp = MANIFEST.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(m, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(MANIFEST)


def plan(wins: dict) -> tuple[int, int]:
    bars = sum((e - s + 1) // STEP_MS for w in wins.values() for s, e in w)
    reqs = sum(-(-((e - s + 1) // STEP_MS) // LIMIT) for w in wins.values() for s, e in w)
    return bars, reqs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true", help="print the windows and sizes; no network")
    ap.add_argument("--symbols", nargs="*", help="subset of universe symbols")
    ap.add_argument("--archive", nargs="*", metavar="SYMBOL",
                    help="fetch these bad_symbol symbols from the data.binance.vision archive")
    a = ap.parse_args(argv)
    if a.archive:
        uni = pd.read_csv(A12 / "universe.csv")
        wins = member_windows(uni)
        man = load_manifest()
        session = requests.Session()
        for sym in a.archive:
            rows, late, files = fetch_archive(session, sym, wins[sym])
            df = frame(rows)
            assert len(df) == 0 or df["timestamp"].max() < CUTOFF
            expected = plan({sym: wins[sym]})[0]
            ok = len(df) > 0
            if ok:
                OUT.mkdir(parents=True, exist_ok=True)
                df.to_parquet(OUT / f"{sym}.parquet", index=False)
            man[sym] = {**man.get(sym, {}), "status": "complete" if ok else "missing",
                        "source": "archive", "fetched_at": now_iso(), "rows": int(len(df)),
                        "expected_bars": expected, "archive_files": files,
                        "dropped_late": late, "windows": wins[sym]}
            save_manifest(man)
            print(f"{sym}: {len(df):,} of ~{expected:,} bars from the archive, late={late}")
        return 0

    uni = pd.read_csv(A12 / "universe.csv")
    wins = member_windows(uni)
    if a.symbols:
        unknown = sorted(set(a.symbols) - set(wins))
        if unknown:
            sys.exit(f"not in the universe (or no spell inside E): {unknown}")
        wins = {s: wins[s] for s in a.symbols}
    assert all(e < to_ms(CUTOFF) for w in wins.values() for _, e in w)
    bars, reqs = plan(wins)
    print(f"a14 5m plan: {len(wins)} symbols, {sum(len(w) for w in wins.values())} windows, "
          f"~{bars:,} bars, ~{reqs:,} requests (~{reqs * (dbn.MIN_SPACING_S + 0.25) / 60:.0f}+ min)")
    if a.plan:
        for s, w in sorted(wins.items()):
            print(f"  {s:<14} " + ", ".join(
                f"{pd.Timestamp(x, unit='ms', tz='UTC'):%Y-%m-%d}..{pd.Timestamp(y, unit='ms', tz='UTC'):%Y-%m-%d}"
                for x, y in w))
        return 0

    OUT.mkdir(parents=True, exist_ok=True)
    man = load_manifest()
    man["holdout_seal"] = f"all requests endTime < {dbn.HOLDOUT_START} 00:00:00.000 UTC"
    todo = [s for s in sorted(wins) if not (man.get(s, {}).get("status") == "complete"
                                              and (OUT / f"{s}.parquet").exists())]
    print(f"{len(todo)} symbols to fetch ({len(wins) - len(todo)} already complete)")
    session = requests.Session()
    t0 = time.time()
    for i, sym in enumerate(todo, 1):
        rows, late, n, empty = [], 0, 0, []
        try:
            for s, e in wins[sym]:
                r, lt, k = fetch_range(session, sym, s, e)
                rows += r
                late += lt
                n += k
                if not r:
                    empty.append([s, e])
        except dbn.BadSymbol as ex:
            man[sym] = {"status": "bad_symbol", "error": str(ex)[:200], "at": now_iso()}
            save_manifest(man)
            print(f"  {sym}: HTTP 400, recorded as bad_symbol")
            continue
        df = frame(rows)
        assert len(df) == 0 or df["timestamp"].max() < CUTOFF
        df.to_parquet(OUT / f"{sym}.parquet", index=False)
        man[sym] = {"status": "complete", "fetched_at": now_iso(), "rows": int(len(df)),
                    "requests": n, "dropped_late": late, "windows": wins[sym],
                    "empty_windows": empty,
                    "first": str(df["timestamp"].iloc[0]) if len(df) else None,
                    "last": str(df["timestamp"].iloc[-1]) if len(df) else None}
        save_manifest(man)
        el = time.time() - t0
        print(f"  {i}/{len(todo)} {sym}: {len(df):,} bars, {n} requests, late={late}"
              + (f", EMPTY windows {len(empty)}" if empty else "")
              + f"; ~{el / i * (len(todo) - i) / 60:.1f} min left", flush=True)
    done = sum(1 for s in wins if man.get(s, {}).get("status") == "complete")
    late_total = sum(man.get(s, {}).get("dropped_late", 0) for s in wins)
    print(f"done: {done}/{len(wins)} symbols complete; dropped_late total = {late_total} (must be 0)")
    return 0 if done == len(wins) and late_total == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
