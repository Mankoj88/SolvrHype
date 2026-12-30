"""Daily Binance futures candles (close, dollar volume, taker-buy volume) from Binance's public archive. No key, no Binance API.

A day's file appears about 9 hours after that day ends. Rows are kept in data/binance_daily.db, so only new days are fetched.
"""
from __future__ import annotations

import io
import sqlite3
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pandas as pd
import requests

BASE = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/futures/um"
DAY = 86_400_000


def symbol(coin: str) -> str:
    """Hyperliquid's kPEPE is Binance's 1000PEPEUSDT."""
    return ("1000" + coin[1:] if coin[0] == "k" and coin[1:].isupper() else coin) + "USDT"


def parse(blob: bytes) -> list[tuple]:
    z = zipfile.ZipFile(io.BytesIO(blob))
    rows = (x.split(",") for x in z.read(z.namelist()[0]).decode().splitlines() if x[:1].isdigit())
    return [(int(r[0]), float(r[4]), float(r[7]), float(r[10])) for r in rows]


def get(key: str):
    """Rows of one archive file, [] if the file does not exist. Raises on any other failure."""
    for i in range(5):
        try:
            r = requests.get(f"{BASE}/{key}", timeout=30)
            if r.status_code == 404:
                return []
            if r.status_code == 200:
                return parse(r.content)
        except requests.RequestException:
            pass
        time.sleep(1 + 2 * i)
    raise RuntimeError(f"Binance archive failed: {key}")


def panel(coins: list[str], today: int, days: int, db) -> dict[str, pd.DataFrame]:
    """close, qv, share: days x coins, NaN where there is no candle. Rows end at the last day with files for most coins."""
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE IF NOT EXISTS k(coin TEXT, t INTEGER, c REAL, qv REAL, tb REAL, PRIMARY KEY(coin, t));"
                      "CREATE TABLE IF NOT EXISTS done(key TEXT PRIMARY KEY);")
    want = list(range(today - days * DAY, today, DAY))
    done = {x for (x,) in con.execute("SELECT key FROM done")}
    have = set(con.execute("SELECT coin, t FROM k WHERE t>=?", (want[0],)))
    iso = lambda t: datetime.fromtimestamp(t / 1000, timezone.utc).strftime("%Y-%m-%d")
    this_month = iso(today)[:7]

    def fetch(jobs):
        """jobs: (coin, key, final). A missing file is remembered only if it can no longer appear."""
        for i in range(0, len(jobs), 400):                            # saved in batches: an interrupted run continues
            with ThreadPoolExecutor(16) as ex:
                for (coin, key, final), rows in zip(jobs[i:i + 400], ex.map(lambda j: get(j[1]), jobs[i:i + 400])):
                    con.executemany("INSERT OR REPLACE INTO k VALUES(?,?,?,?,?)", [(coin, *r) for r in rows])
                    have.update((coin, r[0]) for r in rows)
                    if rows or final:
                        con.execute("INSERT OR IGNORE INTO done VALUES(?)", (key,)); done.add(key)
            con.commit()

    jobs = []
    for c in coins:                                                   # finished months: one file each
        for m in sorted({iso(t)[:7] for t in want if (c, t) not in have} - {this_month}):
            key = f"monthly/klines/{symbol(c)}/1d/{symbol(c)}-1d-{m}.zip"
            if key not in done:
                jobs.append((c, key, False))
    fetch(jobs)
    first = {}
    for c, t in have:
        first[c] = min(t, first.get(c, t))
    jobs = []
    for c in coins:                                                   # the rest day by day
        for t in want:
            key = f"daily/klines/{symbol(c)}/1d/{symbol(c)}-1d-{iso(t)}.zip"
            recent = t >= today - 10 * DAY
            if (c, t) not in have and key not in done and (recent or t > first.get(c, today)):
                jobs.append((c, key, not recent))
    fetch(jobs)
    d = pd.read_sql("SELECT * FROM k WHERE t>=?", con, params=(want[0],))
    con.close()
    d = d[d.coin.isin(coins) & (d.qv > 0) & (d.t < today)]
    d["share"] = d.tb / d.qv
    out = {n: d.pivot(index="t", columns="coin", values=v).reindex(want) for n, v in (("close", "c"), ("qv", "qv"), ("share", "share"))}
    n = out["close"].notna().sum(axis=1)
    last = n.index[n >= 0.8 * n.max()][-1]                            # a day whose files are still arriving is not used
    return {k: v.loc[:last] for k, v in out.items()}
