"""Amendment 16 data (docs/backtest_preregistration.md, 16c): Binance USDT-M 1d klines and funding from the
monthly archive in the data.binance.vision S3 bucket. TRAIN ONLY: only keys for months <= 2026-03 are
requested, and rows at/after 2026-04-01 are dropped and counted.

Usage: python -m backtest.a16_data klines | funding
"""
from __future__ import annotations

import io
import re
import sys
import threading
import zipfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import requests

from backtest.a12_data import BUCKET, S3NS, SUSPECT, exclusion_reason

ROOT = Path(__file__).resolve().parent / "data_local" / "a16"
LAST_MONTH = "2026-03"
CUTOFF = pd.Timestamp("2026-04-01", tz="UTC")
LISTED_BY = "2025-03"          # a coin needs 365 days of history, so later listings can never be members
_tl = threading.local()


def sess() -> requests.Session:
    if not hasattr(_tl, "s"):
        _tl.s = requests.Session()
    return _tl.s


def get(url, **kw):
    for i in range(5):
        try:
            r = sess().get(url, timeout=60, **kw)
            r.raise_for_status()
            return r
        except requests.RequestException:
            if i == 4:
                raise


def listing(prefix: str, tag: str) -> list[str]:
    out, marker = [], None
    while True:
        p = {"delimiter": "/", "prefix": prefix, **({"marker": marker} if marker else {})}
        root = ET.fromstring(get(BUCKET, params=p).content)
        page = [e.text for e in root.findall(tag, S3NS)]
        out += page
        if root.findtext("s3:IsTruncated", "false", S3NS) != "true":
            return out
        marker = root.findtext("s3:NextMarker", None, S3NS) or page[-1]


def month_keys(prefix: str) -> list[str]:
    ks = [k for k in listing(prefix, "s3:Contents/s3:Key") if k.endswith(".zip")]
    return sorted(k for k in ks if re.search(r"(\d{4}-\d{2})\.zip$", k).group(1) <= LAST_MONTH)


def rows(key: str) -> list[list[str]]:
    assert key[-11:-4] <= LAST_MONTH
    z = zipfile.ZipFile(io.BytesIO(get(f"{BUCKET}/{key}").content))
    txt = z.read(z.namelist()[0]).decode()
    return [l.split(",") for l in txt.splitlines() if l and l[0].isdigit()]


def ts(x: str) -> pd.Timestamp:
    v = int(x)
    return pd.Timestamp(v // 1000 if v > 10**14 else v, unit="ms", tz="UTC")


def klines(sym: str):
    ks = month_keys(f"data/futures/um/monthly/klines/{sym}/1d/")
    if not ks or ks[0][-11:-4] > LISTED_BY:
        return sym, 0, 0
    rs = [r for k in ks for r in rows(k)]
    d = pd.DataFrame({"ts": [ts(r[0]) for r in rs], "open": [float(r[1]) for r in rs],
                      "high": [float(r[2]) for r in rs], "low": [float(r[3]) for r in rs],
                      "close": [float(r[4]) for r in rs], "qv": [float(r[7]) for r in rs]})
    n = len(d)
    d = d[d.ts < CUTOFF].drop_duplicates("ts").sort_values("ts")
    d.to_parquet(ROOT / "k1d" / f"{sym}.parquet")
    return sym, len(d), n - len(d)


def funding(sym: str):
    rs = [r for k in month_keys(f"data/futures/um/monthly/fundingRate/{sym}/") for r in rows(k)]
    d = pd.DataFrame({"ts": [ts(r[0]) for r in rs], "rate": [float(r[2]) for r in rs]})
    n = len(d)
    d = d[d.ts < CUTOFF].drop_duplicates("ts").sort_values("ts")
    d.to_parquet(ROOT / "fund" / f"{sym}.parquet")
    return sym, len(d), n - len(d)


def main():
    step = sys.argv[1]
    for d in ("k1d", "fund"):
        (ROOT / d).mkdir(parents=True, exist_ok=True)
    if step == "klines":
        names = [p.rstrip("/").split("/")[-1] for p in
                 listing("data/futures/um/monthly/klines/", "s3:CommonPrefixes/s3:Prefix")]
        names = [n for n in names if "_" not in n and n.endswith("USDT")]
        syms = [n for n in names if not exclusion_reason(n)]
        print(len(names), "USDT perps,", len(syms), "after exclusions; review:", [n for n in syms if SUSPECT.search(n[:-4])])
        f = klines
    else:
        syms = sorted(pd.read_csv(ROOT / "universe.csv").symbol.unique())
        f = funding
    done = {p.stem for p in (ROOT / ("k1d" if step == "klines" else "fund")).glob("*.parquet")}
    with ThreadPoolExecutor(48) as ex:
        res = list(ex.map(f, [s for s in syms if s not in done]))
    print("files", sum(1 for r in res if r[1]), "rows", sum(r[1] for r in res), "dropped at/after cutoff", sum(r[2] for r in res))
    print("empty:", [r[0] for r in res if step == "funding" and not r[1]])


if __name__ == "__main__":
    main()
