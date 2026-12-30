"""Amendment 19 data: daily means of Binance's 5-minute positioning metrics, only for coin-days a universe needs. TRAIN only.
Universes: Binance top 50, and Binance top 50 among coins Hyperliquid lists (2024 on); each with 9 days of warm-up."""
import io
import zipfile
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import requests

from backtest import a16_data as a
from backtest import a18_engine as e

COL = ["sum_open_interest_value", "count_toptrader_long_short_ratio", "sum_toptrader_long_short_ratio",
       "count_long_short_ratio", "sum_taker_long_short_vol_ratio"]
hb = lambda n: ("k" + n[4:] if n.startswith("1000") and not n.startswith("1000000") else n)


def hl_listed(B, H):
    """B-shaped mask: the coin has a Hyperliquid contract that day."""
    live, off = {}, len(B.days) - len(H.days)
    for j, n in enumerate(H.names):
        k = n.split("#")[0]
        live[k] = live.get(k, False) | H.alive[:, j]
    m = np.zeros_like(B.alive)
    for j, n in enumerate(B.names):
        k = hb(n.split("#")[0].removesuffix("USDT"))
        if k in live:
            m[off:, j] = live[k]
    return m


def hl_universe(B, H):
    q = B.qv
    B.qv = np.where(hl_listed(B, H), q, np.nan)
    m = B.universe()
    B.qv = q
    return m


def one(x):
    s, d = x
    try:
        r = a.sess().get(f"{a.BUCKET}/data/futures/um/daily/metrics/{s}/{s}-metrics-{d}.zip", timeout=60)
        if r.status_code == 404:
            return None
        r.raise_for_status()
    except requests.RequestException:
        r = a.get(f"{a.BUCKET}/data/futures/um/daily/metrics/{s}/{s}-metrics-{d}.zip")
    z = zipfile.ZipFile(io.BytesIO(r.content))
    t = pd.read_csv(io.BytesIO(z.read(z.namelist()[0])))
    v = t[COL].apply(pd.to_numeric, errors="coerce")
    lg = np.log(v[COL[1:]].where(v[COL[1:]] > 0)).mean()
    return (s, d, len(t), v[COL[0]].mean(), *lg)


def main():
    B, H = e.Panel(), e.Panel("hk", "hf", start="2023-05-01")
    need = B.universe() | (hl_universe(B, H) & (B.days >= pd.Timestamp("2023-12-20", tz="UTC"))[:, None])
    need &= (B.days >= pd.Timestamp("2020-08-20", tz="UTC"))[:, None]
    n = need.copy()
    for k in range(1, 10):
        n[:-k] |= need[k:]
    n &= B.alive
    T, J = np.where(n)
    jobs = sorted({(B.names[j].split("#")[0], f"{B.days[t]:%Y-%m-%d}") for t, j in zip(T, J)})
    assert max(d for _, d in jobs) < "2026-04-01"
    p = e.ROOT / "metrics.parquet"
    old = pd.read_parquet(p) if p.exists() else None
    if old is not None:
        done = set(zip(old.sym, old.day)); jobs = [x for x in jobs if x not in done]
    print("files to read", len(jobs), flush=True)
    for i in range(0, len(jobs), 20000):
        with ThreadPoolExecutor(64) as ex:
            r = [x for x in ex.map(one, jobs[i:i + 20000]) if x]
        new = pd.DataFrame(r, columns=["sym", "day", "rows", "oi", "top_count", "top_sum", "retail", "taker"])
        old = new if old is None else pd.concat([old, new])
        old.to_parquet(p)
        print(i + 20000, len(old), flush=True)


if __name__ == "__main__":
    main()
