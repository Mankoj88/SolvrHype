"""Amendment 15 Stage 0: can't-pass bound (docs/backtest_preregistration.md 15c, 15e, 15f, 15g b/d).

Reads only backtest/data_local/a15/ (written by a15_data.py) and the Reservoir file date=2025-08-01
(coin identity columns only). Writes backtest/output/a15/stage0.json and stage0_report.txt.
Stage 0 can only stop the amendment; it never passes it.

Usage: python -m backtest.a15_stage0
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data_local" / "a15"
RES = ROOT / "data_local" / "reservoir" / "date=2025-08-01" / "candles.parquet"
OUTD = ROOT / "output" / "a15"
HOLDOUT = pd.Timestamp("2026-04-01T00:00:00Z")
START = pd.Timestamp("2025-08-01T00:00:00Z")
END = pd.Timestamp("2026-03-31T23:00:00Z")
K = 1000.0
VPS_PER_H = 11.0 / 730.0
MARGIN = 10.0
ANCHOR = 0.0000125
PAIRS = {"HYPE": ("HYPE", "@107"), "UBTC": ("BTC", "@142"), "UETH": ("ETH", "@151"), "USOL": ("SOL", "@156")}

lines: list[str] = []


def out(s: str = "") -> None:
    print(s, flush=True)
    lines.append(s)


def universe() -> list[str]:
    t = pq.read_table(RES, columns=["coin", "asset_class", "base_symbol", "quote_symbol"]).to_pandas()
    t = t.drop_duplicates()
    keep = []
    for base, (perp, sid) in PAIRS.items():
        sp = ((t.asset_class == "spot") & (t.coin == sid) & (t.base_symbol == base) & (t.quote_symbol == "USDC")).any()
        pp = ((t.asset_class == "perp") & (t.coin == perp)).any()
        if sp and pp:
            keep.append(base)
    return keep


def load_funding(perp: str, fname: str = "funding") -> tuple[pd.DataFrame, int]:
    d = pd.read_parquet(DATA / f"{fname}_{perp}.parquet")
    dup = int(d.hour.duplicated().sum())
    d = d.drop_duplicates("hour", keep="first").set_index("hour").sort_index()
    return d, dup


def grid(a: pd.Timestamp, b: pd.Timestamp) -> pd.DatetimeIndex:
    """settlement hours t with a < t <= b"""
    return pd.date_range(a + pd.Timedelta(hours=1), b, freq="h")


def hlp_period(h: pd.DataFrame, a: pd.Timestamp, b: pd.Timestamp) -> dict:
    t = h.time
    i0 = int((t - a).abs().idxmin())
    i1 = int((t - b).abs().idxmin())
    av = h.account_value.to_numpy()
    pnl = h.pnl.to_numpy()
    g = (pnl[i0 + 1:i1 + 1] - pnl[i0:i1]) / av[i0:i1]
    R = float(np.prod(1 + g) - 1)
    hrs = (t[i1] - t[i0]).total_seconds() / 3600
    return {"t0": str(t[i0]), "t1": str(t[i1]), "R": R, "hours": hrs, "ann": R * 8760 / hrs}


def basis_range(sp: pd.DataFrame, pp: pd.DataFrame, a: pd.Timestamp, b: pd.Timestamp) -> float:
    m = sp[["open_time", "close"]].merge(pp[["open_time", "close"]], on="open_time", suffixes=("_s", "_p"))
    m = m[(m.open_time >= a) & (m.open_time <= b)]
    bs = m.close_s / m.close_p - 1
    return float(bs.max() - bs.min())


def bound(r: pd.Series, Kp: float, a_full: float, periods: dict, a_per: dict) -> tuple[dict, pd.Series]:
    """r indexed by settlement hour over the full window. B before first settlement = B0."""
    B0 = Kp * (1 + a_full)
    B = B0 * np.cumprod(1 + np.maximum(r.to_numpy(), 0.0))
    Bs = pd.Series(B, index=r.index)
    res = {}
    for name, (a, b) in periods.items():
        Bstart = B0 if a == START else float(Bs.loc[a])
        Bend = float(Bs.loc[b])
        res[name] = {"B_start": Bstart, "B_end": Bend, "a": a_per[name],
                     "U": Bend - Bstart + a_per[name] * Bstart}
    return res, Bs


def main() -> int:
    OUTD.mkdir(parents=True, exist_ok=True)
    js: dict = {}
    out("AMENDMENT 15 — STAGE 0 (can't-pass bound). Train only; holdout sealed.")
    uni = universe()
    out(f"UNIVERSE (15c, Reservoir 2025-08-01): {', '.join(uni)}  (n = {len(uni)})")
    n = len(uni)
    Kp = K / n
    js["universe"] = uni

    # HLP and halves
    h = pd.read_parquet(DATA / "hlp_alltime.parquet").sort_values("time_ms").reset_index(drop=True)
    assert (h.time < HOLDOUT).all()
    gaps = h.time.diff().dropna().dt.total_seconds() / 86400
    hw = h[(h.time >= START - pd.Timedelta(days=40)) & (h.time <= END + pd.Timedelta(hours=1))]
    gw = hw.time.diff().dropna().dt.total_seconds() / 86400
    mid = START + (END - START) / 2
    im = int((h.time - mid).abs().idxmin())
    M = h.time[im].floor("h")
    periods = {"full": (START, END), "half1": (START, M), "half2": (M, END)}
    hours = {k: len(grid(a, b)) for k, (a, b) in periods.items()}
    out(f"WINDOW: settlements in ({START}, {END}] = {hours['full']} h. Midpoint {mid}; nearest HLP point "
        f"{h.time[im]} -> M = {M}. Half 1: {hours['half1']} h, half 2: {hours['half2']} h.")
    js["M"] = str(M)
    js["hours"] = hours
    out(f"HLP allTime points: {len(h)} kept (all <= cut); spacing near the window: median {gw.median():.2f} d, "
        f"max {gw.max():.2f} d; whole series median {gaps.median():.2f} d.")
    # b3
    al = h.account_value.notna() & h.pnl.notna()
    flows = h.account_value.diff() - h.pnl.diff()
    hp = {k: hlp_period(h, a, b) for k, (a, b) in periods.items()}
    js["hlp"] = hp
    b3_ok = bool(al.all()) and gw.max() <= 31
    out(f"b3 (internal only): both series present at every point: {bool(al.all())}; max spacing in window "
        f"{gw.max():.2f} d (<= 31 required for 'at least monthly'); flows over the window "
        f"(sum of dAV - dpnl): {flows[(h.time > START) & (h.time <= END)].sum():,.0f} USD -> "
        f"{'CONSISTENT' if b3_ok else 'FAIL'}")
    js["b3_ok"] = b3_ok
    for k, v in hp.items():
        out(f"  HLP {k}: points {v['t0'][:16]} -> {v['t1'][:16]} ({v['hours']:.0f} h): return {v['R']*100:+.3f}%, "
            f"annualized {v['ann']*100:+.2f}%")
    # DefiLlama soft check
    man = json.loads((DATA / "manifest.json").read_text())
    out(f"DefiLlama: {man.get('defillama')}")
    dl = DATA / "defillama_hlp.parquet"
    js["defillama"] = {}
    if dl.exists():
        d = pd.read_parquet(dl)
        assert (d.time < HOLDOUT).all()
        for k, (a, b) in periods.items():
            s = d[(d.time > a) & (d.time <= b + pd.Timedelta(hours=1))]
            if len(s):
                js["defillama"][k] = float(s.apy.mean())
                out(f"  DefiLlama {k}: {len(s)} daily rows, mean APY {s.apy.mean():.2f}% "
                    f"(HLP vaultDetails annualized {hp[k]['ann']*100:+.2f}%)")
            else:
                out(f"  DefiLlama {k}: no rows")

    # per pair
    js["pairs"] = {}
    b2_fail = []
    out("")
    out("PAIRS")
    for base in uni:
        perp, sid = PAIRS[base]
        f, dup = load_funding(perp)
        sp = pd.read_parquet(DATA / f"candles_1d_spot_{base}.parquet")
        pp = pd.read_parquet(DATA / f"candles_1d_perp_{perp}.parquet")
        g = grid(START, END)
        present = f.index.intersection(g)
        r = f.rate.reindex(g).fillna(0.0)
        missing = len(g) - len(present)
        dup_w = int(pd.read_parquet(DATA / f"funding_{perp}.parquet").hour.pipe(lambda s: s[(s > START) & (s <= END)]).duplicated().sum())
        mode_str = f.loc[present, "rate_str"].mode().iloc[0]
        mode_ok = (mode_str in ("0.0000125", "1.25e-05")) and float(mode_str) == ANCHOR
        share_anchor = float((f.loc[present, "rate"] == ANCHOR).sum() / len(g))
        if not mode_ok:
            b2_fail.append(base)
        # b1
        fb, _ = load_funding(perp, "funding_b1")
        A = f.rate_str.reindex(g)
        Bb = fb.rate_str.reindex(g)
        b1_ok = bool(A.notna().equals(Bb.notna()) and (A.dropna() == Bb.dropna()).all())
        a_per = {k: max(0.01, basis_range(sp, pp, a, b)) for k, (a, b) in periods.items()}
        res, Bs = bound(r, Kp, a_per["full"], periods, a_per)
        first_spot = sp.open_time.min()
        vw = sp[(sp.open_time >= START) & (sp.open_time <= END)]
        med_vol = float((vw.volume * vw.close).median())
        neg = r < 0
        fund_part = res["full"]["B_end"] - res["full"]["B_start"]
        anchor_pay = Kp * 0.1095 * hours["full"] / 8760
        js["pairs"][base] = {"perp": perp, "spot": sid, "first_spot_day": str(first_spot.date()),
                             "median_spot_vol_usd": med_vol, "a": a_per, "bound": res,
                             "funding_part": fund_part, "anchor": anchor_pay,
                             "neg_share": float(neg.mean()), "neg_cost_usd_on_Kp": float(r[neg].sum() * Kp),
                             "b2": {"mode": mode_str, "ok": mode_ok, "share_at_anchor": share_anchor,
                                    "missing": missing, "dup_in_window": dup_w},
                             "b1_ok": b1_ok}
        out(f"{base}/{perp} (spot {sid}): first spot day {first_spot.date()}; median daily spot volume in window "
            f"USD {med_vol:,.0f}")
        out(f"  b2: modal rate {mode_str} ({'OK' if mode_ok else 'NOT 0.0000125 -> STOP'}); share of hours at it "
            f"{share_anchor*100:.1f}%; missing hours {missing}; duplicated hours {dup_w}")
        out(f"  b1: second (monthly) pagination identical hour by hour: {b1_ok}")
        out(f"  basis allowance a: full {a_per['full']*100:.2f}%, half1 {a_per['half1']*100:.2f}%, half2 {a_per['half2']*100:.2f}%")
        for k in periods:
            out(f"  U_p {k}: {res[k]['U']:.2f} USD (B {res[k]['B_start']:.2f} -> {res[k]['B_end']:.2f})")
        out(f"  d: funding part {fund_part:.2f} vs interest-only anchor {anchor_pay:.2f} "
            f"(ratio {fund_part/anchor_pay:.2f}); negative hours {neg.mean()*100:.1f}%, cost {r[neg].sum()*Kp:.2f} USD on K_p")

    if b2_fail:
        out(f"b2 FAILED for {b2_fail}: run STOPS here; shown to the operator.")
        (OUTD / "stage0_report.txt").write_text("\n".join(lines), encoding="utf-8")
        return 2

    # stop rule
    out("")
    out("STOP RULE (15e): shortfall = hurdle - (U - VPS); stop if > USD 10 in any period")
    js["periods"] = {}
    stop = False
    for k in periods:
        U = sum(js["pairs"][p]["bound"][k]["U"] for p in uni)
        vps = VPS_PER_H * hours[k]
        hurdle = max(hp[k]["ann"], 0.0) * K * hours[k] / 8760
        sf = hurdle - (U - vps)
        stop |= sf > MARGIN
        js["periods"][k] = {"U": U, "VPS": vps, "U_minus_VPS": U - vps, "hurdle": hurdle, "shortfall": sf,
                            "U_ann": U / K * 8760 / hours[k]}
        out(f"  {k:5s}: U {U:7.2f} | U-VPS {U - vps:7.2f} | max(HLP,0)xK {hurdle:7.2f} | shortfall {sf:+7.2f} "
            f"-> {'STOP' if sf > MARGIN else 'ok'}   (U annualized {U / K * 8760 / hours[k] * 100:.2f}%, "
            f"hurdle annualized {max(hp[k]['ann'], 0)*100:.2f}%)")
    js["verdict"] = "STOPPED" if stop else "PROCEED"
    out(f"VERDICT: {js['verdict']}")

    # context
    out("")
    out("CONTEXT (report only)")
    rU = js["periods"]["full"]["U_ann"]
    den = rU - max(hp["full"]["ann"], 0.0)
    if den > 0:
        k0 = 132 / den
        js["K0"] = k0
        out(f"  capacity: K*_0 = 132 / ({rU*100:.2f}% - {max(hp['full']['ann'],0)*100:.2f}%) = USD {k0:,.0f} (floor for K*)")
        for p in uni:
            mv = js["pairs"][p]["median_spot_vol_usd"]
            nK0 = 2 / 3 * k0 / n
            nK = 2 / 3 * K / n
            out(f"    {p}: perp notional per pair at K*_0 {nK0:,.0f} USD = {nK0/mv*100:.4f}% of median daily spot "
                f"volume; at K {nK:,.0f} USD = {nK/mv*100:.5f}%")
    else:
        js["K0"] = None
        out("  capacity: there is no break-even capital even for the bound")
    for base in uni:
        perp, _ = PAIRS[base]
        f, _ = load_funding(perp)
        sp = pd.read_parquet(DATA / f"candles_1d_spot_{base}.parquet")
        pp = pd.read_parquet(DATA / f"candles_1d_perp_{perp}.parquet")
        a0 = max(sp.open_time.min(), f.index.min().floor("D"))
        g = grid(a0, END)
        r = f.rate.reindex(g).fillna(0.0)
        a = max(0.01, basis_range(sp, pp, a0, END))
        B = Kp * (1 + a) * np.cumprod(1 + np.maximum(r.to_numpy(), 0))
        U = B[-1] - Kp * (1 + a) + a * Kp * (1 + a)
        out(f"  own window {base}: from {a0.date()} ({len(g)} h): bound {U:.2f} USD on K_p {Kp:.0f}, "
            f"annualized {U / Kp * 8760 / len(g) * 100:.2f}% (a {a*100:.2f}%)")
    out("  funding-only from 2023-05, notional 1 (annualized; missing hours 0):")
    for perp in ["HYPE", "BTC", "ETH", "SOL"]:
        f, _ = load_funding(perp)
        g = grid(f.index.min() - pd.Timedelta(hours=1), END)
        r = f.rate.reindex(g).fillna(0.0)
        for y, s in list(r.groupby(r.index.year)) + [("all", r)]:
            H = len(s)
            out(f"    {perp} {y}: {H} h, mean {s.sum()*8760/H*100:6.2f}%, positive-only "
                f"{s.clip(lower=0).sum()*8760/H*100:6.2f}%, negative hours {(s<0).mean()*100:5.1f}%, "
                f"their cost {s.clip(upper=0).sum()*8760/H*100:6.2f}%")
    for p in uni:
        v = js["pairs"][p]
        out(f"  primary window {p}: negative hours {v['neg_share']*100:.1f}%, cost {v['neg_cost_usd_on_Kp']:.2f} USD on K_p")
    (OUTD / "stage0.json").write_text(json.dumps(js, indent=1, default=str))
    (OUTD / "stage0_report.txt").write_text("\n".join(lines), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
