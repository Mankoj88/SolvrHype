"""Independent recomputation of amendment 17's DISCOVERY numbers from 17c-17e, without the study module.
Argument `keep_split`: also keeps SNDK, which the instrument check drops (Yahoo closes don't match)."""
import json, sys, datetime as dt
from zoneinfo import ZoneInfo
from pathlib import Path
import numpy as np, pandas as pd
R = Path(__file__).resolve().parent / "data_local" / "a17"; NY = ZoneInfo("America/New_York"); U = dt.timezone.utc
meta = json.loads((R / "meta.json").read_text()); bk = pd.read_csv(R / "books.csv").groupby("coin").half_spread.median()
S = lambda d, h, z: int(dt.datetime(d.year, d.month, d.day, h, tzinfo=z).timestamp() * 1000)
def yh(t):
    j = json.loads((R / "y" / f"{t}.json").read_text())["chart"]["result"][0]
    return {dt.datetime.fromtimestamp(a, NY).date(): c for a, c in zip(j["timestamp"], j["indicators"]["quote"][0]["close"]) if c}
cal = set(yh("NVDA")); out = []
for c, i in meta.items():
    if c.startswith("hyna"): continue
    o = {k: pd.read_parquet(R / k / f"{c.replace(':', '__')}.parquet") for k in ("1d", "4h", "1h")}
    bars = {k: {int(r.t): (r.o, r.c) for r in v.itertuples()} for k, v in o.items()}
    dv = [(int(r.t), r.v * r.c) for r in o["1d"].itertuples()]; st = yh(c.split(":")[1]); tmp = []
    f = dt.date(2025, 10, 3)
    while f < dt.date(2026, 12, 27):
        s, m = f + dt.timedelta(2), f + dt.timedelta(3); new = f >= dt.date(2026, 6, 5)
        if f in cal and m in cal:
            B, step, a, e, x = (bars["1h"], 1, S(f, 16, NY), S(s, 20, NY), S(m, 10, NY)) if new else (bars["4h"], 4, S(f, 20, U), S(m, 0, U), S(m, 16, U))
            v = [q for t, q in dv if t < S(f, 0, U)][-30:]
            if all(z in B for z in (a, e - step * 3600000, e, x)) and len(v) >= 15 and np.median(v) >= 1e6:
                mis = abs(np.log(B[a][0] / st[f])) if f in st else 9
                tmp.append((c, f, mis, np.log(B[e - step * 3600000][1] / B[a][0]), B[x][0] / B[e][0] - 1, .00009 if i["growth"] else .0009, bk.get(c, bk.median())))
        f += dt.timedelta(7)
    split_ok = "keep_split" in sys.argv and c.endswith(":SNDK")
    if tmp and (split_ok or np.median([t[2] for t in tmp]) < .03): out += [t for t in tmp if split_ok or t[2] < .05]
w = sorted({t[1] for t in out}); disc = set(w[:int(.6 * len(w))]); D = [t for t in out if t[1] in disc]
m = np.array([t[3] for t in D]); y = np.log1p([t[4] for t in D]); b = np.polyfit(m, y, 1)[0]
wk = {}
for t in D:
    if abs(t[3]) >= .01: wk.setdefault(t[1], []).append(np.sign(b * t[3]) * t[4] - 2 * t[5] - 2 * t[6])
r = np.array([np.mean(v) for v in wk.values()]); se = r.std(ddof=1) / len(r) ** .5
print(f"rows {len(D)} b {b:+.4f} trades {sum(map(len, wk.values()))} weekends {len(r)} net {r.mean()*1e4:+.2f} bp, normal 95% lower {(r.mean()-1.645*se)*1e4:+.1f}, t {r.mean()/se:+.2f}, worst/best weekend {r.min()*1e4:+.0f}/{r.max()*1e4:+.0f}")
