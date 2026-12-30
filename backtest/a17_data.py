"""Amendment 17 data: HIP-3 perp candles only (names with a deployer prefix), Yahoo daily bars, live books."""
import json, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent / "data_local" / "a17"
START = int(pd.Timestamp("2025-10-01", tz="UTC").timestamp() * 1000)
H1 = int(pd.Timestamp("2026-06-04", tz="UTC").timestamp() * 1000)
END = int(pd.Timestamp("2026-12-29", tz="UTC").timestamp() * 1000)


def hl(weight, **b):
    if "req" in b:
        assert ":" in b["req"]["coin"]                 # never a crypto perp
    for i in range(8):
        r = requests.post("https://api.hyperliquid.xyz/info", json=b, timeout=40)
        if r.status_code == 200:
            time.sleep(weight / 18)                    # 1,200 weight a minute allowed
            return r.json()
        time.sleep(5 + 5 * i)
    r.raise_for_status()


def candles(coin, iv, a, b, w):
    f = ROOT / iv / (coin.replace(":", "__") + ".parquet")
    if f.exists():
        return pd.read_parquet(f)
    k = hl(w, type="candleSnapshot", req=dict(coin=coin, interval=iv, startTime=a, endTime=b)) or []
    d = pd.DataFrame([{"t": x["t"], "o": float(x["o"]), "c": float(x["c"]), "v": float(x["v"])} for x in k], columns=list("tocv"))
    f.parent.mkdir(parents=True, exist_ok=True); d.to_parquet(f)
    return d


def yahoo(t):
    f = ROOT / "y" / f"{t}.json"
    if not f.exists():
        for i in range(4):
            r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{t}", params=dict(period1=START // 1000, period2=END // 1000, interval="1d", events="split"), headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
            if r.status_code in (200, 404): break
            time.sleep(5)
        f.parent.mkdir(parents=True, exist_ok=True); f.write_text(r.text if r.status_code in (200, 404) else "{}")
    j = json.loads(f.read_text() or "{}"); return ((j.get("chart") or {}).get("result") or [None])[0]


def main():
    coins, meta = [], {}
    for d in hl(20, type="perpDexs"):
        if d:
            for u in hl(20, type="meta", dex=d["name"])["universe"]:
                coins.append(u["name"]); meta[u["name"]] = dict(growth=u.get("growthMode") == "enabled", delisted=bool(u.get("isDelisted")))
    print(len(coins), "HIP-3 perps", flush=True)
    base = {c: c.split(":")[1] for c in coins}
    with ThreadPoolExecutor(6) as ex:
        ys = dict(zip(base, ex.map(yahoo, [b if re.fullmatch(r"[A-Z.]{1,6}", b) else "ZZZZNONE" for b in base.values()])))
    us = [c for c in coins if ys[c] and ys[c]["meta"].get("currency") == "USD" and ys[c]["meta"].get("instrumentType") in ("EQUITY", "ETF")
          and ys[c]["meta"].get("exchangeName") in ("NMS", "NYQ", "NGM", "NCM", "PCX", "ASE", "BTS")]
    print(len(us), "match a US-listed ticker", flush=True)
    keep = []
    for c in us:
        d = candles(c, "1d", START, END, 28)
        if len(d) and ((d.v * d.c).rolling(30, min_periods=15).median() >= 1e6).any():
            keep.append(c)
    print(len(keep), "ever pass the volume floor", flush=True)
    for c in keep:
        candles(c, "4h", START, H1 + 7 * 86400000, 48)
        candles(c, "1h", H1, END, 104)
    (ROOT / "meta.json").write_text(json.dumps({c: meta[c] for c in keep}))
    print("done", flush=True)


def books():
    m = json.loads((ROOT / "meta.json").read_text()); out = []
    for rnd in range(3):
        for c in [c for c in m if not m[c]["delisted"]]:
            L = hl(2, type="l2Book", coin=c)["levels"]
            if not (L[0] and L[1]): continue
            mid = (float(L[0][0]["px"]) + float(L[1][0]["px"])) / 2; cost = []
            for side in L:
                left, val = 500.0, 0.0
                for l in side:
                    q = min(left, float(l["px"]) * float(l["sz"])); val += q * abs(float(l["px"]) / mid - 1); left -= q
                    if left <= 0: break
                cost.append(val / 500 if left <= 0 else float("nan"))
            out.append(dict(coin=c, half_spread=sum(cost) / 2, t=time.time()))
    d = pd.DataFrame(out); d.to_csv(ROOT / "books.csv", index=False); print((d.groupby("coin").half_spread.median() * 1e4).describe())


if __name__ == "__main__":
    books() if sys.argv[1:] == ["books"] else main()
