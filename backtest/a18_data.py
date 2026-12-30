"""Amendment 18 data. TRAIN only: rows at/after 2026-04-01 are never requested (B: monthly files <= 2026-03; H: endTime).

Usage: python -m backtest.a18_data binance_k | binance_fix | binance_f | hl_k | hl_f
"""
from __future__ import annotations

import io
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import requests

from backtest import a16_data as a
from backtest.a12_data import SUSPECT, exclusion_reason

ROOT = a.ROOT.parent / "a18"
CUT = pd.Timestamp("2026-04-01", tz="UTC")
END = int(CUT.timestamp() * 1000) - 1
HL = "https://api.hyperliquid.xyz/info"


def bk(sym):
    ks = a.month_keys(f"data/futures/um/monthly/klines/{sym}/1d/")
    rs = [r for k in ks for r in a.rows(k)]
    if not rs:
        return sym, 0
    d = pd.DataFrame({"ts": [a.ts(r[0]) for r in rs], **{c: [float(r[i]) for r in rs] for c, i in
                      (("open", 1), ("high", 2), ("low", 3), ("close", 4), ("vol", 5), ("qv", 7))}})
    d = d[d.ts < CUT].drop_duplicates("ts").sort_values("ts")
    d.to_parquet(ROOT / "bk" / f"{sym}.parquet")
    return sym, len(d)


def bf(sym):
    rs = [r for k in a.month_keys(f"data/futures/um/monthly/fundingRate/{sym}/") for r in a.rows(k)]
    d = pd.DataFrame({"ts": [a.ts(r[0]) for r in rs], "rate": [float(r[2]) for r in rs]})
    if len(d):
        d = d[d.ts < CUT].drop_duplicates("ts").sort_values("ts")
        d.to_parquet(ROOT / "bf" / f"{sym}.parquet")
    return sym, len(d)


def bfix(sym):
    """Days missing from the monthly files (e.g. 2022-02-26..28) filled from the archive's daily files."""
    p = ROOT / "bk" / f"{sym}.parquet"
    d = pd.read_parquet(p)
    if d.empty:
        return sym, 0
    miss = pd.date_range(d.ts.iloc[0], d.ts.iloc[-1], freq="D").difference(pd.DatetimeIndex(d.ts))
    rs = []
    for x in miss:
        try:
            z = zipfile.ZipFile(io.BytesIO(a.get(f"{a.BUCKET}/data/futures/um/daily/klines/{sym}/1d/{sym}-1d-{x:%Y-%m-%d}.zip").content))
            rs += [l.split(",") for l in z.read(z.namelist()[0]).decode().splitlines() if l and l[0].isdigit()]
        except requests.RequestException:
            pass
    if rs:
        n = pd.DataFrame({"ts": [a.ts(r[0]) for r in rs], **{c: [float(r[i]) for r in rs] for c, i in
                          (("open", 1), ("high", 2), ("low", 3), ("close", 4), ("vol", 5), ("qv", 7))}})
        d = pd.concat([d, n]).drop_duplicates("ts").sort_values("ts")
        assert d.ts.max() < CUT
        d.to_parquet(p)
    return sym, len(rs)


def post(body):
    for i in range(12):
        r = requests.post(HL, json=body, timeout=60)
        if r.status_code == 200:
            return r.json()
        time.sleep(5 + 5 * i)
    raise RuntimeError(r.status_code)


def hk(coin):
    j = post({"type": "candleSnapshot", "req": {"coin": coin, "interval": "1d", "startTime": 1672531200000, "endTime": END}})
    if not j:
        return coin, 0
    d = pd.DataFrame({"ts": pd.to_datetime([x["t"] for x in j], unit="ms", utc=True), **{n: [float(x[k]) for x in j] for n, k in
                      (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c"), ("vol", "v"))}})
    d["qv"] = d.vol * d.close
    assert d.ts.max() < CUT
    d.to_parquet(ROOT / "hk" / f"{coin}.parquet")
    return coin, len(d)


def hf(coin, start, end):
    out, t = [], int(start.timestamp() * 1000)
    stop = min(int(end.timestamp() * 1000), END)
    while t < stop:
        j = post({"type": "fundingHistory", "coin": coin, "startTime": t, "endTime": stop})
        out += [(x["time"], float(x["fundingRate"])) for x in j]
        time.sleep((20 + len(j) / 20) * 60 / 1150)       # API budget: 1,200 weight a minute, 20 + 1 per 20 rows a call
        if len(j) < 500:
            break
        t = j[-1]["time"] + 1
    d = pd.DataFrame(out, columns=["ts", "rate"])
    d["ts"] = pd.to_datetime(d.ts, unit="ms", utc=True)
    assert d.empty or d.ts.max() < CUT
    d.drop_duplicates("ts").to_parquet(ROOT / "hf" / f"{coin}.parquet")
    return coin, len(d)


def main():
    step = sys.argv[1]
    for x in ("bk", "bf", "hk", "hf"):
        (ROOT / x).mkdir(parents=True, exist_ok=True)
    if step in ("binance_k", "binance_f"):
        if step == "binance_k":
            n = [p.rstrip("/").split("/")[-1] for p in a.listing("data/futures/um/monthly/klines/", "s3:CommonPrefixes/s3:Prefix")]
            syms = [s for s in n if "_" not in s and s.endswith("USDT") and not exclusion_reason(s)]
            print(len(syms), "review:", [s for s in syms if SUSPECT.search(s[:-4])])
            f, dd = bk, "bk"
        else:
            syms, f, dd = sorted(p.stem for p in (ROOT / "bk").glob("*.parquet")), bf, "bf"
        done = {p.stem for p in (ROOT / dd).glob("*.parquet")}
        with ThreadPoolExecutor(48) as ex:
            res = list(ex.map(f, [s for s in syms if s not in done]))
        print(step, len(res), "rows", sum(r[1] for r in res), "empty", [r[0] for r in res if not r[1]])
    elif step == "binance_fix":
        with ThreadPoolExecutor(32) as ex:
            res = list(ex.map(bfix, sorted(p.stem for p in (ROOT / "bk").glob("*.parquet"))))
        print("filled", sum(r[1] for r in res), "in", sum(r[1] > 0 for r in res))
    elif step == "hl_k":
        names = [x["name"] for x in post({"type": "meta"})["universe"]]
        done = {p.stem for p in (ROOT / "hk").glob("*.parquet")}
        res = []
        for c in names:
            if c not in done:
                res.append(hk(c)); time.sleep(1.5)
        print(step, len(res), "rows", sum(r[1] for r in res), "empty", [r[0] for r in res if not r[1]])
    else:
        need = pd.read_csv(ROOT / "hl_need.csv", parse_dates=["start", "end"])
        done = {p.stem for p in (ROOT / "hf").glob("*.parquet")}
        for r in need.itertuples():
            if r.coin not in done:
                print(*hf(r.coin, r.start, r.end), flush=True)


if __name__ == "__main__":
    main()
