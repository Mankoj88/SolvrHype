"""Amendment 21 data: daily taker-buy share of dollar volume from Binance's monthly kline files. TRAIN only."""
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from backtest import a16_data as a
from backtest import a18_engine as e
from backtest.a19_data import hl_universe


def one(sym):
    rs = [r for k in a.month_keys(f"data/futures/um/monthly/klines/{sym}/1d/") for r in a.rows(k)]
    d = pd.DataFrame({"ts": [a.ts(r[0]) for r in rs], "qv": [float(r[7]) for r in rs], "tb": [float(r[10]) for r in rs]})
    d = d[d.ts < e.CUT].drop_duplicates("ts")
    d["sym"], d["share"] = sym, d.tb / d.qv.where(d.qv > 0)
    return d[["ts", "sym", "share"]]


if __name__ == "__main__":
    B, H = e.Panel(), e.Panel("hk", "hf", start="2023-05-01")
    u = (B.universe() | hl_universe(B, H)).any(0)
    syms = sorted({n.split("#")[0] for n, k in zip(B.names, u) if k})
    print("symbols", len(syms), flush=True)
    with ThreadPoolExecutor(48) as ex:
        d = pd.concat(ex.map(one, syms))
    d.to_parquet(e.ROOT / "taker.parquet")
    print(len(d), d.share.describe().round(3).to_dict())
