"""Amendment 11e: the placebo gate for the same-time cross-sectional baseline. TRAIN only.

Synthetic prices, per coin and hour: log return = beta_c x m(tau) + eps, where
  m(tau)      the real equal-weight 1h log return of the in-universe coins;
  beta_c      the coin's real DAILY beta on the daily sum of m (1h betas of thin coins are biased
              toward zero by stale prices);
  eps         sigma_c(day) x z in the log world, or sigma_c(day) x z - sigma_c(day)^2 / 2 in the
              simple world, with z iid N(0, 1) keyed by (seed, coin) and sigma_c(day) the coin's
              real hourly residual SD that UTC day.
No predictability by construction. Real bar timestamps, real volumes and real universe membership
are kept. The real triggers of experiments 4 and 7 run on synthetic 4h bars; experiment 10 is a
calibrated price proxy (an approximation). Each world gates its own return space. The exactly known
zero-mean shock part of every position's return is used as a control variate.

  python -m backtest.amend11_placebo skeleton              real-data skeleton (once)
  python -m backtest.amend11_placebo calibrate             exp-10 proxy on seed 0, both worlds
  python -m backtest.amend11_placebo run --seeds 1-5 [--beta1]
  python -m backtest.amend11_placebo pilot                 seeds needed (S) from seeds 1-5
  python -m backtest.amend11_placebo gate                  decision on seeds 1..S

Outputs go to backtest/output/amend11/ (gitignored). Seed 0 is calibration only and is never
gated. 11c (the fallback) is computed in the same pass, but written only under sealed/, which is
read only if 11b fails.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
import zlib

import numpy as np
import pandas as pd

from backtest import xs_baseline as xs
from backtest.event_study import (DATA_ROOT, HOLDOUT_START, OUTPUT_ROOT, TRAIN_START, index_ms,
                                  load_tf)
from backtest.signals import breakout_retest_4h as BR
from backtest.signals import trend_pullback_4h as TP

OUT = OUTPUT_ROOT / "amend11"
SEALED = OUT / "sealed"
H1, H4, DAY = 3_600_000, 14_400_000, 86_400_000
GAP = {"1h": 180 * 60_000, "4h": 240 * 60_000}
MIN_VOL = 500_000.0
HSET = ["24h", "48h", "72h"]
WORLDS = ("log", "simple")
GATE_BAND = 0.0005                 # +-0.05%
SD_TARGET = 0.00025                # half the band (seed-count formula)
T975_4 = 2.7764451051977987        # t(0.975, 4)
S_MAX = 30
# geometry: (tf, trigger, direction, registered horizons, de-overlap hours, D hours)
GEOMS = {
    "exp4": ("4h", "tp", "long", ["24h", "48h", "72h"], 72, 200),
    "exp7": ("4h", "br", "long", ["24h", "48h"], 48, 768),
    "exp10L": ("1h", "proxyL", "long", ["24h", "48h", "72h"], 72, 72),
    "exp10S": ("1h", "proxyS", "short", ["24h", "48h", "72h"], 72, 72),
}
REAL_RUNS = {"exp4": "trend_pullback_4h/20260728_104532Z",
             "exp7": "breakout_retest_4h/20261103_035509Z",
             "exp10L": "funding_carry_long/20261109_124435Z",
             "exp10S": "funding_carry_short/20261109_124503Z"}
CAL_TARGET = {"exp10L": (3139, -0.032456), "exp10S": (970, 0.026178)}   # count, mean move


def _crc(coin: str) -> int:
    return zlib.crc32(coin.encode("utf-8"))


# ------------------------------------------------------------------ skeleton (real data, once)

def build_skeleton() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    coins = sorted(p.stem for p in (DATA_ROOT / "5m").glob("*.parquet"))
    lat1 = xs.lattice(TRAIN_START, HOLDOUT_START, H1)
    lat4 = xs.lattice(TRAIN_START, HOLDOUT_START, H4)
    days = xs.lattice(TRAIN_START, HOLDOUT_START, DAY)
    arr = {"coins": np.array(coins), "lat1": lat1, "lat4": lat4, "days": days}
    t0 = time.time()
    for coin in coins:
        df5 = load_tf(coin, "5m", HOLDOUT_START)
        d1 = load_tf(coin, "1h", HOLDOUT_START)
        d4 = load_tf(coin, "4h", HOLDOUT_START)
        arr[f"{coin}|vol1"] = xs.volume_at(df5, lat1 + H1).astype(np.float32)
        arr[f"{coin}|vol4"] = xs.volume_at(df5, lat4 + H4).astype(np.float32)
        arr[f"{coin}|volD"] = xs.volume_at(df5, days + DAY).astype(np.float32)
        if d1 is not None and len(d1):
            d1 = d1[d1.index >= TRAIN_START]
            arr[f"{coin}|t1"] = index_ms(d1.index)
            arr[f"{coin}|o1"] = d1["open"].to_numpy(dtype=float)
            arr[f"{coin}|c1"] = d1["close"].to_numpy(dtype=float)
        if d4 is not None and len(d4):
            d4 = d4[d4.index >= TRAIN_START]
            arr[f"{coin}|t4"] = index_ms(d4.index)
            arr[f"{coin}|v4"] = d4["volume"].to_numpy(dtype=float)
        del df5, d1, d4
    np.savez(OUT / "skeleton.npz", **arr)
    print(f"skeleton: {len(coins)} coins in {time.time() - t0:.0f}s -> {OUT / 'skeleton.npz'}")


class Skeleton:
    def __init__(self):
        z = np.load(OUT / "skeleton.npz", allow_pickle=False)
        self.z = z
        self.coins = [str(c) for c in z["coins"]]
        self.lat1, self.lat4, self.days = z["lat1"], z["lat4"], z["days"]

    def get(self, coin: str, key: str):
        k = f"{coin}|{key}"
        return self.z[k] if k in self.z.files else None


# ------------------------------------------------------------------ real factors

class Factors:
    """m(tau), beta_c (daily), sigma_c(day) from REAL data; used only to build the placebo."""

    def __init__(self, sk: Skeleton):
        L1, C, ND = len(sk.lat1), len(sk.coins), len(sk.days)
        R = np.full((L1, C), np.nan)
        U = np.zeros((L1, C), bool)
        dclose = np.full((ND, C), np.nan)
        for j, coin in enumerate(sk.coins):
            U[:, j] = np.nan_to_num(sk.get(coin, "vol1"), nan=-1) >= MIN_VOL
            t1, c1 = sk.get(coin, "t1"), sk.get(coin, "c1")
            if t1 is None or len(t1) < 2:
                continue
            pos = (t1 - sk.lat1[0]) // H1
            cons = np.diff(t1) == H1
            r = np.log(c1[1:] / c1[:-1])
            R[pos[1:][cons], j] = r[cons]
            close_t = t1 + H1
            k = np.searchsorted(close_t, sk.days + DAY, side="right") - 1
            ok = (k >= 0) & (close_t[np.clip(k, 0, None)] > sk.days)
            dclose[ok, j] = c1[k[ok]]
        ok = U & ~np.isnan(R)
        cnt = ok.sum(axis=1)
        self.m = np.where(cnt > 0, np.where(ok, R, 0.0).sum(axis=1) / np.maximum(cnt, 1), 0.0)
        hours_per_day = L1 // ND
        mD = self.m.reshape(ND, hours_per_day).sum(axis=1)
        with np.errstate(invalid="ignore", divide="ignore"):
            rD = np.vstack([np.full((1, C), np.nan), np.log(dclose[1:] / dclose[:-1])])
        self.beta = np.ones(C)
        for j in range(C):
            v = ~np.isnan(rD[:, j])
            if v.sum() >= 20 and np.var(mD[v]) > 0:
                x, y = mD[v], rD[v, j]
                self.beta[j] = np.mean((x - x.mean()) * (y - y.mean())) / np.var(x)
        res = R - self.beta[None, :] * self.m[:, None]
        res3 = res.reshape(ND, hours_per_day, C)
        n_ok = (~np.isnan(res3)).sum(axis=1)
        with np.errstate(invalid="ignore"):
            sd_day = np.nanstd(res3, axis=1, ddof=1)
            sd_all = np.nanstd(res, axis=0, ddof=1)
        sd_all = np.where(np.isfinite(sd_all), sd_all, 0.01)
        self.sigma = np.where((n_ok >= 6) & np.isfinite(sd_day), sd_day, sd_all[None, :])
        self.cumM = np.concatenate([[0.0], np.cumsum(self.m)])


# ------------------------------------------------------------------ synthetic coin

class SynCoin:
    pass


def synth_coin(j: int, coin: str, sk: Skeleton, F: Factors, world: str, seed: int,
               beta1: bool) -> SynCoin | None:
    t1 = sk.get(coin, "t1")
    if t1 is None or not len(t1):
        return None
    pos = (t1 - sk.lat1[0]) // H1
    i0, i1 = int(pos[0]), int(pos[-1])
    nh = i1 - i0 + 1
    rng = np.random.default_rng([seed, _crc(coin), 11])
    z = rng.standard_normal(nh)
    day = (sk.lat1[i0:i1 + 1] - sk.lat1[0]) // DAY
    sd = F.sigma[day, j]
    eps = sd * z if world == "log" else sd * z - 0.5 * sd * sd
    b = 1.0 if beta1 else F.beta[j]
    inc = b * F.m[i0:i1 + 1] + eps
    p_end = math.log(float(sk.get(coin, "o1")[0])) + np.cumsum(inc)
    p_start = p_end - inc
    k = pos - i0
    o, c = np.exp(p_start[k]), np.exp(p_end[k])
    sub = rng.standard_normal((len(k), 12)) * (sd[k] / math.sqrt(12.0))[:, None]
    w = np.cumsum(sub, axis=1)
    frac = np.arange(1, 13) / 12.0
    br = w - frac[None, :] * (w[:, -1:] - inc[k][:, None])
    hi = np.maximum(o * np.exp(np.maximum(br.max(axis=1), 0.0)), np.maximum(o, c))
    lo = np.minimum(o * np.exp(np.minimum(br.min(axis=1), 0.0)), np.minimum(o, c))
    s = SynCoin()
    s.i0 = i0
    s.cumE = np.concatenate([[0.0], np.cumsum(eps)])
    s.p_start, s.p_end = p_start, p_end
    idx1 = pd.DatetimeIndex(pd.to_datetime(t1, unit="ms", utc=True))
    s.df1 = pd.DataFrame({"open": o, "high": hi, "low": lo, "close": c}, index=idx1)
    s.hopen1 = pos.astype(np.int64)          # price-defining hours of each 1h bar
    s.hclose1 = pos.astype(np.int64)
    s.df4 = None
    t4, v4 = sk.get(coin, "t4"), sk.get(coin, "v4")
    if t4 is not None and len(t4):
        bucket = (t1 - sk.lat4[0]) // H4
        b4 = (t4 - sk.lat4[0]) // H4
        ub, first = np.unique(bucket, return_index=True)
        last = np.r_[first[1:] - 1, len(bucket) - 1]
        hb = np.full(len(sk.lat4), -np.inf)
        lb = np.full(len(sk.lat4), np.inf)
        np.maximum.at(hb, bucket, hi)
        np.minimum.at(lb, bucket, lo)
        loc = np.searchsorted(ub, b4)
        has = (loc < len(ub)) & (ub[np.clip(loc, 0, len(ub) - 1)] == b4)
        f_i, l_i = first[loc[has]], last[loc[has]]
        idx4 = pd.DatetimeIndex(pd.to_datetime(t4[has], unit="ms", utc=True))
        s.df4 = pd.DataFrame({"open": o[f_i], "high": hb[b4[has]], "low": lb[b4[has]],
                              "close": c[l_i], "volume": v4[has]}, index=idx4)
        s.hopen4 = pos[f_i].astype(np.int64)
        s.hclose4 = pos[l_i].astype(np.int64)
    s.trail72 = np.full(len(t1), np.nan)                  # at each 1h bar's close
    kk = k - 72
    okk = kk >= 0
    s.trail72[okk] = p_end[k[okk]] - p_end[kk[okk]]
    rng2 = np.random.default_rng([seed, _crc(coin), 12])
    s.uL, s.uS = rng2.random(len(t1)), rng2.random(len(t1))
    return s


def into_entry_72h(s: SynCoin, entry_hour: np.ndarray) -> np.ndarray:
    """log(open at entry / open 72h earlier) on the synthetic path (NaN before the coin's start)."""
    a = entry_hour - s.i0
    b = a - 72
    out = np.full(len(a), np.nan)
    ok = (b >= 0) & (a < len(s.p_start))
    out[ok] = s.p_start[a[ok]] - s.p_start[b[ok]]
    return out


def window_terms(s: SynCoin, cols: xs.CoinColumns, h: str, tf: str, cumM: np.ndarray):
    """Shock sum S and market log return M over each lattice position's realised window."""
    hopen = s.hopen1 if tf == "1h" else s.hopen4
    hclose = s.hclose1 if tf == "1h" else s.hclose4
    L = len(cols.ent)
    S = np.full(L, np.nan)
    M = np.full(L, np.nan)
    v = cols.valid[h]
    if not v.any():
        return S, M
    a = hopen[cols.ent_idx[v]]
    b = hclose[cols.exit_idx[h][v]]
    S[v] = s.cumE[b - s.i0 + 1] - s.cumE[a - s.i0]
    M[v] = cumM[b + 1] - cumM[a]
    return S, M


# ------------------------------------------------------------------ one world

def delist_ms(t: np.ndarray | None, bar_ms: int) -> int | None:
    if t is None or not len(t):
        return None
    return xs.delist_close_ms(int(t[-1]), bar_ms, HOLDOUT_START)


def build_world(sk: Skeleton, F: Factors, world: str, seed: int, beta1: bool,
                params: dict | None, geoms: tuple = tuple(GEOMS)) -> dict:
    """Generate one synthetic world and collect panels, firing masks, events and CV terms."""
    C = len(sk.coins)
    start_ms = int(TRAIN_START.value // 10**6)
    need1 = any(GEOMS[g][0] == "1h" for g in geoms)
    need4 = any(GEOMS[g][0] == "4h" for g in geoms)
    P1 = xs.Panel(sk.lat1, sk.coins, HSET, H1) if need1 else None
    P4 = xs.Panel(sk.lat4, sk.coins, HSET, H4) if need4 else None
    S1 = {h: np.full((len(sk.lat1), C), np.nan) for h in HSET} if need1 else None
    M1 = {h: np.full((len(sk.lat1), C), np.nan) for h in HSET} if need1 else None
    S4 = {h: np.full((len(sk.lat4), C), np.nan) for h in HSET} if need4 else None
    M4 = {h: np.full((len(sk.lat4), C), np.nan) for h in HSET} if need4 else None
    fire = {g: np.zeros((len(sk.lat1 if GEOMS[g][0] == "1h" else sk.lat4), C), bool)
            for g in geoms}
    events = {g: [] for g in geoms}        # (row, col, move into entry)
    dp = xs.DailyPanel(sk.days, sk.coins)
    for j, coin in enumerate(sk.coins):
        s = synth_coin(j, coin, sk, F, world, seed, beta1)
        if s is None:
            dp.put(j, np.full(len(sk.days), np.nan), np.zeros(len(sk.days), bool))
            continue
        dp.put(j, xs.daily_closes(s.df1, sk.days),
               np.nan_to_num(sk.get(coin, "volD"), nan=-1) >= MIN_VOL)
        c1 = c4 = None
        if need1:
            c1 = xs.coin_columns(s.df1, None, None, sk.lat1, H1, GAP["1h"], HSET, MIN_VOL,
                                 delist_ms(sk.get(coin, "t1"), H1), False,
                                 vol_at_decision=sk.get(coin, "vol1"))
            P1.put(j, c1)
            for h in HSET:
                S1[h][:, j], M1[h][:, j] = window_terms(s, c1, h, "1h", F.cumM)
        if need4 and s.df4 is not None:
            c4 = xs.coin_columns(s.df4, None, None, sk.lat4, H4, GAP["4h"], HSET, MIN_VOL,
                                 delist_ms(sk.get(coin, "t4"), H4), False,
                                 vol_at_decision=sk.get(coin, "vol4"))
            P4.put(j, c4)
            for h in HSET:
                S4[h][:, j], M4[h][:, j] = window_terms(s, c4, h, "4h", F.cumM)
        for g in geoms:
            tf, trig, _, _, dedup_h, _ = GEOMS[g]
            if tf == "4h":
                if c4 is None:
                    continue
                sig = (TP.compute(None, None, s.df4) if trig == "tp"
                       else BR.compute(None, None, s.df4))
                raw = xs.firing_on_lattice(s.df4, sig.to_numpy(dtype=bool), sk.lat4)
                cols, lat, hmap = c4, sk.lat4, None
            else:
                p = params[world][g]
                if trig == "proxyL":
                    f = (s.trail72 <= p["q"]) & (s.uL < p["p"])
                else:
                    f = (s.trail72 >= p["q"]) & (s.uS < p["p"])
                raw = xs.firing_on_lattice(s.df1, f, sk.lat1)
                cols, lat = c1, sk.lat1
            fire[g][:, j] = raw & cols.uni
            ev = xs.select_events(raw, cols, lat, start_ms, int(dedup_h * H1))
            if len(ev):
                entry_hour = (cols.ent_ms[ev] - sk.lat1[0]) // H1
                mv = into_entry_72h(s, entry_hour)
                events[g].extend(zip(ev.tolist(), [j] * len(ev), mv.tolist()))
        del s
    dp.finish()
    return {"P1": P1, "P4": P4, "S1": S1, "M1": M1, "S4": S4, "M4": M4, "fire": fire,
            "events": events, "dp": dp}


def score_world(W: dict, F: Factors, world: str, beta1: bool, geoms: tuple = tuple(GEOMS)):
    """Per geometry and horizon: event count, mean raw and adjusted diff for 11b and 11c."""
    beta_true = np.ones(len(F.beta)) if beta1 else F.beta
    prim, fall = {}, {}
    for g in geoms:
        tf, _, direction, hs, _, d_h = GEOMS[g]
        P = W["P1"] if tf == "1h" else W["P4"]
        Sm = W["S1"] if tf == "1h" else W["S4"]
        Mm = W["M1"] if tf == "1h" else W["M4"]
        ev = W["events"][g]
        ev_t = np.array([e[0] for e in ev], dtype=np.int64)
        ev_c = np.array([e[1] for e in ev], dtype=np.int64)
        moves = np.array([e[2] for e in ev], dtype=float)
        sign = 1.0 if direction == "long" else -1.0
        bh, used = xs.fallback_beta(W["dp"], P.lat[ev_t] if len(ev_t) else ev_t, ev_c,
                                    int(d_h * H1)) if len(ev_t) else (np.ones(0), np.zeros(0, bool))
        prim[g] = {"n_events": int(len(ev)), "mean_move_into_entry": float(np.nanmean(moves))
                   if len(ev) else None}
        fall[g] = {"beta_from_ols": float(used.mean()) if len(used) else None}
        for h in hs:
            r = xs.returns(P, h, direction, world, False)
            if world == "log":
                cv = sign * Sm[h]
            else:
                cv = sign * np.exp(beta_true[None, :] * Mm[h]) * (np.exp(Sm[h]) - 1.0)
            elig = P.uni & P.ent & P.valid[h] & ~W["fire"][g]
            n = elig.sum(axis=1)
            with np.errstate(invalid="ignore", divide="ignore"):
                base_r = np.where(n >= xs.N_MIN, np.where(elig, r, 0.0).sum(axis=1) / np.maximum(n, 1),
                                  np.nan)
                base_cv = np.where(n >= xs.N_MIN, np.where(elig, cv, 0.0).sum(axis=1)
                                   / np.maximum(n, 1), np.nan)
            if not len(ev_t):
                prim[g][h] = fall[g][h] = {"n": 0}
                continue
            r_ev, cv_ev = r[ev_t, ev_c], cv[ev_t, ev_c]
            br_, bc_ = base_r[ev_t], base_cv[ev_t]
            ok = np.isfinite(r_ev) & np.isfinite(br_) & np.isfinite(cv_ev) & np.isfinite(bc_)
            raw = r_ev - br_
            adj = raw - (cv_ev - bc_)
            raw_b = r_ev - bh * br_
            adj_b = raw_b - (cv_ev - bh * bc_)
            prim[g][h] = {"n": int(ok.sum()), "raw": float(raw[ok].mean()) if ok.any() else None,
                          "adj": float(adj[ok].mean()) if ok.any() else None}
            fall[g][h] = {"n": int(ok.sum()), "raw": float(raw_b[ok].mean()) if ok.any() else None,
                          "adj": float(adj_b[ok].mean()) if ok.any() else None}
    return prim, fall


# ------------------------------------------------------------------ calibration (seed 0)

def _count_and_move(Wc: list, q: float, p: float, short: bool, start_ms: int) -> tuple[int, float]:
    n, tot = 0, 0.0
    for d in Wc:
        f = (d["trail"] >= q) if short else (d["trail"] <= q)
        f &= d["u"] < p
        raw = xs.firing_on_lattice(d["df1"], f, d["lat"])
        ev = xs.select_events(raw, d["cols"], d["lat"], start_ms, 72 * H1)
        if len(ev):
            mv = d["move"](ev)
            ok = ~np.isnan(mv)
            n += len(ev)
            tot += float(mv[ok].sum())
    return n, (tot / n if n else float("nan"))


def calibrate() -> None:
    sk = Skeleton()
    F = Factors(sk)
    start_ms = int(TRAIN_START.value // 10**6)
    out = {}
    for world in WORLDS:
        Wc_L, Wc_S = [], []
        for j, coin in enumerate(sk.coins):
            s = synth_coin(j, coin, sk, F, world, 0, False)
            if s is None:
                continue
            c1 = xs.coin_columns(s.df1, None, None, sk.lat1, H1, GAP["1h"], ["24h"], MIN_VOL,
                                 delist_ms(sk.get(coin, "t1"), H1), False,
                                 vol_at_decision=sk.get(coin, "vol1"))
            ent_ms = c1.ent_ms

            def mover(ev, s=s, ent_ms=ent_ms):
                return into_entry_72h(s, (ent_ms[ev] - sk.lat1[0]) // H1)
            base = {"trail": s.trail72, "df1": s.df1, "lat": sk.lat1, "cols": c1, "move": mover}
            Wc_L.append({**base, "u": s.uL})
            Wc_S.append({**base, "u": s.uS})
        out[world] = {}
        for g, Wc, short in (("exp10L", Wc_L, False), ("exp10S", Wc_S, True)):
            n_t, mv_t = CAL_TARGET[g]
            allt = np.concatenate([d["trail"] for d in Wc])
            allt = allt[~np.isnan(allt)]
            p = 1.0
            for _ in range(3):
                # q from the mean move (monotone in q), then p from the count (monotone in p).
                # The bracket spans the whole distribution: the real events' pre-entry moves are
                # mild next to the synthetic 72h spread, so q can sit on either side of the median.
                lo_q, hi_q = np.quantile(allt, 0.001), np.quantile(allt, 0.999)
                for _ in range(16):
                    q = 0.5 * (lo_q + hi_q)
                    _, mv = _count_and_move(Wc, q, p, short, start_ms)
                    if short:                      # move rises with q
                        lo_q, hi_q = (q, hi_q) if mv < mv_t else (lo_q, q)
                    else:                          # move falls as q falls
                        lo_q, hi_q = (lo_q, q) if mv > mv_t else (q, hi_q)
                q = 0.5 * (lo_q + hi_q)
                lo_p, hi_p = 1e-4, 1.0
                for _ in range(16):
                    p = 0.5 * (lo_p + hi_p)
                    n, _ = _count_and_move(Wc, q, p, short, start_ms)
                    if n > n_t:
                        hi_p = p
                    else:
                        lo_p = p
                p = 0.5 * (lo_p + hi_p)
            n, mv = _count_and_move(Wc, q, p, short, start_ms)
            out[world][g] = {"q": float(q), "p": float(p), "count_seed0": n, "move_seed0": mv,
                             "target_count": n_t, "target_move": mv_t}
            print(f"  {world:<6} {g}: q {q:+.5f} p {p:.4f} -> seed-0 count {n} (target {n_t}), "
                  f"move {mv * 100:+.3f}% (target {mv_t * 100:+.3f}%)", flush=True)
    (OUT / "calibration.json").write_text(json.dumps(out, indent=1), encoding="utf-8")


# ------------------------------------------------------------------ runs

def run_seeds(seeds: list[int], beta1: bool) -> None:
    sk = Skeleton()
    F = Factors(sk)
    params = json.loads((OUT / "calibration.json").read_text(encoding="utf-8"))
    SEALED.mkdir(parents=True, exist_ok=True)
    tag = "b1" if beta1 else "bc"
    for seed in seeds:
        if seed == 0:
            raise SystemExit("seed 0 is calibration only (amendment 11e)")
        for world in WORLDS:
            f = OUT / f"run_{tag}_{world}_s{seed}.json"
            if f.exists():
                print(f"  {f.name} exists, skipped", flush=True)
                continue
            t0 = time.time()
            W = build_world(sk, F, world, seed, beta1, params)
            prim, fall = score_world(W, F, world, beta1)
            del W
            f.write_text(json.dumps(prim, indent=1), encoding="utf-8")
            (SEALED / f.name).write_text(json.dumps(fall, indent=1), encoding="utf-8")
            print(f"  {f.name}: {time.time() - t0:.0f}s  " + "  ".join(
                f"{g} n={prim[g]['n_events']}" for g in GEOMS), flush=True)


def _cells(beta1: bool, seeds: list[int], sealed: bool = False):
    tag = "b1" if beta1 else "bc"
    root = SEALED if sealed else OUT
    A = {}
    for world in WORLDS:
        for seed in seeds:
            d = json.loads((root / f"run_{tag}_{world}_s{seed}.json").read_text(encoding="utf-8"))
            for g, (_, _, _, hs, _, _) in GEOMS.items():
                for h in hs:
                    A.setdefault((g, h, world), []).append(d[g][h]["adj"])
    return A


def pilot() -> int:
    A = _cells(False, [1, 2, 3, 4, 5])
    sd_max = max(np.std(v, ddof=1) for v in A.values())
    S = min(S_MAX, max(5, math.ceil((T975_4 * sd_max / SD_TARGET) ** 2)))
    print(f"pilot (seeds 1-5, both worlds): SDmax {sd_max * 100:.4f}% -> S = {S}")
    (OUT / "pilot.json").write_text(json.dumps({"sd_max": sd_max, "S": S}), encoding="utf-8")
    return S


def real_moves(sk: Skeleton) -> dict:
    """Real events' mean trailing-72h price change into entry (log(open at entry / open 72h
    earlier) on real 1h bars), from the recorded runs: the placebo's reference."""
    out = {}
    for g, run in REAL_RUNS.items():
        ev = pd.read_csv(OUTPUT_ROOT / run / "events.csv", usecols=["coin", "entry_time"])
        ev["e"] = pd.to_datetime(ev["entry_time"], utc=True).dt.as_unit("ms").astype("int64")
        tot, n = 0.0, 0
        for coin, grp in ev.groupby("coin"):
            t1, o1 = sk.get(coin, "t1"), sk.get(coin, "o1")
            if t1 is None:
                continue
            s = pd.Series(o1, index=t1)
            a = s.reindex(grp["e"].to_numpy()).to_numpy()
            b = s.reindex(grp["e"].to_numpy() - 72 * H1).to_numpy()
            v = np.log(a / b)
            v = v[np.isfinite(v)]
            tot += float(v.sum())
            n += len(v)
        out[g] = {"n_events": int(len(ev)), "mean_move_into_entry": tot / n if n else None}
    return out


def _ci(v: list[float]) -> tuple[float, float, float]:
    from scipy import stats
    a = np.asarray(v, dtype=float)
    m = float(a.mean())
    half = float(stats.t.ppf(0.975, len(a) - 1) * a.std(ddof=1) / math.sqrt(len(a)))
    return m, m - half, m + half


def gate() -> None:
    """Decision on seeds 1..S (S from the pilot) and the beta = 1 sanity on seeds 1-5."""
    sk = Skeleton()
    S = json.loads((OUT / "pilot.json").read_text(encoding="utf-8"))["S"]
    lines = []

    def P(s=""):
        print(s, flush=True)
        lines.append(s)
    P(f"AMENDMENT 11e GATE — design 11b (same-time cross-sectional, co-firers excluded). TRAIN only.")
    P(f"Statistic: mean control-variate-adjusted diff per seed; CI = 95% t-interval over seeds "
      f"1..{S}; band +-{GATE_BAND * 100:.2f}%.")
    ok_all = True
    for beta1, seeds, label in ((False, list(range(1, S + 1)), "real daily betas"),
                                (True, [1, 2, 3, 4, 5], "SANITY beta = 1")):
        A = _cells(beta1, seeds)
        P(f"\n{label} — seeds {seeds[0]}..{seeds[-1]}:")
        for (g, h, w), v in sorted(A.items()):
            m, lo, hi = _ci(v)
            good = -GATE_BAND < lo and hi < GATE_BAND
            ok_all &= good
            P(f"  {g:<7} {h:>3} {w:<6} mean {m * 100:+.4f}%  CI [{lo * 100:+.4f}, {hi * 100:+.4f}]"
              f"  {'inside' if good else 'OUTSIDE'}")
    rm = real_moves(sk)
    P("\nsynthetic vs real events (seeds 1..S, real daily betas):")
    for g in GEOMS:
        for w in WORLDS:
            ns, mv = [], []
            for seed in range(1, S + 1):
                d = json.loads((OUT / f"run_bc_{w}_s{seed}.json").read_text(encoding="utf-8"))
                ns.append(d[g]["n_events"])
                mv.append(d[g]["mean_move_into_entry"])
            P(f"  {g:<7} {w:<6} events {np.mean(ns):8.1f} (real {rm[g]['n_events']:,}) | mean "
              f"trailing-72h move into entry {np.nanmean(mv) * 100:+.3f}% (real "
              f"{rm[g]['mean_move_into_entry'] * 100:+.3f}%)")
    P(f"\nGATE 11b: {'PASS' if ok_all else 'FAIL'}")
    (OUT.parent / "amend11_gate.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["skeleton", "calibrate", "run", "pilot", "gate"])
    ap.add_argument("--seeds", default="1-5")
    ap.add_argument("--beta1", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "skeleton":
        build_skeleton()
    elif a.cmd == "calibrate":
        calibrate()
    elif a.cmd == "run":
        lo, _, hi = a.seeds.partition("-")
        run_seeds(list(range(int(lo), int(hi or lo) + 1)), a.beta1)
    elif a.cmd == "pilot":
        pilot()
    elif a.cmd == "gate":
        gate()


if __name__ == "__main__":
    main()
