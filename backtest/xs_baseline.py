"""Same-time cross-sectional baseline (amendment 11): shared machinery.

Registered in docs/backtest_preregistration.md, amendment 11 (11b, 11c, 11c-bis). Take an event of
signal S on coin c at signal bar t, with entry T at the open of the first bar after t:

  b_c(T, h)  the equal-weight mean of r_j(T, h) over coins j != c that, at the same decision time,
             are in the universe, have an entry under the event's rule, have a valid return at h,
             and are NOT firing S at bar t (in-universe, before de-overlap)
  xs         diff = r_c - b_c
  xs-beta    diff = r_c - beta_c * b_c, with beta_c from daily data over [t - D - 30d, t - D),
             shrunk as 2/3 x OLS + 1/3; beta_c = 1 if fewer than 20 days

Returns come in two spaces (11c-bis): "log" (the engine's definition: direction-adjusted log price
return plus funding) and "simple" (P&L as a fraction of entry notional). Missing data follows the
engine's exit rule, identically for every coin. A coin whose data stops for good inside the train
window is settled at its last close.

Everything works on a WORLD: per-coin native bars plus 5m quote volume (for the universe) plus
funding. A world is either the real TRAIN data or a synthetic placebo (amendment 11e). One coin's
frames are in memory at a time. The cross-section is held only as the compact panel built here.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from backtest.event_study import (HORIZONS_MS, dedup_first_of_cluster, funding_accrual,
                                  index_ms)

# Amendment 11e adopted design 11b. Its gate (backtest/amend11_placebo.py) PASSED on
# 2026-11-10: every cell's 95% CI over 25 seeds lies inside +-0.05%, in both worlds, and the
# beta = 1 sanity run reads ~0. The engine refuses every other cross-sectional mode.
ADOPTED_MODE = "xs"

N_MIN = 20          # baseline coins needed at h (11b)
N_MIN_LIQ = 10      # liquidity-matched reading (11f)
BETA_DAYS = 30      # fallback beta window length (11c)
BETA_MIN_DAYS = 20
DAY_MS = 86_400_000
HOUR_MS = 3_600_000
TRAIN_END = pd.Timestamp("2026-04-01 00:00:00", tz="UTC")   # exclusive; the holdout's start
SPACES = ("log", "simple")
DIRS = ("long", "short")


# ------------------------------------------------------------------ per coin

def lattice(period_start: pd.Timestamp, period_end: pd.Timestamp, bar_ms: int) -> np.ndarray:
    """Open times (ms) of every native bar in [period_start, period_end)."""
    s = int(period_start.value // 10**6)
    e = int(period_end.value // 10**6)
    return np.arange(s, e, bar_ms, dtype=np.int64)


def volume_at(df5: pd.DataFrame | None, decision_ms: np.ndarray) -> np.ndarray:
    """Rolling 24h 5m quote volume as of each decision time (the last 5m bar CLOSING at
    or before it): the engine's universe measure, at arbitrary times. NaN before data."""
    out = np.full(len(decision_ms), np.nan)
    if df5 is None or not len(df5):
        return out
    roll = df5["volume_quote"].rolling("24h").sum().to_numpy(dtype=float)
    t5c = index_ms(df5.index) + 300_000
    pos = np.searchsorted(t5c, decision_ms, side="right") - 1
    ok = pos >= 0
    out[ok] = roll[pos[ok]]
    return out


@dataclass
class CoinColumns:
    """One coin's panel columns on the lattice (length L)."""
    uni: np.ndarray                     # bool: in the universe at t's close
    vol24: np.ndarray                   # float: rolling 24h quote volume at t's close
    ent: np.ndarray                     # bool: executable entry after bar t
    ent_ms: np.ndarray                  # int64: entry open time, -1 if none
    ent_idx: np.ndarray | None = None   # int64: entry bar index in the coin's frame, -1 if none
    exit_idx: dict = field(default_factory=dict)  # h -> exit bar index, -1 invalid
    valid: dict = field(default_factory=dict)     # h -> bool
    logp: dict = field(default_factory=dict)      # h -> long log price return (NaN invalid)
    fund: dict = field(default_factory=dict)      # h -> long funding accrual (NaN invalid)
    exit_ms: dict = field(default_factory=dict)   # h -> exit close time, -1 invalid
    dset: dict = field(default_factory=dict)      # h -> settled at a delisting


def coin_columns(native: pd.DataFrame | None, df5: pd.DataFrame | None,
                 fund: pd.DataFrame | None, lat: np.ndarray, bar_ms: int, gap_ms: int,
                 horizons: list[str], min_vol: float, delist_close_ms: int | None,
                 with_funding: bool, vol_at_decision: np.ndarray | None = None) -> CoinColumns:
    """Forward returns of one coin from every lattice decision time, under the engine's
    entry and exit rules (11b ii-iii) plus the delisting settlement of 11b.
    `vol_at_decision` (rolling 24h quote volume at each t's close) may be passed instead of
    df5. The placebo does this to keep the real universe while prices are synthetic."""
    L = len(lat)
    dec = lat + bar_ms
    vol = volume_at(df5, dec) if vol_at_decision is None else np.asarray(vol_at_decision, float)
    cols = CoinColumns(uni=np.nan_to_num(vol, nan=-1.0) >= min_vol, vol24=vol,
                       ent=np.zeros(L, bool), ent_ms=np.full(L, -1, np.int64),
                       ent_idx=np.full(L, -1, np.int64))
    nanf = np.full(L, np.nan)
    if native is None or not len(native):
        for h in horizons:
            cols.valid[h] = np.zeros(L, bool)
            cols.logp[h] = nanf.copy()
            cols.fund[h] = nanf.copy()
            cols.exit_ms[h] = np.full(L, -1, np.int64)
            cols.exit_idx[h] = np.full(L, -1, np.int64)
            cols.dset[h] = np.zeros(L, bool)
        return cols
    times = index_ms(native.index)
    opens = native["open"].to_numpy(dtype=float)
    closes = native["close"].to_numpy(dtype=float)
    n = len(times)
    e = np.searchsorted(times, dec, side="left")          # first bar opening at/after t's close
    e_safe = np.clip(e, 0, n - 1)
    ent = (e < n) & (times[e_safe] - dec <= gap_ms) & (opens[e_safe] > 0)
    cols.ent = ent
    cols.ent_ms = np.where(ent, times[e_safe], -1)
    cols.ent_idx = np.where(ent, e_safe, -1)
    close_t = times + bar_ms
    f_hours = f_rates = None
    if with_funding and fund is not None and len(fund):
        f_hours = index_ms(fund.index)
        f_rates = fund["funding_rate"].to_numpy(dtype=float)
    for h in horizons:
        h_ms = HORIZONS_MS[h]
        target = cols.ent_ms + h_ms
        k = np.searchsorted(close_t, target, side="right") - 1
        k_safe = np.clip(k, 0, n - 1)
        valid = ent & (k >= e_safe) & (target - close_t[k_safe] <= h_ms // 2)
        dset = np.zeros(L, bool)
        if delist_close_ms is not None:
            past = ent & (target > delist_close_ms) & (e_safe <= n - 1)
            k_safe = np.where(past, n - 1, k_safe)
            valid = np.where(past, True, valid)
            dset = past
        lp = np.full(L, np.nan)
        lp[valid] = np.log(closes[k_safe[valid]] / opens[e_safe[valid]])
        ex = np.where(valid, close_t[k_safe], -1)
        if with_funding:
            acc, _, _ = funding_accrual(cols.ent_ms, ex, f_hours, f_rates, "long")
            fu = np.where(valid, acc, np.nan)
        else:
            fu = np.where(valid, 0.0, np.nan)
        cols.valid[h], cols.logp[h], cols.fund[h] = valid, lp, fu
        cols.exit_ms[h], cols.dset[h] = ex, dset
        cols.exit_idx[h] = np.where(valid, k_safe, -1)
    return cols


def firing_on_lattice(native: pd.DataFrame | None, sig: np.ndarray, lat: np.ndarray) -> np.ndarray:
    """The signal's raw boolean (on the coin's own bars) placed on the lattice."""
    out = np.zeros(len(lat), bool)
    if native is None or not len(native):
        return out
    times = index_ms(native.index)
    pos = np.searchsorted(lat, times)
    ok = (pos < len(lat)) & (lat[np.clip(pos, 0, len(lat) - 1)] == times)
    out[pos[ok]] = np.asarray(sig, dtype=bool)[ok]
    return out


def select_events(fire: np.ndarray, cols: CoinColumns, lat: np.ndarray, period_start_ms: int,
                  dedup_ms: int) -> np.ndarray:
    """Lattice indices of the coin's events: fired, in-universe, inside the period,
    executable entry, then de-overlapped keeping the first of each cluster (engine order)."""
    cand = np.flatnonzero(fire & cols.uni & cols.ent & (lat >= period_start_ms))
    if not len(cand):
        return cand
    return cand[dedup_first_of_cluster(lat[cand], dedup_ms)]


# ------------------------------------------------------------------ panel

class Panel:
    """Cross-section on the lattice: matrices [L, C] for every coin of a world."""

    def __init__(self, lat: np.ndarray, coins: list[str], horizons: list[str], bar_ms: int):
        self.lat, self.coins, self.horizons, self.bar_ms = lat, list(coins), list(horizons), bar_ms
        L, C = len(lat), len(coins)
        self.uni = np.zeros((L, C), bool)
        self.ent = np.zeros((L, C), bool)
        self.vol24 = np.full((L, C), np.nan)
        self.ent_ms = np.full((L, C), -1, np.int64)
        self.valid = {h: np.zeros((L, C), bool) for h in horizons}
        self.logp = {h: np.full((L, C), np.nan) for h in horizons}
        self.fund = {h: np.full((L, C), np.nan) for h in horizons}
        self.exit_ms = {h: np.full((L, C), -1, np.int64) for h in horizons}
        self.dset = {h: np.zeros((L, C), bool) for h in horizons}

    def put(self, j: int, cols: CoinColumns) -> None:
        self.uni[:, j], self.ent[:, j], self.vol24[:, j] = cols.uni, cols.ent, cols.vol24
        self.ent_ms[:, j] = cols.ent_ms
        for h in self.horizons:
            self.valid[h][:, j] = cols.valid[h]
            self.logp[h][:, j] = cols.logp[h]
            self.fund[h][:, j] = cols.fund[h]
            self.exit_ms[h][:, j] = cols.exit_ms[h]
            self.dset[h][:, j] = cols.dset[h]


def returns(panel: Panel, h: str, direction: str, space: str, with_funding: bool) -> np.ndarray:
    """[L, C] position returns at h in the given direction and space (NaN = invalid)."""
    lp = panel.logp[h]
    sign = 1.0 if direction == "long" else -1.0
    if space == "log":
        price = sign * lp
    else:                       # simple P&L: long exit/entry - 1, short 1 - exit/entry
        price = sign * (np.exp(lp) - 1.0)
    if with_funding:
        return price + sign * panel.fund[h]
    return price


def recent_firing(fire: np.ndarray, n_back: int) -> np.ndarray:
    """[L, C]: True where the coin fired (in-universe) at any bar in (t - n_back bars, t)."""
    if n_back <= 1:
        return np.zeros_like(fire)
    c = np.cumsum(fire.astype(np.int64), axis=0)
    c = np.vstack([np.zeros((1, fire.shape[1]), np.int64), c])     # c[i] = fires in [0, i)
    L = fire.shape[0]
    hi = np.arange(L)                                              # bars < t
    lo = np.clip(np.arange(L) - (n_back - 1), 0, None)             # bars > t - n_back
    return (c[hi] - c[lo]) > 0


@dataclass
class XSResult:
    """Per-event cross-sectional readings for one (h, direction, space)."""
    r_event: np.ndarray        # event return
    base: np.ndarray           # b(t): equal-weight mean over the eligible baseline (NaN if < N_MIN)
    n_base: np.ndarray         # eligible baseline coins
    dil: np.ndarray            # share of baseline weight from coins that fired in (t - h, t)
    dset_base: np.ndarray      # baseline coins settled at a delisting
    base_liq: np.ndarray       # liquidity-matched baseline (NaN if < N_MIN_LIQ)
    n_liq: np.ndarray


def xs_readings(panel: Panel, fire_inu: np.ndarray, ev_t: np.ndarray, ev_c: np.ndarray, h: str,
                direction: str, space: str, with_funding: bool,
                r_all: np.ndarray | None = None) -> XSResult:
    """Cross-sectional baseline of 11b for events at lattice rows ev_t, coin columns ev_c.

    Eligible baseline coins at row t: in universe, executable entry, valid at h, and not firing
    S (in-universe, before de-overlap) at t. Every event fires at its own row, so it is never in
    its own baseline. All events in a row share one baseline."""
    r = returns(panel, h, direction, space, with_funding) if r_all is None else r_all
    elig = panel.uni & panel.ent & panel.valid[h] & ~fire_inu
    rr = np.where(elig, r, 0.0)
    n = elig.sum(axis=1)
    s = rr.sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        base_row = np.where(n >= N_MIN, s / np.maximum(n, 1), np.nan)
    n_back = max(1, HORIZONS_MS[h] // panel.bar_ms)
    rec = recent_firing(fire_inu, n_back)
    dil_row = np.where(n > 0, (elig & rec).sum(axis=1) / np.maximum(n, 1), np.nan)
    dset_row = (elig & panel.dset[h]).sum(axis=1)
    # liquidity terciles over the universe at t (24h quote volume)
    vol = np.where(panel.uni, panel.vol24, np.nan)
    with np.errstate(all="ignore"):
        q1 = np.nanquantile(vol, 1 / 3, axis=1)
        q2 = np.nanquantile(vol, 2 / 3, axis=1)
    terc = np.where(vol <= q1[:, None], 0, np.where(vol <= q2[:, None], 1, 2))
    ev_terc = terc[ev_t, ev_c]
    same = terc[ev_t] == ev_terc[:, None]
    el_e = elig[ev_t] & same
    n_liq = el_e.sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        base_liq = np.where(n_liq >= N_MIN_LIQ,
                            np.where(el_e, r[ev_t], 0.0).sum(axis=1) / np.maximum(n_liq, 1),
                            np.nan)
    r_ev = r[ev_t, ev_c]
    return XSResult(r_event=r_ev, base=base_row[ev_t], n_base=n[ev_t], dil=dil_row[ev_t],
                    dset_base=dset_row[ev_t], base_liq=base_liq, n_liq=n_liq)


# ------------------------------------------------------------------ fallback beta (11c)

def daily_closes(native_1h: pd.DataFrame | None, days_ms: np.ndarray) -> np.ndarray:
    """Close of the last 1h bar closing at or before each UTC day end (NaN if none that day)."""
    out = np.full(len(days_ms), np.nan)
    if native_1h is None or not len(native_1h):
        return out
    times = index_ms(native_1h.index)
    close_t = times + HOUR_MS
    closes = native_1h["close"].to_numpy(dtype=float)
    day_end = days_ms + DAY_MS
    k = np.searchsorted(close_t, day_end, side="right") - 1
    ok = (k >= 0) & (close_t[np.clip(k, 0, None)] > days_ms)       # a bar closing inside the day
    out[ok] = closes[k[ok]]
    return out


class DailyPanel:
    """Daily log returns [days, C] and daily universe flags, for the fallback's beta."""

    def __init__(self, days_ms: np.ndarray, coins: list[str]):
        self.days_ms = days_ms
        self.coins = list(coins)
        self.close = np.full((len(days_ms), len(coins)), np.nan)
        self.uni = np.zeros((len(days_ms), len(coins)), bool)

    def put(self, j: int, close: np.ndarray, uni: np.ndarray) -> None:
        self.close[:, j], self.uni[:, j] = close, uni

    def finish(self) -> None:
        with np.errstate(invalid="ignore", divide="ignore"):
            r = np.log(self.close[1:] / self.close[:-1])
        self.ret = np.vstack([np.full((1, self.close.shape[1]), np.nan), r])
        ok = self.uni & ~np.isnan(self.ret)
        self.ok = ok
        self.sum = np.where(ok, self.ret, 0.0).sum(axis=1)
        self.cnt = ok.sum(axis=1)


def fallback_beta(dp: DailyPanel, ev_signal_ms: np.ndarray, ev_c: np.ndarray,
                  d_ms: int) -> tuple[np.ndarray, np.ndarray]:
    """beta_c per event: 2/3 OLS + 1/3 on daily log returns vs the leave-one-out equal-weight
    in-universe market, over days inside [t - D - 30d, t - D). Returns (beta, used_ols)."""
    beta = np.ones(len(ev_c))
    used = np.zeros(len(ev_c), bool)
    day_end = dp.days_ms + DAY_MS
    for i, (t, c) in enumerate(zip(ev_signal_ms, ev_c)):
        hi_t = t - d_ms
        lo_t = hi_t - BETA_DAYS * DAY_MS
        rows = np.flatnonzero((dp.days_ms >= lo_t) & (day_end <= hi_t))
        if len(rows) < BETA_MIN_DAYS:
            continue
        rc = dp.ret[rows, c]
        own = dp.ok[rows, c]
        cnt = dp.cnt[rows] - own
        with np.errstate(invalid="ignore", divide="ignore"):
            m = (dp.sum[rows] - np.where(own, rc, 0.0)) / cnt
        ok = ~np.isnan(rc) & ~np.isnan(m) & (cnt > 0)
        if ok.sum() < BETA_MIN_DAYS:
            continue
        x, y = m[ok], rc[ok]
        vx = np.var(x)
        if not vx > 0:
            continue
        slope = np.mean((x - x.mean()) * (y - y.mean())) / vx
        beta[i] = (2.0 / 3.0) * slope + 1.0 / 3.0
        used[i] = True
    return beta, used


# ------------------------------------------------------------------ inference helpers

def h_block_keys(entry_ms: np.ndarray, period_start_ms: int, h: str) -> np.ndarray:
    """11d: consecutive non-overlapping blocks of length h by entry time, from the period start."""
    return (np.asarray(entry_ms, dtype=np.int64) - period_start_ms) // HORIZONS_MS[h]


def delist_close_ms(last_train_bar_ms: int | None, bar_ms: int,
                    period_end: pd.Timestamp) -> int | None:
    """Close time of the coin's last native bar if its data stops for good inside the run's
    period: its last bar in the WHOLE train window (not just this period) closes before both
    the train window's end and this period's end (11b). Otherwise None."""
    if last_train_bar_ms is None:
        return None
    close_ms = int(last_train_bar_ms) + bar_ms
    if close_ms >= int(TRAIN_END.value // 10**6):
        return None                    # trades to the end of train: not a delisting
    if close_ms >= int(period_end.value // 10**6):
        return None                    # still trading when this period ends
    return close_ms


# ------------------------------------------------------------------ engine run (real data)

def run_xs_engine(signal_mod, args, *, signal_name: str, params: dict, tf: str,
                  horizon_order: list[str], direction: str, funding: bool, entry_gap_min: int,
                  period_start: pd.Timestamp, period_end: pd.Timestamp | None, period_label: str,
                  coins: list[str], d_hours: float | None) -> dict:
    """Implements `python -m backtest.event_study --baseline-mode xs`. Events are selected
    exactly as the engine selects them, then each is scored against the same-time
    cross-section (11b) in both return spaces (11c-bis). One coin's frames are in memory at a
    time, and only the compact panel is kept. TRAIN only."""
    import json
    import sys
    from datetime import datetime, timezone

    from backtest import event_study as es
    if period_end is None:
        raise SystemExit("cross-sectional runs are TRAIN only (amendment 11)")
    mode = args.baseline_mode
    bar_ms = es.TF_MS[tf]
    gap_ms = entry_gap_min * 60_000
    lat = lattice(period_start, period_end, bar_ms)
    start_ms = int(period_start.value // 10**6)
    panel = Panel(lat, coins, horizon_order, bar_ms)
    fire = np.zeros((len(lat), len(coins)), bool)
    days = lattice(period_start, period_end, DAY_MS)
    dp = DailyPanel(days, coins) if mode == "xs-beta" else None
    ev_t: list[int] = []
    ev_c: list[int] = []
    ev_px: list[float] = []
    diag = {"n_coins_processed": 0, "n_signal_bars_raw": 0, "n_in_universe": 0,
            "n_pre_dedup": 0, "n_deduped": 0, "n_events_final": 0, "n_coins_with_events": 0,
            "n_coins_delisted_in_period": 0}
    period = lat >= start_ms
    for j, coin in enumerate(coins):
        df5 = es.load_tf(coin, "5m", period_end)
        if df5 is None or len(df5) < 100:
            continue
        df1h = es.load_tf(coin, "1h", period_end)
        df4h = es.load_tf(coin, "4h", period_end)
        df15 = es.load_tf(coin, "15m", period_end) if tf == "15m" else None
        native = {"5m": df5, "15m": df15, "1h": df1h, "4h": df4h}.get(tf)
        if native is None or len(native) < 10:
            continue
        kw = {}
        if getattr(signal_mod, "NEEDS_COIN", False):
            kw["coin"] = coin
        if getattr(signal_mod, "NEEDS_VARIANT", False):
            kw["variant"] = args.signal_variant
        if tf == "15m":
            kw["df_15m"] = df15
        df_f = None
        if funding:
            df_f = es.load_funding(coin, period_end)
            kw["df_funding"] = df_f
        sig = signal_mod.compute(df5, df1h, df4h, **kw)
        sig = sig.reindex(native.index).fillna(False).to_numpy(dtype=bool)
        full = es.load_tf(coin, tf, es.HOLDOUT_START)    # whole-TRAIN last bar (delisting rule)
        last_ms = int(es.index_ms(full.index)[-1]) if full is not None and len(full) else None
        del full
        dl = delist_close_ms(last_ms, bar_ms, period_end)
        diag["n_coins_delisted_in_period"] += int(dl is not None)
        cols = coin_columns(native, df5, df_f, lat, bar_ms, gap_ms, horizon_order,
                            args.min_24h_vol, dl, funding)
        panel.put(j, cols)
        raw = firing_on_lattice(native, sig, lat)
        fire[:, j] = raw & cols.uni
        ev = select_events(raw, cols, lat, start_ms, int(args.dedup_hours * HOUR_MS))
        diag["n_coins_processed"] += 1
        diag["n_signal_bars_raw"] += int((raw & period).sum())
        diag["n_in_universe"] += int((raw & cols.uni & period).sum())
        pre = int((raw & cols.uni & cols.ent & period).sum())
        diag["n_pre_dedup"] += pre
        diag["n_deduped"] += pre - len(ev)
        diag["n_events_final"] += len(ev)
        diag["n_coins_with_events"] += int(len(ev) > 0)
        if len(ev):
            opens = native["open"].to_numpy(dtype=float)
            ev_t.extend(ev.tolist())
            ev_c.extend([j] * len(ev))
            ev_px.extend(opens[cols.ent_idx[ev]].tolist())
            print(f"[{j + 1}/{len(coins)}] {coin}: events={len(ev)}", file=sys.stderr)
        if dp is not None:
            dp.put(j, daily_closes(df1h, days),
                   np.nan_to_num(volume_at(df5, days + DAY_MS), nan=-1) >= args.min_24h_vol)
        del df5, df1h, df4h, df15, native, df_f
    if dp is not None:
        dp.finish()
    et = np.asarray(ev_t, dtype=np.int64)
    ec = np.asarray(ev_c, dtype=np.int64)
    beta = np.ones(len(et))
    beta_ols = np.zeros(len(et), bool)
    if mode == "xs-beta" and len(et):
        beta, beta_ols = fallback_beta(dp, lat[et], ec, int((d_hours or 0.0) * HOUR_MS))
    cols_out = {"coin": [coins[c] for c in ec],
                "signal_time": pd.to_datetime(lat[et], unit="ms", utc=True),
                "entry_time": pd.to_datetime(panel.ent_ms[et, ec], unit="ms", utc=True),
                "entry_px": ev_px}
    if mode == "xs-beta":
        cols_out["beta"] = beta
        cols_out["beta_from_ols"] = beta_ols
    horizons = {}
    for h_ord, h in enumerate(horizon_order):
        cols_out[f"exit_{h}"] = es.ms_to_ts(panel.exit_ms[h][et, ec])
        cols_out[f"dset_{h}"] = panel.dset[h][et, ec]
        for space in SPACES:
            res = xs_readings(panel, fire, et, ec, h, direction, space, funding)
            cols_out[f"r_{space}_{h}"] = res.r_event
            cols_out[f"b_{space}_{h}"] = res.base
            cols_out[f"bliq_{space}_{h}"] = res.base_liq
            if space == "log":
                cols_out[f"n_base_{h}"] = res.n_base
                cols_out[f"n_liq_{h}"] = res.n_liq
                cols_out[f"dil_{h}"] = res.dil
                cols_out[f"dset_base_{h}"] = res.dset_base
            if funding:      # price-only beside the total (11g)
                px = xs_readings(panel, fire, et, ec, h, direction, space, False)
                cols_out[f"rpx_{space}_{h}"] = px.r_event
                cols_out[f"bpx_{space}_{h}"] = px.base
        d = cols_out[f"r_log_{h}"] - beta * cols_out[f"b_log_{h}"]
        ok = np.isfinite(d)
        ci = es.bootstrap_ci_mean(d[ok], args.bootstrap_iters, [args.seed, 10_000 + h_ord])
        mean_d = float(d[ok].mean()) if ok.any() else None
        horizons[h] = {"n_paired": int(ok.sum()), "n_events": int(len(d)),
                       "n_events_no_baseline": int((~np.isfinite(cols_out[f"b_log_{h}"])).sum()),
                       "mean_event": float(np.nanmean(cols_out[f"r_log_{h}"])) if len(d) else None,
                       "mean_baseline": (float(np.nanmean(cols_out[f"b_log_{h}"]))
                                         if np.isfinite(cols_out[f"b_log_{h}"]).any() else None),
                       "mean_diff_paired": mean_d, "ci95_diff": list(ci), "space": "log",
                       "net_diff_by_cost": {f"{c:.4f}": (mean_d - c if mean_d is not None else None)
                                            for c in [args.round_trip_cost]
                                            + list(args.extra_cost or [])}}
    days_n = (period_end - period_start).total_seconds() / 86400
    diag["events_per_day"] = diag["n_events_final"] / days_n
    run_ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    meta = {"signal": signal_name, "params": params, "args": dict(vars(args)),
            "git_commit": es.git_commit_hash(), "period_label": period_label,
            "period_start": str(period_start), "period_end_exclusive": str(period_end),
            "run_timestamp": run_ts, "horizons": horizon_order, "timeframe": tf,
            "entry_gap_min": entry_gap_min, "dedup_hours": args.dedup_hours,
            "engine": "backtest.event_study + backtest.xs_baseline", "direction": direction,
            "funding_accrual": funding, "baseline_mode": mode,
            "baseline_xs": {"rule": "amendment 11b: equal-weight mean over coins j != c that "
                                    "are in the universe at t's close, have an entry under the "
                                    "event's rule and a valid return at h, and are not firing S "
                                    "at bar t (in-universe, before de-overlap); delisted coins "
                                    "are settled at their last close",
                            "n_min": N_MIN, "n_min_liquidity": N_MIN_LIQ, "spaces": list(SPACES),
                            "defining_lookback_hours": d_hours}}
    tag = "".join(f"_{t}" for t in (args.signal_variant, args.sub_period) if t) + f"_{mode}"
    if args.out_tag:
        tag += f"_{args.out_tag}"
    outdir = es.OUTPUT_ROOT / signal_name / (run_ts + tag)
    outdir.mkdir(parents=True, exist_ok=True)
    results = {"meta": meta, "diag": diag, "horizons": horizons}
    (outdir / "results.json").write_text(json.dumps(es.jsonable(results), indent=2),
                                         encoding="utf-8")
    pd.DataFrame(cols_out).to_csv(outdir / "events.csv", index=False)
    lines = [f"EVENT STUDY (cross-sectional, amendment 11b): {signal_name} [{tf}] {direction}",
             f"period {period_label} | mode {mode} | events {diag['n_events_final']} "
             f"({diag['events_per_day']:.2f}/day)"]
    for h in horizon_order:
        x = horizons[h]
        md = x["mean_diff_paired"]
        lines.append(f"  {h}: n {x['n_paired']} log diff "
                     f"{(md if md is not None else float('nan')) * 100:+.4f}% iid CI95 "
                     f"[{x['ci95_diff'][0] * 100:+.4f}, {x['ci95_diff'][1] * 100:+.4f}] "
                     f"| no baseline {x['n_events_no_baseline']}")
    (outdir / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\noutput: {outdir}", file=sys.stderr)
    return results
