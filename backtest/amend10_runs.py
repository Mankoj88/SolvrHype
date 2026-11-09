"""Amendment 10 — the engine runs behind the gate, ONE PROCESS AT A TIME.

Together with
    python -m backtest.baseline_bias               (G1, the exact design bias)
    python -m backtest.amend10_score --gate-only   (backtest/output/amend10_gate.txt)
    python -m backtest.amend10_score --short-only  (10g, backtest/output/amend10_short.txt)
this reproduces the recorded amendment-10 result: the buffered baseline FAILED its
gate and was not adopted.

  python -m backtest.amend10_runs            run all 15; stop at the first failure
  python -m backtest.amend10_runs --dry-run  print the 15 commands only

L1-L5 re-run five nulls under --baseline-mode legacy (amendment 1b). Each must
reproduce its recorded run exactly: diag and horizons, plus identical CSV bytes.
N1-N10 run the named nulls under the buffered baseline. Because that mode failed
its gate, the engine refuses it unless --i-understand-buffered-failed-gate is
given, and this script passes that flag only so the failure stays reproducible.
The amendment-10f re-measurement is deliberately absent: the gate failed, so it
is not authorised. TRAIN only; the holdout is never read.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

try:                                  # optional: peak memory incl. child processes
    import psutil
except ImportError:                   # pragma: no cover
    psutil = None

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "backtest" / "output"
ACK = "--i-understand-buffered-failed-gate"
LEG = ["--baseline-mode", "legacy", "--out-tag", "a10legacy", "--dump-baseline"]
BUF = ["--baseline-mode", "buffered", ACK, "--dump-baseline"]
F1H = ["--dedup-hours", "72", "--extra-cost", "0.0009"]
F1H_REC = F1H + ["--mfe-mae", "--mfe-mae-hours", "72"]   # the recorded 1h-null flags (exp 10)
F15 = ["--dedup-hours", "6", "--extra-cost", "0.0009"]
F4H72 = ["--dedup-hours", "72"]
F4H48 = ["--dedup-hours", "48", "--extra-cost", "0.0009"]


def _d(hours):
    return ["--defining-lookback-hours", str(hours)]


# (label, signal, flags, reproduction: (recorded dir for diag+horizons, dir for bytes, files))
RUNS = [
    ("L1 null_random legacy", "null_random", LEG,
     ("null_random/20260728_151104Z", "null_random/20261109_070411Z", ["events.csv"])),
    ("L2 null_random_4h d72 legacy", "null_random_4h", F4H72 + LEG,
     ("null_random_4h/20260728_113640Z", "null_random_4h/20261109_070409Z", ["events.csv"])),
    ("L3 null_random_15m legacy", "null_random_15m", F15 + LEG,
     ("null_random_15m/20261104_092633Z", "null_random_15m/20261104_092633Z",
      ["events.csv", "baseline_draws.csv"])),
    ("L4 null_random_1h_long legacy", "null_random_1h_long", F1H_REC + LEG,
     ("null_random_1h_long/20261109_084356Z", "null_random_1h_long/20261109_084356Z",
      ["events.csv", "baseline_draws.csv"])),
    ("L5 null_random_1h_short legacy", "null_random_1h_short", F1H_REC + LEG,
     ("null_random_1h_short/20261109_084356Z", "null_random_1h_short/20261109_084356Z",
      ["events.csv", "baseline_draws.csv"])),
    ("N1 null_random buffered D0", "null_random", BUF, None),
    ("N2 null_random_15m buffered D0", "null_random_15m", F15 + BUF, None),
    ("N3 null_random_4h d72 buffered D0", "null_random_4h", F4H72 + BUF, None),
    ("N4 null_random_4h d72 buffered D200", "null_random_4h", F4H72 + BUF + _d(200), None),
    ("N5 null_random_4h d48 buffered D0", "null_random_4h", F4H48 + BUF, None),
    ("N6 null_random_4h d48 buffered D768", "null_random_4h", F4H48 + BUF + _d(768), None),
    ("N7 null_random_1h_long buffered D0", "null_random_1h_long", F1H + BUF, None),
    ("N8 null_random_1h_long buffered D72", "null_random_1h_long", F1H + BUF + _d(72), None),
    ("N9 null_random_1h_short buffered D0", "null_random_1h_short", F1H + BUF, None),
    ("N10 null_random_1h_short buffered D72", "null_random_1h_short",
     F1H + BUF + _d(72), None),
]


def command(signal: str, flags: list[str]) -> list[str]:
    return [sys.executable, "-m", "backtest.event_study", "--signal", signal, *flags]


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def reproduces(new: Path, ref) -> tuple[bool, str]:
    jd, bd, files = ref
    a = json.loads((OUT / jd / "results.json").read_text(encoding="utf-8"))
    b = json.loads((new / "results.json").read_text(encoding="utf-8"))
    ok = a["diag"] == {k: v for k, v in b["diag"].items() if k in a["diag"]}
    for h in a["meta"]["horizons"]:
        ok &= all(a["horizons"][h][k] == b["horizons"][h][k] for k in a["horizons"][h])
    parts = [f"diag+horizons vs {jd.split('/')[1]} {'EXACT' if ok else 'MISMATCH'}"]
    for f in files:
        same = _sha(OUT / bd / f) == _sha(new / f)
        ok &= same
        parts.append(f"{f} {'identical' if same else 'DIFFERS'}")
    return ok, "; ".join(parts)


def run_one(label: str, signal: str, flags: list[str]) -> tuple[int, Path | None, float, float]:
    stem = re.sub(r"[^A-Za-z0-9]+", "_", label)
    log, err = OUT / f"amend10_{stem}.log", OUT / f"amend10_{stem}.err"
    t0, peak = time.time(), 0
    with open(log, "w") as fo, open(err, "w") as fe:
        p = subprocess.Popen(command(signal, flags), cwd=ROOT, stdout=fo, stderr=fe)
        ps = psutil.Process(p.pid) if psutil else None
        while p.poll() is None:
            if ps is not None:
                try:
                    for q in [ps] + ps.children(recursive=True):
                        mi = q.memory_info()
                        peak = max(peak, getattr(mi, "peak_wset", mi.rss))
                except psutil.NoSuchProcess:
                    pass
            time.sleep(0.2)
        rc = p.wait()
    lines = err.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    m = re.search(r"output: (.+)$", lines[-1]) if lines else None
    out = Path(m.group(1).strip()) if (rc == 0 and m) else None
    return rc, out, time.time() - t0, peak / 2**20


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--dry-run" in argv:
        for label, sig, flags, _ in RUNS:
            print(f"{label:<40} {' '.join(command(sig, flags)[1:])}")
        return 0
    for label, sig, flags, ref in RUNS:
        rc, out, secs, mb = run_one(label, sig, flags)
        if out is None:
            print(f"{label}: exit {rc} — RUN FAILED OR KILLED; stopping (nothing from it is "
                  f"used)", flush=True)
            return 1
        note = ""
        if ref:
            ok, note = reproduces(out, ref)
            if not ok:
                print(f"{label}: REPRODUCTION FAILED ({note}); stopping", flush=True)
                return 2
        print(f"{label:<40} exit 0 {secs:5.0f}s peak {mb:6.0f} MB -> {out.name}  {note}",
              flush=True)
    print("all 15 runs complete; next: python -m backtest.baseline_bias, then "
          "python -m backtest.amend10_score --gate-only (and --short-only for 10g)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
