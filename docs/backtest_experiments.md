# Backtest Experiments Log

Companion to `docs/backtest_preregistration.md`. That document is immutable and
defines the rules; this one is the running record of each experiment's
registration, result, and verdict. Run outputs live under `backtest/output/`
(gitignored) — every result here is reproducible with the command given.

Holdout (2026-04-01 →) remains UNTOUCHED. Nothing below was computed on it.

---

## Methodology correction — 2026-07-28 (found while running experiments 2 & 3)

**The baseline exclusion rule fabricated edge. It has been removed.**

The engine originally drew its matched-random baseline from in-universe bars
within ±3 days of each event, *excluding bars within ±6h of any signal bar*.
That exclusion was intended to stop the baseline re-sampling the event itself.
It does something else: a bar sitting a few hours **before** an event has a
forward window that captures the run-up **into** that event. Excluding those
bars strips the pool of its best forward returns, the baseline sinks, and any
up-move signal looks predictive.

Measured on `breakout_24h` over SUI/ENA/NEAR (6h forward log-return by bucket):

| bucket | n | mean 6h forward return |
|---|---|---|
| bars 0–6h BEFORE an event (excluded by the rule) | 34,153 | **+2.19%** |
| bars 0–6h AFTER an event (excluded by the rule) | 34,152 | +0.07% |
| surviving baseline pool | 153,293 | **−0.56%** |
| the event bars themselves | 1,271 | +0.15% |

The bias is one-sided (pre-event, not post-event) and scales with the exclusion
width, while the event mean — which does not depend on the exclusion at all —
never moves:

| exclusion | 15m diff | 1h diff | 6h diff |
|---|---|---|---|
| 0h (now default) | −0.02% | −0.00% | +0.01% |
| 1h | +0.00% | +0.08% | +0.08% |
| 6h (old default) | +0.01% | +0.13% | **+0.56%** |
| 12h | +0.01% | +0.14% | **+0.72%** |

With the exclusion in place, both new signals reported a large positive 6h
"edge" with CI excluding zero — a false PASS in both cases. The question the
biased design silently asks is "rallies vs periods with no rally", which
answers itself.

**Fix:** no event-keyed exclusion. The pool is every in-universe, executable
bar in the ±3d window. It may include event bars (a few % of the pool), which
dilutes a genuine effect slightly — an error toward the null, the safe
direction for a program hunting for edge. `--baseline-exclusion-hours`
reproduces the biased variant for diagnostics only and prints a warning.

**Consequence for the record:** experiment 1 (`legacy_dipbuy`, commit a33b310)
was scored under the biased baseline and its numbers are superseded below. For
a dip-buy signal the bias runs the *opposite* way — pre-event bars capture the
decline into the dip — so that experiment was penalised, not flattered.

**New standing control:** `backtest/signals/null_random.py` fires at uniformly
random bars and must show ~zero diff at every horizon. Run it after any change
to baseline sampling, universe filtering, or return measurement. Had it existed
on 2026-07-28 this bug would have announced itself instead of masquerading as a
discovery.

Null control, full train (`python -m backtest.event_study --signal null_random`):

34,186 events (comparable power to `breakout_24h`'s 34,685), 197 coins.

| horizon | diff vs baseline | CI95 | straddles 0? |
|---|---|---|---|
| 15m | −0.0036% | [−0.0188, +0.0093] | ✓ |
| 1h | −0.0064% | [−0.0241, +0.0123] | ✓ |
| 6h | +0.0062% | [−0.0319, +0.0428] | ✓ |

All three straddle zero with magnitude < 0.01% — two orders below the artifact
the biased baseline produced (+0.56% at 6h). The corrected engine measures no
edge where none exists.

---

## Experiment 1 — `legacy_dipbuy` (calibration, not a hypothesis)

Reconstruction of the live spot entry gate. Not part of the multiplicity
budget: it was run to check the engine reproduces a known no-edge result, not
to find edge. Registered expectation: diff ≈ 0 or negative.

Reproduce: `python -m backtest.event_study --signal legacy_dipbuy [--sub-period half1|half2]`

**Corrected numbers (unbiased baseline).** 33,061 events, 136.05/day, 197 coins,
top-5 concentration 6.6%.

| period | horizon | diff | CI95 | net-of-cost diff |
|---|---|---|---|---|
| full train | 15m | +0.0608% | [+0.0461, +0.0769] | −0.0892% |
| full train | 1h | +0.0888% | [+0.0706, +0.1073] | −0.0612% |
| full train | 6h | +0.1102% | [+0.0654, +0.1577] | −0.0398% |
| half1 | 6h | +0.1541% | [+0.0848, +0.2235] | +0.0041% |
| half2 | 6h | +0.0590% | [+0.0168, +0.1017] | −0.0910% |

**Verdict: FAIL** (no net-of-cost edge), but the *reason* is now sharper than
the superseded run suggested. The dip-buy entry does genuinely beat a matched
random entry — raw diff is positive with CI excluding zero in every period —
it just beats it by **less than the 0.15% round-trip cost**. Under the biased
baseline the 6h diff read −0.2406%; corrected it is +0.1102%, a 0.35pp swing.
The original conclusion (no tradeable edge) survives; its stated magnitude did
not. Half-period consistency also fails: 6h net-of-cost is +0.004% in half1 vs
−0.091% in half2.

---

## Experiment 2 — `breakout_24h` (multiplicity budget: 2 of N)

**Registered before running** (verbatim in `backtest/signals/breakout_24h.py`):

> PASS = net-of-cost diff > 0 with CI95 excluding 0 at 1h or 6h, AND same-sign
> effect in both train halves (2025-08-01..2025-11-30 vs 2025-12-01..2026-03-31),
> AND >= 5 events/day. FAIL = anything else; no threshold re-tuning on train
> after seeing results.

Signal: `close[t] >` max high over trailing 24h excluding t, AND `volume[t] >=
2.0 ×` mean volume over the same window. PARAMS `{lookback_hours: 24,
vol_mult: 2.0}`. 34,685 events, 142.74/day, 194 coins, top-5 concentration 7.6%.

Reproduce: `python -m backtest.event_study --signal breakout_24h [--sub-period half1|half2]`

| period | horizon | diff | CI95 | net-of-cost diff |
|---|---|---|---|---|
| full train | 15m | −0.0049% | [−0.0259, +0.0155] | −0.1549% |
| full train | 1h | +0.0260% | [−0.0048, +0.0587] | −0.1240% |
| full train | 6h | −0.2045% | [−0.2587, −0.1517] | −0.3545% |
| half1 | 1h | +0.0667% | [+0.0212, +0.1093] | −0.0833% |
| half1 | 6h | −0.0502% | [−0.1312, +0.0292] | −0.2002% |
| half2 | 1h | −0.0322% | [−0.0795, +0.0109] | −0.1822% |
| half2 | 6h | −0.4454% | [−0.5215, −0.3708] | −0.5954% |

**Verdict: FAIL.** Criterion (a) fails outright — net-of-cost diff is negative
at every horizon in every period. Criterion (b) also fails on the raw effect:
the 1h diff is +0.067% in half1 and −0.032% in half2, opposite signs. Only the
volume criterion (c) passes. Buying a 24h-high breakout on volume is, if
anything, mildly *harmful* at 6h.

---

## Experiment 3 — `rel_strength_btc` (multiplicity budget: 3 of N)

**Registered before running** (verbatim in `backtest/signals/rel_strength_btc.py`):
same PASS/FAIL text as experiment 2.

Signal: `rs[t] = log(close[t]/close[t−12h]) − log(btc[t]/btc[t−12h])`; fires when
`rs[t] >=` its rolling 90th percentile over the trailing 30 days (≥10 days of
history) AND the bar is green. PARAMS `{rs_hours: 12, pct: 0.90,
pct_window_days: 30, min_history_days: 10}`. 376,091 events, 1547.70/day, 196
coins, top-5 concentration 5.1%. BTC itself is excluded from its own study
(`rs ≡ 0` there, which would make the percentile condition vacuously true and
fire on every green bar).

Reproduce: `python -m backtest.event_study --signal rel_strength_btc [--sub-period half1|half2]`

| period | horizon | diff | CI95 | net-of-cost diff |
|---|---|---|---|---|
| full train | 15m | −0.0143% | [−0.0181, −0.0104] | −0.1643% |
| full train | 1h | −0.0534% | [−0.0601, −0.0462] | −0.2034% |
| full train | 6h | −0.3146% | [−0.3298, −0.2998] | −0.4646% |
| half1 | 1h | −0.0430% | [−0.0533, −0.0329] | −0.1930% |
| half1 | 6h | −0.3121% | [−0.3357, −0.2888] | −0.4621% |
| half2 | 1h | −0.0649% | [−0.0742, −0.0556] | −0.2149% |
| half2 | 6h | −0.3235% | [−0.3433, −0.3045] | −0.4735% |

**Verdict: FAIL.** Negative at every horizon in every period, before costs.

Two cautions on reading this. First, 376k events is ~5% of all bars — this is
not a selective entry trigger, and with n that large the CIs are tight enough
that statistical significance is automatic; only effect size carries
information. Second, the effect is *consistently negative* across both halves,
which invites the thought "then fade it". **The pre-registration explicitly
prohibits that**: post-hoc sign-flipping of a failed hypothesis is data mining.
A short/fade version of this idea is a NEW hypothesis that must be registered
before being run, and would consume its own multiplicity budget.

---

## Combined verdict table

Signs are of the **net-of-cost diff**; where the raw diff sign differs across
halves that is called out, since criterion (b) is about the effect itself.

| signal | full-train net diff (1h) | full-train net diff (6h) | half1 sign | half2 sign | events/day | verdict |
|---|---|---|---|---|---|---|
| `legacy_dipbuy` (calibration) | −0.0612% | −0.0398% | − (6h +0.004%) | − | 136.05 | **FAIL** |
| `breakout_24h` (exp 2) | −0.1240% | −0.3545% | − | − | 142.74 | **FAIL** |
| `rel_strength_btc` (exp 3) | −0.2034% | −0.4646% | − | − | 1547.70 | **FAIL** |

Criterion detail:

| signal | (a) net diff > 0, CI excl. 0 @1h or 6h | (b) same sign both halves | (c) ≥5 events/day |
|---|---|---|---|
| `breakout_24h` | ✗ | ✗ (raw 1h: +0.067% vs −0.032%) | ✓ |
| `rel_strength_btc` | ✗ | ✓ (consistently negative) | ✓ |

No candidate is declared. The holdout stays sealed.

---

## Multiplicity budget status

| # | signal | status |
|---|---|---|
| — | `legacy_dipbuy` | calibration, not budgeted — FAIL (no net-of-cost edge) |
| 2 | `breakout_24h` | FAIL |
| 3 | `rel_strength_btc` | FAIL |

Three ideas tested on train, zero survivors, holdout untouched. Per the
pre-registration's multiplicity rule, any future PASS must clear either a
Bonferroni-adjusted threshold reflecting the running count of tested variants,
or the cross-sub-period consistency requirement used here.
