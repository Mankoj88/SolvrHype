"""Amendment 12 — data-coverage report (DRAFT stage, before registration). TRAIN ONLY.

Reads nothing dated 2026-04-01 or later: Reservoir aggregates are read with a pyarrow
row filter timestamp < 2026-04-01; the Binance files were fetched with endTime pinned
before the cutoff (backtest/download_binance.py) and are re-checked here. Computes no
strategy, indicator or forward return — only data-quality facts:

  rank   HL perps by median daily notional volume over 2025-08-01..2026-03-31 (Reservoir
         agg/1h volume_quote; days without trades count as 0). No price column is read.
  probe  listing dates for the top-K ranked coins (Binance perp first/last daily candle,
         first HL funding record) and HL candle retention; guarded REST, dates only.
  qa     per Binance symbol: span, missing hours, gaps, zero-volume bars, OHLC integrity,
         extreme 1h moves (count/dates only); funding cadence and gaps; HL-vs-Binance
         tracking over the train overlap (basis, return correlation); evaluation window.

Usage:  python -m backtest.a12_coverage rank
        python -m backtest.a12_coverage probe --top 45
        python -m backtest.a12_coverage qa --coins BTC ETH ... --universe BTC ETH ...
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.dataset as ds

HERE = Path(__file__).resolve().parent
DATA = HERE / "data_local"
A12 = DATA / "a12"
OUT = HERE / "output"
TRAIN0 = pd.Timestamp("2025-08-01", tz="UTC")
CUTOFF = pd.Timestamp("2026-04-01", tz="UTC")
H = pd.Timedelta(hours=1)
SPECIAL = {"kPEPE": "1000PEPEUSDT", "kBONK": "1000BONKUSDT", "kSHIB": "1000SHIBUSDT"}


def sym(coin: str) -> str:
    return SPECIAL.get(coin, f"{coin}USDT")


def read_reservoir(coin: str, cols: list[str], start=TRAIN0) -> pd.DataFrame:
    p = DATA / "agg" / "1h" / f"{coin}.parquet"
    dset = ds.dataset(p, format="parquet")
    f = (ds.field("timestamp") >= start.to_pydatetime()) & \
        (ds.field("timestamp") < CUTOFF.to_pydatetime())
    df = dset.to_table(columns=["timestamp"] + cols, filter=f).to_pandas()
    assert len(df) == 0 or df["timestamp"].max() < CUTOFF
    return df.sort_values("timestamp").reset_index(drop=True)


def cmd_rank(_a) -> None:
    days = pd.date_range(TRAIN0, CUTOFF - pd.Timedelta(days=1), freq="D")
    rows = []
    for p in sorted((DATA / "agg" / "1h").glob("*.parquet")):
        df = read_reservoir(p.stem, ["volume_quote"])
        daily = (df.groupby(df["timestamp"].dt.floor("D"))["volume_quote"].sum()
                 if len(df) else pd.Series(dtype=float))
        full = daily.reindex(days, fill_value=0.0)
        traded = daily[daily > 0]
        rows.append({"coin": p.stem, "days_traded": int((full > 0).sum()),
                     "median_all_days_usd": float(full.median()),
                     "median_traded_days_usd": float(traded.median()) if len(traded) else 0.0,
                     "first_train_day": str(traded.index.min().date()) if len(traded) else ""})
    # rank on full precision; round only for display
    res = pd.DataFrame(rows).sort_values("median_all_days_usd", ascending=False, kind="stable")
    res.insert(0, "rank", range(1, len(res) + 1))
    for c in ("median_all_days", "median_traded_days"):
        res[f"{c}_musd"] = (res.pop(f"{c}_usd") / 1e6).round(2)
    OUT.mkdir(exist_ok=True)
    res.to_csv(OUT / "a12_hl_volume_rank.csv", index=False)
    print(res.head(30).to_string(index=False))


def cmd_probe(a) -> None:
    """Listing dates only (guarded REST): Binance perp first/last daily candle before the
    cutoff and the first HL funding record, for the top-K coins of the volume ranking; plus
    HL candleSnapshot retention for BTC at 1h/4h/1d. Rows at/after the cutoff are dropped
    unseen and counted; no price, volume or rate is printed or stored."""
    import time
    import requests
    cut = int(CUTOFF.timestamp() * 1000)
    end = cut - 1
    s = requests.Session()
    s.headers["User-Agent"] = "backtest-data/0.1"

    def hl(body):
        assert body.get("endTime", body.get("req", {}).get("endTime", 0)) < cut
        r = s.post("https://api.hyperliquid.xyz/info", json=body, timeout=30)
        r.raise_for_status()
        time.sleep(2.6)  # a full fundingHistory page weighs ~45 of the 1200/min budget
        return r.json()

    def bn_first_last(symbol):
        out = []
        for params in ({"startTime": int(pd.Timestamp("2019-01-01", tz="UTC").timestamp() * 1000),
                        "endTime": end}, {"endTime": end}):
            r = s.get("https://fapi.binance.com/fapi/v1/klines",
                      params={"symbol": symbol, "interval": "1d", "limit": 1, **params}, timeout=30)
            time.sleep(0.2)
            if r.status_code == 400:
                return None, None
            r.raise_for_status()
            t = [int(x[0]) for x in r.json() if int(x[0]) < cut]
            out.append(pd.Timestamp(t[0], unit="ms", tz="UTC") if t else None)
        return out[0], out[1]

    lines = []
    P = lambda x="": (print(x, flush=True), lines.append(x))  # noqa: E731
    P("HL candleSnapshot retention, BTC, window [2019-01-01, 2026-03-31 23:59:59.999]")
    for iv in ("1h", "4h", "1d"):
        rows = hl({"type": "candleSnapshot", "req": {"coin": "BTC", "interval": iv,
                   "startTime": int(pd.Timestamp("2019-01-01", tz="UTC").timestamp() * 1000),
                   "endTime": end}})
        ts = [int(x["t"]) for x in rows]
        kept = [t for t in ts if t < cut]
        P(f"  {iv}: rows {len(kept)}, rows at/after cutoff (dropped unseen) {len(ts) - len(kept)}, "
          f"first {pd.Timestamp(min(kept), unit='ms', tz='UTC') if kept else '-'}, "
          f"last {pd.Timestamp(max(kept), unit='ms', tz='UTC') if kept else '-'}")
    rank = pd.read_csv(OUT / "a12_hl_volume_rank.csv").head(a.top)
    recs = []
    for _, r in rank.iterrows():
        c = r["coin"]
        f, l = bn_first_last(sym(c))
        fr = hl({"type": "fundingHistory", "coin": c, "startTime": 0, "endTime": end})
        ft = [int(x["time"]) for x in fr if int(x["time"]) < cut]
        hl0 = pd.Timestamp(min(ft), unit="ms", tz="UTC") if ft else None
        yrs = (CUTOFF - f).days / 365.25 if f is not None else 0.0
        recs.append({"rank": int(r["rank"]), "coin": c, "binance_symbol": sym(c),
                     "median_all_days_musd": r["median_all_days_musd"],
                     "bn_first_1d": f.date() if f is not None else "",
                     "bn_last_1d": l.date() if l is not None else "",
                     "bn_years": round(yrs, 2), "hl_funding_first": hl0.date() if hl0 else ""})
        P(f"  {int(r['rank']):>3} {c:<9} {sym(c):<14} binance {recs[-1]['bn_first_1d']} .. "
          f"{recs[-1]['bn_last_1d']} ({yrs:.2f} y)  HL funding from {recs[-1]['hl_funding_first']}")
    pd.DataFrame(recs).to_csv(OUT / "a12_history_probe.csv", index=False)
    (OUT / "a12_probe.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def qa_klines(s: str) -> dict:
    k = pd.read_parquet(A12 / "binance_1h" / f"{s}.parquet")
    assert (k["timestamp"] < CUTOFF).all()
    ts = k["timestamp"]
    d = ts.diff().dropna()
    gap_h = (d / H).astype(int) - 1
    gaps = gap_h[gap_h > 0]
    big = [(str(ts.iloc[i - 1] + H)[:16], int(g)) for i, g in gaps.items() if g >= 3]
    span_h = int((ts.iloc[-1] - ts.iloc[0]) / H) + 1
    hi_bad = (k["high"] < k[["open", "close"]].max(axis=1)).sum()
    lo_bad = (k["low"] > k[["open", "close"]].min(axis=1)).sum()
    nonpos = (k[["open", "high", "low", "close"]] <= 0).any(axis=1).sum()
    consec = d == H
    r = np.log(k["close"] / k["close"].shift())
    ext = r[consec.reindex(r.index, fill_value=False) & (r.abs() > 0.15)]
    return {"symbol": s, "first": str(ts.iloc[0])[:16], "last": str(ts.iloc[-1])[:16],
            "bars": len(k), "span_h": span_h, "missing_h": span_h - len(k),
            "n_gaps": int(len(gaps)), "longest_gap_h": int(gaps.max()) if len(gaps) else 0,
            "gaps_ge3h": big, "zero_vol": int((k["volume"] == 0).sum()),
            "ohlc_bad": int(hi_bad + lo_bad), "nonpos": int(nonpos),
            "ext_1h_gt15pct": [str(ts.loc[i])[:16] for i in ext.index]}


def qa_funding(s: str) -> dict:
    f = pd.read_parquet(A12 / "binance_funding" / f"{s}.parquet")
    assert (f["timestamp"] < CUTOFF).all()
    t = f["timestamp"].dt.round("h")
    iv = (t.diff().dropna() / H).round().astype(int)
    cadence = iv.value_counts().sort_index().to_dict()
    # Binance's longest scheduled interval is 8h; a longer spacing is a missing settlement
    gaps = int((iv > 8).sum())
    return {"symbol": s, "f_first": str(t.iloc[0])[:16], "f_last": str(t.iloc[-1])[:16],
            "f_rows": len(f), "cadence_h": cadence, "f_gaps": gaps,
            "f_nan": int(f["funding_rate"].isna().sum())}


def hl_vs_binance(coin: str) -> dict:
    hl = read_reservoir(coin, ["close"]).set_index("timestamp")["close"]
    bn = pd.read_parquet(A12 / "binance_1h" / f"{sym(coin)}.parquet",
                         columns=["timestamp", "close"]).set_index("timestamp")["close"]
    bn = bn[bn.index >= TRAIN0]
    j = pd.concat({"hl": hl, "bn": bn}, axis=1, join="inner").dropna()
    basis = (np.log(j["hl"] / j["bn"]) * 1e4).abs()
    r1 = np.log(j).diff().dropna()
    dc = j.groupby(j.index.floor("D")).last()
    rd = np.log(dc).diff().dropna()
    return {"coin": coin, "overlap_h": len(j),
            "median_abs_basis_bps": round(float(basis.median()), 2),
            "p99_abs_basis_bps": round(float(basis.quantile(0.99)), 1),
            "corr_1h": round(float(r1["hl"].corr(r1["bn"])), 4),
            "corr_1d": round(float(rd["hl"].corr(rd["bn"])), 5),
            "mean_abs_1d_diff_bps": round(float((rd["hl"] - rd["bn"]).abs().mean() * 1e4), 2)}


def eval_window(firsts: dict[str, pd.Timestamp]) -> tuple[pd.Timestamp, str]:
    latest_coin = max(firsts, key=firsts.get)
    ready = firsts[latest_coin] + pd.Timedelta(days=200) + pd.DateOffset(months=6)
    e0 = (ready + pd.offsets.MonthBegin(1)).normalize() if ready.day != 1 or ready != ready.normalize() \
        else ready.normalize()
    return e0, latest_coin


def cmd_qa(a) -> None:
    lines = []
    P = lambda s="": (print(s), lines.append(s))  # noqa: E731
    P("AMENDMENT 12 — DATA COVERAGE / QA (train only; nothing at or after 2026-04-01 read)")
    P(f"generated {pd.Timestamp.now(tz='UTC').isoformat(timespec='seconds')}")
    P()
    kq = [qa_klines(sym(c)) for c in a.coins]
    P("Binance USDT-M perpetual 1h klines (REST, endTime pinned < 2026-04-01)")
    for q in kq:
        P(f"  {q['symbol']:<9} {q['first']} .. {q['last']}  bars={q['bars']:>6}  "
          f"missing_h={q['missing_h']:>3} in {q['n_gaps']} gaps (longest {q['longest_gap_h']}h)  "
          f"zero_vol={q['zero_vol']}  ohlc_bad={q['ohlc_bad']}  nonpos={q['nonpos']}  "
          f"|1h move|>15%: {len(q['ext_1h_gt15pct'])}")
        if q["gaps_ge3h"]:
            P(f"            gaps >= 3h (start UTC, hours): {q['gaps_ge3h']}")
        if q["ext_1h_gt15pct"]:
            P(f"            >15% 1h moves at: {q['ext_1h_gt15pct']}")
    P()
    P("Binance funding history (REST, endTime pinned)")
    for c in a.coins:
        f = qa_funding(sym(c))
        P(f"  {f['symbol']:<9} {f['f_first']} .. {f['f_last']}  rows={f['f_rows']:>5}  "
          f"interval counts (h: n)={f['cadence_h']}  intervals>8h={f['f_gaps']}  nan={f['f_nan']}")
    P()
    P("HL (Reservoir agg/1h) vs Binance perp, train overlap 2025-08-01..2026-03-31")
    for c in a.coins:
        if (DATA / "agg" / "1h" / f"{c}.parquet").exists():
            x = hl_vs_binance(c)
            P(f"  {c:<5} overlap_h={x['overlap_h']}  |basis| median {x['median_abs_basis_bps']} bps, "
              f"p99 {x['p99_abs_basis_bps']} bps  corr 1h {x['corr_1h']}  corr 1d {x['corr_1d']}  "
              f"mean |1d ret diff| {x['mean_abs_1d_diff_bps']} bps")
    P()
    uni = a.universe or a.coins
    firsts = {c: pd.Timestamp(next(q["first"] for q in kq if q["symbol"] == sym(c)), tz="UTC")
              for c in uni}
    e0, lc = eval_window(firsts)
    days = (CUTOFF - e0).days
    mid = e0 + pd.Timedelta(days=days // 2)
    P(f"Evaluation window for universe {uni}:")
    P(f"  latest first bar: {lc} {firsts[lc]}; + 200 days (daily EMA200 seed) + 6 months "
      f"(adaptive look-back) -> next month start")
    P(f"  E = [{e0.date()}, {CUTOFF.date()})  = {days} days = {days / 365.25:.2f} years;  "
      f"halves [{e0.date()}, {mid.date()}) / [{mid.date()}, {CUTOFF.date()})")
    OUT.mkdir(exist_ok=True)
    (OUT / "a12_coverage.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("rank")
    pr = sub.add_parser("probe")
    pr.add_argument("--top", type=int, default=45)
    q = sub.add_parser("qa")
    q.add_argument("--coins", nargs="+", required=True)
    q.add_argument("--universe", nargs="*", default=None)
    a = ap.parse_args(argv)
    {"rank": cmd_rank, "probe": cmd_probe, "qa": cmd_qa}[a.cmd](a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
