"""Amendment 14 engine (docs/backtest_preregistration.md, 14b–14k).

Per symbol (memory-light): A12 1h klines -> indicator conditions on 1h and 4h (UTC lattice),
BTC context; A14 5m klines -> barrier outcome of a long entry at every member coin-bar inside
E. Then every combination is a mask over coin-bars, the one-position-per-coin rule is applied,
and statistics are computed against the coin-month matched baseline.

TRAIN only: every input is asserted < 2026-04-01. Standalone backtest tooling.
"""
from __future__ import annotations

import itertools
import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd

from backtest import a12_engine as E12
from backtest import a14_data as D

A12 = D.A12
RESULTS = Path(__file__).resolve().parent / "output" / "a14"
CUT = pd.Timestamp("2026-04-01", tz="UTC")
CUT_MS = D.to_ms(CUT)
E0 = pd.Timestamp("2020-09-01", tz="UTC")
S1 = (E0, pd.Timestamp("2024-07-01", tz="UTC"))
S1_HALF = pd.Timestamp("2022-08-01", tz="UTC")
S2 = (pd.Timestamp("2024-07-01", tz="UTC"), CUT)
HOUR_MS, M5 = 3_600_000, 300_000
HOLD_MS = 7 * 24 * HOUR_MS
GAP_MS = 24 * HOUR_MS
SL, TP = 0.98, 1.03
FEE = 0.00045
MAJ = {"BTCUSDT", "ETHUSDT"}
WEEK_MS = 7 * 24 * HOUR_MS
MONDAY_OFFSET = 4 * 24 * HOUR_MS          # 1970-01-05 was a Monday
EXIT_TP, EXIT_SL, EXIT_TIME, EXIT_DATA, EXIT_CUT = 1, 2, 3, 4, 5
PHI = NormalDist()


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def side_cost(sym: str, mult: float = 1.0) -> float:
    return mult * (FEE + (0.0002 if sym in MAJ else 0.0004))


# =============================================================== indicators (per symbol)

def _col(x):
    return np.asarray(x, float)[:, None]


def _sma(x, n):
    return pd.Series(x).rolling(n, min_periods=n).mean().to_numpy()


def _pstd(x, n):
    return pd.Series(x).rolling(n, min_periods=n).std(ddof=0).to_numpy()


def _pct_rank(x, n=2160):
    """Percentile (0-100) of the current value among the last n values, current included."""
    return pd.Series(x).rolling(n, min_periods=n).rank(pct=True).to_numpy() * 100.0


def _within(ev: np.ndarray, w: int) -> np.ndarray:
    """True iff the event happened on this bar or one of the previous w-1 bars."""
    return pd.Series(ev.astype(float)).rolling(w, min_periods=1).max().to_numpy() > 0


def _slope(y, n=20):
    k = np.arange(n) - (n - 1) / 2.0
    out = np.full(len(y), np.nan)
    if len(y) >= n:
        out[n - 1:] = np.convolve(y, k[::-1], mode="valid") / (k ** 2).sum()
    return out


def _cmp(x, op, v):
    with np.errstate(invalid="ignore"):
        r = {">": x > v, "<": x < v, ">=": x >= v, "<=": x <= v}[op]
    return r & ~np.isnan(x)


def _band(x, lo, hi, hi_inclusive=False):
    with np.errstate(invalid="ignore"):
        r = (x >= lo) & ((x <= hi) if hi_inclusive else (x < hi))
    return r & ~np.isnan(x)


TREND_BASES = ["ema20>50", "ema20<50", "c>ema200", "c<ema200", "adx>25", "adx<20", "st_up", "st_dn",
               "don_top", "don_bot", "adx>20", "adx>30", "adx<15", "adx<25", "don_top34",
               "don_top35", "don_bot14", "don_bot25"]


def trend_conditions(o, h, l, c, tag: str) -> dict[str, np.ndarray]:
    H, L, C = _col(h), _col(l), _col(c)
    e20, e50, e200 = (E12.ema(C, n)[:, 0] for n in (20, 50, 200))
    adx = E12.adx(H, L, C, 14)[:, 0]
    atr10 = E12.wilder(E12.true_range(H, L, C, first_is_hl=True), 10)
    st = E12.supertrend(H, L, C, atr10, 3.0, ~np.isnan(atr10))[:, 0]
    hh = pd.Series(h).rolling(20, min_periods=20).max().to_numpy()
    ll = pd.Series(l).rolling(20, min_periods=20).min().to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        pos = np.where(hh > ll, (c - ll) / (hh - ll), np.nan)
    ok = ~np.isnan(e50)
    out = {
        f"ema20>50@{tag}": ok & (e20 > e50), f"ema20<50@{tag}": ok & (e20 < e50),
        f"c>ema200@{tag}": _cmp(c - e200, ">", 0), f"c<ema200@{tag}": _cmp(c - e200, "<", 0),
        f"adx>25@{tag}": _cmp(adx, ">", 25), f"adx<20@{tag}": _cmp(adx, "<", 20),
        f"st_up@{tag}": st == 1, f"st_dn@{tag}": st == -1,
        f"don_top@{tag}": _cmp(pos, ">=", 2 / 3), f"don_bot@{tag}": _cmp(pos, "<=", 1 / 3),
        # neighbours (veto only)
        f"adx>20@{tag}": _cmp(adx, ">", 20), f"adx>30@{tag}": _cmp(adx, ">", 30),
        f"adx<15@{tag}": _cmp(adx, "<", 15), f"adx<25@{tag}": _cmp(adx, "<", 25),
        f"don_top34@{tag}": _cmp(pos, ">=", 3 / 4), f"don_top35@{tag}": _cmp(pos, ">=", 3 / 5),
        f"don_bot14@{tag}": _cmp(pos, "<=", 1 / 4), f"don_bot25@{tag}": _cmp(pos, "<=", 2 / 5),
    }
    return out


def hour_conditions(o, h, l, c, v) -> dict[str, np.ndarray]:
    H, L, C = _col(h), _col(l), _col(c)
    out: dict[str, np.ndarray] = {}
    rsi = E12.rsi(C, 14)[:, 0]
    out["rsi<30"] = _cmp(rsi, "<", 30)
    out["rsi30_50"] = _band(rsi, 30, 50)
    out["rsi50_70"] = _band(rsi, 50, 70, hi_inclusive=True)
    out["rsi>70"] = _cmp(rsi, ">", 70)
    out.update({"rsi<25": _cmp(rsi, "<", 25), "rsi<35": _cmp(rsi, "<", 35),
                "rsi25_50": _band(rsi, 25, 50), "rsi35_50": _band(rsi, 35, 50),
                "rsi30_45": _band(rsi, 30, 45), "rsi30_55": _band(rsi, 30, 55),
                "rsi45_70": _band(rsi, 45, 70, True), "rsi55_70": _band(rsi, 55, 70, True),
                "rsi50_65": _band(rsi, 50, 65, True), "rsi50_75": _band(rsi, 50, 75, True),
                "rsi>65": _cmp(rsi, ">", 65), "rsi>75": _cmp(rsi, ">", 75)})
    m = E12.ema(C, 12)[:, 0] - E12.ema(C, 26)[:, 0]
    sig = np.full_like(m, np.nan)
    vm = ~np.isnan(m)
    if vm.sum() >= 9:
        sig[vm] = E12.ema(m[vm][:, None], 9)[:, 0]
    hist = m - sig
    pm, ps = np.r_[np.nan, m[:-1]], np.r_[np.nan, sig[:-1]]
    with np.errstate(invalid="ignore"):
        cross = (m > sig) & (pm <= ps) & ~np.isnan(pm) & ~np.isnan(ps) & ~np.isnan(sig)
    out["macdh>0"], out["macdh<0"] = _cmp(hist, ">", 0), _cmp(hist, "<", 0)
    for w in (3, 2, 4):
        out[f"macd_x{w}"] = _within(cross, w)
    roc = c / np.r_[np.full(12, np.nan), c[:-12]] - 1.0 if len(c) > 12 else np.full(len(c), np.nan)
    out["roc>0"], out["roc<0"] = _cmp(roc, ">", 0), _cmp(roc, "<", 0)
    hh = pd.Series(h).rolling(14, min_periods=14).max().to_numpy()
    ll = pd.Series(l).rolling(14, min_periods=14).min().to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        raw = np.where(hh > ll, 100.0 * (c - ll) / (hh - ll), np.nan)
    k = _sma(raw, 3)
    d = _sma(k, 3)
    for t_ in (20, 15, 25):
        out[f"k<{t_}"] = _cmp(k, "<", t_)
    for t_ in (80, 75, 85):
        out[f"k>{t_}"] = _cmp(k, ">", t_)
    pk, pd_ = np.r_[np.nan, k[:-1]], np.r_[np.nan, d[:-1]]
    for t_ in (20, 15, 25):
        with np.errstate(invalid="ignore"):
            kx = (k > d) & (pk <= pd_) & (k < t_) & ~np.isnan(pk) & ~np.isnan(pd_) & ~np.isnan(d)
        for w in (3, 2, 4):
            if t_ == 20 or w == 3:
                out[f"kx{t_}_{w}"] = _within(kx, w)
    atrp = _pct_rank(E12.wilder(E12.true_range(H, L, C, first_is_hl=False), 14)[:, 0] / c)
    out["atr<33"], out["atr33_67"], out["atr>67"] = (
        _cmp(atrp, "<", 33), _band(atrp, 33, 67, True), _cmp(atrp, ">", 67))
    out.update({"atr<23": _cmp(atrp, "<", 23), "atr<43": _cmp(atrp, "<", 43),
                "atr23_67": _band(atrp, 23, 67, True), "atr43_67": _band(atrp, 43, 67, True),
                "atr33_57": _band(atrp, 33, 57, True), "atr33_77": _band(atrp, 33, 77, True),
                "atr>57": _cmp(atrp, ">", 57), "atr>77": _cmp(atrp, ">", 77)})
    mid, sd = _sma(c, 20), _pstd(c, 20)
    with np.errstate(invalid="ignore", divide="ignore"):
        pb = np.where(sd > 0, (c - (mid - 2 * sd)) / (4 * sd), np.nan)
        width = np.where(mid > 0, 4 * sd / mid, np.nan)
    out["pb<0"], out["pb0_05"], out["pb05_1"], out["pb>1"] = (
        _cmp(pb, "<", 0), _band(pb, 0, 0.5), _band(pb, 0.5, 1, True), _cmp(pb, ">", 1))
    out.update({"pb<-0.1": _cmp(pb, "<", -0.1), "pb<0.1": _cmp(pb, "<", 0.1),
                "pb-0.1_05": _band(pb, -0.1, 0.5), "pb0.1_05": _band(pb, 0.1, 0.5),
                "pb0_04": _band(pb, 0, 0.4), "pb0_06": _band(pb, 0, 0.6),
                "pb04_1": _band(pb, 0.4, 1, True), "pb06_1": _band(pb, 0.6, 1, True),
                "pb05_09": _band(pb, 0.5, 0.9, True), "pb05_11": _band(pb, 0.5, 1.1, True),
                "pb>0.9": _cmp(pb, ">", 0.9), "pb>1.1": _cmp(pb, ">", 1.1)})
    wp = _pct_rank(width)
    out["bw<=20"], out["bw>=80"] = _cmp(wp, "<=", 20), _cmp(wp, ">=", 80)
    out.update({"bw<=10": _cmp(wp, "<=", 10), "bw<=30": _cmp(wp, "<=", 30),
                "bw>=70": _cmp(wp, ">=", 70), "bw>=90": _cmp(wp, ">=", 90)})
    mv, sv = _sma(v, 20), _pstd(v, 20)
    with np.errstate(invalid="ignore", divide="ignore"):
        z = np.where(sv > 0, (v - mv) / sv, np.nan)
    for t_ in (1.5, 1.0, 2.0):
        out[f"vz>{t_}"] = _cmp(z, ">", t_)
    for t_ in (-0.5, -0.25, -1.0):
        out[f"vz<{t_}"] = _cmp(z, "<", t_)
    obv = np.cumsum(np.sign(np.r_[0.0, np.diff(c)]) * v)
    s = _slope(obv, 20)
    out["obv_up"], out["obv_dn"] = _cmp(s, ">", 0), _cmp(s, "<", 0)
    return out


FAMILIES: dict[str, list[str]] = {
    "trend": [f"{b}@{tf}" for tf in ("1h", "4h") for b in
              ("ema20>50", "ema20<50", "c>ema200", "c<ema200", "adx>25", "adx<20",
               "st_up", "st_dn", "don_top", "don_bot")],
    "momentum": ["rsi<30", "rsi30_50", "rsi50_70", "rsi>70", "macdh>0", "macdh<0", "macd_x3",
                 "roc>0", "roc<0", "k<20", "k>80", "kx20_3"],
    "volatility": ["atr<33", "atr33_67", "atr>67", "pb<0", "pb0_05", "pb05_1", "pb>1",
                   "bw<=20", "bw>=80"],
    "volume": ["vz>1.5", "vz<-0.5", "obv_up", "obv_dn"],
    "btc": ["btc>ema200@4h", "btc<ema200@4h", "btc24h>=3", "btc24h<=-3"],
}


def _nb_trend(b):
    base, tf = b.split("@")
    m = {"adx>25": ["adx>20", "adx>30"], "adx<20": ["adx<15", "adx<25"],
         "don_top": ["don_top34", "don_top35"], "don_bot": ["don_bot14", "don_bot25"]}
    return [f"{x}@{tf}" for x in m.get(base, [])]


NEIGHBOURS: dict[str, list[str]] = {
    **{b: _nb_trend(b) for b in FAMILIES["trend"]},
    "rsi<30": ["rsi<25", "rsi<35"], "rsi30_50": ["rsi25_50", "rsi35_50", "rsi30_45", "rsi30_55"],
    "rsi50_70": ["rsi45_70", "rsi55_70", "rsi50_65", "rsi50_75"], "rsi>70": ["rsi>65", "rsi>75"],
    "macd_x3": ["macd_x2", "macd_x4"], "k<20": ["k<15", "k<25"], "k>80": ["k>75", "k>85"],
    "kx20_3": ["kx20_2", "kx20_4", "kx15_3", "kx25_3"],
    "atr<33": ["atr<23", "atr<43"], "atr33_67": ["atr23_67", "atr43_67", "atr33_57", "atr33_77"],
    "atr>67": ["atr>57", "atr>77"],
    "pb<0": ["pb<-0.1", "pb<0.1"], "pb0_05": ["pb-0.1_05", "pb0.1_05", "pb0_04", "pb0_06"],
    "pb05_1": ["pb04_1", "pb06_1", "pb05_09", "pb05_11"], "pb>1": ["pb>0.9", "pb>1.1"],
    "bw<=20": ["bw<=10", "bw<=30"], "bw>=80": ["bw>=70", "bw>=90"],
    "vz>1.5": ["vz>1.0", "vz>2.0"], "vz<-0.5": ["vz<-0.25", "vz<-1.0"],
    "btc24h>=3": ["btc24h>=2", "btc24h>=4"], "btc24h<=-3": ["btc24h<=-2", "btc24h<=-4"],
}


def combinations():
    """All registered combinations in a fixed order: k = 2..5, family subsets in FAMILIES order,
    conditions in list order. Yields tuples of condition names."""
    fams = list(FAMILIES)
    for k in range(2, 6):
        for sub in itertools.combinations(fams, k):
            for combo in itertools.product(*(FAMILIES[f] for f in sub)):
                yield combo


def n_combinations() -> int:
    sizes = [len(v) for v in FAMILIES.values()]
    return sum(math.prod(c) for k in range(2, 6) for c in itertools.combinations(sizes, k))


# =============================================================== bars and conditions

def load_1h_full(sym: str, end: pd.Timestamp = CUT) -> pd.DataFrame:
    k = pd.read_parquet(A12 / "binance_1h" / f"{sym}.parquet",
                        columns=["timestamp", "open", "high", "low", "close", "volume"])
    assert (k["timestamp"] < CUT).all(), sym
    k = k[k["timestamp"] < end].sort_values("timestamp").reset_index(drop=True)
    return k


def to_4h(k: pd.DataFrame) -> pd.DataFrame:
    """UTC-lattice 4h bars, complete only (all four 1h bars present)."""
    g = k.set_index("timestamp").resample("4h", label="left", closed="left")
    b = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                      "close": g["close"].last(), "n": g["open"].count()})
    return b[b["n"] == 4].drop(columns="n").reset_index()


def map_4h(times_1h: pd.Series, t4: pd.Series, vals: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Value of the last 4h bar CLOSED at or before each 1h bar's close."""
    close1 = (times_1h + pd.Timedelta(hours=1)).to_numpy()
    close4 = (t4 + pd.Timedelta(hours=4)).to_numpy()
    idx = np.searchsorted(close4, close1, side="right") - 1
    ok = idx >= 0
    return {k: np.where(ok, v[np.maximum(idx, 0)], False) for k, v in vals.items()}


def btc_context(end: pd.Timestamp = CUT) -> pd.DataFrame:
    """Per BTC 1h bar (by open time): the four BTC-context states (+ neighbours) at its close."""
    k = load_1h_full("BTCUSDT", end)
    b4 = to_4h(k)
    e = E12.ema(_col(b4["close"]), 200)[:, 0]
    st4 = {"btc>ema200@4h": _cmp(b4["close"].to_numpy() - e, ">", 0),
           "btc<ema200@4h": _cmp(b4["close"].to_numpy() - e, "<", 0)}
    out = map_4h(k["timestamp"], b4["timestamp"], st4)
    c = k["close"].to_numpy()
    r = np.full(len(c), np.nan)
    r[24:] = c[24:] / c[:-24] - 1.0
    for t_ in (3, 2, 4):
        out[f"btc24h>={t_}"] = _cmp(r, ">=", t_ / 100)
        out[f"btc24h<=-{t_}"] = _cmp(r, "<=", -t_ / 100)
    df = pd.DataFrame(out)
    df.insert(0, "timestamp", k["timestamp"])
    return df


def symbol_conditions(sym: str, btc: pd.DataFrame, end: pd.Timestamp = CUT,
                      k: pd.DataFrame | None = None) -> pd.DataFrame:
    """All conditions (base + neighbours) per 1h bar of `sym`, by bar open time."""
    if k is None:
        k = load_1h_full(sym, end)
    o, h, l, c, v = (k[x].to_numpy(float) for x in ("open", "high", "low", "close", "volume"))
    out = trend_conditions(o, h, l, c, "1h")
    out.update(hour_conditions(o, h, l, c, v))
    b4 = to_4h(k)
    if len(b4):
        t4 = trend_conditions(*(b4[x].to_numpy(float) for x in ("open", "high", "low", "close")), "4h")
        out.update(map_4h(k["timestamp"], b4["timestamp"], t4))
    else:
        out.update({f"{b}@4h": np.zeros(len(k), bool) for b in TREND_BASES})
    df = pd.DataFrame(out)
    df.insert(0, "timestamp", k["timestamp"])
    m = df.merge(btc, on="timestamp", how="left")
    for col in btc.columns[1:]:
        m[col] = m[col].fillna(False).astype(bool)
    return m


# =============================================================== membership and rows

def member_months(uni: pd.DataFrame) -> dict[str, set]:
    out: dict[str, set] = {}
    for s, g in uni.groupby("symbol"):
        out[s] = {pd.Timestamp(m, tz="UTC") for m in g["month"]}
    return out


def rank_by_month(uni: pd.DataFrame) -> dict[tuple, int]:
    return {(s, pd.Timestamp(m, tz="UTC")): int(r) for s, m, r in
            zip(uni["symbol"], uni["month"], uni["rank"])}


# =============================================================== funding

def funding_rate_hours(sym: str, t0_ms: int, t1_ms: int) -> tuple[np.ndarray, int]:
    """Hourly settlement rates on [t0, t1) per A12 12b (HL where an HL record exists; inside the
    HL record range a missing hour is 0 and counted; outside it, Binance). Returns (rate, misses)."""
    b, hl = E12.load_funding([sym])[sym]
    T = int((t1_ms - t0_ms) // HOUR_MS)
    rate = np.zeros(T)
    if len(b):
        bh = ((D.to_ms_series(b["timestamp"].dt.round("h")) - t0_ms) // HOUR_MS)
        ok = (bh >= 0) & (bh < T)
        rate[bh[ok]] = b["funding_rate"].to_numpy()[ok]
    miss = 0
    if hl is not None and len(hl):
        hh = (D.to_ms_series(hl["timestamp"]) - t0_ms) // HOUR_MS
        a, z = int(hh.min()), int(hh.max())
        lo, hi = max(a, 0), min(z + 1, T)
        if lo < hi:
            rate[lo:hi] = 0.0
            okh = (hh >= 0) & (hh < T)
            rate[hh[okh]] = hl["funding_rate"].to_numpy()[okh]
            present = np.zeros(T, bool)
            present[hh[okh]] = True
            miss = int((~present[lo:hi]).sum())
    return rate, miss


# =============================================================== barrier outcomes

@dataclass
class Outcomes:
    entry_px: np.ndarray
    exit_px: np.ndarray
    exit_ms: np.ndarray
    kind: np.ndarray
    price: np.ndarray      # exit/entry - 1
    cost: np.ndarray       # base costs (fraction of entry notional)
    fund: np.ndarray       # funding P&L (fraction; negative = paid)
    ok: np.ndarray         # an entry bar existed


def barrier_one(t5, o5, h5, l5, c5, i0: int, tau: int):
    """One long entry at 5m index i0 (open time tau). Returns (exit_px, exit_ms, kind)."""
    n = len(t5)
    entry = o5[i0]
    slp, tpp = entry * SL, entry * TP
    tend = tau + HOLD_MS
    iend = int(np.searchsorted(t5, tend, side="left"))
    start = i0
    chunk = 288
    while start < iend:
        stop = min(iend, start + chunk)
        tt = t5[start - 1 if start > i0 else start: stop]
        # data stop: a gap of >= 24h between consecutive bars inside the path
        gaps = np.flatnonzero(np.diff(tt) >= GAP_MS)
        lo, hi = l5[start:stop], h5[start:stop]
        hit = (lo <= slp) | (hi >= tpp)
        j = int(np.argmax(hit)) if hit.any() else -1
        if len(gaps):
            gpos = (gaps[0] + (start - 1 if start > i0 else start)) + 1   # index of first bar after gap
            if j < 0 or start + j >= gpos:
                k = gpos - 1
                return c5[k], int(t5[k]) + M5, EXIT_DATA
        if j >= 0:
            jj = start + j
            op = o5[jj]
            if lo[j] <= slp:
                px = op if (jj > i0 and op <= slp) else slp
                return px, int(t5[jj]) + M5, EXIT_SL
            px = op if (jj > i0 and op >= tpp) else tpp
            return px, int(t5[jj]) + M5, EXIT_TP
        start = stop
        chunk *= 4
    if iend < n:
        if t5[iend] - (t5[iend - 1] if iend > 0 else tau) >= GAP_MS:
            k = iend - 1
            return c5[k], int(t5[k]) + M5, EXIT_DATA
        return o5[iend], int(t5[iend]), EXIT_TIME
    k = n - 1
    kind = EXIT_CUT if int(t5[k]) + M5 >= CUT_MS else EXIT_DATA
    return c5[k], int(t5[k]) + M5, kind


def outcomes_for(sym: str, entry_ms: np.ndarray, five: pd.DataFrame, rate: np.ndarray,
                 rate_t0: int) -> Outcomes:
    t5 = D.to_ms_series(five["timestamp"])
    o5, h5, l5, c5 = (five[x].to_numpy(float) for x in ("open", "high", "low", "close"))
    n = len(entry_ms)
    ep, xp, xm, kd = (np.full(n, np.nan), np.full(n, np.nan), np.zeros(n, np.int64),
                      np.zeros(n, np.int8))
    ok = np.zeros(n, bool)
    idx = np.searchsorted(t5, entry_ms)
    csum = np.r_[0.0, np.cumsum(rate)]
    fund = np.zeros(n)
    for r in range(n):
        i0 = idx[r]
        if i0 >= len(t5) or t5[i0] != entry_ms[r]:
            continue
        ok[r] = True
        ep[r] = o5[i0]
        xp[r], xm[r], kd[r] = barrier_one(t5, o5, h5, l5, c5, int(i0), int(entry_ms[r]))
        # settlements s with tau < s <= exit: hours (tau/H, floor(exit/H)]
        a = (entry_ms[r] - rate_t0) // HOUR_MS
        b = (xm[r] - rate_t0) // HOUR_MS
        a, b = int(np.clip(a, 0, len(rate))), int(np.clip(b, 0, len(rate) - 1))
        fund[r] = -(csum[b + 1] - csum[a + 1]) if b >= a + 1 else 0.0
    price = xp / ep - 1.0
    cost = side_cost(sym) * (1.0 + xp / ep)
    return Outcomes(ep, xp, xm, kd, price, cost, np.where(ok, fund, 0.0), ok)


# =============================================================== world

@dataclass
class World:
    sym: np.ndarray            # symbol index per row
    syms: list[str]
    entry_ms: np.ndarray
    exit_ms: np.ndarray
    kind: np.ndarray
    price: np.ndarray
    cost: np.ndarray
    fund: np.ndarray
    ok: np.ndarray
    cm: np.ndarray             # coin-month id
    week: np.ndarray
    vrank: np.ndarray          # monthly volume rank of the coin
    conds: dict[str, np.ndarray] = field(default_factory=dict)
    jump: np.ndarray | None = None
    meta: dict = field(default_factory=dict)

    @property
    def net(self):
        return self.price - self.cost + self.fund


def build_world(syms: list[str] | None = None, end: pd.Timestamp = CUT, path_override=None,
                bars_override=None, progress=True) -> World:
    """Rows = every member coin-bar with entry time in [E0, end). path_override(sym) -> 5m frame
    and bars_override(sym) -> 1h frame substitute data (null world, causality gate)."""
    uni = pd.read_csv(A12 / "universe.csv")
    mm = member_months(uni)
    vr = rank_by_month(uni)
    syms = sorted(syms or [s for s in mm if any(m >= E0 for m in mm[s])])   # member inside E (14s)
    if bars_override is not None:
        kb = bars_override("BTCUSDT")
        btc = btc_from_bars(kb)
    else:
        btc = btc_context(end)
    parts, t0 = [], time.time()
    rate_t0 = D.to_ms(pd.Timestamp("2019-01-01", tz="UTC"))
    names = None
    for si, s in enumerate(syms):
        k = bars_override(s) if bars_override is not None else load_1h_full(s, end)
        cond = symbol_conditions(s, btc, end, k=k)
        et = cond["timestamp"] + pd.Timedelta(hours=1)          # entry = next 1h open
        month = et.dt.tz_convert("UTC").dt.to_period("M").dt.to_timestamp().dt.tz_localize("UTC")
        member = month.isin(mm[s])
        keep = member & (et >= E0) & (et < end)
        if not keep.any():
            continue
        sub = cond[keep.to_numpy()].reset_index(drop=True)
        ems = D.to_ms_series(et[keep])
        five = path_override(s) if path_override is not None else pd.read_parquet(D.OUT / f"{s}.parquet")
        five = five[five["timestamp"] < end]
        rate, _ = funding_rate_hours(s, rate_t0, CUT_MS) if path_override is None else (
            np.zeros(int((CUT_MS - rate_t0) // HOUR_MS)), 0)
        oc = outcomes_for(s, ems, five, rate, rate_t0)
        mon = month[keep].to_numpy()
        parts.append(dict(si=si, ems=ems, oc=oc, cond=sub.drop(columns="timestamp"),
                          months=mon, vrank=np.array([vr[(s, pd.Timestamp(m))] for m in mon])))
        names = names or list(sub.columns[1:])
        if progress and (si + 1) % 10 == 0:
            log(f"  world: {si + 1}/{len(syms)} symbols ({time.time() - t0:.0f}s)")
    cat = lambda f: np.concatenate([f(p) for p in parts])  # noqa: E731
    sym = cat(lambda p: np.full(len(p["ems"]), p["si"]))
    months = cat(lambda p: p["months"])
    mon_key = pd.PeriodIndex(pd.DatetimeIndex(months).tz_localize(None), freq="M").asi8
    cmk = sym.astype(np.int64) * 10_000 + mon_key
    _, cm = np.unique(cmk, return_inverse=True)
    ems = cat(lambda p: p["ems"])
    w = World(sym=sym, syms=syms, entry_ms=ems, exit_ms=cat(lambda p: p["oc"].exit_ms),
              kind=cat(lambda p: p["oc"].kind), price=cat(lambda p: p["oc"].price),
              cost=cat(lambda p: p["oc"].cost), fund=cat(lambda p: p["oc"].fund),
              ok=cat(lambda p: p["oc"].ok), cm=cm.astype(np.int64),
              week=((ems - MONDAY_OFFSET) // WEEK_MS).astype(np.int64),
              vrank=cat(lambda p: p["vrank"]))
    allnames = list(parts[0]["cond"].columns)
    for nm in allnames:
        w.conds[nm] = cat(lambda p: p["cond"][nm].to_numpy(bool)) & w.ok
    w.price[~w.ok] = 0.0
    w.cost[~w.ok] = 0.0
    w.jump = jump_index(w)
    w.meta["rows"] = int(len(sym))
    w.meta["rows_without_entry_bar"] = int((~w.ok).sum())
    return w


def btc_from_bars(k: pd.DataFrame) -> pd.DataFrame:
    b4 = to_4h(k)
    e = E12.ema(_col(b4["close"]), 200)[:, 0]
    out = map_4h(k["timestamp"], b4["timestamp"],
                 {"btc>ema200@4h": _cmp(b4["close"].to_numpy() - e, ">", 0),
                  "btc<ema200@4h": _cmp(b4["close"].to_numpy() - e, "<", 0)})
    c = k["close"].to_numpy()
    r = np.full(len(c), np.nan)
    r[24:] = c[24:] / c[:-24] - 1.0
    for t_ in (3, 2, 4):
        out[f"btc24h>={t_}"] = _cmp(r, ">=", t_ / 100)
        out[f"btc24h<=-{t_}"] = _cmp(r, "<=", -t_ / 100)
    df = pd.DataFrame(out)
    df.insert(0, "timestamp", k["timestamp"])
    return df


def jump_index(w: World) -> np.ndarray:
    """jump[r] = first row of the same coin whose entry time >= exit time of row r (rows of a coin
    are contiguous and time-ordered); the end of the coin's block if none."""
    jump = np.empty(len(w.sym), np.int64)
    bounds = np.flatnonzero(np.r_[True, w.sym[1:] != w.sym[:-1], True])
    for a, b in zip(bounds[:-1], bounds[1:]):
        e = w.entry_ms[a:b]
        assert np.all(np.diff(e) > 0)
        x = np.where(w.ok[a:b], w.exit_ms[a:b], e + 1)
        jump[a:b] = a + np.searchsorted(e, x, side="left")
    return jump


# =============================================================== one position per coin

def accept(sig_rows: np.ndarray, jump: np.ndarray) -> np.ndarray:
    """Walk the time-ordered signal rows: take a row, skip signals until jump[row]."""
    out = []
    i, n = 0, len(sig_rows)
    ss = np.searchsorted
    while i < n:
        r = sig_rows[i]
        out.append(r)
        i = ss(sig_rows, jump[r], side="left")
    return np.asarray(out, np.int64)


def window_rows(w: World, a: pd.Timestamp, b: pd.Timestamp) -> np.ndarray:
    return (w.entry_ms >= D.to_ms(a)) & (w.entry_ms < D.to_ms(b)) & w.ok


# =============================================================== statistics

def cluster_var(x: np.ndarray, g: np.ndarray) -> float:
    n = len(x)
    if n < 2:
        return float("nan")
    u, inv = np.unique(g, return_inverse=True)
    G = len(u)
    if G < 2:
        return float("nan")
    s = np.bincount(inv, weights=x - x.mean())
    return float(G / (G - 1) * (s @ s) / n ** 2)


@dataclass
class Baseline:
    """14r: plain, unmatched bar-level baseline over all member coin-bars of the stage window."""
    mean: float
    var: float             # week-clustered variance of the mean
    tp: float              # take-profit-first rate of the same bars
    n: int


def baseline(w: World, win: np.ndarray, net: np.ndarray) -> Baseline:
    rows = np.flatnonzero(win)
    x = net[rows]
    return Baseline(float(x.mean()), cluster_var(x, w.week[rows]),
                    float((w.kind[rows] == EXIT_TP).mean()), len(rows))


def be_rate(kind: np.ndarray, x: np.ndarray) -> float:
    """Exact break-even take-profit-first rate: the p at which expectancy is zero holding the
    stop/take-profit mean returns and the time/data/cutoff exits fixed."""
    tp, sl = kind == EXIT_TP, kind == EXIT_SL
    if not tp.any() or not sl.any():
        return float("nan")
    a, b = x[tp].mean(), x[sl].mean()
    oth = ~(tp | sl)
    s_t = oth.mean()
    tau = x[oth].mean() if oth.any() else 0.0
    return float(-((1 - s_t) * b + s_t * tau) / (a - b))


def combo_stats(w: World, acc: np.ndarray, net: np.ndarray, base: Baseline,
                half_ms: int | None = None) -> dict:
    n = len(acc)
    x = net[acc]
    k = w.kind[acc]
    out = {"n": n}
    if n < 2:
        return out
    mean = float(x.mean())
    var = cluster_var(x, w.week[acc])
    bmean, btp, bvar = base.mean, base.tp, base.var
    se = math.sqrt(max(var, 0) + bvar) if not math.isnan(var) else float("nan")
    t = (mean - bmean) / se if se and se > 0 else float("nan")
    out.update(mean=mean, var=var, base_mean=bmean, base_var=bvar, t=t,
               p=(1 - PHI.cdf(t)) if not math.isnan(t) else 1.0,
               lb=mean - 1.645 * math.sqrt(var) if var == var else float("nan"),
               tp_rate=float((k == EXIT_TP).mean()), base_tp=btp, be=be_rate(k, x),
               weeks=int(len(np.unique(w.week[acc]))))
    if half_ms is not None:
        e = w.entry_ms[acc]
        h1, h2 = x[e < half_ms], x[e >= half_ms]
        out["half1"] = float(h1.mean()) if len(h1) else float("nan")
        out["half2"] = float(h2.mean()) if len(h2) else float("nan")
        out["share1"], out["share2"] = len(h1) / n, len(h2) / n
    return out


def bh(p: np.ndarray, q: float) -> np.ndarray:
    m = len(p)
    o = np.argsort(p)
    thr = q * np.arange(1, m + 1) / m
    ok = p[o] <= thr
    k = np.flatnonzero(ok).max() + 1 if ok.any() else 0
    rej = np.zeros(m, bool)
    rej[o[:k]] = True
    return rej


def holm(p: np.ndarray, alpha: float) -> np.ndarray:
    m = len(p)
    o = np.argsort(p)
    rej = np.zeros(m, bool)
    for i, j in enumerate(o):
        if p[j] <= alpha / (m - i):
            rej[j] = True
        else:
            break
    return rej


def required_inputs(syms) -> list[Path]:
    """Every file a build over `syms` reads (A12 universe, 1h klines and funding; A14 5m)."""
    req = [A12 / "universe.csv"]
    for s in syms:
        req += [A12 / "binance_1h" / f"{s}.parquet", A12 / "binance_funding" / f"{s}.parquet",
                D.OUT / f"{s}.parquet"]
    return req


def preflight(syms, extra=()) -> None:
    """Fail BEFORE any long computation if an input is missing (14s)."""
    missing = [str(p) for p in [*required_inputs(syms), *extra] if not Path(p).exists()]
    if missing:
        nl = chr(10) + "  "
        raise SystemExit("PRE-FLIGHT FAILED, nothing was computed; missing inputs:" + nl
                         + nl.join(missing))
    log(f"pre-flight: {len(syms)} symbols, all {len(required_inputs(syms)) + len(extra)} inputs present")


def row_symbols(w: World) -> list[str]:
    """Symbols that actually have rows (member coin-bars inside E)."""
    return [w.syms[i] for i in np.unique(w.sym)]


def combo_mask(w: World, combo, win: np.ndarray) -> np.ndarray:
    m = win.copy()
    for c in combo:
        m &= w.conds[c]
    return m
