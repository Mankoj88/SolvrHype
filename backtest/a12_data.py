"""Amendment 12 data pipeline — point-in-time Binance top-10 universe (docs/backtest_preregistration.md,
amendment 12, sections 12b-12d). TRAIN ONLY, guarded. Standalone backtest tooling: no bot imports.

Steps (each resumable; give one or more, in order, or `all`):
  daily       1d klines for every candidate: USDT-quoted perpetual names from the data.binance.vision
              folder list, data from the REST API (archive monthly files only where REST has none)
              -> a12/binance_1d/{SYMBOL}.parquet
  universe    monthly membership (12c) and the evaluation window (12d)
              -> a12/universe.csv, a12/members.csv, a12/window.json,
                 backtest/output/a12_universe_report.txt
  members     1h klines + Binance funding for every member (REST, archive fallback)
              -> a12/binance_1h/, a12/binance_funding/ (download_binance's files and manifest)
  hl-funding  HL hourly funding for every member's membership spells after 2023-05-01, behind
              backtest/download_funding.py's guard and throttle -> a12/hl_funding/{SYMBOL}.parquet
              (--plan prints the request plan and an ETA without sending anything)
  report      member data coverage (1h, Binance funding, HL funding)
              -> backtest/output/a12_data_report.txt

HOLDOUT SEAL: every Binance REST request passes download_binance.guard() (endTime < 2026-04-01);
archive files are requested only for months <= 2026-03; every HL request passes
download_funding.guard_request_window(). Rows at/after 2026-04-01 are dropped in memory and counted.
A folder name with no daily bar before the cutoff is dropped in memory and only counted.

Usage (from D:\\SolvrHype):
  python -m backtest.a12_data all
  python -m backtest.a12_data members hl-funding report
  python -m backtest.a12_data hl-funding --plan
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import io
import json
import math
import re
import sys
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from backtest import download_binance as dbn
from backtest import download_funding as dfu

HERE = Path(__file__).resolve().parent
A12 = HERE / "data_local" / "a12"
D1 = A12 / "binance_1d"
H1 = A12 / "binance_1h"
BF = A12 / "binance_funding"
HLF = A12 / "hl_funding"
OUT = HERE / "output"
MANIFEST = A12 / "manifest_a12_data.json"

CUTOFF = pd.Timestamp("2026-04-01", tz="UTC")
CUT_MS = dbn.CUTOFF_MS
END_MS = dbn.END_MS
HL_ERA = pd.Timestamp("2023-05-01", tz="UTC")
HOUR = pd.Timedelta(hours=1)
BUCKET = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
ARCHIVE = "https://data.binance.vision"
S3NS = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}

# 12c exclusions, matched on the base asset with any "1000"/"1000000"/"1M" multiplier removed.
STABLE = {"USDC", "BUSD", "TUSD", "USDP", "DAI", "FDUSD", "USDE", "USD1", "PYUSD", "USTC", "EUR",
          "AEUR", "XUSD", "RLUSD"}
INDEX = {"BTCDOM", "DEFI", "FOOTBALL", "BLUEBIRD"}
NONCRYPTO = {"XAU", "XAG", "PAXG", "XAUT",
             # equity perpetuals found in the candidate list on 2026-11-10 (12c: added before any run)
             "AMZN", "GOOGL", "HOOD", "META", "MSTR", "NVDA", "TSLA"}
# Names printed for review only (possible further exclusions under 12c's definitions).
SUSPECT = re.compile(r"USD|EUR|GBP|JPY|TRY|BRL|DOM$|GOLD|SILVER|XAU|XAG|OIL|TSLA|NVDA|AAPL|MSTR|"
                     r"AMZN|GOOG|META|MSFT|HOOD|QQQ|SPY$")
MULT = re.compile(r"^(1000000|1000|1M)(?=[A-Z])")


def base_asset(sym: str) -> str:
    return MULT.sub("", sym[:-4])


def hl_coin(sym: str) -> str:
    """12b mapping: the Binance base asset, a leading '1000' written as 'k' (1000PEPEUSDT -> kPEPE)."""
    b = sym[:-4]
    if b.startswith("1000") and not b.startswith("1000000") and b[4:5].isalpha():
        return "k" + b[4:]
    return b


def exclusion_reason(sym: str) -> str | None:
    b = base_asset(sym)
    return ("stablecoin" if b in STABLE else "index" if b in INDEX
            else "non-crypto" if b in NONCRYPTO else None)


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def load_manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}


def save_manifest(m: dict) -> None:
    A12.mkdir(parents=True, exist_ok=True)
    tmp = MANIFEST.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(m, indent=1, sort_keys=True, default=str), encoding="utf-8")
    tmp.replace(MANIFEST)


# ------------------------------------------------------------------ archive (names / fallback)

def s3_list(session, prefix: str, delimiter: str = "/") -> tuple[list[str], list[str]]:
    prefixes, keys, marker = [], [], None
    while True:
        params = {"delimiter": delimiter, "prefix": prefix}
        if marker:
            params["marker"] = marker
        r = session.get(BUCKET, params=params, timeout=60)
        r.raise_for_status()
        root = ET.fromstring(r.content)
        ps = [e.text for e in root.findall("s3:CommonPrefixes/s3:Prefix", S3NS)]
        ks = [e.text for e in root.findall("s3:Contents/s3:Key", S3NS)]
        prefixes += ps
        keys += ks
        if root.findtext("s3:IsTruncated", default="false", namespaces=S3NS) != "true":
            return prefixes, keys
        marker = root.findtext("s3:NextMarker", namespaces=S3NS) or (ks or ps)[-1]
        time.sleep(0.2)


def usdt_perp_names(session) -> list[str]:
    prefixes, _ = s3_list(session, "data/futures/um/monthly/klines/")
    names = [p.rstrip("/").rsplit("/", 1)[-1] for p in prefixes]
    return sorted(n for n in names if "_" not in n and n.endswith("USDT"))


def archive_keys(session, symbol: str, kind: str, interval: str | None = None) -> list[str]:
    """Monthly archive file keys dated <= 2026-03 (later names dropped in memory)."""
    prefix = f"data/futures/um/monthly/{kind}/{symbol}/" + (f"{interval}/" if interval else "")
    _, keys = s3_list(session, prefix, delimiter="")
    out = []
    for k in keys:
        m = re.search(r"-(\d{4})-(\d{2})\.zip$", k)
        if m and (int(m.group(1)), int(m.group(2))) <= (2026, 3):
            out.append(k)
    return sorted(out)


def archive_rows(session, key: str) -> list[list[str]]:
    r = session.get(f"{ARCHIVE}/{key}", timeout=60)
    r.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        raw = zf.read(zf.namelist()[0]).decode()
    time.sleep(0.1)
    return [row for row in csv.reader(io.StringIO(raw)) if row and row[0].strip().isdigit()]


def to_ms(t: int) -> int:
    return t // 1000 if t > 10**14 else t        # some archive files use microseconds


def archive_klines(session, symbol: str, interval: str) -> tuple[pd.DataFrame, int]:
    rows, late = [], 0
    for key in archive_keys(session, symbol, "klines", interval):
        for r in archive_rows(session, key):
            t = to_ms(int(r[0]))
            if t >= CUT_MS:
                late += 1
                continue
            rows.append((t, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]),
                         float(r[7]), int(float(r[8]))))
    df = pd.DataFrame(rows, columns=["t", "open", "high", "low", "close", "volume",
                                     "quote_volume", "trades"])
    df = df.drop_duplicates("t", keep="last").sort_values("t")
    df.insert(0, "timestamp", pd.to_datetime(df.pop("t"), unit="ms", utc=True))
    return df.reset_index(drop=True), late


def archive_funding(session, symbol: str) -> tuple[pd.DataFrame, int]:
    rows, late = [], 0
    for key in archive_keys(session, symbol, "fundingRate"):
        for r in archive_rows(session, key):
            t = to_ms(int(r[0]))
            if t >= CUT_MS:
                late += 1
                continue
            rows.append((t, float(r[2])))
    df = pd.DataFrame(rows, columns=["t", "funding_rate"]).drop_duplicates("t").sort_values("t")
    df.insert(0, "timestamp", pd.to_datetime(df.pop("t"), unit="ms", utc=True))
    return df.reset_index(drop=True), late


def klines_any(session, sym: str, interval: str, log) -> tuple[pd.DataFrame | None, int, str | None]:
    try:
        df, late = dbn.fetch_klines(session, sym, log=log, interval=interval)
        if len(df):
            return df, late, "rest"
    except dbn.BadSymbol:
        pass
    adf, alate = archive_klines(session, sym, interval)
    return (adf, alate, "archive") if len(adf) else (None, 0, None)


def funding_any(session, sym: str, log) -> tuple[pd.DataFrame, int, str]:
    try:
        df, late = dbn.fetch_funding(session, sym, log=log)
        if len(df):
            return df, late, "rest"
    except dbn.BadSymbol:
        pass
    adf, alate = archive_funding(session, sym)
    return adf, alate, "archive"


# ------------------------------------------------------------------------------- steps

def step_daily(a, session, log) -> None:
    D1.mkdir(parents=True, exist_ok=True)
    names = usdt_perp_names(session)
    if a.symbols:
        names = [n for n in names if n in set(a.symbols)]
    man = load_manifest()
    sec = man.setdefault("daily", {})
    counts = collections.Counter()
    t0 = time.time()
    log(f"daily: {len(names)} USDT perpetual folder names")
    for i, sym in enumerate(names, 1):
        path = D1 / f"{sym}.parquet"
        if sec.get(sym, {}).get("status") == "complete" and path.exists():
            counts["skipped_complete"] += 1
            continue
        df, late, src = klines_any(session, sym, "1d", log)
        if df is None:
            counts["no_train_data"] += 1          # the name is not recorded
            continue
        assert (df["timestamp"] < CUTOFF).all()
        df.to_parquet(path, index=False)
        sec[sym] = {"status": "complete", "source": src, "rows": int(len(df)),
                    "first": str(df["timestamp"].iloc[0].date()),
                    "last": str(df["timestamp"].iloc[-1].date()), "dropped_late": late,
                    "at": now_iso()}
        counts[src] += 1
        if i % 25 == 0:
            save_manifest(man)
            el = time.time() - t0
            log(f"  {i}/{len(names)}  {el / 60:.1f} min elapsed, ~{el / i * (len(names) - i) / 60:.1f} min left")
    man["daily_summary"] = {"names_listed": len(names), **counts, "at": now_iso()}
    save_manifest(man)
    log(f"daily: done {dict(counts)}")


def spells(months: list[pd.Timestamp]) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Contiguous runs of member months -> [(start, end_exclusive)]."""
    out = []
    for m in sorted(months):
        if out and out[-1][1] == m:
            out[-1] = (out[-1][0], m + pd.offsets.MonthBegin(1))
        else:
            out.append((m, m + pd.offsets.MonthBegin(1)))
    return out


def load_daily_volume() -> dict[str, pd.Series]:
    series = {}
    for p in sorted(D1.glob("*.parquet")):
        df = pd.read_parquet(p, columns=["timestamp", "quote_volume"])
        assert df["timestamp"].max() < CUTOFF
        s = df.set_index(df["timestamp"].dt.floor("D"))["quote_volume"].astype(float)
        series[p.stem] = s[~s.index.duplicated(keep="last")].sort_index()
    return series


def membership_rows(series: dict[str, pd.Series], months) -> tuple[list[dict], pd.Timestamp | None, list[str]]:
    """12c membership for each month start m: eligible iff not excluded, first daily bar at or
    before m - 31 days and a daily bar for day m - 1; ranked by quote volume over m-30 .. m-1."""
    rows, m0, short = [], None, []
    for m in months:
        elig = []
        for sym, s in series.items():
            if len(s) == 0 or exclusion_reason(sym) or s.index[0] > m - pd.Timedelta(days=31):
                continue
            if (m - pd.Timedelta(days=1)) not in s.index:
                continue
            elig.append((float(s.loc[m - pd.Timedelta(days=30): m - pd.Timedelta(days=1)].sum()), sym))
        if len(elig) < 10:
            if m0 is not None:
                short.append(str(m.date()))
            continue
        m0 = m0 or m
        elig.sort(key=lambda x: (-x[0], x[1]))
        for rank, (v, sym) in enumerate(elig[:10], 1):
            rows.append({"month": m.date(), "rank": rank, "symbol": sym, "qv30_usd": v,
                         "n_eligible": len(elig)})
    return rows, m0, short


def step_universe(a, session, log) -> None:
    series = load_daily_volume()
    excluded = {s: r for s in series if (r := exclusion_reason(s))}
    review = sorted(s for s in series if s not in excluded and SUSPECT.search(base_asset(s)))
    months = pd.date_range("2019-10-01", "2026-03-01", freq="MS", tz="UTC")
    rows, m0, short = membership_rows(series, months)
    if m0 is None:
        sys.exit("universe: never 10 eligible symbols — is the daily step complete?")
    if short:
        log(f"universe: WARNING fewer than 10 eligible after m0 at {short}")
    uni = pd.DataFrame(rows)
    e0 = m0 + pd.DateOffset(months=6)
    ndays = int((CUTOFF - e0) / pd.Timedelta(days=1))
    split = e0 + pd.Timedelta(days=ndays // 2)
    uni.to_csv(A12 / "universe.csv", index=False)
    window = {"m0": str(m0.date()), "E0": str(e0.date()), "E_end_exclusive": str(CUTOFF.date()),
              "days": ndays, "years": round(ndays / 365.25, 3),
              "halves": [[str(e0.date()), str(split.date())], [str(split.date()), str(CUTOFF.date())]]}
    (A12 / "window.json").write_text(json.dumps(window, indent=1), encoding="utf-8")
    mems = []
    for sym, g in uni.groupby("symbol"):
        ms = [pd.Timestamp(x, tz="UTC") for x in g["month"]]
        s = series[sym]
        mems.append({"symbol": sym, "hl_coin": hl_coin(sym), "months_total": len(ms),
                     "months_in_E": sum(1 for x in ms if x >= e0),
                     "first_month": str(min(ms).date()), "last_month": str(max(ms).date()),
                     "n_spells": len(spells(ms)), "daily_first": str(s.index[0].date()),
                     "daily_last": str(s.index[-1].date()),
                     "delisted": bool(s.index[-1] < CUTOFF - pd.Timedelta(days=1))})
    mem = pd.DataFrame(mems).sort_values(["first_month", "symbol"]).reset_index(drop=True)
    mem.to_csv(A12 / "members.csv", index=False)
    summ = load_manifest().get("daily_summary", {})
    L = [f"AMENDMENT 12 — POINT-IN-TIME UNIVERSE (12c, 12d), generated {now_iso()}",
         "TRAIN only; nothing at or after 2026-04-01 read.", "",
         f"Candidates: {len(series)} USDT perpetuals with a daily bar before 2026-04-01 "
         f"(folder names listed {summ.get('names_listed', '?')}; names with no train data "
         f"{summ.get('no_train_data', '?')}, dropped unseen; sources rest {summ.get('rest', 0)}, "
         f"archive {summ.get('archive', 0)} on the last daily run).",
         f"Excluded ({len(excluded)}): " + ", ".join(f"{s} ({r})" for s, r in sorted(excluded.items())),
         "Names flagged for review under 12c's definitions (not excluded): " + (", ".join(review) or "none"),
         "",
         f"m0 = {window['m0']}; E0 = {window['E0']}; E = [{window['E0']}, {window['E_end_exclusive']}) = "
         f"{ndays} days = {window['years']} years; halves {window['halves'][0]} / {window['halves'][1]}",
         f"Months with membership: {uni['month'].nunique()}; symbols ever a member: {len(mem)}; "
         f"members with >= 12 months inside E: {int((mem['months_in_E'] >= 12).sum())}",
         f"New members per month inside E: mean "
         f"{_turnover(uni, e0):.2f}", "",
         "Members (first month order):",
         mem.to_string(index=False), "",
         "Delisted members (daily data ends before 2026-03-31): "
         + (", ".join(f"{r.symbol} (last {r.daily_last}, member to {r.last_month})"
                      for r in mem[mem["delisted"]].itertuples()) or "none")]
    OUT.mkdir(exist_ok=True)
    (OUT / "a12_universe_report.txt").write_text("\n".join(L) + "\n", encoding="utf-8")
    log("\n".join(L[:12]))


def _turnover(uni: pd.DataFrame, e0: pd.Timestamp) -> float:
    by = {pd.Timestamp(m, tz="UTC"): set(g["symbol"]) for m, g in uni.groupby("month")}
    ms = sorted(by)
    new = [len(by[b] - by[a]) for a, b in zip(ms, ms[1:]) if b >= e0]
    return float(np.mean(new)) if new else float("nan")


def step_members(a, session, log) -> None:
    H1.mkdir(parents=True, exist_ok=True)
    BF.mkdir(parents=True, exist_ok=True)
    mem = pd.read_csv(A12 / "members.csv")
    man = dbn.load_manifest()
    sec = man.setdefault("a12_binance", {})
    sec["holdout_seal"] = f"all requests endTime < {dbn.HOLDOUT_START} 00:00:00.000 UTC"
    todo = [s for s in mem["symbol"] if not (sec.get(s, {}).get("status") == "complete"
            and (H1 / f"{s}.parquet").exists() and (BF / f"{s}.parquet").exists())]
    log(f"members: {len(mem)} symbols, {len(todo)} to fetch")
    t0 = time.time()
    for i, sym in enumerate(todo, 1):
        k, late_k, src_k = klines_any(session, sym, "1h", log)
        if k is None:
            sec[sym] = {"status": "missing_1h", "at": now_iso()}
            dbn.save_manifest(man)
            log(f"  {sym}: NO 1h history (REST and archive)")
            continue
        f, late_f, src_f = funding_any(session, sym, log)
        assert (k["timestamp"] < CUTOFF).all() and (f["timestamp"] < CUTOFF).all()
        k.to_parquet(H1 / f"{sym}.parquet", index=False)
        f.to_parquet(BF / f"{sym}.parquet", index=False)
        sec[sym] = {"status": "complete", "fetched_at": now_iso(), "klines_rows": int(len(k)),
                    "funding_rows": int(len(f)), "klines_source": src_k, "funding_source": src_f,
                    "klines_first": str(k["timestamp"].iloc[0]), "klines_last": str(k["timestamp"].iloc[-1]),
                    "dropped_late_klines": late_k, "dropped_late_funding": late_f}
        dbn.save_manifest(man)
        el = time.time() - t0
        log(f"  {i}/{len(todo)} {sym}: {len(k)} bars ({src_k}), {len(f)} funding ({src_f}); "
            f"~{el / i * (len(todo) - i) / 60:.1f} min left")


def hl_windows(uni: pd.DataFrame) -> dict[str, list[tuple[int, int]]]:
    out = {}
    for sym, g in uni.groupby("symbol"):
        ws = []
        for s, e in spells([pd.Timestamp(x, tz="UTC") for x in g["month"]]):
            s, e = max(s, HL_ERA), min(e, CUTOFF)
            if s < e:
                ws.append((int(s.timestamp() * 1000), int(e.timestamp() * 1000) - 1))
        if ws:
            out[sym] = ws
    return out


def hl_exists(session, coin: str, start_ms: int, throttle) -> bool:
    """One small request: HL answers an unknown coin with HTTP 500 and body 'null'."""
    body = {"type": "fundingHistory", "coin": coin, "startTime": start_ms,
            "endTime": start_ms + 24 * 3_600_000 - 1}
    dfu.guard_request_window(body["startTime"], body["endTime"])
    nulls = 0
    for attempt in range(6):
        throttle.wait(dfu.BASE_WEIGHT + 2)
        try:
            r = session.post(dfu.API_URL, json=body, timeout=30)
        except requests.RequestException:
            throttle.record(dfu.BASE_WEIGHT)
            time.sleep(5 * (attempt + 1))
            continue
        throttle.record(dfu.BASE_WEIGHT + 2)
        if r.status_code == 200:
            return True
        if r.status_code == 500 and r.text.strip() == "null":
            nulls += 1
            if nulls >= 2:
                return False
            time.sleep(3)
            continue
        time.sleep(5 * (attempt + 1))           # 429 / other 5xx: back off and retry
    raise RuntimeError(f"HL: no decision for {coin} after 6 attempts")


def step_hl_funding(a, session, log) -> None:
    uni = pd.read_csv(A12 / "universe.csv")
    plan = hl_windows(uni)
    hours = {s: sum((e - b + 1) / 3_600_000 for b, e in ws) for s, ws in plan.items()}
    pages = sum(math.ceil(h / dfu.PAGE_CAP) + len(plan[s]) for s, h in hours.items())
    eta_min = (pages + len(plan)) * (dfu.request_weight(dfu.PAGE_CAP) / dfu.WEIGHT_LIMIT_PER_MIN)
    log(f"hl-funding plan: {len(plan)} members with spells after {HL_ERA.date()}, "
        f"{sum(hours.values()):,.0f} member-hours, ~{pages} pages + {len(plan)} probes, "
        f"ETA ~{eta_min:.0f} min at the 1200-weight/min budget")
    if a.plan:
        return
    HLF.mkdir(parents=True, exist_ok=True)
    man = load_manifest()
    sec = man.setdefault("hl_funding", {})
    throttle = dfu.Throttle()
    t0 = time.time()
    for i, (sym, ws) in enumerate(sorted(plan.items()), 1):
        if sec.get(sym, {}).get("status") in ("complete", "no_hl_coin") and \
                (sec[sym]["status"] == "no_hl_coin" or (HLF / f"{sym}.parquet").exists()):
            continue
        coin = hl_coin(sym)
        if not hl_exists(session, coin, ws[0][0], throttle):
            sec[sym] = {"status": "no_hl_coin", "coin": coin, "at": now_iso()}
            save_manifest(man)
            log(f"  {i}/{len(plan)} {sym}: no HL coin '{coin}' -> Binance funding")
            continue
        recs, st = [], collections.Counter()
        for b, e in ws:
            r, stats = dfu.fetch_coin(session, coin, b, e, throttle, log=log)
            recs += r
            st.update(stats)
        df, _off = dfu.records_to_frame(recs)
        assert len(df) == 0 or (df["timestamp"] < CUTOFF).all()
        df.to_parquet(HLF / f"{sym}.parquet", index=False)
        sec[sym] = {"status": "complete", "coin": coin, "windows": ws, "rows": int(len(df)),
                    "first": str(df["timestamp"].iloc[0]) if len(df) else None,
                    "last": str(df["timestamp"].iloc[-1]) if len(df) else None,
                    "pages": st["pages"], "dropped_outside_window": st["dropped_outside_window"],
                    "at": now_iso()}
        save_manifest(man)
        el = time.time() - t0
        log(f"  {i}/{len(plan)} {sym} ({coin}): {len(df)} hourly records; "
            f"~{el / i * (len(plan) - i) / 60:.1f} min left")


def step_report(a, session, log) -> None:
    uni = pd.read_csv(A12 / "universe.csv")
    mem = pd.read_csv(A12 / "members.csv")
    hl = load_manifest().get("hl_funding", {})
    L = [f"AMENDMENT 12 — MEMBER DATA COVERAGE, generated {now_iso()} (train only)", "",
         "symbol | member hours | 1h bars present | gaps>=24h in spells | ohlc_bad | zero_vol | "
         "Binance funding settlements in spells (max gap h) | HL coin: hours with record / HL-era hours"]
    for r in mem.itertuples():
        sp = spells([pd.Timestamp(x, tz="UTC") for x in uni.loc[uni["symbol"] == r.symbol, "month"]])
        p1, pf = H1 / f"{r.symbol}.parquet", BF / f"{r.symbol}.parquet"
        if not p1.exists():
            L.append(f"{r.symbol} | MISSING 1h file")
            continue
        k = pd.read_parquet(p1)
        f = pd.read_parquet(pf) if pf.exists() else pd.DataFrame({"timestamp": []})
        exp = pres = gaps = 0
        nf, maxgap = 0, 0.0
        for s, e in sp:
            e = min(e, CUTOFF)
            exp += int((e - s) / HOUR)
            kk = k[(k["timestamp"] >= s) & (k["timestamp"] < e)]
            pres += len(kk)
            d = kk["timestamp"].diff().dropna() / HOUR
            gaps += int((d >= 25).sum())
            ff = f[(f["timestamp"] >= s) & (f["timestamp"] < e)]["timestamp"] if len(f) else pd.Series([], dtype=object)
            nf += len(ff)
            if len(ff) > 1:
                maxgap = max(maxgap, float((ff.diff().dropna() / HOUR).max()))
        bad = int(((k["high"] < k[["open", "close"]].max(axis=1)) |
                   (k["low"] > k[["open", "close"]].min(axis=1)) | (k["low"] <= 0)).sum())
        zv = int((k["volume"] == 0).sum())
        h = hl.get(r.symbol)
        if h is None:
            hls = "pre-HL only"
        elif h["status"] == "no_hl_coin":
            hls = f"no HL coin '{h['coin']}'"
        else:
            hrs = sum((e - b + 1) / 3_600_000 for b, e in h["windows"])
            hls = f"{h['coin']}: {h['rows']} / {hrs:.0f}"
        L.append(f"{r.symbol} | {exp} | {pres} | {gaps} | {bad} | {zv} | {nf} ({maxgap:.0f}) | {hls}")
    OUT.mkdir(exist_ok=True)
    (OUT / "a12_data_report.txt").write_text("\n".join(L) + "\n", encoding="utf-8")
    log(f"report: {OUT / 'a12_data_report.txt'}")


STEPS = {"daily": step_daily, "universe": step_universe, "members": step_members,
         "hl-funding": step_hl_funding, "report": step_report}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("steps", nargs="+", choices=list(STEPS) + ["all"])
    ap.add_argument("--symbols", nargs="*", default=None, help="daily: restrict to these names (testing)")
    ap.add_argument("--plan", action="store_true", help="hl-funding: print the plan only")
    a = ap.parse_args(argv)
    steps = list(STEPS) if "all" in a.steps else a.steps
    session = requests.Session()
    session.headers["User-Agent"] = "backtest-data/0.1"
    log = lambda s: print(s, flush=True)  # noqa: E731
    for st in steps:
        log(f"== {st} ({now_iso()})")
        STEPS[st](a, session, log)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
