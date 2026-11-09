"""Amendment 11f-g: the real-data engine runs, ONE PROCESS AT A TIME. TRAIN only.

Run only after the 11e gate adopted 11b and the design was locked (commit d11356b). Afterwards
`python -m backtest.amend11_score` writes the report.

  python -m backtest.amend11_runs            run all; stop at the first failure
  python -m backtest.amend11_runs --dry-run  print the commands only

  - L1-L3: experiment 4 under legacy, with --dump-baseline, for the old side. These must
    reproduce the recorded runs exactly; the scorer checks that.
  - X*: experiments 4, 7, 10 long, 10 short and the two 11g inversions under --baseline-mode xs,
    on full train and both halves.
  - N*: the named nulls of the re-measured experiments, under xs (report only).
"""
from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path

try:                                   # optional: peak memory incl. child processes
    import psutil
except ImportError:                    # pragma: no cover
    psutil = None

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "backtest" / "output"
XS = ["--baseline-mode", "xs"]
HALVES = ("full", "half1", "half2")


def _sub(p):
    return [] if p == "full" else ["--sub-period", p]


RUNS = (
    [(f"L exp4 {p} legacy", "trend_pullback_4h",
      ["--dedup-hours", "72", "--dump-baseline", "--baseline-mode", "legacy", "--out-tag",
       "a11legacy"] + _sub(p)) for p in HALVES]
    + [(f"X exp4 {p}", "trend_pullback_4h", ["--dedup-hours", "72"] + XS + _sub(p))
       for p in HALVES]
    + [(f"X exp7 {p}", "breakout_retest_4h",
        ["--dedup-hours", "48", "--extra-cost", "0.0009"] + XS + _sub(p)) for p in HALVES]
    + [(f"X exp10 {d} {p}", f"funding_carry_{d}",
        ["--dedup-hours", "72", "--extra-cost", "0.0009"] + XS + _sub(p))
       for d in ("long", "short") for p in HALVES]
    + [(f"X exp4S {p}", "trend_pullback_4h_short",
        ["--dedup-hours", "72", "--extra-cost", "0.0009"] + XS + _sub(p)) for p in HALVES]
    + [(f"X exp7S {p}", "breakout_retest_4h_short",
        ["--dedup-hours", "48", "--extra-cost", "0.0009"] + XS + _sub(p)) for p in HALVES]
    + [("N null_random_4h d72", "null_random_4h", ["--dedup-hours", "72"] + XS),
       ("N null_random_4h d48", "null_random_4h",
        ["--dedup-hours", "48", "--extra-cost", "0.0009"] + XS),
       ("N null_random_1h_long", "null_random_1h_long",
        ["--dedup-hours", "72", "--extra-cost", "0.0009"] + XS),
       ("N null_random_1h_short", "null_random_1h_short",
        ["--dedup-hours", "72", "--extra-cost", "0.0009"] + XS)]
)


def command(signal: str, flags: list[str]) -> list[str]:
    return [sys.executable, "-m", "backtest.event_study", "--signal", signal, *flags]


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--dry-run" in argv:
        for label, sig, flags in RUNS:
            print(f"{label:<28} {' '.join(command(sig, flags)[1:])}")
        return 0
    for label, sig, flags in RUNS:
        stem = re.sub(r"[^A-Za-z0-9]+", "_", label)
        log, err = OUT / f"amend11_{stem}.log", OUT / f"amend11_{stem}.err"
        t0, peak = time.time(), 0
        with open(log, "w") as fo, open(err, "w") as fe:
            p = subprocess.Popen(command(sig, flags), cwd=ROOT, stdout=fo, stderr=fe)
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
        if rc != 0 or not m:
            print(f"{label}: exit {rc} — RUN FAILED OR KILLED; stopping. Last stderr: "
                  f"{lines[-3:] if lines else ''}", flush=True)
            return 1
        print(f"{label:<28} exit 0 {time.time() - t0:5.0f}s peak {peak / 2**20:6.0f} MB -> "
              f"{Path(m.group(1).strip()).name}", flush=True)
    print("all runs complete; next: python -m backtest.amend11_score")
    return 0


if __name__ == "__main__":
    sys.exit(main())
