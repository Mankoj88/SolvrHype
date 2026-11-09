"""Amendment 11f-h scorer: re-measurement under the adopted same-time cross-sectional design.

TRAIN only; nothing is nominated. It reads the xs runs written by
`python -m backtest.event_study --baseline-mode xs` and, for the old side, the legacy runs:
experiment 4 re-run with --dump-baseline --out-tag a11legacy (which must reproduce its recorded
runs), and experiments 7 and 10 from their recorded dumps.

For every cell it reports, in both return spaces:
  - the paired diff;
  - the hour-clustered CI and the h-block CI, both at the experiment's registered alpha;
  - both halves;
  - net at c2, the unhedged simple event return net of c2, and the hedged simple diff net of 2c2;
  - the log-minus-simple gap;
  - dilution, delisting settlements, and events dropped for fewer than 20 baseline coins (with
    the share of the legacy diff they carried and 2025-10-10 called out);
  - the liquidity-matched reading and the "liquidity-sensitive" flag.
A reading "meets its rule under the corrected instrument" only if the registered rule holds in
BOTH spaces under BOTH intervals; it then has screen status (11h). Recorded verdicts are not
rewritten.

Also reported:
  - the new hypotheses of 11g (short inversions of experiments 4 and 7: total return, with price
    only beside);
  - the named nulls under xs;
  - G1 under xs (identically zero);
  - the descriptive 10g cross-check.

Usage: python -m backtest.amend11_score   ->  backtest/output/amend11_report.txt
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from backtest import xs_baseline as xs
from backtest.event_study import (DATA_ROOT, HOLDOUT_START, HORIZONS_MS, SUB_PERIODS, TF_MS,
                                  TRAIN_START, entry_executable, index_ms, load_funding,
                                  load_tf, universe_mask)
from backtest.execution_study import clustered_ci

HERE = Path(__file__).resolve().parent
OUT_ROOT = HERE / "output"
REPORT = OUT_ROOT / "amend11_report.txt"
ITERS, SEED = 2000, 42
C1, C2 = 0.0009, 0.0015
OCT10 = pd.Timestamp("2025-10-10", tz="UTC")
PERIOD_START = {"full": TRAIN_START, "half1": SUB_PERIODS["half1"][0],
                "half2": SUB_PERIODS["half2"][0]}
# experiment: signal, direction, horizons, decision horizons, alpha, funding, de-overlap, D,
#             legacy run dirs (full, half1, half2) or None for the new hypotheses
EXPS = {
    "exp4": ("trend_pullback_4h", "long", ["24h", "48h", "72h"], ["48h", "72h"], 0.05, False, 72,
             200, "a11legacy"),
    "exp7": ("breakout_retest_4h", "long", ["24h", "48h"], ["24h", "48h"], 0.05, False, 48, 768,
             ("20261103_035509Z", "20261103_035509Z_half1", "20261103_035509Z_half2")),
    "exp10L": ("funding_carry_long", "long", ["24h", "48h", "72h"], ["24h", "48h", "72h"], 0.025,
               True, 72, 72, ("20261109_124435Z", "20261109_124445Z_half1",
                              "20261109_124454Z_half2")),
    "exp10S": ("funding_carry_short", "short", ["24h", "48h", "72h"], ["24h", "48h", "72h"], 0.025,
               True, 72, 72, ("20261109_124503Z", "20261109_124510Z_half1",
                              "20261109_124518Z_half2")),
    "exp4S": ("trend_pullback_4h_short", "short", ["24h", "48h", "72h"], ["48h", "72h"], 0.05,
              True, 72, 200, None),
    "exp7S": ("breakout_retest_4h_short", "short", ["24h", "48h"], ["24h", "48h"], 0.05, True, 48,
              768, None),
}
RECORDED_EXP4 = ("20260728_104532Z", "20260728_104537Z_half1", "20260728_104548Z_half2")
NULLS = [("null_random_4h", 72.0), ("null_random_4h", 48.0), ("null_random_1h_long", 72.0),
         ("null_random_1h_short", 72.0)]
SPACES = ("log", "simple")
_lines: list[str] = []


def P(s=""):
    print(s, flush=True)
    _lines.append(s)


def pct(x, nd=4):
    return "n/a" if x is None or not np.isfinite(x) else f"{x * 100:+.{nd}f}%"


def ci_s(c, nd=4):
    return f"[{c[0] * 100:+.{nd}f}, {c[1] * 100:+.{nd}f}]"


def read_json(d: Path) -> dict:
    return json.loads((d / "results.json").read_text(encoding="utf-8"))


def sub_tag(period: str) -> str:
    return "" if period == "full" else f"_{period}"


def newest(signal: str, suffix: str) -> Path:
    root = OUT_ROOT / signal
    cands = [d for d in sorted(root.iterdir()) if d.is_dir() and (d / "results.json").exists()
             and d.name[len("YYYYMMDD_HHMMSSZ"):] == suffix]
    if not cands:
        raise SystemExit(f"no {signal} run with suffix '{suffix}'")
    return cands[-1]


# ------------------------------------------------------------------ readings

def xs_events(signal: str, period: str) -> tuple[Path, dict, pd.DataFrame]:
    d = newest(signal, sub_tag(period) + "_xs")
    r = read_json(d)
    assert r["meta"]["baseline_mode"] == xs.ADOPTED_MODE, d
    assert pd.Timestamp(r["meta"]["period_end_exclusive"]) <= HOLDOUT_START, d
    ev = pd.read_csv(d / "events.csv")
    ev["signal_time"] = pd.to_datetime(ev["signal_time"], utc=True)
    ev["entry_time"] = pd.to_datetime(ev["entry_time"], utc=True)
    assert ev["signal_time"].max() < HOLDOUT_START
    st = ev["signal_time"].dt.as_unit("ms")
    ev["k_hour"] = st.dt.floor("h").astype("int64")
    ev["entry_ms"] = ev["entry_time"].dt.as_unit("ms").astype("int64")
    return d, r, ev


def legacy_events(signal: str, legacy, period: str, direction: str, funding: bool,
                  horizons: list[str]) -> tuple[Path, pd.DataFrame]:
    """Legacy per-event diffs in both spaces, rebuilt from the baseline dump."""
    i = ("full", "half1", "half2").index(period)
    if legacy == "a11legacy":
        d = newest(signal, sub_tag(period) + "_a11legacy")
    else:
        d = OUT_ROOT / signal / legacy[i]
    ev = pd.read_csv(d / "events.csv")
    bd = pd.read_csv(d / "baseline_draws.csv")
    for df in (ev, bd):
        df["signal_time"] = pd.to_datetime(df["signal_time"], utc=True)
    ev["event_ord"] = ev.groupby("coin", sort=False).cumcount()

    def simple(df, h):
        if funding:
            px = df[f"pret_{h}"]
            sp = (np.exp(px) - 1.0) if direction == "long" else (1.0 - np.exp(-px))
            return sp + df[f"fund_{h}"]
        return np.exp(df[f"ret_{h}"]) - 1.0
    for h in horizons:
        for df in (ev, bd):
            df[f"L_log_{h}"] = df[f"ret_{h}"]
            df[f"L_simple_{h}"] = simple(df, h)
    cols = [f"L_{s}_{h}" for s in SPACES for h in horizons]
    bm = bd.groupby(["coin", "event_ord"])[cols].mean()
    ev = ev.join(bm.add_prefix("b"), on=["coin", "event_ord"])
    for s in SPACES:
        for h in horizons:
            ev[f"Ld_{s}_{h}"] = ev[f"L_{s}_{h}"] - ev[f"bL_{s}_{h}"]
    st = ev["signal_time"].dt.as_unit("ms")
    ev["k_hour"] = st.dt.floor("h").astype("int64")
    return d, ev


def ci_pair(d: np.ndarray, keys_hour: np.ndarray, keys_block: np.ndarray, h_ord: int,
            alpha: float):
    ok = np.isfinite(d)
    if ok.sum() < 2:
        return (np.nan, np.nan), (np.nan, np.nan)
    return (clustered_ci(d[ok], keys_hour[ok], ITERS, SEED, h_ord, alpha=alpha),
            clustered_ci(d[ok], keys_block[ok], ITERS, SEED, 20 + h_ord, alpha=alpha))


def rule_ok(exp: str, diff: float, lo: float, h1: float, h2: float) -> bool:
    """The registered PASS rule at one horizon (experiment 10 adds diff - c2 > 0, implied)."""
    if not all(np.isfinite(x) for x in (diff, lo, h1, h2)):
        return False
    return diff - C2 > 0 and lo > C2 and h1 > 0 and h2 > 0


def score_experiment(key: str) -> dict:
    sig, direction, hs, dec_h, alpha, funding, _, d_h, legacy = EXPS[key]
    new = {p: xs_events(sig, p) for p in ("full", "half1", "half2")}
    d_full, r_full, ev = new["full"]
    p0 = int(PERIOD_START["full"].value // 10**6)
    out = {"key": key, "signal": sig, "n_events": r_full["diag"]["n_events_final"],
           "dirs": {p: v[0].name for p, v in new.items()}, "rows": {}, "old": {}}
    old = None
    if legacy is not None:
        old = {p: legacy_events(sig, legacy, p, direction, funding, hs)
               for p in ("full", "half1", "half2")}
        out["old_dirs"] = {p: v[0].name for p, v in old.items()}
        # the event set must be identical in both instruments (11b)
        a = old["full"][1][["coin", "signal_time"]].reset_index(drop=True)
        b = ev[["coin", "signal_time"]].reset_index(drop=True)
        out["same_events"] = bool(a.equals(b))
    for h_ord, h in enumerate(hs):
        blk = xs.h_block_keys(ev["entry_ms"].to_numpy(), p0, h)
        row = {}
        for s in SPACES:
            dd = (ev[f"r_{s}_{h}"] - ev[f"b_{s}_{h}"]).to_numpy(float)
            ch, cb = ci_pair(dd, ev["k_hour"].to_numpy(), blk, h_ord, alpha)
            halves = []
            for p in ("half1", "half2"):
                e2 = new[p][2]
                halves.append(float(np.nanmean(e2[f"r_{s}_{h}"] - e2[f"b_{s}_{h}"])))
            m = float(np.nanmean(dd))
            row[s] = {"n": int(np.isfinite(dd).sum()), "diff": m, "ci_hour": ch, "ci_block": cb,
                      "h1": halves[0], "h2": halves[1]}
            liq = (ev[f"r_{s}_{h}"] - ev[f"bliq_{s}_{h}"]).to_numpy(float)
            row[s]["liq"] = float(np.nanmean(liq)) if np.isfinite(liq).any() else np.nan
            row[s]["n_liq"] = int(np.isfinite(liq).sum())
            if funding and f"rpx_{s}_{h}" in ev:
                px = (ev[f"rpx_{s}_{h}"] - ev[f"bpx_{s}_{h}"]).to_numpy(float)
                row[s]["price_only"] = float(np.nanmean(px))
                row[s]["funding_part"] = m - float(np.nanmean(px))
            if old is not None:
                oe = old["full"][1]
                od = oe[f"Ld_{s}_{h}"].to_numpy(float)
                och = clustered_ci(od[np.isfinite(od)], oe["k_hour"].to_numpy()[np.isfinite(od)],
                                   ITERS, SEED, h_ord, alpha=alpha)
                row[s]["old"] = {"diff": float(np.nanmean(od)), "ci_hour": och,
                                 "h1": float(np.nanmean(old["half1"][1][f"Ld_{s}_{h}"])),
                                 "h2": float(np.nanmean(old["half2"][1][f"Ld_{s}_{h}"]))}
        row["unhedged"] = float(np.nanmean(ev[f"r_simple_{h}"])) - C2
        row["hedged"] = row["simple"]["diff"] - 2 * C2
        row["gap"] = row["log"]["diff"] - row["simple"]["diff"]
        row["dil"] = float(np.nanmean(ev[f"dil_{h}"]))
        row["dset_events"] = int(ev[f"dset_{h}"].sum())
        row["dset_base"] = int(ev[f"dset_base_{h}"].fillna(0).sum())
        nob = ~np.isfinite(ev[f"b_log_{h}"].to_numpy(float))
        row["dropped"] = int(nob.sum())
        row["dropped_oct10"] = int((nob & (ev["signal_time"].dt.floor("D") == OCT10)).sum())
        if old is not None and out.get("same_events"):
            od = old["full"][1][f"Ld_log_{h}"].to_numpy(float)
            tot = np.nansum(od)
            row["dropped_legacy_share"] = (float(np.nansum(od[nob]) / tot) if tot != 0 else np.nan)
        out["rows"][h] = row
    # registered rule: both spaces x both intervals (11c-bis, 11d)
    meets, verdict_parts = [], []
    for h in dec_h:
        row = out["rows"][h]
        checks = {}
        for s in SPACES:
            x = row[s]
            checks[(s, "hour")] = rule_ok(key, x["diff"], x["ci_hour"][0], x["h1"], x["h2"])
            checks[(s, "block")] = rule_ok(key, x["diff"], x["ci_block"][0], x["h1"], x["h2"])
        row["checks"] = checks
        if all(checks.values()):
            meets.append(h)
    out["meets"] = meets
    out["power_ok"] = out["n_events"] >= 300
    # liquidity-sensitivity flag (11f), on the registered (log) reading
    flags = []
    for h in meets:
        x = out["rows"][h]["log"]
        if not np.isfinite(x["liq"]) or np.sign(x["liq"]) != np.sign(x["diff"]) \
                or abs(x["liq"]) < 0.5 * abs(x["diff"]):
            flags.append(h)
    out["liquidity_sensitive"] = flags
    # experiment 10's registered CARRY-CONFIRMED tier (amendment 9b), same frame: funding diff
    if key in ("exp10L", "exp10S"):
        carry = {}
        for h_ord, h in enumerate(hs):
            fd = ((ev[f"r_log_{h}"] - ev[f"rpx_log_{h}"])
                  - (ev[f"b_log_{h}"] - ev[f"bpx_log_{h}"])).to_numpy(float)
            okf = np.isfinite(fd)
            c = clustered_ci(fd[okf], ev["k_hour"].to_numpy()[okf], ITERS, SEED, h_ord, alpha=alpha)
            fh = []
            for p in ("half1", "half2"):
                e2 = new[p][2]
                fh.append(float(np.nanmean((e2[f"r_log_{h}"] - e2[f"rpx_log_{h}"])
                                           - (e2[f"b_log_{h}"] - e2[f"bpx_log_{h}"]))))
            pdiff = out["rows"][h]["log"]["price_only"]
            fdm = float(np.nanmean(fd))
            carry[h] = {"fund_diff": fdm, "ci": c, "h1": fh[0], "h2": fh[1], "price_diff": pdiff,
                        "ok": bool(fdm - C2 > 0 and c[0] > C2 and fh[0] > 0 and fh[1] > 0
                                   and pdiff < 0)}
        out["carry"] = carry
    return out


def report_experiment(o: dict) -> None:
    key = o["key"]
    sig, direction, hs, dec_h, alpha, funding, dedup, _, legacy = EXPS[key]
    lvl = f"{(1 - alpha) * 100:g}%"
    new_h = legacy is None
    P(f"=== {key}: {sig} ({direction}{', total return' if funding else ''}) — "
      f"{'NEW HYPOTHESIS (11g, screen only)' if new_h else 're-measured (11f)'}; registered CI "
      f"{lvl}; decision horizons {'/'.join(dec_h)} ===")
    P(f"  xs runs: {', '.join(o['dirs'].values())}"
      + (f" | legacy: {', '.join(o['old_dirs'].values())}" if not new_h else ""))
    if not new_h:
        P(f"  same events in both instruments: {'yes' if o['same_events'] else 'NO'}")
    P(f"  events {o['n_events']:,} | power gate {'met' if o['power_ok'] else 'NOT met'}")
    for h in hs:
        row = o["rows"][h]
        for s in SPACES:
            x = row[s]
            tail = ""
            if "old" in x:
                ox = x["old"]
                tail = (f" || OLD legacy {pct(ox['diff'])} CI{lvl} hour {ci_s(ox['ci_hour'])} "
                        f"halves {pct(ox['h1'])} / {pct(ox['h2'])}")
            extra = ""
            if "price_only" in x:
                extra = f" | price-only {pct(x['price_only'])} funding {pct(x['funding_part'])}"
            P(f"  {h:>3} {s:<6} n {x['n']:>5,} diff {pct(x['diff'])} CI{lvl} hour "
              f"{ci_s(x['ci_hour'])} block {ci_s(x['ci_block'])} | halves {pct(x['h1'])} / "
              f"{pct(x['h2'])} | net@c2 {pct(x['diff'] - C2)} | liq-matched {pct(x['liq'])} "
              f"(n {x['n_liq']:,}){extra}{tail}")
        P(f"      unhedged (simple event - c2) {pct(row['unhedged'])} | hedged (simple diff - 2c2) "
          f"{pct(row['hedged'])} | log-simple gap {pct(row['gap'])} | dilution {row['dil'] * 100:.2f}% "
          f"| delisting settled: events {row['dset_events']}, baseline positions {row['dset_base']} "
          f"| no baseline (<20 coins): {row['dropped']} (2025-10-10: {row['dropped_oct10']})"
          + (f", legacy-diff share {row['dropped_legacy_share'] * 100:.1f}%"
             if 'dropped_legacy_share' in row and np.isfinite(row['dropped_legacy_share']) else ""))
    for h in dec_h:
        c = o["rows"][h]["checks"]
        P(f"  rule at {h}: " + "  ".join(f"{s}/{k} {'✓' if v else '✗'}" for (s, k), v in c.items()))
    status = ("meets its rule under the corrected instrument at " + "/".join(o["meets"])
              if o["meets"] and o["power_ok"] else "does not meet its rule")
    if o["meets"] and o["liquidity_sensitive"]:
        status += f" — LIQUIDITY-SENSITIVE at {'/'.join(o['liquidity_sensitive'])}"
    if "carry" in o:
        P("  CARRY-CONFIRMED tier (amendment 9b; funding diff, same frame): " + "  ".join(
            f"{h} fund {pct(c['fund_diff'])} CI{lvl} {ci_s(c['ci'])} halves {pct(c['h1'])} / "
            f"{pct(c['h2'])} price {pct(c['price_diff'])} {'✓' if c['ok'] else '✗'}"
            for h, c in o["carry"].items()))
    P(f"  -> {status}" + (" (screen status, 11h)" if o["meets"] else ""))
    P()


# ------------------------------------------------------------------ 10g cross-check

def trailing_excess_native(signal: str, events: pd.DataFrame, tf: str, d_hours: float) -> float:
    """10g's M on the native grid: events' trailing log price change into entry over
    min(D, W) minus its mean over the event's legacy +/-W pool (W = 7d)."""
    w_ms = 7 * 86_400_000
    m_ms = int(min(d_hours * 3_600_000, w_ms))
    bar = TF_MS[tf]
    gap = {"1h": 180, "4h": 240}[tf] * 60_000
    start_ms = int(TRAIN_START.value // 10**6)
    tot, n = 0.0, 0
    events = events.assign(t=events["signal_time"].dt.as_unit("ms").astype("int64"))
    for coin, g in events.groupby("coin", sort=False):
        df5 = load_tf(coin, "5m", HOLDOUT_START)
        nat = load_tf(coin, tf, HOLDOUT_START)
        times = index_ms(nat.index)
        opens = nat["open"].to_numpy(dtype=float)
        in_u = universe_mask(df5, nat.index, tf, 500_000.0)
        pool = np.flatnonzero(in_u & (times >= start_ms) & entry_executable(times, opens, bar, gap))
        e_t = times[pool + 1]
        j = np.searchsorted(times, e_t - m_ms, side="right") - 1
        tr = np.where(j >= 0, np.log(opens[pool + 1] / opens[np.clip(j, 0, None)]), np.nan)
        pt = times[pool]
        ok = ~np.isnan(tr)
        cs = np.concatenate([[0.0], np.cumsum(np.where(ok, tr, 0.0))])
        cn = np.concatenate([[0], np.cumsum(ok)])
        k = np.searchsorted(pt, g["t"].to_numpy())
        kk = np.clip(k, 0, len(pt) - 1)
        hit = (k < len(pt)) & (pt[kk] == g["t"].to_numpy())
        lo = np.searchsorted(pt, pt[kk] - w_ms, side="left")
        hi = np.searchsorted(pt, pt[kk] + w_ms, side="right")
        cnt = cn[hi] - cn[lo]
        good = hit & ok[kk] & (cnt > 0)
        tot += float((tr[kk][good] - (cs[hi] - cs[lo])[good] / cnt[good]).sum())
        n += int(good.sum())
        del df5, nat
    return tot / n if n else float("nan")


def report_10g(scores: dict) -> None:
    P("=== 10g cross-check (descriptive): formula M x H/(2W) vs (new - old), log space ===")
    P("  new - old also contains drift and beta differences between the baselines; agreement is "
      "rough by construction. 'corrected' divides by (1 - m/(2W)), amendment 11a(i).")
    for key in ("exp4", "exp7", "exp10L", "exp10S"):
        sig, direction, hs, _, _, _, _, d_h, _ = EXPS[key]
        o = scores[key]
        tf = "1h" if key.startswith("exp10") else "4h"
        ev = xs_events(sig, "full")[2]
        M = trailing_excess_native(sig, ev, tf, d_h)
        m_h = min(d_h, 168.0)
        corr = 1.0 / (1.0 - m_h / 336.0)
        sign = 1.0 if direction == "long" else -1.0
        parts = []
        for h in hs:
            f = HORIZONS_MS[h] / 3_600_000 / 336.0
            pred = sign * M * f
            nm = o["rows"][h]["log"]["diff"] - o["rows"][h]["log"]["old"]["diff"]
            parts.append(f"{h}: 10g {pct(pred, 3)}, corrected {pct(pred * corr, 3)} | "
                         f"new - old {pct(nm, 3)}")
        P(f"  {key} (M = {pct(M, 3)} over min(D, W) = {m_h:g}h): " + "; ".join(parts))
    P()


# ------------------------------------------------------------------ nulls and G1

def report_nulls() -> None:
    P("=== named nulls under xs (report only; too noisy to gate) — hour-clustered CI95 ===")
    for sig, dedup in NULLS:
        cands = [d for d in sorted((OUT_ROOT / sig).iterdir())
                 if d.name.endswith("_xs") and (d / "results.json").exists()
                 and read_json(d)["meta"]["args"]["dedup_hours"] == dedup]
        if not cands:
            P(f"  {sig} (dedup {dedup:g}h): no xs run")
            continue
        d = cands[-1]
        r = read_json(d)
        ev = pd.read_csv(d / "events.csv")
        st = pd.to_datetime(ev["signal_time"], utc=True).dt.as_unit("ms")
        kh = st.dt.floor("h").astype("int64").to_numpy()
        parts = []
        for h_ord, h in enumerate(r["meta"]["horizons"]):
            for s in SPACES:
                dd = (ev[f"r_{s}_{h}"] - ev[f"b_{s}_{h}"]).to_numpy(float)
                ok = np.isfinite(dd)
                c = clustered_ci(dd[ok], kh[ok], ITERS, SEED, h_ord, alpha=0.05)
                parts.append(f"{h} {s} {pct(dd[ok].mean())} {ci_s(c)}"
                             f"{'' if c[0] < 0 < c[1] else ' (excl 0)'}")
        P(f"  {sig} (dedup {dedup:g}h, {d.name}, {r['diag']['n_events_final']:,} events): "
          + " | ".join(parts))
    P()


def report_g1() -> None:
    """G1 under xs: every eligible bar as an event, baseline = all other eligible coins at that
    timestamp (no signal, so no co-firer rule). Identically zero by algebra; computed here as a
    bookkeeping check on the real 4h and 1h panels."""
    P("=== G1 under xs (report only): exact random-entry bias, real data ===")
    coins = sorted(p.stem for p in (DATA_ROOT / "5m").glob("*.parquet"))
    for tf, funding in (("4h", False), ("1h", True)):
        bar = TF_MS[tf]
        lat = xs.lattice(TRAIN_START, HOLDOUT_START, bar)
        panel = xs.Panel(lat, coins, ["72h"], bar)
        for j, coin in enumerate(coins):
            df5 = load_tf(coin, "5m", HOLDOUT_START)
            nat = load_tf(coin, tf, HOLDOUT_START)
            if df5 is None or nat is None:
                continue
            f = load_funding(coin, HOLDOUT_START) if funding else None
            panel.put(j, xs.coin_columns(nat, df5, f, lat, bar, {"1h": 180, "4h": 240}[tf] * 60_000,
                                         ["72h"], 500_000.0, None, funding))
            del df5, nat, f
        parts = []
        for direction in ("long", "short"):
            for s in SPACES:
                r = xs.returns(panel, "72h", direction, s, funding)
                el = panel.uni & panel.ent & panel.valid["72h"]
                n = el.sum(axis=1, keepdims=True)
                tot = np.where(el, r, 0.0).sum(axis=1, keepdims=True)
                with np.errstate(invalid="ignore", divide="ignore"):
                    loo = (tot - np.where(el, r, 0.0)) / (n - 1)
                dev = np.where(el & (n > 1), r - loo, 0.0)
                parts.append(f"{direction} {s} {dev.sum() / max(1, (el & (n > 1)).sum()):+.2e}")
        P(f"  {tf}{' +funding' if funding else ''} 72h: " + " | ".join(parts))
    P()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    P("AMENDMENT 11 — re-measurement under the adopted same-time cross-sectional baseline (11b). "
      "TRAIN only; holdout untouched; nothing nominated.")
    P(f"CI: hour-clustered (registered) and h-block (11d), {ITERS} iters, seed {SEED}, at each "
      f"experiment's registered alpha. Diffs in log (registered) and simple space.")
    P("A reading meets its rule only if it does in BOTH spaces under BOTH intervals; then it has "
      "screen status (11h). Recorded verdicts are not rewritten.")
    P()
    # experiment 4's legacy re-runs must reproduce the recorded runs
    for p, rec in zip(("full", "half1", "half2"), RECORDED_EXP4):
        new = newest("trend_pullback_4h", sub_tag(p) + "_a11legacy")
        a, b = read_json(OUT_ROOT / "trend_pullback_4h" / rec), read_json(new)
        same = a["diag"] == {k: v for k, v in b["diag"].items() if k in a["diag"]}
        for h in a["meta"]["horizons"]:
            same &= all(a["horizons"][h][k] == b["horizons"][h][k] for k in a["horizons"][h])
        P(f"experiment 4 legacy re-run {new.name} vs recorded {rec}: "
          f"{'EXACT' if same else 'MISMATCH'}")
    P()
    scores = {}
    for key in EXPS:
        scores[key] = score_experiment(key)
        report_experiment(scores[key])
    report_10g(scores)
    report_nulls()
    report_g1()
    REPORT.write_text("\n".join(_lines) + "\n", encoding="utf-8")
    print(f"\nreport: {REPORT}")


if __name__ == "__main__":
    main()
