"""Amendment 15 check c (docs/backtest_preregistration.md 15g c): independent re-computation of Stage 0.

Written from the registered text only; imports nothing from a15_data / a15_stage0. Re-reads the stored
files with plain Python loops (no shared helper, no vectorised path) and compares the Stage 0 bound
(per pair, per period), the HLP figures and the shortfalls with backtest/output/a15/stage0.json to
1e-6 relative. Also re-runs the holdout assert independently.

Also re-checks b1 independently (hours where the two paginations differ) and, with --selftest-b1,
proves that check is sensitive: it copies the stored funding files to a temporary folder, changes one
hour's rate, confirms exactly that hour is flagged, and deletes the copy. Stored data are not touched.

Usage: python -m backtest.a15_check
       python -m backtest.a15_check --selftest-b1
"""
from __future__ import annotations

import datetime as dt
import json
import shutil
import sys
import tempfile
from pathlib import Path

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data_local" / "a15"
S0 = ROOT / "output" / "a15" / "stage0.json"
UTC = dt.timezone.utc
HOLD = dt.datetime(2026, 4, 1, tzinfo=UTC)
T0 = dt.datetime(2025, 8, 1, tzinfo=UTC)
T1 = dt.datetime(2026, 3, 31, 23, tzinfo=UTC)
PERP = {"HYPE": "HYPE", "UBTC": "BTC", "UETH": "ETH", "USOL": "SOL"}
H = dt.timedelta(hours=1)


def rows(name: str) -> list[dict]:
    return pq.read_table(DATA / name).to_pylist()


def to_dt(x) -> dt.datetime:
    if isinstance(x, dt.datetime):
        return x if x.tzinfo else x.replace(tzinfo=UTC)
    return dt.datetime.fromtimestamp(int(x) / 1000, tz=UTC)


def hour_of(ms: int) -> dt.datetime:
    t = dt.datetime.fromtimestamp(ms / 1000, tz=UTC)
    base = t.replace(minute=0, second=0, microsecond=0)
    return base + H if (t - base) >= dt.timedelta(minutes=30) else base


def b1_diff(data: Path, perp: str) -> list[dt.datetime]:
    """Hours in (T0, T1] where the main and the monthly pagination disagree (value or presence)."""
    def load(name):
        m = {}
        for r in pq.read_table(data / name, columns=["time_ms", "rate_str"]).to_pylist():
            h = hour_of(r["time_ms"])
            if T0 < h <= T1 and h not in m:
                m[h] = r["rate_str"]
        return m
    a, b = load(f"funding_{perp}.parquet"), load(f"funding_b1_{perp}.parquet")
    return sorted(h for h in set(a) | set(b) if a.get(h) != b.get(h))


def selftest_b1() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="a15_b1_"))
    try:
        for perp in PERP.values():
            for n in (f"funding_{perp}.parquet", f"funding_b1_{perp}.parquet"):
                shutil.copy(DATA / n, tmp / n)
        target = dt.datetime(2025, 12, 15, 13, tzinfo=UTC)
        t = pq.read_table(tmp / "funding_b1_ETH.parquet").to_pylist()
        hit = [r for r in t if hour_of(r["time_ms"]) == target]
        assert len(hit) == 1
        hit[0]["rate_str"] = "0.0000126" if hit[0]["rate_str"] != "0.0000126" else "0.0000125"
        import pyarrow as pa
        pq.write_table(pa.Table.from_pylist(t, schema=pq.read_schema(tmp / "funding_b1_ETH.parquet")),
                       tmp / "funding_b1_ETH.parquet")
        got = {perp: b1_diff(tmp, perp) for perp in PERP.values()}
        ok = got["ETH"] == [target] and all(not v for k, v in got.items() if k != "ETH")
        print(f"b1 self-test: changed ETH {target}; flagged {{{', '.join(f'{k}: {[str(h) for h in v]}' for k, v in got.items())}}}"
              f" -> {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def close(a: float, b: float, tol: float = 1e-6) -> bool:
    return abs(a - b) <= tol * max(1.0, abs(a), abs(b))


def main() -> int:
    if "--selftest-b1" in sys.argv[1:]:
        return selftest_b1()
    s0 = json.loads(S0.read_text())
    bad: list[str] = []
    for perp in PERP.values():
        d = b1_diff(DATA, perp)
        print(f"b1 (independent) {perp}: {len(d)} differing hours")
        if d:
            bad.append(f"b1 {perp}")

    # holdout assert, independent
    hold_ms = int(HOLD.timestamp() * 1000)
    for f in sorted(DATA.glob("*.parquet")):
        for r in pq.read_table(f).to_pylist():
            for k, v in r.items():
                if isinstance(v, dt.datetime) and to_dt(v) >= HOLD:
                    bad.append(f"holdout {f.name}")
                elif k.endswith("_ms") and v is not None and int(v) >= hold_ms:
                    bad.append(f"holdout {f.name}")
    print(f"holdout assert (independent): {'PASS' if not any(b.startswith('holdout') for b in bad) else 'FAIL'}")

    # HLP
    hp = sorted(rows("hlp_alltime.parquet"), key=lambda r: r["time_ms"])
    ts = [dt.datetime.fromtimestamp(r["time_ms"] / 1000, tz=UTC) for r in hp]

    def nearest(t):
        best = 0
        for i, x in enumerate(ts):
            if abs((x - t).total_seconds()) < abs((ts[best] - t).total_seconds()):
                best = i
        return best

    mid = T0 + (T1 - T0) / 2
    M = ts[nearest(mid)].replace(minute=0, second=0, microsecond=0)
    if str(M) != s0["M"]:
        bad.append(f"M {M} vs {s0['M']}")
    per = {"full": (T0, T1), "half1": (T0, M), "half2": (M, T1)}
    hrs = {k: int((b - a) / H) for k, (a, b) in per.items()}
    for k in per:
        if hrs[k] != s0["hours"][k]:
            bad.append(f"hours {k}")
    hlp_ann = {}
    for k, (a, b) in per.items():
        i0, i1 = nearest(a), nearest(b)
        R = 1.0
        for i in range(i0 + 1, i1 + 1):
            R *= 1 + (hp[i]["pnl"] - hp[i - 1]["pnl"]) / hp[i - 1]["account_value"]
        R -= 1
        ann = R * 8760 / ((ts[i1] - ts[i0]).total_seconds() / 3600)
        hlp_ann[k] = ann
        ok = close(ann, s0["hlp"][k]["ann"])
        print(f"HLP {k}: annualized {ann*100:+.4f}% {'match' if ok else 'MISMATCH'}")
        if not ok:
            bad.append(f"hlp {k}")

    Kp = 1000.0 / len(s0["universe"])
    tot = {k: 0.0 for k in per}
    for base in s0["universe"]:
        perp = PERP[base]
        rate = {}
        for r in rows(f"funding_{perp}.parquet"):
            h = hour_of(r["time_ms"])
            if h not in rate:
                rate[h] = float(r["rate_str"])
        spot = {to_dt(r["open_time"]): r["close"] for r in rows(f"candles_1d_spot_{base}.parquet")}
        perpc = {to_dt(r["open_time"]): r["close"] for r in rows(f"candles_1d_perp_{perp}.parquet")}

        def arange(a, b):
            v = [spot[t] / perpc[t] - 1 for t in spot if t in perpc and a <= t <= b]
            return max(0.01, max(v) - min(v))

        A = {k: arange(a, b) for k, (a, b) in per.items()}
        B = Kp * (1 + A["full"])
        Bat = {}
        t = T0
        Bat[t] = B
        while t < T1:
            t += H
            B *= 1 + max(rate.get(t, 0.0), 0.0)
            Bat[t] = B
        for k, (a, b) in per.items():
            U = Bat[b] - Bat[a] + A[k] * Bat[a]
            tot[k] += U
            ref = s0["pairs"][base]["bound"][k]["U"]
            if not close(U, ref):
                bad.append(f"U {base} {k}: {U} vs {ref}")
        print(f"{base}: U full {Bat[T1] - Bat[T0] + A['full'] * Bat[T0]:.6f} "
              f"(stage0 {s0['pairs'][base]['bound']['full']['U']:.6f})")
    for k in per:
        vps = 11.0 * hrs[k] / 730.0
        hurdle = max(hlp_ann[k], 0.0) * 1000.0 * hrs[k] / 8760
        sf = hurdle - (tot[k] - vps)
        ref = s0["periods"][k]
        ok = close(tot[k], ref["U"]) and close(sf, ref["shortfall"]) and close(hurdle, ref["hurdle"])
        print(f"period {k}: U {tot[k]:.6f}, shortfall {sf:+.6f} -> {'STOP' if sf > 10 else 'ok'} "
              f"{'match' if ok else 'MISMATCH'}")
        if not ok:
            bad.append(f"period {k}")
    verdict = "STOPPED" if any(
        max(hlp_ann[k], 0) * 1000 * hrs[k] / 8760 - (tot[k] - 11 * hrs[k] / 730) > 10 for k in per) else "PROCEED"
    if verdict != s0["verdict"]:
        bad.append("verdict")
    print(f"verdict (independent): {verdict}; stage0: {s0['verdict']}")
    print(f"CHECK c: {'PASS' if not bad else 'FAIL ' + '; '.join(bad)}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
