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

**4h / long-horizon mode** (`null_random_4h`, added 2026-07-28 with the 4h
engine mode, required by amendment 1b). Run with the same flags as
experiment 4 — `--dedup-hours 72`. 3,772 post-dedup events, 195 coins.

| horizon | diff vs baseline | CI95 | straddles 0? |
|---|---|---|---|
| 24h | −0.0361% | [−0.2451, +0.1599] | ✓ |
| 48h | −0.0692% | [−0.3472, +0.1978] | ✓ |
| 72h | −0.0121% | [−0.3075, +0.2855] | ✓ |

Magnitudes are larger than the 5m control purely because the horizons are
longer and the event count smaller (more variance per observation); all three
CIs straddle zero comfortably. The 4h machinery — native 4h indexing, the
5m→4h point-in-time universe mapping, next-4h-bar entry, long-horizon lookups,
72h de-overlap and the ±7d baseline window — measures no edge where none
exists.

A 5m regression check was also run alongside: `null_random` on SUI/ENA/NEAR
reproduces its pre-refactor numbers exactly (1,076 events, 15m diff +0.0149%,
CI [−0.0153, +0.0471]), confirming the timeframe generalisation left the 5m
path that produced experiments 1–3 untouched.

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

## Experiment 4 — `trend_pullback_4h` (multiplicity budget: 4 of N)

**Registered before running** — in `docs/backtest_preregistration.md`
amendment 1c and verbatim in `backtest/signals/trend_pullback_4h.py`:

> POWER GATE: post-dedup n_events >= 300 on full train, else verdict =
> UNDERPOWERED (not PASS, not FAIL — the concept may be re-registered once with
> relaxed trigger only if underpowered).
> PASS = net-of-cost diff > 0 with CI95 excluding 0 at 48h OR 72h, AND
> same-sign raw diff in both train halves (2025-08-01..2025-11-30 /
> 2025-12-01..2026-03-31) at that same horizon.
> FAIL = anything else. No post-hoc sign-flipping, no parameter re-tuning on
> train. Cost stays 0.0015 round-trip.

Signal (4h native, closed bars): `uptrend[t] = EMA20[t] > EMA50[t] AND
close[t] > EMA50[t]`; `trigger[t] = uptrend[t] AND low[t] <= EMA20[t] AND
close[t] >= EMA20[t]`. PARAMS `{ema_fast: 20, ema_slow: 50,
min_history_days: 20}`. Entry at the next 4h bar's open; horizons 24h/48h/72h;
baseline K=20 in-universe 4h bars, same coin, ±7d, no event-keyed exclusion;
de-overlap keeps the FIRST event per coin per 72h.

Reproduce: `python -m backtest.event_study --signal trend_pullback_4h --dedup-hours 72 [--sub-period half1|half2]`

**Event counts.** Full train: signal fired 10,763 → 6,311 in-universe → 6,310
executable → **1,969 post-dedup** (4,341 de-overlapped), 8.10/day, 195 coins,
top-5 concentration 7.0%. The de-overlap removes 69% of raw events, versus 39%
for the random null — the real trigger clusters within trends, as expected.

**POWER GATE: passed** (1,969 ≥ 300). This is a genuine FAIL, not UNDERPOWERED,
so the "re-register once with relaxed trigger" escape hatch does **not** apply.

| period | horizon | diff | CI95 | net-of-cost diff |
|---|---|---|---|---|
| full train | 24h | −1.0990% | [−1.3815, −0.7963] | −1.2490% |
| full train | 48h | −1.7904% | [−2.1757, −1.4018] | −1.9404% |
| full train | 72h | −2.3313% | [−2.7673, −1.8867] | −2.4813% |
| half1 | 48h | −2.2866% | [−2.8814, −1.6757] | −2.4366% |
| half1 | 72h | −2.8922% | [−3.5698, −2.1771] | −3.0422% |
| half2 | 48h | −1.1127% | [−1.5525, −0.6850] | −1.2627% |
| half2 | 72h | −1.4933% | [−2.0257, −0.9479] | −1.6433% |

**Verdict: FAIL.** Criterion (a) fails in the strongest possible direction —
the net-of-cost diff is not merely ≤ 0, it is −1.9% to −2.5% at the registered
horizons with CI far from zero. Buying a pullback to the 20-EMA inside a 4h
uptrend underperformed a matched random entry in the same coin and week by
about 2.3% over 72h.

Two honest caveats on reading this. First, absolute returns are negative
across the board in this sample (baseline 72h mean is −0.55%) — the train
period was a broad alt drawdown, so what is measured is *relative*
underperformance, which is exactly what the diff metric isolates. Second, the
effect is consistently negative in both halves, which again invites "then fade
it". As with experiment 3, **the pre-registration prohibits that**: a short or
fade variant is a NEW hypothesis requiring its own registration and its own
slot in the multiplicity budget. It is not licensed by this result.

The engine was validated in this exact configuration before the signal was
scored — see the 4h null control above, which reads zero.

---

## Experiment 5 — `extreme_dip_5m` (multiplicity budget: 5 of N)

**Registered before running** — `docs/backtest_preregistration.md` amendment 2a
and verbatim in `backtest/signals/extreme_dip_5m.py`:

> POWER GATE: post-dedup n_events >= 300 on full train, else UNDERPOWERED (one
> re-registration allowed with z relaxed to -2.5, nothing else changed).
> PASS = at 1h OR 6h: raw diff > 0 with CI95 excluding 0, AND net at c2 (0.15%)
> > 0, AND same-sign raw diff in both halves at that horizon.
> WEAK-PASS = same but net positive only at c1 (fee-only): logged as "edge
> exists but execution-cost-bound; viable only with maker-side execution", NOT
> eligible for holdout until an execution-cost analysis justifies c < 0.15%.
> FAIL = anything else. No re-tuning after results.

Why this direction: across experiments 1–4 every long-side momentum trigger
underperformed a matched random entry, while the one mean-reversion trigger
(`legacy_dipbuy`) was the only signal with a positive raw diff and CI excluding
zero at every horizon — it failed only because the edge was smaller than costs.
This is a new hypothesis in the same direction as that partially-positive
result, **not** an inversion of a failed one.

Signal (5m native, closed bars): `r1h[t] = log(close[t] / close_at_or_before[t−1h])`;
`z[t] = (r1h[t] − rolling_mean(r1h, 30d)) / rolling_std(r1h, 30d)`; fires when
`z[t] <= −3.0` and the coin is in-universe. PARAMS `{ret_window_hours: 1,
z_threshold: −3.0, vol_window_days: 30, min_history_days: 10}`. Entry at the
next 5m bar's open; horizons 15m/1h/6h; baseline K=20, ±3d, no event-keyed
exclusion; de-overlap keeps the FIRST event per coin per 6h.

Costs: **c1 = 0.0009** (measured Hyperliquid taker fee 0.045%/leg, fee-only
floor) and **c2 = 0.0015** (conservative, incl. spread allowance; the PASS
threshold).

Reproduce: `python -m backtest.event_study --signal extreme_dip_5m --dedup-hours 6 --extra-cost 0.0009 --mfe-mae [--sub-period half1|half2]`

**Engine controls re-run first** (amendment 1b — this experiment added
`--extra-cost` and `--mfe-mae`, which touch shared code). Both nulls reproduce
their previous numbers *exactly*: `null_random` 34,186 events with diffs
−0.0036/−0.0064/+0.0062% and identical CIs; `null_random_4h` −0.0361/−0.0692/
−0.0121% with identical CIs. The additions are behaviour-neutral, so
experiments 1–4 stand and these results are trustworthy.

**Event counts.** Full train: fired 78,549 → 51,477 in-universe → 51,475
executable → **8,204 post-dedup** (43,271 de-overlapped), 33.76/day, 197 coins,
top-5 concentration 6.4%.

**POWER GATE: passed** (8,204 ≥ 300). This is a genuine FAIL, not UNDERPOWERED
— the one permitted re-registration at z = −2.5 is therefore **not** available.

| period | horizon | raw diff | CI95 | net @ c1 (0.09%) | net @ c2 (0.15%) |
|---|---|---|---|---|---|
| full train | 15m | −0.5856% | [−0.7702, −0.4140] | −0.6756% | −0.7356% |
| full train | 1h | −0.1240% | [−0.2261, −0.0238] | −0.2140% | −0.2740% |
| full train | 6h | −0.3720% | [−0.5338, −0.2159] | −0.4620% | −0.5220% |
| half1 | 1h | −0.2543% | [−0.4518, −0.0549] | −0.3443% | −0.4043% |
| half1 | 6h | −0.6592% | [−0.9597, −0.3700] | −0.7492% | −0.8092% |
| half2 | 1h | +0.0065% | [−0.0642, +0.0731] | −0.0835% | −0.1435% |
| half2 | 6h | −0.0914% | [−0.2208, +0.0299] | −0.1814% | −0.2414% |

**Verdict: FAIL.** The PASS gate needs raw diff > 0 with CI excluding zero at
1h or 6h; the full-train raw diff is *negative* at both, with CIs excluding
zero on the negative side. WEAK-PASS requires the same raw-diff condition and
so is unavailable too. Half2's 1h is nominally positive (+0.0065%) but its CI
straddles zero and half1 is firmly negative, so the both-halves condition fails
independently. Costs never became the binding constraint — the signal does not
clear zero before costs.

**Mean vs median divergence — an observation, not a finding.** The mean diff is
negative everywhere while the *median* diff is slightly positive in most cells:

| period | 15m mean / median | 1h mean / median | 6h mean / median |
|---|---|---|---|
| full train | −0.5856% / **+0.0504%** | −0.1240% / **+0.0660%** | −0.3720% / **+0.0019%** |
| half1 | −1.0750% / +0.1133% | −0.2543% / +0.1202% | −0.6592% / −0.0494% |
| half2 | −0.1335% / −0.0191% | +0.0065% / +0.0473% | −0.0914% / +0.0875% |

That is the classic falling-knife signature: after a 3-sigma hourly collapse the
typical outcome is a small bounce, but a fat left tail of continued collapses
destroys the average. **The registered primary metric is the mean, so the
verdict is FAIL.** Re-scoring this experiment on the median after seeing the
results would be post-hoc metric-switching — the same class of error as
sign-flipping — and is not permitted. A median-based or tail-capped variant
(e.g. mean return *with a hard stop*, which changes the payoff being measured)
would be a NEW hypothesis requiring its own registration and budget slot.

**MFE/MAE profile** (descriptive only; per the registration it may inform exit
design only if the signal passes — it did not). Log-returns from entry open,
within 6h, n = 8,204:

| | mean | p25 | p50 | p75 | p90 |
|---|---|---|---|---|---|
| MFE | +3.1950% | +0.8327% | +1.9721% | +3.8315% | +6.5053% |
| MAE | −5.4851% | −4.6526% | −2.2821% | −0.9696% | −0.2763% |

Read the MAE row as a loss distribution: a quarter of events drew down 4.65% or
worse, the median drew down 2.28%, and the mean of −5.49% sits far below the
median — the same fat tail. Median adverse excursion (−2.28%) exceeds median
favourable excursion (+1.97%), so even the typical event is unfavourably
skewed before any tail effect. This corroborates the mean/median split above
rather than offering a rescue.

---

## Combined verdict table

Signs are of the **net-of-cost diff**; where the raw diff sign differs across
halves that is called out, since criterion (b) is about the effect itself.

Experiments 1–3 are 5m-native (horizons 15m/1h/6h); experiment 4 is 4h-native
(horizons 24h/48h/72h), so its columns report the 48h/72h pair.

| signal | full-train net diff (short) | full-train net diff (long) | half1 sign | half2 sign | events/day | verdict |
|---|---|---|---|---|---|---|
| `legacy_dipbuy` (calibration) | −0.0612% (1h) | −0.0398% (6h) | − (6h +0.004%) | − | 136.05 | **FAIL** |
| `breakout_24h` (exp 2) | −0.1240% (1h) | −0.3545% (6h) | − | − | 142.74 | **FAIL** |
| `rel_strength_btc` (exp 3) | −0.2034% (1h) | −0.4646% (6h) | − | − | 1547.70 | **FAIL** |
| `trend_pullback_4h` (exp 4) | −1.9404% (48h) | −2.4813% (72h) | − | − | 8.10 | **FAIL** |
| `extreme_dip_5m` (exp 5) | −0.2740% (1h) | −0.5220% (6h) | − | − (1h +0.007%, CI∋0) | 33.76 | **FAIL** |

Criterion detail:

| signal | (a) net diff > 0, CI excl. 0 | (b) same sign both halves | (c) power / rate |
|---|---|---|---|
| `breakout_24h` | ✗ | ✗ (raw 1h: +0.067% vs −0.032%) | ✓ 142.7/day |
| `rel_strength_btc` | ✗ | ✓ (consistently negative) | ✓ 1547.7/day |
| `trend_pullback_4h` | ✗ (−1.94% / −2.48%) | ✓ (consistently negative) | ✓ 1,969 ≥ 300 post-dedup |
| `extreme_dip_5m` | ✗ (raw diff negative before costs) | ✗ (half1 −0.25%, half2 +0.007% CI∋0 @1h) | ✓ 8,204 ≥ 300 post-dedup |

No candidate is declared. The holdout stays sealed.

---

## Multiplicity budget status

| # | signal | status |
|---|---|---|
| — | `legacy_dipbuy` | calibration, not budgeted — FAIL (no net-of-cost edge) |
| — | `null_random`, `null_random_4h` | engine controls, not budgeted — both read ~0 |
| 2 | `breakout_24h` | FAIL |
| 3 | `rel_strength_btc` | FAIL |
| 4 | `trend_pullback_4h` | FAIL (power gate passed: 1,969 ≥ 300) |
| 5 | `extreme_dip_5m` | FAIL (power gate passed: 8,204 ≥ 300) |

Five ideas tested on train, zero survivors, holdout untouched. Per the
pre-registration's multiplicity rule, any future PASS must clear either a
Bonferroni-adjusted threshold reflecting the running count of tested variants,
or the cross-sub-period consistency requirement used here — and with five
hypotheses now spent, a Bonferroni-adjusted alpha would be alpha/5 or tighter.

A pattern worth naming, though it is an observation and not a registered
finding: every entry trigger tested so far — dip-buy, breakout, relative
strength, trend pullback, and now a 3-sigma extreme dip — underperforms a
matched random entry in the same coin and window on the mean, and the
underperformance generally grows with horizon. Both directions have now been
tested: momentum/continuation (exps 2–4) and mean reversion (exps 1, 5). It is
NOT a licence to invert any of them; each inversion is a new hypothesis
requiring its own registration.

What experiment 5 adds to that picture is *why* the mean is negative in at
least one case: not a uniformly bad entry, but a mildly positive median paired
with a fat left tail (median MAE −2.28% against median MFE +1.97%, mean MAE
−5.49%). Any future hypothesis in this space should probably be framed around
a bounded-loss payoff rather than raw forward return — but framing it is a
registration, not a re-score of this experiment.
