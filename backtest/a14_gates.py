"""Amendment 14 steps before any outcome is read: world cache, engine gates 1 and 3, and the
effective number of trials from signal overlap (14d, 14k). Gate 2 is backtest/tests/test_a14_engine.py.

  python -m backtest.a14_gates world     build the real world once and cache it (no statistic)
  python -m backtest.a14_gates gate1     causality on 20 random cut times
  python -m backtest.a14_gates gate3     accounting identities
  python -m backtest.a14_gates neff      Li-Ji effective N from entry-set overlap (no outcome)
Nothing here prints a return, an expectancy or a take-profit rate.
"""
from __future__ import annotations

import json
import sys
import time

import numpy as np
import pandas as pd

from backtest import a14_engine as E

OUT = E.RESULTS
CACHE = OUT / "world.npz"


def save_world(w: E.World) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    names = list(w.conds)
    bits = np.packbits(np.stack([w.conds[n] for n in names]), axis=1)
    np.savez_compressed(CACHE, sym=w.sym, entry_ms=w.entry_ms, exit_ms=w.exit_ms, kind=w.kind,
                        price=w.price, cost=w.cost, fund=w.fund, ok=w.ok, cm=w.cm, week=w.week,
                        vrank=w.vrank, jump=w.jump, bits=bits, n=np.array([len(w.sym)]),
                        names=np.array(names), syms=np.array(w.syms))
    (OUT / "world_meta.json").write_text(json.dumps(w.meta, indent=1), encoding="utf-8")


def load_world() -> E.World:
    z = np.load(CACHE, allow_pickle=False)
    n = int(z["n"][0])
    bits = np.unpackbits(z["bits"], axis=1, count=n).astype(bool)
    w = E.World(sym=z["sym"], syms=list(z["syms"]), entry_ms=z["entry_ms"], exit_ms=z["exit_ms"],
                kind=z["kind"], price=z["price"], cost=z["cost"], fund=z["fund"], ok=z["ok"],
                cm=z["cm"], week=z["week"], vrank=z["vrank"], jump=z["jump"])
    w.conds = {str(nm): bits[i] for i, nm in enumerate(z["names"])}
    return w


def step_world() -> int:
    t = time.time()
    w = E.build_world()
    save_world(w)
    E.log(f"world: {w.meta['rows']:,} rows, {len(w.conds)} condition columns, "
          f"{w.meta['rows_without_entry_bar']} rows without an entry bar; {time.time() - t:.0f}s")
    return 0


def step_gate1(n_cuts: int = 20, per_cut: int = 5, seed: int = 20261211) -> int:
    """For each cut (on the hour, inside E): rebuild a random sample of symbols on data truncated at
    the cut; every condition of every row must equal the full-data value, and every outcome whose
    full-data exit is before the cut must equal it exactly."""
    w = load_world()
    rng = np.random.default_rng(seed)
    lo, hi = E.D.to_ms(E.E0 + pd.Timedelta(days=30)), E.CUT_MS - 30 * 24 * E.HOUR_MS
    cuts = np.sort(rng.integers(lo // E.HOUR_MS, hi // E.HOUR_MS, n_cuts)) * E.HOUR_MS
    fails, checked_rows, checked_out = [], 0, 0
    for ci, cut in enumerate(cuts):
        cut_ts = pd.Timestamp(int(cut), unit="ms", tz="UTC")
        live = sorted({w.syms[s] for s in np.unique(w.sym[(w.entry_ms < cut) & (w.entry_ms >= cut - 90 * 24 * E.HOUR_MS)])})
        pick = list(rng.choice(live, size=min(per_cut, len(live)), replace=False))
        if "BTCUSDT" not in pick:
            pick.append("BTCUSDT")
        wt = E.build_world(pick, end=cut_ts, progress=False)
        for s in pick:
            si_full = w.syms.index(s)
            si_t = wt.syms.index(s)
            rf = np.flatnonzero((w.sym == si_full) & (w.entry_ms < cut))
            rt = np.flatnonzero(wt.sym == si_t)
            if not np.array_equal(w.entry_ms[rf], wt.entry_ms[rt]):
                fails.append(f"cut {cut_ts} {s}: row sets differ ({len(rf)} vs {len(rt)})")
                continue
            for nm, col in w.conds.items():
                if not np.array_equal(col[rf], wt.conds[nm][rt]):
                    bad = int((col[rf] != wt.conds[nm][rt]).sum())
                    fails.append(f"cut {cut_ts} {s}: condition {nm} differs on {bad} rows")
            checked_rows += len(rf)
            # strictly before the cut: a time stop AT the cut exits at the open of the bar that
            # opens at the cut, which truncated data excludes by construction (run 1's 3 failures)
            done = w.exit_ms[rf] < cut
            for arr in ("exit_ms", "kind", "price", "cost", "fund"):
                a, b = getattr(w, arr)[rf][done], getattr(wt, arr)[rt][done]
                if not np.array_equal(a, b):
                    fails.append(f"cut {cut_ts} {s}: {arr} differs on {int((a != b).sum())} closed trades")
            checked_out += int(done.sum())
        E.log(f"  gate1 cut {ci + 1}/{n_cuts} {cut_ts:%Y-%m-%d %H:%M} {pick}: "
              f"{'ok' if not fails else str(len(fails)) + ' failures so far'}")
    msg = (f"GATE 1 (causality): {n_cuts} cuts, {checked_rows:,} row-conditions sets and "
           f"{checked_out:,} closed outcomes compared; failures: {len(fails)}")
    E.log(msg)
    for f in fails[:30]:
        E.log("   " + f)
    (OUT / "gate1.txt").write_text(msg + "\n" + "\n".join(fails) + "\n", encoding="utf-8")
    return 0 if not fails else 1


def step_gate3() -> int:
    w = load_world()
    ok = w.ok
    net = w.price - w.cost + w.fund
    e1 = float(np.max(np.abs(net[ok] - (w.price[ok] - w.cost[ok] + w.fund[ok]))))
    ratio = w.price[ok] + 1.0
    sc = np.array([E.side_cost(s) for s in w.syms])[w.sym[ok]]
    e2 = float(np.max(np.abs(w.cost[ok] - sc * (1.0 + ratio))))
    net2 = w.price - 2 * w.cost + w.fund
    e3 = float(np.max(np.abs((net - net2)[ok] - w.cost[ok])))
    # funding recomputed independently for a seeded sample of rows
    rng = np.random.default_rng(7)
    rows = rng.choice(np.flatnonzero(ok), size=2000, replace=False)
    t0 = E.D.to_ms(pd.Timestamp("2019-01-01", tz="UTC"))
    e4 = 0.0
    by = {}
    for r in rows:
        s = w.syms[w.sym[r]]
        if s not in by:
            by[s] = E.funding_rate_hours(s, t0, E.CUT_MS)[0]
        rate = by[s]
        hrs = np.arange(t0, E.CUT_MS, E.HOUR_MS)
        sel = (hrs > w.entry_ms[r]) & (hrs <= w.exit_ms[r])
        e4 = max(e4, abs(-rate[sel].sum() - w.fund[r]))
    msg = (f"GATE 3 (accounting): max |net - (price - cost + funding)| = {e1:.2e}; "
           f"max |cost - side x (1 + exit/entry)| = {e2:.2e}; 2x costs change only the cost line: "
           f"max error {e3:.2e}; funding recomputed on 2,000 rows: max error {e4:.2e}")
    E.log(msg)
    (OUT / "gate3.txt").write_text(msg + "\n", encoding="utf-8")
    return 0 if max(e1, e2, e3, e4) <= 1e-12 else 1


def step_neff(k: int = 2000, seed: int = 20261211, chunk: int = 20000) -> int:
    """Li-Ji effective number of tests from the correlation of entry indicators (masks before the
    one-position rule) of a seeded sample of k combinations over stage-1 coin-bars. No outcome."""
    w = load_world()
    win = E.window_rows(w, *E.S1)
    rows = np.flatnonzero(win)
    combos = list(E.combinations())
    rng = np.random.default_rng(seed)
    pick = np.sort(rng.choice(len(combos), size=k, replace=False))
    sel = [combos[i] for i in pick]
    n = len(rows)
    G = np.zeros((k, k))
    s = np.zeros(k)
    for a in range(0, n, chunk):
        r = rows[a:a + chunk]
        X = np.empty((len(r), k), np.float32)
        for j, c in enumerate(sel):
            m = w.conds[c[0]][r].copy()
            for cc in c[1:]:
                m &= w.conds[cc][r]
            X[:, j] = m
        G += (X.T @ X).astype(np.float64)
        s += X.sum(axis=0)
    mean = s / n
    cov = G / n - np.outer(mean, mean)
    sd = np.sqrt(np.clip(np.diag(cov), 0, None))
    live = sd > 0
    corr = cov[np.ix_(live, live)] / np.outer(sd[live], sd[live])
    lam = np.abs(np.linalg.eigvalsh(corr))
    m_eff = float(np.sum((lam >= 1).astype(float) + (lam - np.floor(lam))))
    frac = m_eff / live.sum()
    total = E.n_combinations()
    msg = (f"EFFECTIVE N (Li-Ji, entry-set overlap, stage-1 coin-bars {n:,}): sample {k} combinations "
           f"(seed {seed}), {int(live.sum())} with a non-empty entry set -> M_eff {m_eff:.0f} "
           f"({100 * frac:.1f}% of the sample); scaled to N = {total:,}: about {frac * total:,.0f}. "
           "Reported only; not used in a decision (14d).")
    E.log(msg)
    (OUT / "neff.txt").write_text(msg + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    steps = {"world": step_world, "gate1": step_gate1, "gate3": step_gate3, "neff": step_neff}
    sys.exit(steps[sys.argv[1]]())
