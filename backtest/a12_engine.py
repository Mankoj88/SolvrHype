"""Amendment 12 engine — complete trading systems on the point-in-time Binance top-10 universe.

docs/backtest_preregistration.md, amendment 12 (12c-12k). TRAIN ONLY: reads backtest/data_local/a12,
every file of which was fetched with endTime < 2026-04-01; the loaders assert it.

Commands (from D:\\SolvrHype):
  python -m backtest.a12_engine timing     one null-world seed + one causality cut, timed (no real result)
  python -m backtest.a12_engine gates      12k gate 1 (causality, 20 cuts) and gate 4 (null world, 10 seeds)
  python -m backtest.a12_engine run        122 configurations + 87 veto-only neighbours + BH (needs gates)
  python -m backtest.a12_engine placebo    1,000 random-timing draws per configuration (12g)
Gate 2 (alignment) and gate 3 (accounting): backtest/tests/test_a12_engine.py, plus assertions in `run`.
`run` and `placebo` print progress only — no statistic of a real configuration is printed;
backtest/a12_score.py reads the outputs in 12h's order.

Design (vectorised): every member sits on one UTC grid per timeframe (1h, 4h, 1d); indicators and
state machines step through time once, operating on all symbols at the same time. The portfolio has
10 slots; a symbol keeps its slot while it stays a member, so continuing members cause no trades.
Accounting: constant capital C = 1, not compounded, units held between trades (12f).
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.signal import lfilter

HERE = Path(__file__).resolve().parent
A12 = HERE / "data_local" / "a12"
OUT = HERE / "output" / "a12"
CUTOFF = pd.Timestamp("2026-04-01", tz="UTC")
HOUR = pd.Timedelta(hours=1)
DAY = pd.Timedelta(days=1)
EPOCH = pd.Timestamp("1970-01-01", tz="UTC")
TF_H = {"1h": 1, "4h": 4, "1d": 24}
FEE = 0.00045
MAJORS = {"BTCUSDT", "ETHUSDT"}
SLIP_MAJOR, SLIP_OTHER = 0.0002, 0.0004
BAND = 0.20
NSLOT = 10


def log(msg: str) -> None:
    print(msg, flush=True)


# ============================================================================ configurations

@dataclasses.dataclass(frozen=True)
class Cfg:
    family: str
    params: tuple
    tf: str
    ls: bool                       # True: long/short; False: long-only
    veto: bool = False

    @property
    def cid(self) -> str:
        p = "_".join(str(x) for x in self.params)
        return f"{self.family}_{p}|{self.tf}|{'LS' if self.ls else 'LO'}" + ("|veto" if self.veto else "")


SINGLE = [("ema", (5, 20)), ("ema", (9, 21)), ("ema", (12, 26)), ("ema", (20, 50)), ("ema", (50, 200)),
          ("donchian", (20,)), ("donchian", (55,)), ("macd", (12, 26, 9)),
          ("rsi", (30, 70)), ("rsi", (25, 75)), ("bbfade", (20, 2)), ("bbbreak", (20, 2)),
          ("supertrend", (10, 2)), ("supertrend", (10, 3)), ("psar", (0.02, 0.02, 0.2)),
          ("tsmom", (20,)), ("tsmom", (60,))]
VETO_SINGLE = [("macd", (10, 21, 7)), ("macd", (14, 31, 11)), ("bbfade", (16, 2)), ("bbfade", (24, 2)),
               ("bbbreak", (16, 2)), ("bbbreak", (24, 2)), ("psar", (0.015, 0.015, 0.15)),
               ("psar", (0.025, 0.025, 0.25))]
EMA_GRID = [(5, 20), (9, 21), (12, 26), (20, 50), (50, 200)]
TDS = [(tf, ls) for tf in ("1h", "4h", "1d") for ls in (False, True)]


def all_configs() -> tuple[list[Cfg], list[Cfg]]:
    main = [Cfg(f, p, tf, ls) for f, p in SINGLE for tf, ls in TDS]
    main += [Cfg("c1", (5, 20, 200), "4h", False), Cfg("c2", (40, 55, 200), "4h", False)]
    main += [Cfg("c3", (20, 25), tf, ls) for tf, ls in TDS]
    main += [Cfg("c4", (20, 25, 30, 70), tf, ls) for tf, ls in TDS]
    main += [Cfg("c5", (6,), tf, ls) for tf, ls in TDS]
    veto = [Cfg(f, p, tf, ls, True) for f, p in VETO_SINGLE for tf, ls in TDS]
    veto += [Cfg("c1", (9, 21, 200), "4h", False, True),
             Cfg("c2", (35, 50, 200), "4h", False, True), Cfg("c2", (45, 60, 200), "4h", False, True)]
    veto += [Cfg("c3", (20, a), tf, ls, True) for a in (20, 30) for tf, ls in TDS]
    veto += [Cfg("c4", (20, a, 30, 70), tf, ls, True) for a in (20, 30) for tf, ls in TDS]
    veto += [Cfg("c5", (wn,), tf, ls, True) for wn in (3, 12) for tf, ls in TDS]
    assert len(main) == 122 and len(veto) == 87, (len(main), len(veto))
    return main, veto


def safe(cid: str) -> str:
    return cid.replace("|", "__").replace(".", "p")


# ===================================================================================== data

@dataclasses.dataclass
class Panel:
    tf: str
    times: pd.DatetimeIndex     # bar open times (UTC)
    O: np.ndarray               # (T, S); NaN = no bar
    H: np.ndarray
    L: np.ndarray
    C: np.ndarray
    complete: np.ndarray        # (T, S) a complete bar (signals are taken only on these)
    last: np.ndarray            # (S,) index of the symbol's final bar (complete, or terminal partial)
    fund: np.ndarray            # (T, S) sum of price x rate over the settlements charged to bar t
    fmiss: np.ndarray           # (T, S) HL hours without a record (inside HL coverage) charged to bar t
    day: np.ndarray             # (T,) day number of the bar's open (days since 1970-01-01)
    mon: np.ndarray             # (T,) month number of the bar's open (year*12 + month-1)
    check: np.ndarray           # (T,) bar opens at 00:00 UTC (daily target check)


@dataclasses.dataclass
class World:
    syms: list[str]
    p: dict                     # tf -> Panel
    delisted: np.ndarray        # (S,) data stops before the end of the grid
    sigma: np.ndarray           # (D, S) sizing SD used for decisions on 1d-grid day D
    day0: int                   # day number of the 1d grid's first day
    months: list[int]           # membership months (month numbers), consecutive from m0
    slots: np.ndarray           # (len(months), 10) symbol index per slot
    m0: int
    e0_day: int                 # day number of E0
    end_day: int                # day number of the grid end (exclusive)
    cost: np.ndarray            # (S,) base cost per side (fee + slippage)


def mon_num(ts: pd.Timestamp) -> int:
    return ts.year * 12 + ts.month - 1


def day_num(ts) -> np.ndarray:
    return ((pd.DatetimeIndex(ts) - EPOCH) // DAY).to_numpy().astype(np.int64)


def month_start(m: int) -> pd.Timestamp:
    return pd.Timestamp(year=m // 12, month=m % 12 + 1, day=1, tz="UTC")


def read_inputs():
    win = json.loads((A12 / "window.json").read_text(encoding="utf-8"))
    uni = pd.read_csv(A12 / "universe.csv")
    mem = pd.read_csv(A12 / "members.csv")
    return win, uni, list(mem["symbol"])


def load_1h(syms: list[str]) -> dict[str, pd.DataFrame]:
    out = {}
    for s in syms:
        k = pd.read_parquet(A12 / "binance_1h" / f"{s}.parquet",
                            columns=["timestamp", "open", "high", "low", "close"])
        assert (k["timestamp"] < CUTOFF).all(), s
        out[s] = k.sort_values("timestamp").reset_index(drop=True)
    return out


def load_funding(syms: list[str]) -> dict[str, tuple]:
    out = {}
    for s in syms:
        b = pd.read_parquet(A12 / "binance_funding" / f"{s}.parquet")
        assert (b["timestamp"] < CUTOFF).all(), s
        p = A12 / "hl_funding" / f"{s}.parquet"
        hl = pd.read_parquet(p) if p.exists() else None
        if hl is not None:
            assert len(hl) == 0 or (hl["timestamp"] < CUTOFF).all(), s
            if len(hl) == 0:
                hl = None
        out[s] = (b, hl)
    return out


def build_1h(syms, frames, t0, grid_end):
    T = int((grid_end - t0) / HOUR)
    S = len(syms)
    arr = {c: np.full((T, S), np.nan) for c in ("open", "high", "low", "close")}
    last = np.full(S, -1, np.int64)
    for j, s in enumerate(syms):
        f = frames[s]
        if len(f) == 0:
            continue
        idx = ((f["timestamp"] - t0) // HOUR).to_numpy().astype(np.int64)
        assert idx[-1] - idx[0] + 1 == len(idx), f"{s}: internal gap in 1h data"
        assert idx[-1] < T
        for c in arr:
            arr[c][idx, j] = f[c].to_numpy(dtype=float)
        last[j] = idx[-1]
    return arr, last


def build_funding_1h(syms, funding, t0, O1, C1, last1):
    """f1[h-1] = P(h) x rate(h) for the settlement at hour h, charged to the position held in the
    hour before it (12f; amendment 9b's convention). Rate (12b): HL where an HL record exists;
    inside [first, last HL record] an hour without a record contributes 0 and is counted; outside
    that range, the Binance settlement at that hour. P(h) = open of the 1h bar at h (the last close
    for a settlement at a symbol's exit time)."""
    T, S = O1.shape
    f1 = np.zeros((T, S))
    m1 = np.zeros((T, S))
    hs = np.arange(1, T + 1)
    for j, s in enumerate(syms):
        lj = last1[j]
        if lj < 0:
            continue
        b, hl = funding[s]
        rate = np.zeros(T + 1)
        if len(b):
            bh = ((b["timestamp"].dt.round("h") - t0) // HOUR).to_numpy().astype(np.int64)
            ok = (bh >= 1) & (bh <= T)
            rate[bh[ok]] = b["funding_rate"].to_numpy()[ok]
        miss = np.zeros(T + 1, bool)
        if hl is not None and len(hl):
            hh = ((hl["timestamp"] - t0) // HOUR).to_numpy().astype(np.int64)
            a, z = int(hh.min()), int(hh.max())
            rate[max(a, 0): z + 1] = 0.0
            miss[max(a, 0): z + 1] = True
            okh = (hh >= 0) & (hh <= T)
            rate[hh[okh]] = hl["funding_rate"].to_numpy()[okh]
            miss[hh[okh]] = False
        price = np.where(hs < T, O1[np.minimum(hs, T - 1), j], np.nan)
        price[hs - 1 == lj] = C1[lj, j]
        alive = hs - 1 <= lj
        f1[:, j] = np.where(alive, np.nan_to_num(price) * rate[1:], 0.0)
        m1[:, j] = np.where(alive, miss[1:], False)
    return f1, m1


def make_panel(tf, times, O, H, L, C, complete, last, fund, fmiss) -> Panel:
    mon = (times.year * 12 + times.month - 1).to_numpy().astype(np.int64)
    return Panel(tf, times, O, H, L, C, complete, last, fund, fmiss, day_num(times), mon,
                 np.asarray(times.hour == 0))


def aggregate(tf, arr1, f1, m1, last1, t0) -> Panel:
    """1h -> tf on the UTC lattice. A bar is complete iff all of its 1h bars exist. The partial final
    bar of a symbol whose data stops inside it is kept as its terminal exit bar (signals are never
    taken on it); other partial bars (at listing) are dropped (12b, 12c)."""
    n = TF_H[tf]
    T1, S = arr1["open"].shape
    Tn = T1 // n
    assert Tn * n == T1
    r = {c: a.reshape(Tn, n, S) for c, a in arr1.items()}
    valid = ~np.isnan(r["close"])
    cnt = valid.sum(axis=1)
    fv = np.argmax(valid, axis=1)
    lv = n - 1 - np.argmax(valid[:, ::-1, :], axis=1)
    O = np.take_along_axis(r["open"], fv[:, None, :], axis=1)[:, 0, :].copy()
    C = np.take_along_axis(r["close"], lv[:, None, :], axis=1)[:, 0, :].copy()
    H = np.fmax.reduce(r["high"], axis=1)
    L = np.fmin.reduce(r["low"], axis=1)
    complete = cnt == n
    last = np.where(last1 >= 0, last1 // n, -1)
    keep = complete.copy()
    have = np.nonzero(last >= 0)[0]
    keep[last[have], have] = True
    for a in (O, H, L, C):
        a[~keep] = np.nan
    times = pd.date_range(t0, periods=Tn, freq=f"{n}h")
    return make_panel(tf, times, O, H, L, C, complete & keep, last,
                      f1.reshape(Tn, n, S).sum(axis=1), m1.reshape(Tn, n, S).sum(axis=1))


def sizing_sigma(p1d: Panel) -> np.ndarray:
    """SD of the last 30 completed UTC-daily log returns, known at 00:00 of day d (>= 20 needed).
    Row d is the value used for decisions during the 1d grid's day d."""
    C = np.where(p1d.complete, p1d.C, np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.log(C[1:] / C[:-1])
    r = np.vstack([np.full((1, C.shape[1]), np.nan), r])
    sd = pd.DataFrame(r).rolling(30, min_periods=20).std(ddof=0).to_numpy()
    return np.vstack([np.full((1, C.shape[1]), np.nan), sd[:-1]])


def assign_slots(uni: pd.DataFrame, syms: list[str]) -> tuple[list[int], np.ndarray]:
    """Monthly top-10 membership -> 10 slots; a symbol keeps its slot while it stays a member."""
    pos = {s: j for j, s in enumerate(syms)}
    months = sorted(uni["month"].unique())
    slots, cur = [], [None] * NSLOT
    for m in months:
        ranked = list(uni.loc[uni["month"] == m].sort_values("rank")["symbol"])
        keep = {k: s for k, s in enumerate(cur) if s in ranked}
        new = [s for s in ranked if s not in keep.values()]
        free = [k for k in range(NSLOT) if k not in keep]
        cur = [keep.get(k) for k in range(NSLOT)]
        for k, s in zip(free, new):
            cur[k] = s
        assert all(c is not None for c in cur) and sorted(cur) == sorted(ranked)
        slots.append([pos[s] for s in cur])
    mn = [mon_num(pd.Timestamp(m, tz="UTC")) for m in months]
    assert mn == list(range(mn[0], mn[0] + len(mn))), "membership months must be consecutive"
    return mn, np.array(slots, np.int64)


def build_world(syms, frames, funding, uni, win, zero_cost=False, grid_end=CUTOFF) -> World:
    t0 = min(f["timestamp"].iloc[0] for f in frames.values() if len(f)).floor("D")
    arr1, last1 = build_1h(syms, frames, t0, grid_end)
    if funding is None:
        f1, m1 = np.zeros_like(arr1["open"]), np.zeros_like(arr1["open"])
    else:
        f1, m1 = build_funding_1h(syms, funding, t0, arr1["open"], arr1["close"], last1)
    times1 = pd.date_range(t0, periods=arr1["open"].shape[0], freq="h")
    p = {"1h": make_panel("1h", times1, arr1["open"], arr1["high"], arr1["low"], arr1["close"],
                          ~np.isnan(arr1["close"]), last1, f1, m1)}
    for tf in ("4h", "1d"):
        p[tf] = aggregate(tf, arr1, f1, m1, last1, t0)
    end1 = arr1["open"].shape[0] - 1
    months, slots = assign_slots(uni, syms)
    cost = np.array([0.0 if zero_cost else FEE + (SLIP_MAJOR if s in MAJORS else SLIP_OTHER)
                     for s in syms])
    return World(syms, p, last1 < end1, sizing_sigma(p["1d"]), int(p["1d"].day[0]), months, slots,
                 mon_num(pd.Timestamp(win["m0"], tz="UTC")),
                 int(day_num([pd.Timestamp(win["E0"], tz="UTC")])[0]), int(day_num([grid_end])[0]), cost)


# =============================================================================== indicators

def seeded_ewm(x: np.ndarray, n: int, alpha: float) -> np.ndarray:
    """Per column: seeded with the SMA of its first n valid values, then y = a*x + (1-a)*y[-1].
    A column's valid values must be contiguous (no internal NaN)."""
    T, S = x.shape
    out = np.full((T, S), np.nan)
    v = ~np.isnan(x)
    fi = np.argmax(v, axis=0)
    la = T - 1 - np.argmax(v[::-1], axis=0)
    for j in np.nonzero(v.any(axis=0))[0]:
        a, b = fi[j], la[j] + 1
        seg = x[a:b, j]
        if len(seg) < n:
            continue
        if np.isnan(seg).any():
            raise ValueError("internal NaN in an indicator input column")
        seed = seg[:n].mean()
        out[a + n - 1, j] = seed
        if len(seg) > n:
            y, _ = lfilter([alpha], [1.0, -(1.0 - alpha)], seg[n:], zi=[(1.0 - alpha) * seed])
            out[a + n:b, j] = y
    return out


def ema(x, n):
    return seeded_ewm(x, n, 2.0 / (n + 1))


def wilder(x, n):
    return seeded_ewm(x, n, 1.0 / n)


def prev(x):
    return np.vstack([np.full((1, x.shape[1]), np.nan), x[:-1]])


def rsi(C, n=14):
    d = C - prev(C)
    g = np.where(np.isnan(d), np.nan, np.maximum(d, 0.0))
    lo = np.where(np.isnan(d), np.nan, np.maximum(-d, 0.0))
    ag, al = wilder(g, n), wilder(lo, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(al == 0, 100.0, 100.0 - 100.0 / (1.0 + ag / al))
    out[np.isnan(ag) | np.isnan(al)] = np.nan
    return out


def true_range(H, L, C, first_is_hl: bool):
    cp = prev(C)
    tr = np.fmax.reduce(np.array([H - L, np.abs(H - cp), np.abs(L - cp)]), axis=0)
    if not first_is_hl:
        tr[np.isnan(cp)] = np.nan
    return tr


def adx(H, L, C, n=14):
    up = H - prev(H)
    dn = prev(L) - L
    nanrow = np.isnan(up) | np.isnan(dn)
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    ndm = np.where((dn > up) & (dn > 0), dn, 0.0)
    pdm[nanrow] = np.nan
    ndm[nanrow] = np.nan
    tr = true_range(H, L, C, first_is_hl=False)
    st, sp, sn = wilder(tr, n), wilder(pdm, n), wilder(ndm, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi = 100.0 * sp / st
        ndi = 100.0 * sn / st
        s = pdi + ndi
        dx = np.where(s > 0, 100.0 * np.abs(pdi - ndi) / s, 0.0)
    dx[np.isnan(pdi) | np.isnan(ndi)] = np.nan
    return wilder(dx, n)


def rolling(x, n, how, shift=0):
    r = pd.DataFrame(x).rolling(n, min_periods=n)
    out = (r.std(ddof=0) if how == "std" else getattr(r, how)()).to_numpy()
    if shift:
        out = np.vstack([np.full((shift, x.shape[1]), np.nan), out[:-shift]])
    return out


def daily_filter_on(p: Panel, p1d: Panel, n=200) -> tuple[np.ndarray, np.ndarray]:
    """F (12e): the close of the last daily bar that CLOSED at or before the bar's close is above
    that day's EMA200 (EMA over complete daily closes). Never a forming day."""
    Cd = np.where(p1d.complete, p1d.C, np.nan)
    e = np.full(Cd.shape, np.nan)
    for j in range(Cd.shape[1]):
        idx = np.nonzero(~np.isnan(Cd[:, j]))[0]
        if len(idx):
            e[idx, j] = ema(Cd[idx, j][:, None], n)[:, 0]
    defined = ~np.isnan(e)
    Fd = np.where(defined, Cd > np.where(defined, e, 0.0), False)
    close_t = p.times + pd.Timedelta(hours=TF_H[p.tf])
    dd = ((close_t - p1d.times[0]) // DAY).to_numpy().astype(np.int64) - 1
    ok = (dd >= 0) & (dd < Cd.shape[0])
    F = np.zeros(p.C.shape, bool)
    D = np.zeros(p.C.shape, bool)
    F[ok] = Fd[dd[ok]]
    D[ok] = defined[dd[ok]]
    return F, D


# ============================================================================ state machines

def sign_state(diff: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """State rules: +1 iff diff > 0, -1 iff diff < 0; an exact tie keeps the previous state."""
    s = np.sign(np.where(valid, diff, 0.0)).astype(np.int8)
    tie = valid & (np.where(valid, diff, 1.0) == 0)
    for t in np.nonzero(tie.any(axis=1))[0]:
        s[t, tie[t]] = s[t - 1, tie[t]] if t > 0 else 0
    s[~valid] = 0
    return s


def machine(valid, le, lx, se, sx, allow_short: bool) -> np.ndarray:
    """Entry/exit state machine (12e conventions): exits are evaluated before entries; a bar that
    exits and meets the opposite entry reverses (L/S). Flat wherever `valid` is False."""
    T, S = valid.shape
    out = np.zeros((T, S), np.int8)
    st = np.zeros(S, np.int8)
    for t in range(T):
        v = valid[t]
        cur = np.where(v, st, 0).astype(np.int8)
        cur[((cur == 1) & lx[t]) | ((cur == -1) & sx[t])] = 0
        flat = (cur == 0) & v
        el = flat & le[t]
        cur[el] = 1
        if allow_short:
            cur[flat & se[t] & ~el] = -1
        out[t] = cur
        st = cur
    return out


def machine_fast(valid, le, lx, se, sx, allow_short: bool) -> np.ndarray:
    """Vectorised machine(): exact whenever, on valid bars, every long entry also exits a short
    (le implies sx) and every short entry also exits a long (se implies lx) - true for every L/S
    entry/exit rule here (Donchian, RSI, Bollinger, C3). Then the state after bar t is the direction
    of the last entry at or before t, unless an exit of that direction fired after the entry bar.
    If the inclusion fails anywhere, the exact loop is used instead."""
    T, S = valid.shape
    le = le & valid
    if allow_short:
        se = se & valid & ~le
        if not (np.all(~le | sx) and np.all(~se | lx)):
            return machine(valid, le, lx, se, sx, allow_short)
    else:
        se = np.zeros_like(le)
    inval = ~valid
    ent = np.where(le, 1, np.where(se, -1, 0)).astype(np.int8)
    idx = np.where(ent != 0, np.arange(T)[:, None], -1)
    last = np.maximum.accumulate(idx, axis=0)
    li = np.maximum(last, 0)
    dirn = np.where(last >= 0, np.take_along_axis(ent, li, axis=0), 0)
    cxl = np.cumsum(lx | inval, axis=0, dtype=np.int64)
    cxs = np.cumsum(sx | inval, axis=0, dtype=np.int64)
    keep_l = (dirn == 1) & (cxl == np.take_along_axis(cxl, li, axis=0))
    keep_s = (dirn == -1) & (cxs == np.take_along_axis(cxs, li, axis=0))
    out = np.where(keep_l, 1, np.where(keep_s, -1, 0)).astype(np.int8)
    out[inval] = 0
    return out


def machine_c4(valid, d_le, d_lx, d_se, d_sx, r_le, r_lx, r_se, r_sx, trend, allow_short):
    """C4 (12e): a position is owned by the sub-rule that opened it (1 Donchian-20, 2 RSI 30/70);
    the owner's own rules exit and reverse it, whatever the regime. Exits come before entries; a
    flat asset (including one that just exited without reversing) takes the entry of the sub-rule
    that the bar's regime selects (ADX > threshold -> Donchian, otherwise RSI)."""
    T, S = valid.shape
    out = np.zeros((T, S), np.int8)
    st = np.zeros(S, np.int8)
    own = np.zeros(S, np.int8)
    for t in range(T):
        v = valid[t]
        cur = np.where(v, st, 0).astype(np.int8)
        ow = np.where(v, own, 0).astype(np.int8)
        isd, isr = ow == 1, ow == 2
        exd = isd & (((cur == 1) & d_lx[t]) | ((cur == -1) & d_sx[t]))
        exr = isr & (((cur == 1) & r_lx[t]) | ((cur == -1) & r_sx[t]))
        rdl = exd & (cur == -1) & d_le[t]
        rds = exd & (cur == 1) & d_se[t] & allow_short
        rrl = exr & (cur == -1) & r_le[t]
        rrs = exr & (cur == 1) & r_se[t] & allow_short
        cur[exd | exr] = 0
        ow[exd | exr] = 0
        cur[rdl | rrl] = 1
        cur[rds | rrs] = -1
        ow[rdl | rds] = 1
        ow[rrl | rrs] = 2
        flat = (cur == 0) & v
        reg = trend[t]
        el = flat & ((reg & d_le[t]) | (~reg & r_le[t]))
        es = flat & ((reg & d_se[t]) | (~reg & r_se[t])) & ~el & allow_short
        cur[el] = 1
        cur[es] = -1
        ow[(el | es) & reg] = 1
        ow[(el | es) & ~reg] = 2
        out[t] = cur
        st, own = cur, ow
    return out


def supertrend(H, L, C, atr, m, valid) -> np.ndarray:
    T, S = C.shape
    out = np.zeros((T, S), np.int8)
    hl2 = (H + L) / 2.0
    lb, ub = hl2 - m * atr, hl2 + m * atr
    up = np.full(S, np.nan)
    dn = np.full(S, np.nan)
    trend = np.zeros(S, np.int8)
    started = np.zeros(S, bool)
    cprev = np.full(S, np.nan)
    for t in range(T):
        v = valid[t]
        run = v & started
        c = C[t]
        up_t = np.where(run & (cprev > up), np.fmax(lb[t], up), lb[t])
        dn_t = np.where(run & (cprev < dn), np.fmin(ub[t], dn), ub[t])
        tr = trend.copy()
        tr[run & (trend == -1) & (c > dn)] = 1
        tr[run & (trend == 1) & (c < up)] = -1
        tr[v & ~started] = 1
        trend = np.where(v, tr, 0).astype(np.int8)
        up = np.where(v, up_t, np.nan)
        dn = np.where(v, dn_t, np.nan)
        started = v.copy()
        cprev = np.where(v, c, np.nan)
        out[t] = trend
    return out


def psar(H, L, valid, af0, step, afmax) -> np.ndarray:
    """Wilder's Parabolic SAR, evaluated at bar closes (12e)."""
    T, S = H.shape
    out = np.zeros((T, S), np.int8)
    trend = np.zeros(S, np.int8)
    sar = np.full(S, np.nan)
    ep = np.full(S, np.nan)
    af = np.full(S, af0)
    started = np.zeros(S, bool)
    l1 = np.full(S, np.nan)
    l2 = np.full(S, np.nan)
    h1 = np.full(S, np.nan)
    h2 = np.full(S, np.nan)
    for t in range(T):
        v = valid[t]
        h, lo = H[t], L[t]
        new = v & ~started
        run = v & started
        ns = sar + af * (ep - sar)
        nsu = np.fmin(ns, np.fmin(l1, l2))
        nsd = np.fmax(ns, np.fmax(h1, h2))
        upm, dnm = run & (trend == 1), run & (trend == -1)
        flip_dn = upm & (lo < nsu)
        flip_up = dnm & (h > nsd)
        n_sar = np.where(upm, nsu, np.where(dnm, nsd, sar))
        n_ep, n_af, n_tr = ep.copy(), af.copy(), trend.copy()
        n_sar[flip_dn], n_ep[flip_dn], n_af[flip_dn], n_tr[flip_dn] = ep[flip_dn], lo[flip_dn], af0, -1
        n_sar[flip_up], n_ep[flip_up], n_af[flip_up], n_tr[flip_up] = ep[flip_up], h[flip_up], af0, 1
        hi_new = upm & ~flip_dn & (h > ep)
        n_ep[hi_new] = h[hi_new]
        n_af[hi_new] = np.minimum(af[hi_new] + step, afmax)
        lo_new = dnm & ~flip_up & (lo < ep)
        n_ep[lo_new] = lo[lo_new]
        n_af[lo_new] = np.minimum(af[lo_new] + step, afmax)
        n_tr[new], n_sar[new], n_ep[new], n_af[new] = 1, lo[new], h[new], af0
        trend = np.where(v, n_tr, 0).astype(np.int8)
        sar = np.where(v, n_sar, np.nan)
        ep = np.where(v, n_ep, np.nan)
        af = np.where(v, n_af, af0)
        started = v.copy()
        l2, l1 = np.where(v, l1, np.nan), np.where(v, lo, np.nan)
        h2, h1 = np.where(v, h1, np.nan), np.where(v, h, np.nan)
        out[t] = trend
    return out


def states(cfg: Cfg, p: Panel, p1d: Panel) -> tuple[np.ndarray, np.ndarray]:
    """(state at each bar close, warm mask) on the configuration's own timeframe panel."""
    H, L, C, comp = p.H, p.L, p.C, p.complete
    f, pr, ls = cfg.family, cfg.params, cfg.ls
    if f == "ema":
        ef, es = ema(C, pr[0]), ema(C, pr[1])
        warm = ~np.isnan(ef) & ~np.isnan(es) & comp
        s = sign_state(ef - es, warm)
    elif f == "macd":
        m = ema(C, pr[0]) - ema(C, pr[1])
        sg = ema(m, pr[2])
        warm = ~np.isnan(sg) & comp
        s = sign_state(m - sg, warm)
    elif f == "tsmom":
        n = pr[0]
        lag = np.vstack([np.full((n, C.shape[1]), np.nan), C[:-n]])
        warm = ~np.isnan(lag) & comp
        s = sign_state(C - lag, warm)
    elif f == "supertrend":
        atr = wilder(true_range(H, L, C, first_is_hl=True), pr[0])
        warm = ~np.isnan(atr) & comp
        s = supertrend(H, L, C, atr, pr[1], warm)
    elif f == "psar":
        warm = comp & ~np.isnan(prev(np.where(comp, C, np.nan)))
        s = psar(H, L, warm, pr[0], pr[1], pr[2])
    elif f in ("donchian", "c3"):
        n = pr[0]
        hh, ll = rolling(H, n, "max", 1), rolling(L, n, "min", 1)
        hx, lx = rolling(H, n // 2, "max", 1), rolling(L, n // 2, "min", 1)
        warm = ~np.isnan(hh) & ~np.isnan(ll) & comp
        le, se, lxx, sxx = C > hh, C < ll, C < lx, C > hx
        if f == "c3":
            a = adx(H, L, C)
            warm &= ~np.isnan(a)
            gate = a > pr[1]
            le, se = le & gate, se & gate
        s = machine_fast(warm, le, lxx, se, sxx, ls)
    elif f == "rsi":
        r = rsi(C)
        warm = ~np.isnan(r) & comp
        s = machine_fast(warm, r < pr[0], r >= 50, r > pr[1], r <= 50, ls)
    elif f in ("bbfade", "bbbreak"):
        mid, sd = rolling(C, pr[0], "mean"), rolling(C, pr[0], "std")
        upb, dnb = mid + pr[1] * sd, mid - pr[1] * sd
        warm = ~np.isnan(mid) & ~np.isnan(sd) & comp
        if f == "bbfade":
            s = machine_fast(warm, C < dnb, C >= mid, C > upb, C <= mid, ls)
        else:
            s = machine_fast(warm, C > upb, C <= mid, C < dnb, C >= mid, ls)
    elif f == "c1":
        ef, es = ema(C, pr[0]), ema(C, pr[1])
        F, D = daily_filter_on(p, p1d, pr[2])
        ok = ~np.isnan(ef) & ~np.isnan(es) & comp
        warm = ok & D
        s = np.where(warm & (sign_state(ef - es, ok) == 1) & F, 1, 0).astype(np.int8)
    elif f == "c2":
        r = rsi(C)
        F, D = daily_filter_on(p, p1d, pr[2])
        warm = ~np.isnan(r) & D & comp
        z = np.zeros_like(F)
        s = machine_fast(warm, F & (r < pr[0]), r >= pr[1], z, z, False)
    elif f == "c4":
        n, thr, lo_, hi_ = pr
        hh, ll = rolling(H, n, "max", 1), rolling(L, n, "min", 1)
        hx, lx = rolling(H, n // 2, "max", 1), rolling(L, n // 2, "min", 1)
        r, a = rsi(C), adx(H, L, C)
        warm = ~np.isnan(hh) & ~np.isnan(ll) & ~np.isnan(r) & ~np.isnan(a) & comp
        s = machine_c4(warm, C > hh, C < lx, C < ll, C > hx, r < lo_, r >= 50, r > hi_, r <= 50,
                       a > thr, ls)
    else:
        raise ValueError(f)
    if not ls:
        s = np.maximum(s, 0).astype(np.int8)
    s[~warm] = 0
    return s, warm


def held_from_state(s: np.ndarray, warm: np.ndarray, p: Panel) -> tuple[np.ndarray, np.ndarray]:
    """Held state during bar t = the state decided at bar t-1's close (complete and warm)."""
    ok = warm & p.complete
    h = np.zeros_like(s)
    h[1:] = np.where(ok[:-1], s[:-1], 0)
    w = np.zeros_like(warm)
    w[1:] = ok[:-1]
    return h, w


# ============================================================================== portfolio

@dataclasses.dataclass
class SlotView:
    """Per-slot arrays on one timeframe grid, from the first bar of m0."""
    t0: int
    sym: np.ndarray        # (T', 10) symbol index
    symprev: np.ndarray    # (T', 10) the slot's symbol at the previous bar
    alive: np.ndarray      # (T', 10) the slot's symbol has a bar
    O: np.ndarray          # (T', 10) open (0 where not alive)
    NO: np.ndarray         # (T', 10) next price: next open, or the close of the final bar
    F: np.ndarray          # (T', 10) funding charge per unit
    M: np.ndarray          # (T', 10) HL missing hours
    c: np.ndarray          # (T', 10) cost rate per side
    term: np.ndarray       # (T', 10) final bar of a delisted symbol: exit at its close
    sw: np.ndarray         # (T', 10) slot symbol changed at this bar
    Oold: np.ndarray       # (T', 10) the previous symbol's open at this bar (0 if none)
    cold: np.ndarray       # (T', 10) the previous symbol's cost rate
    v: np.ndarray          # (T', 10) slot weight (inverse vol over the members) for the bar's day
    dayi: np.ndarray       # (T',) day index relative to the m0 day
    check: np.ndarray      # (T',) daily target check
    inE: np.ndarray        # (T',) bar opens inside E
    ndays: int


def slot_view(w: World, tf: str) -> SlotView:
    p = w.p[tf]
    T, _ = p.O.shape
    t0 = int(np.searchsorted(p.mon, w.m0))
    mi = p.mon[t0:] - w.m0
    assert mi.min() >= 0 and mi.max() < len(w.months), "grid months outside the membership"
    sym = w.slots[mi]
    rows = np.arange(t0, T)[:, None]
    Oraw = p.O[rows, sym]
    alive = ~np.isnan(Oraw)
    final = rows == p.last[sym]
    NO = np.where(final, p.C[rows, sym], p.O[np.minimum(rows + 1, T - 1), sym])
    NO = np.where(alive, NO, 0.0)
    assert not np.isnan(NO[alive]).any(), "next price missing for a live slot"
    symprev = np.vstack([sym[:1], sym[:-1]])
    sw = sym != symprev
    Oold = np.where(sw, np.nan_to_num(p.O[rows, symprev]), 0.0)
    dd = np.clip(p.day[t0:] - w.day0, 0, w.sigma.shape[0] - 1)
    sig = w.sigma[dd[:, None], sym]
    inv = np.where(np.isnan(sig) | (sig <= 0), 0.0, 1.0 / np.where(sig > 0, sig, 1.0))
    tot = inv.sum(axis=1, keepdims=True)
    v = np.where(tot > 0, inv / np.where(tot > 0, tot, 1.0), 0.0)
    dayi = p.day[t0:] - p.day[t0]
    return SlotView(t0, sym, symprev, alive, np.where(alive, Oraw, 0.0), NO,
                    np.where(alive, p.fund[rows, sym], 0.0), np.where(alive, p.fmiss[rows, sym], 0.0),
                    w.cost[sym], alive & final & w.delisted[sym], sw, Oold, w.cost[symprev], v, dayi,
                    p.check[t0:], p.day[t0:] >= w.e0_day, int(dayi.max()) + 1)


def slot_held(sv: SlotView, held_sym: np.ndarray) -> np.ndarray:
    rows = np.arange(sv.t0, sv.t0 + sv.sym.shape[0])[:, None]
    return np.where(sv.alive, held_sym[rows, sv.sym], 0).astype(np.int8)


def day_starts(dayi: np.ndarray) -> np.ndarray:
    return np.r_[0, np.nonzero(np.diff(dayi))[0] + 1]


def portfolio(sv: SlotView, hk: np.ndarray, collect: bool = False):
    """hk: (T', B, 10) held state per slot (B draws). Returns daily (B, ndays) price, funding and
    cost arrays, and if collect (B == 1) per-bar records for reporting.

    12f: target units = h x v / open. A state change, a slot (membership) change or a data stop
    always trades; at a bar opening at 00:00 UTC an open position more than 20% of its target away
    from the target is traded back to it. Costs = |units traded| x price x (fee + slippage)."""
    Tn, B, K = hk.shape
    q = np.zeros((B, K))
    hp = np.zeros((B, K), np.int8)
    pbar, fbar, cbar = np.zeros((Tn, B)), np.zeros((Tn, B)), np.zeros((Tn, B))
    vO = sv.v / np.where(sv.O > 0, sv.O, 1.0)
    dO = sv.NO - sv.O
    Ocs = sv.O * sv.c
    swc = sv.Oold * sv.cold
    tmc = sv.NO * sv.c
    sw_any, term_any = sv.sw.any(axis=1), sv.term.any(axis=1)
    chk = sv.check
    if collect:
        assert B == 1
        rec = {k: np.zeros((Tn, K)) for k in ("pnl", "cin", "cxs", "cxt", "csw")}
        rec.update({k: np.zeros(Tn) for k in ("notional", "gross", "miss")})
    for t in range(Tn):
        ct = np.zeros(B)
        if sw_any[t]:
            k = sv.sw[t]
            cx = np.abs(q[:, k]) * swc[t, k]
            ct += cx.sum(axis=1)
            if collect:
                rec["csw"][t, k] = cx[0]
                rec["notional"][t] += (np.abs(q[:, k]) * sv.Oold[t, k]).sum()
            q[:, k] = 0.0
            hp[:, k] = 0
        h = hk[t]
        chg = h != hp
        if chk[t]:
            w_ = h * sv.v[t]
            upd = chg | ((h != 0) & (np.abs(q * sv.O[t] - w_) > BAND * np.abs(w_)))
        else:
            upd = chg
        nq = np.where(upd, h * vO[t], q)
        dq = np.abs(nq - q)
        ct += (dq * Ocs[t]).sum(axis=1)
        if collect:
            ex = np.where(chg & (hp != 0), np.abs(q) * Ocs[t], 0.0)
            rec["cxs"][t] = ex[0]
            rec["cin"][t] = (dq * Ocs[t] - ex)[0]
            rec["notional"][t] += (dq * sv.O[t]).sum()
        q = nq
        pq = q * dO[t]
        fq = q * sv.F[t]
        pbar[t] = pq.sum(axis=1)
        fbar[t] = -fq.sum(axis=1)
        if collect:
            rec["pnl"][t] = (pq - fq)[0]
            rec["gross"][t] = (np.abs(q) * sv.O[t]).sum()
            rec["miss"][t] = ((h != 0) * sv.M[t]).sum()
        if term_any[t]:
            k = sv.term[t]
            cx = np.abs(q[:, k]) * tmc[t, k]
            ct += cx.sum(axis=1)
            if collect:
                rec["cxt"][t, k] = cx[0]
                rec["notional"][t] += (np.abs(q[:, k]) * sv.NO[t, k]).sum()
            q[:, k] = 0.0
            h = h.copy()
            h[:, k] = 0
        cbar[t] = ct
        hp = h
    st = day_starts(sv.dayi)
    day = lambda x: np.add.reduceat(x, st, axis=0).T  # noqa: E731
    return day(pbar), day(fbar), day(cbar), (rec if collect else None)


def trip_stats(sv: SlotView, hk: np.ndarray, rec: dict) -> dict:
    """Round trips per slot, ending inside E: maximal runs of one symbol in one non-zero state.
    P&L = price + funding - entry and rebalance costs, minus the exit cost when it ends."""
    Tn, K = hk.shape
    body = rec["pnl"] - rec["cin"] - rec["cxt"]
    endc = rec["cxs"] + rec["csw"]
    trips = []
    for k in range(K):
        hs, sy = hk[:, k], sv.sym[:, k]
        chg = np.r_[True, (hs[1:] != hs[:-1]) | (sy[1:] != sy[:-1])]
        rid = np.cumsum(chg) - 1
        starts = np.nonzero(chg)[0]
        sums = np.bincount(rid, weights=body[:, k])
        for r, a in enumerate(starts):
            if hs[a] == 0:
                continue
            e = starts[r + 1] - 1 if r + 1 < len(starts) else Tn - 1
            pnl = sums[r] - (endc[e + 1, k] if e + 1 < Tn else 0.0)
            if sv.inE[e]:
                trips.append(pnl)
    a = np.array(trips)
    gp = float(a[a > 0].sum()) if len(a) else 0.0
    gl = float(-a[a < 0].sum()) if len(a) else 0.0
    return {"round_trips": int(len(a)), "win_rate": float((a > 0).mean()) if len(a) else None,
            "profit_factor": (gp / gl) if gl > 0 else None}


# ============================================================================== orchestration

def c5_held(cfg: Cfg, w: World, ema_runs: dict, sv: SlotView) -> tuple[np.ndarray, np.ndarray, list]:
    """C5 (12e): at each month start select, among the five EMA-cross configurations of the same
    timeframe and direction, the highest trailing net Sharpe (base costs) over the previous W
    calendar months (all months since m0 when fewer exist; the first selection needs 6, or 3 for
    W = 3), using only returns before the month start. Ties go to the faster pair."""
    W = cfg.params[0]
    p = w.p[cfg.tf]
    d0 = p.day[sv.t0]
    any_run = next(iter(ema_runs.values()))
    held = np.zeros_like(any_run["held"])
    warm = np.zeros_like(any_run["warm"])
    picks = []
    need = min(W, 6)
    for i, m in enumerate(w.months):
        if i < need:
            picks.append(None)
            continue
        ms = month_start(m)
        lo = max(ms - pd.DateOffset(months=W), month_start(w.m0))
        a = int(day_num([lo])[0]) - d0
        b = int(day_num([ms])[0]) - d0
        best, bsr = None, -np.inf
        for pair in EMA_GRID:
            r = ema_runs[pair]["net"][a:b]
            sd = r.std() if len(r) else 0.0
            if sd > 0 and r.mean() / sd > bsr:
                best, bsr = pair, r.mean() / sd
        picks.append(best)
        if best is not None:
            rows = p.mon == m
            held[rows] = ema_runs[best]["held"][rows]
            warm[rows] = ema_runs[best]["warm"][rows]
    return held, warm, picks


def compute_all(w: World, cfgs: list[Cfg], outdir: Path | None = None, collect: bool = False,
                progress: bool = False) -> dict:
    """Run every configuration (each C5 after the EMA grid it selects from). {cid: result}."""
    res = {}
    svs = {tf: slot_view(w, tf) for tf in ("1h", "4h", "1d")}
    order = sorted(cfgs, key=lambda c: (c.tf, c.family == "c5"))
    ema_runs: dict = {}
    for i, cfg in enumerate(order):
        t1 = time.time()
        sv = svs[cfg.tf]
        picks = None
        if cfg.family == "c5":
            held, warm, picks = c5_held(cfg, w, ema_runs[(cfg.tf, cfg.ls)], sv)
        else:
            s, wm = states(cfg, w.p[cfg.tf], w.p["1d"])
            held, warm = held_from_state(s, wm, w.p[cfg.tf])
        hk = slot_held(sv, held)
        price, fund, cost, rec = portfolio(sv, hk[:, None, :], collect=collect)
        net = price[0] + fund[0] - cost[0]
        if cfg.family == "ema" and not cfg.veto:
            ema_runs.setdefault((cfg.tf, cfg.ls), {})[cfg.params] = {"net": net, "held": held, "warm": warm}
        r = {"net": net, "picks": picks}
        if collect:
            rows = np.arange(sv.t0, sv.t0 + sv.sym.shape[0])[:, None]
            holdable = sv.alive & warm[rows, sv.sym]
            r.update({"price": price[0], "fund": fund[0], "cost": cost[0], "hk": hk,
                      "holdable": holdable, "rec": rec})
            if outdir is not None:
                save_run(cfg, w, sv, r, outdir)
        res[cfg.cid] = r
        if progress:
            log(f"  {i + 1}/{len(order)} {cfg.cid}  {time.time() - t1:.1f}s")
    return res


def save_run(cfg: Cfg, w: World, sv: SlotView, r: dict, outdir: Path) -> None:
    rec = r["rec"]
    E = sv.inE
    contrib = np.zeros(len(w.syms))
    np.add.at(contrib, sv.sym[E].ravel(), (rec["pnl"] - rec["cin"] - rec["cxs"] - rec["cxt"])[E].ravel())
    np.add.at(contrib, sv.symprev[E].ravel(), -rec["csw"][E].ravel())
    yrs = (w.end_day - w.e0_day) / 365.25
    d0 = w.p[cfg.tf].day[sv.t0]
    a, b = w.e0_day - d0, w.end_day - d0
    # identity check (12k gate 3): per-symbol contributions sum to the portfolio's E-net
    assert abs(contrib.sum() - r["net"][a:b].sum()) < 1e-9, (cfg.cid, contrib.sum(), r["net"][a:b].sum())
    cost_e = float(r["cost"][a:b].sum())
    fee_e = FEE * float(rec["notional"][E].sum())
    meta = {"cid": cfg.cid, "family": cfg.family, "params": list(cfg.params), "tf": cfg.tf,
            "ls": cfg.ls, "veto": cfg.veto, **trip_stats(sv, r["hk"], rec),
            "avg_gross": float(rec["gross"][E].mean()), "time_in_market": float((r["hk"][E] != 0).mean()),
            "turnover_per_year": float(rec["notional"][E].sum() / yrs),
            "price_E": float(r["price"][a:b].sum()), "funding_E": float(r["fund"][a:b].sum()),
            "fee_E": fee_e, "slippage_E": cost_e - fee_e,
            "hl_missing_hours_held": float(rec["miss"][E].sum()),
            "c5_picks": None if r["picks"] is None else [None if x is None else list(x) for x in r["picks"]]}
    np.savez_compressed(outdir / (safe(cfg.cid) + ".npz"), price=r["price"], fund=r["fund"],
                        cost=r["cost"], net=r["net"], contrib=contrib, hk=r["hk"], holdable=r["holdable"])
    (outdir / (safe(cfg.cid) + ".json")).write_text(json.dumps(meta, indent=1), encoding="utf-8")


def world_real() -> World:
    win, uni, syms = read_inputs()
    return build_world(syms, load_1h(syms), load_funding(syms), uni, win)


def bh_config() -> Cfg:
    return Cfg("bh", ("members",), "1d", False)


def run_bh(w: World, outdir: Path | None, collect=True) -> dict:
    """BH (12g): long every member while it is a member, same sizing, band, costs and funding."""
    p = w.p["1d"]
    held = np.where(~np.isnan(p.O), 1, 0).astype(np.int8)
    warm = ~np.isnan(p.O)
    sv = slot_view(w, "1d")
    hk = slot_held(sv, held)
    price, fund, cost, rec = portfolio(sv, hk[:, None, :], collect=collect)
    r = {"net": price[0] + fund[0] - cost[0], "picks": None}
    if collect:
        r.update({"price": price[0], "fund": fund[0], "cost": cost[0], "hk": hk,
                  "holdable": sv.alive & warm[np.arange(sv.t0, sv.t0 + sv.sym.shape[0])[:, None], sv.sym],
                  "rec": rec})
        if outdir is not None:
            save_run(bh_config(), w, sv, r, outdir)
    return r


# ==================================================================================== gates

def daily_E(net: np.ndarray, w: World, tf: str) -> np.ndarray:
    p = w.p[tf]
    d0 = p.day[int(np.searchsorted(p.mon, w.m0))]
    return net[w.e0_day - d0: w.end_day - d0]


def sharpe(x: np.ndarray) -> float:
    sd = x.std()
    return float(x.mean() / sd * np.sqrt(365.0)) if sd > 0 else 0.0


def synthetic_frames(frames: dict, rng: np.random.Generator) -> dict:
    """12k gate 4: a symbol's real 1h bars as ratios to the previous close, scaled by one constant so
    the mean close-to-close ratio is exactly 1, resampled iid from its own history; real first bar."""
    out = {}
    for s, f in frames.items():
        o, h, lo, c = (f[x].to_numpy(dtype=float) for x in ("open", "high", "low", "close"))
        cp = c[:-1]
        ro, rh, rl, rc = o[1:] / cp, h[1:] / cp, lo[1:] / cp, c[1:] / cp
        k = 1.0 / rc.mean()
        idx = rng.integers(0, len(rc), size=len(rc))
        cc = np.empty(len(c))
        cc[0] = c[0]
        cc[1:] = c[0] * np.cumprod(rc[idx] * k)
        g = f.copy()
        g["close"] = cc
        g.loc[g.index[1:], "open"] = cc[:-1] * ro[idx] * k
        g.loc[g.index[1:], "high"] = cc[:-1] * rh[idx] * k
        g.loc[g.index[1:], "low"] = cc[:-1] * rl[idx] * k
        out[s] = g
    return out


def null_seed(frames, uni, win, syms, cfgs, seed) -> dict:
    rng = np.random.default_rng(20261110 + seed)
    w = build_world(syms, synthetic_frames(frames, rng), None, uni, win, zero_cost=True)
    res = compute_all(w, cfgs)
    return {c.cid: sharpe(daily_E(res[c.cid]["net"], w, c.tf)) for c in cfgs}


def gate_null(n_seeds: int = 10, tol: float = 0.55) -> dict:
    win, uni, syms = read_inputs()
    frames = load_1h(syms)
    cfgs, _ = all_configs()
    per = {c.cid: [] for c in cfgs}
    for seed in range(1, n_seeds + 1):
        t1 = time.time()
        for k, v in null_seed(frames, uni, win, syms, cfgs, seed).items():
            per[k].append(v)
        log(f"  null world seed {seed}/{n_seeds}: {time.time() - t1:.0f}s")
    means = {k: float(np.mean(v)) for k, v in per.items()}
    bad = {k: m for k, m in means.items() if abs(m) > tol}
    return {"seeds": n_seeds, "tolerance": tol, "pass": not bad, "fails": bad,
            "max_abs_mean": max(abs(m) for m in means.values()),
            "mean_of_means": float(np.mean(list(means.values()))),
            "sd_of_seed_sharpes_median": float(np.median([np.std(v) for v in per.values()])),
            "per_config_mean": means}


def causality_cut(cut, frames, funding, uni, win, syms, cfgs, full, full_picks, w_full, series):
    """One cut: everything computed on data truncated at the cut must equal the full-data values for
    every bar that closes at or before the cut (states, warm masks), every day that starts before it
    (sizing) and every month that starts at or before it (membership, C5 selections)."""
    from backtest.a12_data import membership_rows
    fails = []
    tfr = {s: f[f["timestamp"] < cut] for s, f in frames.items()}
    fund_c = {s: (b[b["timestamp"] < cut], None if hl is None else hl[hl["timestamp"] < cut])
              for s, (b, hl) in funding.items()}
    mstarts = pd.to_datetime(uni["month"]).dt.tz_localize("UTC")
    uni_c = uni[mstarts <= cut]
    wc = build_world(syms, tfr, fund_c, uni_c, win, grid_end=cut.ceil("D"))
    for c in cfgs:
        if c.family == "c5":
            continue
        p = w_full.p[c.tf]
        code_c = state_code(*states(c, wc.p[c.tf], wc.p["1d"]))
        n = min(int(np.searchsorted(p.times + pd.Timedelta(hours=TF_H[c.tf]), cut, side="right")),
                code_c.shape[0])
        if not np.array_equal(full[c.cid][:n], code_c[:n]):
            fails.append(c.cid)
    dcut = int(day_num([cut.floor("D")])[0]) - w_full.day0
    a, b = w_full.sigma[:dcut + 1], wc.sigma[:dcut + 1]
    if not (a.shape == b.shape and np.array_equal(np.isnan(a), np.isnan(b))
            and np.array_equal(a[~np.isnan(a)], b[~np.isnan(b)])):
        fails.append("sizing_sigma")
    # membership recomputed from daily volume truncated at the cut (a day counts once it has closed)
    ser_c = {s: x[x.index + DAY <= cut] for s, x in series.items()}
    months = pd.date_range(pd.Timestamp("2019-10-01", tz="UTC"), cut.floor("D"), freq="MS")
    rows, _, _ = membership_rows(ser_c, months)
    got = pd.DataFrame(rows)
    exp = uni[mstarts <= cut]
    if not (len(got) == len(exp) and list(got["symbol"]) == list(exp["symbol"])
            and list(got["month"].astype(str)) == list(exp["month"].astype(str))):
        fails.append("membership")
    resc = compute_all(wc, [c for c in cfgs if c.family in ("ema", "c5")])
    n_m = sum(1 for m in w_full.months if month_start(m) <= cut)
    for c in cfgs:
        if c.family == "c5" and full_picks[c.cid][:n_m] != resc[c.cid]["picks"][:n_m]:
            fails.append(c.cid + " (selection)")
    return fails


def state_code(s: np.ndarray, warm: np.ndarray) -> np.ndarray:
    """One int8 per bar and symbol: 0 not warm, else state + 3 (2 short, 3 flat, 4 long)."""
    return np.where(warm, s.astype(np.int8) + 3, 0).astype(np.int8)


def peak_mb() -> float:
    try:
        import psutil
        mi = psutil.Process().memory_info()
        return getattr(mi, "peak_wset", mi.rss) / 2**20
    except Exception:  # noqa: BLE001
        return float("nan")


def causality_setup():
    from backtest.a12_data import load_daily_volume
    win, uni, syms = read_inputs()
    frames, funding = load_1h(syms), load_funding(syms)
    cfgs, _ = all_configs()
    w = build_world(syms, frames, funding, uni, win)
    full = {c.cid: state_code(*states(c, w.p[c.tf], w.p["1d"])) for c in cfgs if c.family != "c5"}
    resf = compute_all(w, [c for c in cfgs if c.family in ("ema", "c5")])
    picks = {c.cid: resf[c.cid]["picks"] for c in cfgs if c.family == "c5"}
    return win, uni, syms, frames, funding, cfgs, w, full, picks, load_daily_volume()


def gate_causality(n_cuts: int = 20) -> dict:
    t1 = time.time()
    win, uni, syms, frames, funding, cfgs, w, full, picks, series = causality_setup()
    log(f"  full-data states and C5 selections: {time.time() - t1:.0f}s")
    rng = np.random.default_rng(42)
    e0 = pd.Timestamp(win["E0"], tz="UTC")
    span = int((CUTOFF - e0) / HOUR)
    cuts = sorted(e0 + HOUR * int(x) for x in rng.integers(24, span - 24, size=n_cuts))
    allf = []
    for i, cut in enumerate(cuts):
        t1 = time.time()
        f = causality_cut(cut, frames, funding, uni, win, syms, cfgs, full, picks, w, series)
        allf += [{"cut": str(cut), "what": x} for x in f]
        log(f"  causality cut {i + 1}/{len(cuts)} at {cut}: {len(f)} fails, {time.time() - t1:.0f}s")
    return {"cuts": [str(c) for c in cuts], "pass": not allf, "n_fails": len(allf), "fails": allf[:100]}


# ================================================================================== placebo

def spells_of(holdable: np.ndarray, sym: np.ndarray, inE: np.ndarray) -> list[tuple[int, int, int]]:
    """Holdable spells inside E per slot: (slot, start, end_inclusive) with one symbol throughout."""
    out = []
    ok = holdable & inE[:, None]
    for k in range(ok.shape[1]):
        o, s = ok[:, k], sym[:, k]
        brk = np.r_[True, (o[1:] != o[:-1]) | (s[1:] != s[:-1])]
        starts = np.nonzero(brk)[0]
        ends = np.r_[starts[1:] - 1, len(o) - 1]
        out += [(k, a, e) for a, e in zip(starts, ends) if o[a]]
    return out


def placebo_draws(hk: np.ndarray, spells: list, B: int, rng: np.random.Generator) -> np.ndarray:
    """12g: inside each holdable spell, run lengths are permuted at random within each state; the
    sequence of states is kept. Outside spells the placebo holds nothing. Returns (T', B, 10)."""
    out = np.zeros((hk.shape[0], B, hk.shape[1]), np.int8)
    for k, a, e in spells:
        seg = hk[a:e + 1, k]
        starts = np.r_[0, np.nonzero(np.diff(seg))[0] + 1]
        lens = np.diff(np.r_[starts, len(seg)])
        st = seg[starts]
        Lm = np.tile(lens, (B, 1))
        for val in (-1, 0, 1):
            idx = np.nonzero(st == val)[0]
            if len(idx) > 1:
                Lm[:, idx] = lens[idx][np.argsort(rng.random((B, len(idx))), axis=1)]
        marks = np.zeros((B, len(seg)), np.int32)
        if len(lens) > 1:
            np.add.at(marks, (np.repeat(np.arange(B), len(lens) - 1),
                              np.cumsum(Lm, axis=1)[:, :-1].ravel()), 1)
        out[a:e + 1, :, k] = st[np.cumsum(marks, axis=1)].T
    return out


def run_placebo(n_draws: int = 1000, chunk: int = 500) -> None:
    w = world_real()
    cfgs, _ = all_configs()
    rdir, pdir = OUT / "runs", OUT / "placebo"
    pdir.mkdir(parents=True, exist_ok=True)
    svs = {tf: slot_view(w, tf) for tf in ("1h", "4h", "1d")}
    for i, c in enumerate(cfgs):
        f = pdir / (safe(c.cid) + ".npy")
        if f.exists():
            continue
        t1 = time.time()
        z = np.load(rdir / (safe(c.cid) + ".npz"))
        sv = svs[c.tf]
        sp = spells_of(z["holdable"], sv.sym, sv.inE)
        rng = np.random.default_rng(20261110 + i)
        srs = []
        for b0 in range(0, n_draws, chunk):
            nb = min(chunk, n_draws - b0)
            price, fund, cost, _ = portfolio(sv, placebo_draws(z["hk"], sp, nb, rng))
            net = price + fund - cost
            srs += [sharpe(daily_E(net[b], w, c.tf)) for b in range(nb)]
        np.save(f, np.array(srs))
        log(f"  placebo {i + 1}/{len(cfgs)} {c.cid}: {time.time() - t1:.0f}s")


# ===================================================================================== main

def gates_passed() -> bool:
    for g in ("gate_causality.json", "gate_null.json"):
        p = OUT / g
        if not p.exists() or not json.loads(p.read_text(encoding="utf-8"))["pass"]:
            return False
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["timing", "gates", "causality", "null", "run", "placebo"])
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--cuts", type=int, default=20)
    a = ap.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    if a.cmd == "timing":
        win, uni, syms = read_inputs()
        frames = load_1h(syms)
        cfgs, veto = all_configs()
        t1 = time.time()
        null_seed(frames, uni, win, syms, cfgs, seed=999)
        t_null = time.time() - t1
        t1 = time.time()
        setup = causality_setup()
        t_setup = time.time() - t1
        win, uni, syms, frames, funding, cfgs, w, full, picks, series = setup
        mid = pd.Timestamp(win["E0"], tz="UTC") + (CUTOFF - pd.Timestamp(win["E0"], tz="UTC")) / 2
        t1 = time.time()
        causality_cut(mid.floor("h"), frames, funding, uni, win, syms, cfgs, full, picks, w, series)
        t_cut = time.time() - t1
        sv = slot_view(w, "1h")
        hk = np.zeros((sv.sym.shape[0], 500, NSLOT), np.int8)
        t1 = time.time()
        portfolio(sv, hk)
        t_pl = time.time() - t1
        log(json.dumps({"null_seed_s": round(t_null), "causality_setup_s": round(t_setup),
                        "causality_cut_mid_s": round(t_cut), "placebo_chunk500_1h_s": round(t_pl, 1),
                        "peak_working_set_mb": round(peak_mb())}))
    if a.cmd in ("gates", "causality"):
        t1 = time.time()
        g = gate_causality(a.cuts)
        (OUT / "gate_causality.json").write_text(json.dumps(g, indent=1), encoding="utf-8")
        log(f"gate 1 causality: {'PASS' if g['pass'] else 'FAIL'} ({g['n_fails']} fails), {time.time() - t1:.0f}s, "
            f"peak {peak_mb():.0f} MB")
    if a.cmd in ("gates", "null"):
        t1 = time.time()
        g = gate_null(a.seeds)
        (OUT / "gate_null.json").write_text(json.dumps(g, indent=1), encoding="utf-8")
        log(f"gate 4 null world: {'PASS' if g['pass'] else 'FAIL'}; max |mean Sharpe| "
            f"{g['max_abs_mean']:.3f} (tolerance {g['tolerance']}), {len(g['fails'])} fails, "
            f"{time.time() - t1:.0f}s, peak {peak_mb():.0f} MB")
    if a.cmd == "run":
        if not gates_passed():
            sys.exit("refusing to run: a 12k gate result is missing or did not pass")
        w = world_real()
        main_c, veto = all_configs()
        outdir = OUT / "runs"
        outdir.mkdir(parents=True, exist_ok=True)
        t1 = time.time()
        compute_all(w, main_c + veto, outdir, collect=True, progress=True)
        run_bh(w, outdir)
        log(f"run: {len(main_c) + len(veto) + 1} runs written to {outdir}, {time.time() - t1:.0f}s")
    if a.cmd == "placebo":
        if not gates_passed():
            sys.exit("refusing to run: a 12k gate result is missing or did not pass")
        run_placebo()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
