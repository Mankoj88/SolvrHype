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

## Experiment 6 — `extreme_dip_liq` (multiplicity budget: 6 of N)

**Registered before running** — `docs/backtest_preregistration.md` amendment 3b
and verbatim in `backtest/signals/extreme_dip_liq.py`:

> POWER GATE: post-dedup n_A >= 200 on full train, else UNDERPOWERED (one
> re-registration allowed lowering the liq threshold to 0.0005, nothing else
> changed).
> PASS = A-minus-B > 0 with CI95 excluding 0 at 1h or 6h, AND A's own raw diff
> vs baseline > 0 with CI95 excluding 0 at that horizon, AND A net at c2
> (0.15%) > 0, AND same-sign A-minus-B in both train halves.
> MECHANISM-FALSIFIED = A-minus-B CI95 excludes 0 on the NEGATIVE side, or both
> A and B negative vs baseline: logged as the liquidation-bounce mechanism
> failing in this market.
> FAIL = anything else. No re-tuning after results.

This is a **two-population separation test**, not a new entry trigger. The dip
condition is experiment 5's, copied verbatim and not re-tuned; the new variable
partitions those same dips by whether forced selling accompanied them:

- `liq_cond[t]` = trailing-15m `long_liq_notional` (absent bars **filled zero**)
  ≥ 0.001 × `rolling_24h_quote_volume[t]`
- **Population A** = dip AND liq_cond — the dip came with a liquidation cascade
- **Population B** = dip AND NOT liq_cond — an ordinary dip

Both are drawn from an identical candidate pool (only where liquidation
coverage exists), so they differ **only** in the partition variable.

Reproduce: `python -m backtest.event_study --signal extreme_dip_liq --signal-variant A|B --dedup-hours 6 --extra-cost 0.0009 [--sub-period half1|half2]`
then `python -m backtest.compare_populations <run_A> <run_B>`

**Engine controls re-run first** (amendment 1b — this experiment added the
`NEEDS_VARIANT` mechanism). Both nulls reproduce exactly: `null_random`
−0.0036/−0.0064/+0.0062%, `null_random_4h` −0.0361/−0.0692/−0.0121%.

**Partition verified before scoring.** A and B are disjoint, exhaustive, and
reconstruct experiment 5's dip set exactly (BTC 833 dips = 379 A + 454 B;
same for SUI and XPL). A and B therefore differ *only* in the partition
variable, which is what makes A−B interpretable.

**Event counts.** Full train: n_A = 2,352, n_B = 7,762 post-dedup.
**POWER GATE: passed** (2,352 ≥ 200) — the z-relaxation escape hatch does not
apply.

### Primary test: A minus B

| period | horizon | mean_A | mean_B | A−B | CI95(A−B) |
|---|---|---|---|---|---|
| full train | 15m | +0.1013% | +0.1202% | −0.0189% | [−0.3889, +0.3247] |
| full train | **1h** | +0.6369% | +0.1821% | **+0.4548%** | **[+0.1467, +0.7677]** |
| full train | **6h** | −1.0034% | −0.2584% | **−0.7450%** | **[−1.3122, −0.1445]** |
| half1 | 1h | +0.8681% | +0.3853% | +0.4828% | [−0.0656, +1.0480] |
| half2 | 1h | +0.3857% | −0.0019% | +0.3876% | [+0.1915, +0.5820] |
| half1 | 6h | −1.8764% | −0.2861% | −1.5903% | [−2.6750, −0.5333] |
| half2 | 6h | −0.0444% | −0.2322% | +0.1878% | [−0.1137, +0.5010] |

### Secondary: A vs its own matched baseline

| period | horizon | A raw diff | CI95 | A net @ c1 | A net @ c2 |
|---|---|---|---|---|---|
| full train | 1h | +0.7061% | [+0.4198, +1.0133] | +0.6161% | +0.5561% |
| full train | 6h | −0.6029% | [−1.1901, −0.0796] | −0.6929% | −0.7529% |

B vs baseline at 1h: +0.2115% [+0.1321, +0.2920]; at 6h −0.0807% [−0.2403, +0.0829].

### Verdict: PASS at 1h **and** MECHANISM-FALSIFIED at 6h — registration is ambiguous

Both labels are literally triggered, at different horizons:

- **At 1h every PASS condition holds.** A−B > 0 with CI95 excluding 0 (+0.4548%);
  A's own raw diff > 0 with CI95 excluding 0 (+0.7061%); A net at c2 > 0
  (+0.5561%); A−B same-signed (positive) in both halves.
- **At 6h both MECHANISM-FALSIFIED conditions hold.** A−B CI95 excludes 0 on
  the negative side (−0.7450%), *and* both A (−0.6029%) and B (−0.0807%) are
  negative vs baseline.

The registration says PASS is horizon-specific ("at 1h **or** 6h … at that same
horizon") but does not say what happens when one horizon passes and another
falsifies. **That is a defect in the pre-registration I wrote, and it is
recorded here rather than resolved in whichever direction flatters the
result.** No overall label is claimed and no final candidate is declared.

The coherent economic reading — offered as interpretation, not as a scored
outcome — is that the liquidation-bounce mechanism is **real but short-lived
and then reverses**: forced selling overshoots and snaps back within an hour,
but a liquidation cascade also marks genuinely distressed assets that keep
falling over six. An entry keyed on this would live or die on a tight exit,
which is precisely the parameter this experiment did not register.

### Audits — the sanity flag fired, so the result was audited before being reported

The engine's own "strong positives are bugs until proven otherwise" flag fired
on A at 1h. Three checks:

1. **Alignment / zero-fill.** The known BTC cascade (2025-10-10 21:15 UTC,
   $1.363B long) lands on exactly its own bar after the join, with no shift.
   Zero NaNs after `join_liq_onto`; 93.3% of BTC bars are zero-filled, matching
   the expected sparsity. The peak bin is **excluded** from the *previous*
   bar's trailing window — no future leak.
2. **Causality stress.** Recomputing the partition using only **strictly-prior**
   liquidation bins (bin *t* excluded entirely) does not weaken the effect —
   A−B at 1h goes from +1.2237% to **+1.6329%** (undeduped basis). A
   same-bar leak would have destroyed the effect; instead it strengthens.
   This rules out the leak the flag warns about.
3. **De-overlap robustness — and it splits the two horizons.** With
   `--dedup-hours 0`:

   | horizon | A−B deduped (registered) | A−B undeduped | stable? |
   |---|---|---|---|
   | 1h | +0.4548% | +1.2237% | **yes** — same sign, larger undeduped |
   | 6h | −0.7450% | **+1.5086%** | **no** — sign inverts |

   (undeduped: A n=9,058 mean_ev 1h +1.3585% / 6h +0.6840%; B n=42,417
   1h +0.1348% / 6h −0.8246%. Undeduped CIs are anti-conservative because
   events overlap heavily, so these are point-estimate diagnostics, not scores.)

   The **1h positive is robust** to the de-overlap choice; the **6h negative is
   not — it flips sign entirely**. This is a robustness diagnostic reported as
   context, NOT a re-score: the registered configuration is 6h de-overlap, and
   under it the MECHANISM-FALSIFIED condition is triggered, full stop. But it
   means the two labels do not deserve equal weight (see below).

**Multiplicity.** Under Bonferroni for six experiments (α = 0.05/6, a 99.17%
interval) the results split the same way: the 1h positive **survives**
([+0.0511, +0.8612], still excluding 0) while the 6h negative **does not**
([−1.5034, +0.0041], including 0). Experiment 6 registered cross-sub-period
consistency rather than Bonferroni, so this is context and not a scoring change.

**The two labels are not equally solid.** Both were triggered under the
registered configuration and both are reported as triggered. But the 1h PASS
survives every robustness check applied to it (Bonferroni, de-overlap removal,
strictly-prior liquidation data, both halves same-signed), while the 6h
MECHANISM-FALSIFIED fails two of them independently — it does not survive
Bonferroni, and it inverts sign when de-overlap is removed. Stating that is not
a re-score and does not clear the registration ambiguity; the falsification
condition triggered as written and stays on the record. It does mean that
whoever resolves the ambiguity should know the falsification rests on the
shakier of the two measurements, and that the 6h horizon is where experiment
5's fat-tail instability bites hardest (at 6h the horizon equals the de-overlap
window, so the deduped sample barely overlaps while the undeduped one overlaps
almost completely — they are close to measuring different things).

**Honest weaknesses.** half1's 1h A−B CI straddles zero ([−0.0656, +1.0480]);
only the sign condition is met there, not significance. And the 1h/6h sign
conflict means any deployment reading rests entirely on an unregistered exit
rule.

### Reconciliation with experiment 5

Experiment 5 scored the *same* dip set and reported a **negative** 1h diff
(−0.1240%), while here both A (+0.71%) and B (+0.21%) are positive. This is not
a contradiction: de-overlap is applied *within* each population here versus
across the combined set there, yielding 10,116 events instead of 8,204. On an
undeduped basis the whole dip population has a positive 1h mean (+0.35%), so
the 6h de-overlap — which keeps the FIRST dip of each cluster — is what makes
experiment 5's figure negative. Later-in-cascade dips bounce; first dips do
not. Both experiments are internally correct; the sensitivity of the *mean* to
which cluster member survives is a direct consequence of experiment 5's fat
left tail, and is itself a caution about the stability of any of these means.

### Robustness addendum — amendment 4 resolution rule: **FAIL**

Reproduce: `python -m backtest.exp6_robustness` (full report:
`backtest/output/exp6_robustness_addendum.txt`).

`docs/backtest_preregistration.md` amendment 4 resolved the PASS@1h /
FALSIFIED@6h conflict with a three-condition rule. **Amendment 4 was written
after A−B was seen** and before these analyses were computed — recorded in the
amendment itself, and the reason any pass under it would have been permanently
labelled *contested*. It did not pass.

| condition | result | value |
|---|---|---|
| (a) A−B 1h CI95 excludes 0 under **clustered** block bootstrap | **FAIL** | +0.4548%, CI [−0.6256, +1.3145] |
| (b) A net vs baseline at c2 > 0, CI95 excluding 0 @1h | PASS | +0.5561%, CI [+0.2698, +0.8633] |
| (c) top-10 UTC-hours hold < 40% of A events | PASS | 30.17% |

**OUTCOME: FAIL. The 6h MECHANISM-FALSIFIED record stands.** No candidate is
declared and the holdout is untouched.

#### Why (a) failed — the events are not independent observations

The iid bootstrap treated 2,353 A events as 2,353 observations. They sit in
**462 distinct UTC-hours across 177 days** — an average of 5.09 events per
active hour, so the nominal sample is ~5.1× the number of genuinely independent
time blocks (effective n ≈ 462).

The top-10 hours make the point unmistakable:

| hour (UTC) | A events | coins | share | market long-liq notional |
|---|---|---|---|---|
| 2025-10-10 21:00 | 112 | 112 | 4.76% | $5,955,880,600 |
| 2025-11-21 07:00 | 93 | 93 | 3.95% | $496,812,234 |
| 2025-10-10 15:00 | 86 | 86 | 3.65% | $270,901,514 |
| 2025-08-14 12:00 | 84 | 84 | 3.57% | $525,335,856 |
| 2026-02-06 00:00 | 73 | 73 | 3.10% | $130,647,546 |
| 2025-09-22 06:00 | 65 | 65 | 2.76% | $738,926,072 |
| 2026-01-31 14:00 | 56 | 56 | 2.38% | $86,419,817 |
| 2025-12-01 00:00 | 56 | 56 | 2.38% | $112,702,269 |
| 2025-09-25 17:00 | 43 | 43 | 1.83% | $168,178,748 |
| 2025-08-25 20:00 | 42 | 42 | 1.78% | $127,229,499 |

**In every one of those hours the event count equals the coin count exactly.**
Each is one market-wide cascade striking 40–112 coins simultaneously — one
event, not 112. Once whole hours are resampled as blocks, every interval widens
by roughly 3× and **not one of them excludes zero at any horizon or period**:

| period | horizon | A−B | CI95 iid | CI95 clustered | excludes 0? |
|---|---|---|---|---|---|
| full train | 1h | +0.4548% | [+0.1467, +0.7677] | [−0.6256, +1.3145] | no |
| full train | 6h | −0.7450% | [−1.3122, −0.1445] | [−4.1308, +1.5712] | no |
| half1 | 1h | +0.4828% | [−0.0656, +1.0480] | [−1.5372, +1.7756] | no |
| half1 | 6h | −1.5903% | [−2.6750, −0.5333] | [−7.5796, +2.6430] | no |
| half2 | 1h | +0.3876% | [+0.1915, +0.5820] | [−0.3100, +1.2132] | no |
| half2 | 6h | +0.1878% | [−0.1137, +0.5010] | [−0.9710, +1.5674] | no |

This dissolves the original conflict rather than adjudicating it: **neither the
1h PASS nor the 6h falsification survives cluster-robust inference.** The
apparent contradiction was two sides of the same over-counting. Note the 6h
interval is now enormous ([−4.13, +1.57]) — consistent with the earlier finding
that the 6h number inverts under de-overlap changes.

#### Full verdict table (registered configuration, dedup 6h)

| period | h | n_A | n_B | A−B | CI95 iid | A raw diff | CI95 | A net c1 | A net c2 | B raw diff |
|---|---|---|---|---|---|---|---|---|---|---|
| full train | 1h | 2,352 | 7,764 | +0.4548% | [+0.1467, +0.7677] | +0.7061% | [+0.4198, +1.0133] | +0.6161% | +0.5561% | +0.2115% |
| full train | 6h | 2,352 | 7,763 | −0.7450% | [−1.3122, −0.1445] | −0.6029% | [−1.1901, −0.0796] | −0.6929% | −0.7529% | −0.0807% |
| half1 | 1h | 1,230 | 3,689 | +0.4828% | [−0.0656, +1.0480] | +0.9295% | [+0.3832, +1.4786] | +0.8395% | +0.7795% | +0.4146% |
| half1 | 6h | 1,230 | 3,689 | −1.5903% | [−2.6750, −0.5333] | −1.4446% | [−2.3940, −0.4234] | −1.5346% | −1.5946% | −0.0946% |
| half2 | 1h | 1,122 | 4,075 | +0.3876% | [+0.1915, +0.5820] | +0.4436% | [+0.2658, +0.6201] | +0.3536% | +0.2936% | +0.0352% |
| half2 | 6h | 1,122 | 4,074 | +0.1878% | [−0.1137, +0.5010] | +0.2790% | [+0.0033, +0.5531] | +0.1890% | +0.1290% | −0.0662% |

#### Execution realism (descriptive only, A events at 1h)

| series | n | mean | p25 | p50 | p75 | p90 |
|---|---|---|---|---|---|---|
| bar range (h−l)/c, entry bar | 2,353 | +2.7067% | +0.6669% | +1.0880% | +1.9376% | +4.2620% |
| bar range (h−l)/c, next bar | 2,352 | +2.1338% | +0.5822% | +0.9061% | +1.4742% | +3.0534% |
| MFE within 1h | 2,353 | +3.0370% | +0.6089% | +1.3171% | +2.8123% | +5.4202% |
| MAE within 1h | 2,353 | −4.8298% | −2.4477% | −1.1265% | −0.3291% | −0.0400% |

Independent of the statistics, this is the practical objection: the median
entry bar spans **1.09%** high-to-low and the mean spans **2.71%**, against a
claimed A−B edge of **0.45%**. The edge is a fraction of the bar it would have
to be filled inside, at the single most violent moment in the tape. Median
adverse excursion within the hour (−1.13%) is also larger than the edge. Even
had (a) passed, capturing this at market would have been optimistic.

#### Note on scope

This addendum touches no engine code — it reads `events.csv`/`results.json`
from completed runs — so amendment 1b's null-control requirement is not
triggered: baseline sampling, universe filtering and return measurement are
unchanged. A unit bug found while writing it (pandas parses these timestamps as
`datetime64[us]`, so `astype('int64')//10**6` silently yields seconds) crashed
section 4 rather than corrupting it; fixed with a pinned `.dt.as_unit("ms")`.
Cluster keys were unaffected, being used only for grouping.

---

## Execution study — maker-side entry for `legacy_dipbuy` (not a signal experiment)

**Registered before running** — `docs/backtest_preregistration.md` amendment 5.

**This is an execution study, not a signal hypothesis.** It proposes no new
entry rule and tests no new predictor, so it does **not** consume the signal
multiplicity budget (still 6). It carries its own control: 8 pre-registered
grid cells, Bonferroni α = 0.05/8 = 0.00625 (a 99.375% interval) for
condition (i).

Question: experiment 1 (`legacy_dipbuy`), rescored under the corrected baseline
of amendment 1a, was the one signal with a positive **raw** diff versus matched
random entry and CI95 excluding zero at every horizon (6h: +0.1102%). It failed
only because the edge was smaller than the round-trip taker cost. Does
maker-side entry close that gap, or does adverse selection eat the saving?

Design: for every event **and every one of its baseline draws, identically** —
limit buy at `P_lim = P0 × (1 − offset)` placed at the next 5m bar's open;
filled iff the 1s tape trades **strictly below** `P_lim` within window W (strict
`<`, because 1s OHLCV cannot model queue position); exit at the same wall-clock
instant and same price as the taker path, so the two differ only in entry price
and fill probability; unfilled contributes 0 to EV per signal.

**Fees verified 2026-07-28** against the official Hyperliquid documentation
([base-tier perps: taker 0.045%, maker 0.015% per leg](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees),
maker being a positive charge, not a rebate). These match the registered
assumptions, so no substitution was needed: maker-entry + taker-exit = 0.0006,
both-maker = 0.0003, both-taker = 0.0009, with 0.0015 retained as the
conservative spread-inclusive reference.

Inference: cluster-robust block bootstrap over whole UTC-hours (amendment
4c-bis standing rule); iid intervals reported for comparison only.

Reproduce: `python -m backtest.event_study --signal legacy_dipbuy --dump-baseline`
then `python -m backtest.execution_study`

### Outcome: **FAIL** — no grid cell satisfied all three conditions

Runtime: one streaming pass, **362 s** for 694,259 windows (33,061 events +
661,198 baseline draws) across 243 day-files. Per-event file reads were never
attempted; at ~18 MiB/day this design was the only feasible one.

#### Decision rule, all 8 cells × 2 horizons (no cherry-picking)

| h | offset | W | EV_ev − EV_base | CI iid (95%) | CI clustered (Bonf.) | (i) | (ii) | (iii) |
|---|---|---|---|---|---|---|---|---|
| 1h | 0.05% | 5 | +0.0517% | [+0.0367, +0.0662] | [−0.0171, +0.1796] | ✗ | ✗ | ✓ |
| 1h | 0.05% | 15 | +0.0587% | [+0.0434, +0.0744] | [−0.0156, +0.1932] | ✗ | ✗ | ✓ |
| 1h | 0.10% | 5 | +0.0510% | [+0.0367, +0.0659] | [−0.0123, +0.1613] | ✗ | ✗ | ✓ |
| 1h | 0.10% | 15 | +0.0566% | [+0.0408, +0.0724] | [−0.0145, +0.2081] | ✗ | ✗ | ✓ |
| 1h | 0.25% | 5 | +0.0415% | [+0.0291, +0.0542] | [−0.0120, +0.1494] | ✗ | ✗ | ✓ |
| 1h | 0.25% | 15 | +0.0452% | [+0.0313, +0.0595] | [−0.0208, +0.1643] | ✗ | ✗ | ✓ |
| 1h | 0.50% | 5 | +0.0372% | [+0.0263, +0.0483] | [−0.0065, +0.1425] | ✗ | ✗ | ✓ |
| 1h | 0.50% | 15 | +0.0400% | [+0.0270, +0.0529] | [−0.0149, +0.1453] | ✗ | ✗ | ✓ |
| **6h** | 0.05% | 5 | +0.0372% | [+0.0003, +0.0736] | [−0.2439, +0.2898] | ✗ | ✗ | ✓ |
| **6h** | 0.05% | 15 | +0.0689% | [+0.0300, +0.1080] | [−0.2251, +0.3179] | ✗ | ✗ | ✓ |
| **6h** | 0.10% | 5 | +0.0271% | [−0.0074, +0.0620] | [−0.2815, +0.2680] | ✗ | ✗ | ✓ |
| **6h** | 0.10% | 15 | +0.0581% | [+0.0192, +0.0968] | [−0.2265, +0.3027] | ✗ | ✗ | ✓ |
| **6h** | 0.25% | 5 | +0.0110% | [−0.0196, +0.0416] | [−0.2515, +0.2385] | ✗ | ✗ | ✗ |
| **6h** | 0.25% | 15 | +0.0422% | [+0.0062, +0.0772] | [−0.2219, +0.2939] | ✗ | ✗ | ✓ |
| **6h** | 0.50% | 5 | +0.0233% | [−0.0023, +0.0477] | [−0.1699, +0.2224] | ✗ | ✗ | ✓ |
| **6h** | 0.50% | 15 | +0.0454% | [+0.0145, +0.0751] | [−0.1957, +0.2491] | ✗ | ✗ | ✓ |

Condition (i) fails in **every** cell: the point estimate is positive
throughout and the iid interval excludes zero in 12 of 16, but **not one
clustered interval excludes zero.** Same lesson as experiment 6 — the iid
interval is 5–10× too narrow once simultaneous multi-coin events are counted as
the single events they are. Condition (ii) fails everywhere too: EV net at
0.0006 is negative in every cell at both horizons (see the grid's `EV@6bp`
column), so even a free-lunch fee assumption does not produce a positive
expectation.

#### The reason: adverse selection, and it is brutal

The fill rule pays you `offset` when you get filled. If fills were random,
`ret|filled` (from the better price `P_lim`) would beat `ret|not-filled` (from
`P0`) by roughly that offset. It does the opposite, by a near-constant margin:

| horizon | offset | fill% | ret\|filled | ret\|not-filled | gap | offset credit | **adverse selection** |
|---|---|---|---|---|---|---|---|
| 1h | 0.05% | 78.3% | −0.0204% | +0.5001% | −0.5205% | +0.0500% | **−0.5705%** |
| 1h | 0.10% | 68.4% | −0.0127% | +0.4124% | −0.4251% | +0.1001% | **−0.5251%** |
| 1h | 0.25% | 44.3% | +0.0053% | +0.2905% | −0.2852% | +0.2503% | **−0.5355%** |
| 1h | 0.50% | 22.7% | +0.0823% | +0.1923% | −0.1100% | +0.5013% | **−0.6113%** |
| 6h | 0.05% | 78.3% | −0.1829% | +0.3923% | −0.5752% | +0.0500% | **−0.6252%** |
| 6h | 0.10% | 68.4% | −0.1875% | +0.3142% | −0.5016% | +0.1001% | **−0.6017%** |
| 6h | 0.25% | 44.3% | −0.1974% | +0.1814% | −0.3789% | +0.2503% | **−0.6292%** |
| 6h | 0.50% | 22.8% | −0.1057% | +0.0527% | −0.1585% | +0.5013% | **−0.6597%** |

Adverse selection sits at **−0.52% to −0.66% regardless of offset**, swamping
the 0.05–0.50% credit at every setting. Deepening the offset buys a larger
credit and a proportionally worse fill population, so the two cancel — which is
why EV per signal barely moves across the grid. The trades you *miss* are the
good ones: at 0.05%/15min the missed 21.7% average **+0.39%** at 6h while the
filled 78.3% average **−0.18%**.

This is the mechanism in one line: **a resting bid below the market is filled
precisely when the dip keeps dipping.** legacy_dipbuy already selects for
falling price; a passive order on top of it selects harder for the same thing.

#### Note on scope and a boundary incident

The baseline received the identical maker treatment throughout — that is what
makes EV_ev − EV_base the decision-relevant quantity, and it is why the study
needed the engine's new (purely additive) `--dump-baseline` output. Both the
null control and legacy_dipbuy itself reproduce to the digit after that change
(null −0.0036/−0.0064/+0.0062%; dipbuy +0.0608/+0.0888/+0.1102%), so amendment
1b is satisfied.

**Holdout boundary incident, disclosed.** The first run let a 15-minute fill
window opened late on 2026-03-31 cross midnight and read
`date=2026-04-01/candles.parquet` — a holdout file. It touched **0 events and
11 of 661,198 baseline draws** (0.0017%), and the data read was ~15 minutes of
1s lows used only to decide fills; no holdout return was measured or reported.
That first run's numbers were **discarded, not reported**. The study was re-run
with windows hard-clamped at the holdout boundary (conservative — a truncated
window can only produce fewer fills) plus a guard that aborts if any day-file at
or after 2026-04-01 would be opened. The re-run confirms 243 day-files, last day
2026-03-31, 11 windows clamped. Every number above comes from the clean run.

---

## Experiment 7 — `breakout_retest_4h` (multiplicity budget: 8 of N)

**Registered before any computation** — in `docs/backtest_preregistration.md`
amendment 7 (the operator called it "amendment 6", but amendment 6 already
registers experiment 8 and the document is append-only; experiment 8 took
budget slot 7, so this is slot 8). The full definition, the implementation
choices left open by the operator's text, and the thresholds are fixed there
and repeated in the module docstring of `backtest/signals/breakout_retest_4h.py`.

> RATIONALE (verbatim): experiment 2 tested a bare 24h-high breakout and
> FAILED. This hypothesis adds two structural elements never tested: (a) the
> level must have a prior history of >=2 bounces, (b) entry occurs on the
> retest of the broken level, not on the break itself. Parameter values are
> taken from the source material, not tuned.

PARAMS `{level_lookback_days: 30, zone_tol_atr: 0.3, min_touches: 2,
vol_sma: 20, retest_window_bars: 12, min_history_days: 35}`. 4h native,
entry at the next 4h bar's open, horizons **24h/48h**, baseline K=20 same
coin ±7d, de-overlap 48h, costs c1 = 0.0009 / c2 = 0.0015, decision CI
clustered by UTC-hour (2000 iters, seed 42).

> POWER GATE: post-dedup n >= 300 on full train, else UNDERPOWERED (one
> re-registration allowed relaxing min_touches to 1, nothing else).
> PASS = at 24h OR 48h: net diff at c2 > 0 with clustered CI95 of the net
> diff excluding 0, AND raw diff > 0 in both train halves at that horizon.
> FAIL = anything else. No re-tuning, no post-hoc sign-flipping.

The zone_tol × retest_window sensitivity grid is **descriptive only and must
not be used to select a passing cell**; only the locked cell (0.3, 12) is
scored.

Reproduce:
`python -m backtest.event_study --signal breakout_retest_4h --dedup-hours 48 --extra-cost 0.0009 --dump-baseline [--sub-period half1|half2]`,
then `python -m backtest.exp7_score`.

Run 2026-11-03, engine unchanged (no shared code touched), report in
`backtest/output/exp7_report.txt`.

**Null control first (amendment 1b).** `null_random_4h` under this exact
configuration (`--dedup-hours 48`), 4,315 events, scored by the same
hour-clustered bootstrap:

| horizon | diff | CI95 hour-clustered | CI95 iid (ref) | straddles 0? |
|---|---|---|---|---|
| 24h | −0.0152% | [−0.2965, +0.2660] | [−0.2056, +0.1605] | ✓ |
| 48h | −0.0788% | [−0.4548, +0.3032] | [−0.3329, +0.1611] | ✓ |

The engine measures no edge where none exists in this configuration.

**Event counts.** Full train: fired 7,211 → 4,491 in-universe → 4,481
executable → **2,843 post-dedup**, 11.70/day, 195 coins, top-5 share 6.5%
(half1 1,307, half2 1,537). **POWER GATE: passed** (2,843 ≥ 300), so this is
a genuine FAIL, not UNDERPOWERED, and the min_touches = 1 fallback does
**not** apply.

| horizon | event | baseline | raw diff | CI95 hour-clustered (decision) | net @c1 | net @c2 | half1 | half2 |
|---|---|---|---|---|---|---|---|---|
| 24h | −0.6661% | −0.3538% | −0.2680% | [−0.6360, +0.0996] | −0.3580% | −0.4180% | −0.3755% | −0.1922% |
| 48h | −1.3875% | −0.7435% | −0.5820% | [−1.0405, −0.0999] | −0.6720% | −0.7320% | −0.6684% | −0.5176% |

Descriptive intervals for the raw diff (no decision weight): iid 24h
[−0.5218, −0.0261], 48h [−0.8880, −0.2651]; UTC-day-clustered 24h
[−0.8131, +0.2156], 48h [−1.2490, +0.0937] (931 hour / 209 day clusters).
The day-clustered interval is ~1.3× wider than the hour-clustered one, as the
registration anticipated; it does not change the reading.

**Verdict: FAIL.** Neither condition holds at either horizon: the net-of-c2
diff is −0.42% (24h) and −0.73% (48h), its clustered CI lies wholly below
zero, and the raw diff is negative in both halves at both horizons. At 48h
the signal *underperforms* a matched random entry with the hour-clustered CI
excluding zero on the negative side. Requiring a defended level and waiting
for the retest did not rescue the breakout of experiment 2 — it lands in the
same place as every other long trigger tested so far. As always, a fade or
short variant would be a NEW hypothesis with its own registration and budget
slot; it is not licensed by this result.

**Descriptive only** (log returns from entry, 4h-bar resolution; not used for
any decision):

| | mean | p25 | p50 | p75 | p90 |
|---|---|---|---|---|---|
| MFE 24h | +4.75% | +1.21% | +2.81% | +5.96% | +11.10% |
| MAE 24h | −5.04% | −6.14% | −3.34% | −1.53% | −0.60% |
| MFE 48h | +6.28% | +1.59% | +3.90% | +7.78% | +14.57% |
| MAE 48h | −7.48% | −9.03% | −5.07% | −2.21% | −0.89% |
| entry → zone_low (structural SL) | +2.54% | +1.21% | +1.87% | +3.10% | +4.82% |

The structural stop sits a median 1.87% under entry, while the median 24h MAE
is −3.34% — most setups would trade through the zone within a day. This is
recorded for completeness only; per the registration the stop distance was
to inform R:R design **only if the signal passed**, and it did not.

**Sensitivity grid — DESCRIPTIVE ONLY. It was not and may not be used to
select a passing cell; only the locked cell (0.3, 12) is scored.**

| zone_tol_atr | retest_window | n | 24h diff | 24h CI hour | 48h diff | 48h CI hour |
|---|---|---|---|---|---|---|
| 0.2 | 8 | 2,733 | −0.1764% | [−0.5606, +0.1960] | −0.4487% | [−0.9101, +0.0214] |
| 0.2 | 12 | 2,793 | −0.1519% | [−0.5311, +0.2145] | −0.4352% | [−0.9079, +0.0218] |
| 0.2 | 20 | 2,872 | −0.1612% | [−0.5392, +0.1982] | −0.4672% | [−0.9279, −0.0014] |
| 0.3 | 8 | 2,766 | −0.2998% | [−0.6828, +0.0834] | −0.6374% | [−1.1103, −0.1557] |
| **0.3** | **12** | **2,843** | **−0.2680%** | **[−0.6360, +0.0996]** | **−0.5820%** | **[−1.0405, −0.0999]** |
| 0.3 | 20 | 2,915 | −0.2145% | [−0.5745, +0.1312] | −0.5204% | [−0.9920, −0.0753] |
| 0.5 | 8 | 2,787 | −0.1857% | [−0.5569, +0.1931] | −0.5211% | [−1.0312, −0.0510] |
| 0.5 | 12 | 2,862 | −0.2124% | [−0.5765, +0.1440] | −0.5204% | [−1.0076, −0.0697] |
| 0.5 | 20 | 2,947 | −0.2135% | [−0.5459, +0.1303] | −0.5288% | [−0.9732, −0.0854] |

All nine cells are negative at both horizons; no cell is anywhere near the
+0.15% net-of-cost bar. The failure is not an artifact of the locked values.

---

## Experiment 8 — `legacy_dipbuy_loose` (multiplicity budget: 7 of N)

*Write-up added 2026-11-09 from the committed scorer's report
(`backtest/output/exp8_report.txt`) and the three run logs; nothing was
re-run or re-scored for it.*

**Registered before running** — `docs/backtest_preregistration.md` amendment
6a, committed (f9a08f4) before any run of this signal, together with its
scorer and signal tests. Numbering: the operator named it "experiment 8"; it
is the 7th budgeted hypothesis (slot 7), and it ran before experiment 7.

> PASS = at 1h OR 6h (all four conditions at the SAME horizon):
> (i) full-train raw diff > 0 with the CLUSTERED CI95 excluding 0;
> (ii) full-train net-of-cost diff at c2 = 0.15% > 0 (raw diff minus 0.0015);
> (iii) raw diff > 0 in BOTH train halves, each from its own --sub-period run;
> (iv) full-train events/day >= 5.
> FAIL = anything else. No re-tuning after results, no post-hoc
> sign-flipping, no substitution of the iid interval for the clustered one.

Motivation (registered): in live logs the legacy gate's two
momentum-confirmation conditions (`stoch_xover`, `macd_turn`) reject 20/20
otherwise-qualifying candidates. Does the gate *without* them have a tradeable
edge over a matched random entry? A new hypothesis (a relaxed gate) in the
direction of experiment 1's positive-but-sub-cost raw diff — not an inversion.

Signal: `legacy_dipbuy` with conditions 4 and 5 dropped — close < EMA60,
EMA10 < EMA60, green bar, 1–10 volume bursts (> 1.5× the window mean) in the
72 bars before t, plus the unchanged data-sufficiency rule and funding
minute-of-hour veto. Engine settings identical to experiment 1: 5m native,
horizons 15m/1h/6h, K = 20 same coin ±3d, **no de-overlap**, c2 = 0.0015,
seed 42, decision CI clustered by UTC-hour (2000 iters).

Reproduce:
`python -m backtest.event_study --signal legacy_dipbuy_loose --dump-baseline`,
`python -m backtest.event_study --signal legacy_dipbuy_loose --sub-period half1|half2`,
then `python -m backtest.exp8_score`. Run 2026-10-27 at commit f9a08f4. No
engine code changed for this experiment (the engine was last changed by the
execution study, 668ee93, after which both nulls reproduced to the digit), so
amendment 1b was not triggered.

**Event counts.** Full train: signal fired 853,947 → in-universe 387,745 →
**387,722 events** (23 without an executable entry), **1,595.56/day**, 197
coins, top-5 share 6.5% (TRUMP, UNI, LTC, SUI, SPX). Half1 218,717
(1,792.76/day), half2 169,005 (1,396.74/day). Dropping the two conditions
multiplies the event rate by 11.7× against experiment 1 (136.05/day).

Experiment-8 rows decide; experiment-1 rows are **descriptive only**, scored
by the same code from its existing `--dump-baseline` run (its FAIL stands):

| signal | h | raw diff | CI95 clustered (decision) | CI95 iid (ref) | net @c2 | half1 | half2 |
|---|---|---|---|---|---|---|---|
| `legacy_dipbuy_loose` | 15m | +0.0035% | [−0.0064, +0.0130] | [−0.0026, +0.0090] | −0.1465% | −0.0002% | +0.0077% |
| `legacy_dipbuy_loose` | **1h** | +0.0227% | [−0.0449, +0.0833] | [+0.0160, +0.0296] | −0.1273% | +0.0246% | +0.0197% |
| `legacy_dipbuy_loose` | **6h** | +0.1070% | [−0.0112, +0.2242] | [+0.0960, +0.1180] | −0.0430% | +0.1067% | +0.1102% |
| `legacy_dipbuy` (exp 1) | 15m | +0.0608% | [−0.0134, +0.1924] | [+0.0461, +0.0769] | −0.0892% | +0.0936% | +0.0185% |
| `legacy_dipbuy` (exp 1) | 1h | +0.0888% | [+0.0011, +0.2241] | [+0.0706, +0.1073] | −0.0612% | +0.1347% | +0.0334% |
| `legacy_dipbuy` (exp 1) | 6h | +0.1102% | [−0.1399, +0.3691] | [+0.0654, +0.1577] | −0.0398% | +0.1541% | +0.0590% |

5,756 distinct UTC-hour clusters (experiment 1: 4,435).

| h | (i) diff > 0, clustered CI excl. 0 | (ii) net @c2 > 0 | (iii) diff > 0 both halves | (iv) ≥ 5 events/day |
|---|---|---|---|---|
| 1h | ✗ | ✗ (−0.1273%) | ✓ | ✓ |
| 6h | ✗ | ✗ (−0.0430%) | ✓ | ✓ |

**Verdict: FAIL.** At both decision horizons the clustered CI95 includes zero
and the net-of-c2 diff is negative. Conditions (iii) and (iv) hold, which is
not enough.

Reading it:

- **The event mean is negative at every horizon** (15m −0.0062%, 1h −0.0167%,
  6h −0.1210%). The positive diff comes from the baseline being *more*
  negative (6h −0.2280%, the train window's drawdown), not from the entries
  making money.
- The relaxation kept experiment 1's 6h raw diff (+0.1070% vs +0.1102%) but
  shrank the short-horizon diffs (1h +0.0227% vs +0.0888%; 15m +0.0035% vs
  +0.0608%). The two dropped conditions were doing most of the short-horizon
  selection — and even experiment 1's edge was below cost.
- Third appearance of the iid-vs-clustered lesson (after experiment 6 and the
  execution study): at n = 387,722 the iid 6h interval [+0.0960, +0.1180]
  excludes zero by a mile; whole-hour resampling gives [−0.0112, +0.2242].
- The limitation disclosed in advance (no de-overlap, so the 6h windows of
  adjacent hours overlap and the hourly clusters may still be too narrow)
  biases toward PASS. It is moot here.
- Even at face value the 6h raw diff (+0.107%) is under the 0.15% cost, as in
  experiment 1. Loosening the gate does not close the cost gap; it adds an
  order of magnitude more trades at the same sub-cost edge.

---

## Experiment 9 — `ema_cross_15m` (multiplicity budget: 9 of N)

**Registered before any computation** — in `docs/backtest_preregistration.md`
amendment 8 (written before the 15m aggregates, the engine change, the signal
module or any run existed). Numbering: amendment 8 is the next free amendment;
experiments 1–8 exist, so this is experiment 9, budget slot 9 (slot 7 =
experiment 8, slot 8 = experiment 7). The full definition and thresholds are
fixed there and repeated in `backtest/signals/ema_cross_15m.py`.

PARAMS `{ema_fast: 5, ema_slow: 20, min_history_bars: 60}` (locked, from the
operator's spec). 15m native (new engine mode): True at closed 15m bar t iff
EMA5 crosses above EMA20 on that bar (ema_f[t] > ema_s[t], ema_f[t-1] <=
ema_s[t-1]), coin in-universe. No SAR, no volume filter, no trend gate — SAR is
part of the exit design and is deliberately not tested here. Entry at the next
15m bar's open, horizons **1h/6h**, baseline K=20 same coin ±3d, de-overlap 6h,
costs c1 = 0.0009 / c2 = 0.0015, decision CI clustered by UTC-hour (2000 iters,
seed 42).

> POWER GATE: post-dedup n >= 300 on full train, else UNDERPOWERED.
> PASS = net diff vs matched baseline > 0 at c2, with cluster-robust CI95
> excluding 0, at 1h OR 6h, AND same-sign raw diff in both train halves at
> that horizon.
> FAIL = anything else. No re-tuning of EMA periods, no post-hoc horizon or
> metric switching, no inversion of a failed result.

MFE/MAE, TP/SL path statistics and concentration are **descriptive only and
never used for scoring.**

Reproduce:
`python -m backtest.aggregate_15m` (15m bars + validation), then
`python -m backtest.event_study --signal ema_cross_15m --dedup-hours 6 --extra-cost 0.0009 --dump-baseline [--sub-period half1|half2]`,
then `python -m backtest.exp9_score`. Run 2026-11-04 from the working tree on top
of 38ee369 (the engine change is part of this experiment's commit). Report in
`backtest/output/exp9_report.txt`.

**Part 1: 15m aggregates.** Built from the 5m aggregates for **train dates only**
(bars opening before 2026-04-01). The 5m files on disk extend into the holdout,
so this keeps any new holdout-period aggregation out, in the spirit of
amendment 3a. Validation is in `backtest/data_local/validation_15m.txt`:

- Sample day 2025-10-10, all 182 perp coins, 17,372 15m bins rebuilt directly
  from the 1s raws: bin sets identical, OHLC identical, trade_count identical.
  Volumes: **5,784 volume/volume_quote values are not bit-identical**, with a
  max relative difference of 3.5e-16 (≈1–2 ulp). The two paths add the same
  numbers in a different order (1s→15m vs 1s→5m→15m), so this is float
  rounding, not a data mismatch. It is reported here as found.
- Per timeframe, train window only (the holdout is not summarised):

| tf | coins | rows | range | OHLC violations | duplicate ts |
|---|---|---|---|---|---|
| 5m | 201 | 12,479,727 | 2025-07-31 00:00 .. 2026-03-31 23:55 | 0 | 0 |
| 15m | 201 | 4,241,444 | 2025-07-31 00:00 .. 2026-03-31 23:45 | 0 | 0 |
| 1h | 201 | 1,069,736 | 2025-07-31 00:00 .. 2026-03-31 23:00 | 0 | 0 |
| 4h | 201 | 267,978 | 2025-07-31 00:00 .. 2026-03-31 20:00 | 0 | 0 |

**Part 2: engine controls (amendment 1b; 15m mode = shared code change).**
- `null_random` (5m, default flags) re-run: 34,186 events, diffs
  −0.0036/−0.0064/+0.0062%, CIs identical to the recorded run → **exact**.
- `null_random_4h` (`--dedup-hours 72`) re-run: 3,772 events, diffs
  −0.0361/−0.0692/−0.0121%, CIs identical → **exact**.
- `null_random_15m` (new; p = 0.04, exp-9 flags), 47,669 post-dedup events:

| horizon | diff | CI95 hour-clustered | CI95 day (ref) | CI95 iid (ref) | straddles 0? |
|---|---|---|---|---|---|
| 1h | +0.0057% | [−0.0247, +0.0325] | [−0.0221, +0.0326] | [−0.0081, +0.0198] | ✓ |
| 6h | +0.0114% | [−0.0526, +0.0789] | [−0.1295, +0.1453] | [−0.0211, +0.0430] | ✓ |

The 5m and 4h paths are unchanged, and the 15m mode shows no edge on a
random signal.

**Event counts.** Full train (243 days): signal fired 135,296 (556.8/day) →
in-universe 71,741 (295.2/day) → executable **before de-overlap 71,731
(295.2/day)** → **post-dedup 45,578 (187.56/day)**. The 6h de-overlap removed
36.5%. 197 coins. Half1 41,233 → 26,072; half2 30,498 → 19,506. **POWER GATE:
passed.**

| horizon | event | baseline | raw diff | CI95 hour-clustered (decision) | net @c1 | net @c2 | half1 | half2 |
|---|---|---|---|---|---|---|---|---|
| 1h | −0.0504% | −0.0266% | −0.0237% | [−0.0557, +0.0095] | −0.1137% | −0.1737% | −0.0284% | −0.0195% |
| 6h | −0.1644% | −0.1649% | +0.0005% | [−0.0932, +0.0982] | −0.0895% | −0.1495% | +0.0231% | −0.0401% |

Net-of-c2 clustered CI95: 1h [−0.2057, −0.1405], 6h [−0.2432, −0.0518], both
wholly below zero. Descriptive intervals for the raw diff (no decision weight):
iid 1h [−0.0368, −0.0111], 6h [−0.0296, +0.0305]; day-clustered 1h
[−0.0597, +0.0112], 6h [−0.1458, +0.1539] (5,251 hour / 243 day clusters).

**Verdict: FAIL.** At both horizons the net-of-c2 diff is negative, with its
clustered CI wholly below zero. The halves agree in sign at 1h (both negative)
and disagree at 6h. A fresh 15m EMA(5/20) bullish cross is, at 6h,
indistinguishable from a random entry in the same coin and week (+0.0005%).
At 1h it is slightly worse than random. Either way it sits about 0.15% short
of costs. Per the registration, no EMA re-tuning, horizon switching or
inversion follows from this.

**DESCRIPTIVE ONLY: never used for scoring.**

(a) Excursions within 6h of entry (log returns, 5m bars):

| | mean | p25 | p50 | p75 | p90 |
|---|---|---|---|---|---|
| MFE 6h | +2.11% | +0.52% | +1.30% | +2.63% | +4.73% |
| MAE 6h | −2.23% | −2.93% | −1.53% | −0.68% | −0.25% |

(b) Path geometry (5m walk from the 15m next-bar open, SL −1%; a 5m bar
touching both levels counts as SL-first):

| geometry | TP before SL | SL before TP | neither within 6h | same-bar ambiguous |
|---|---|---|---|---|
| +1.75% / −1% | 27.1% | 57.3% | 15.7% | 58 |
| +2.5% / −1% | 17.8% | 60.7% | 21.5% | 34 |

For reference only: before costs, +1.75/−1 breaks even at a 36.4% hit rate
among resolved trades, and +2.5/−1 at 28.6%. The observed rates among resolved
trades are 32.1% and 22.7%.

(c) Concentration: the top-10 UTC-hours hold 1.9% of events (largest hour:
107 events, 2025-10-17 11:00). The top-5 coins hold 5.3% (ETH, HYPE, LTC, BTC,
TAO). The signal is diffuse, not cascade-driven.

---

## Experiment 10 — `funding_carry_long` / `funding_carry_short` (multiplicity budget: 10 of N)

**Registered before any computation** — `docs/backtest_preregistration.md`
amendment 9 (written 2026-11-09 06:50 UTC, before the funding downloader, the
engine changes, the signal modules or any run existed, and before any funding
data had been downloaded). Numbering: amendments 1–8 exist, so amendment 9;
experiments 1–9 exist, so experiment 10; slots 2–9 are taken (slot 7 =
experiment 8, slot 8 = experiment 7, slot 9 = experiment 9), so slot 10. The
two directions share that one slot; their multiplicity is handled by the
registered Bonferroni α = 0.05/2. Counted per scored variant, the program's
running count rises by two.

The program's first non-directional (carry) hypothesis, the first to test the
short side, and the first to use funding data. The full definition is fixed
in amendment 9 and repeated in `backtest/signals/funding_carry.py`.

**Holdout note (amendment 9a).** `data/ctx_snapshots/` (2026-06-26 .. 2026-10-27)
and `backtest/data_local/ctx_snapshots/` (2026-06-26 .. 2026-07-06) lie entirely
inside the holdout and are sealed for all exploratory work. Funding for this
experiment comes from the Hyperliquid API, train window only, behind a hard
guard.

**Sign convention (verified 2026-11-09 against the official docs, quoted in
amendment 9):** positive `fundingRate` → **longs pay shorts**; negative →
shorts pay longs. A long accrues −rate per settled hour, a short +rate.

Signals (1h native, closed bars, PARAMS `{funding_threshold: 0.00005}`,
locked): `funding_carry_long` fires when `funding_rate[t] <= −0.00005`,
`funding_carry_short` when `funding_rate[t] >= +0.00005`, coin in-universe.
`funding_rate[t]` is the settlement made at bar t's **open** (exact-hour match,
no fallback). Entry at the next 1h bar's open; horizons 24h/48h/72h; baseline
K = 20, same coin, ±7d, **same direction**; de-overlap 72h; costs c1 = 0.0009 /
c2 = 0.0015. Total return = direction-adjusted log price return + funding
accrued **hour by hour at each hour's own rate** over the settlements
E < H ≤ exit; a missing hour credits 0 and is counted.

> POWER GATE: post-dedup n >= 300 per direction on full train, else UNDERPOWERED for that direction.
> MULTIPLICITY: two directions x three horizons. PASS requires the cluster-robust CI to exclude zero at a Bonferroni-adjusted alpha of 0.05/2 per direction (horizons are nested, so take the best horizon's CI at that alpha), AND same-sign total-return diff in both train halves at that horizon.
> PASS = total-return diff vs matched baseline > 0 at c2, meeting the above.
> CARRY-CONFIRMED (a distinct, weaker tier worth recording): the funding component alone is positive and exceeds costs, but the price component cancels it out — i.e. carry is real but not capturable with this holding rule.
> FAIL = anything else. No threshold re-tuning, no post-hoc sign-flipping, no horizon shopping.

Operationalised in amendment 9 before any computation (CI = hour-clustered
97.5% interval): PASS at h iff total diff − c2 > 0 with the CI lower bound of
the total diff > c2, and total diff > 0 in both halves. CARRY-CONFIRMED at h
iff the funding-component diff − c2 > 0 with its CI lower bound > c2, funding
diff > 0 in both halves, and price-component diff < 0. Engine controls first:
the three recorded nulls must reproduce exactly, and new `null_random_1h_long`
/ `null_random_1h_short` (p = 0.01, independent RNGs, accrual active) must
straddle 0 (hour-clustered CI95 of the total diff) at all three horizons.

Decomposition, funding decay, MFE/MAE, concentration and funding coverage are
**descriptive only and never used for scoring.**

Reproduce: `python -m backtest.download_funding`, then for `null_random_1h_long`,
`null_random_1h_short`, `funding_carry_long`, `funding_carry_short`:
`python -m backtest.event_study --signal <module> --dedup-hours 72 --extra-cost 0.0009 --dump-baseline --mfe-mae --mfe-mae-hours 72 [--sub-period half1|half2]`
(halves for the two signals only). Then `python -m backtest.exp10_score --controls-only`,
which was run and read **before either signal was run**, and
`python -m backtest.exp10_score`. Run 2026-11-09 from the working tree on top
of e9f144d. Reports: `backtest/output/exp10_controls.txt`, `exp10_report.txt`,
and the post-hoc `exp10_posthoc.txt`.

Run hygiene. The six signal runs were first run three at a time. At the
operator's request they were then re-run one process at a time: 7–12 s and
256–331 MB peak memory each. They reproduced byte-identically (events,
baseline draws, every results section), and so did the scored report. No run
was killed or partial. Every full and half2 run processed 201/201 coins with
data, and every half1 run 193: the 11 coins with no 1h bar before 2025-12-01
are absent, 3 of which have no train-window bars at all.

**Holdout-seal incident (disclosed).** While confirming that half1 count, a
one-off check on 2026-11-09 read the timestamp column of every 1h candle file
without the < 2026-04-01 cut. It therefore displayed three coins' first-bar
dates, which lie inside the holdout; amendment 3a forbids inspecting
holdout-period data. Only timestamps were read — no prices, volumes or
returns — and nothing feeds any result. Such checks must apply the cut at
read time, as the funding validation does.

**Part 1: funding data** (`backtest/data_local/validation_funding.txt`). The
download was interrupted once at 70/204 coins by host memory pressure (not a
code fault). The operator resumed it from the manifest.
- 204 coins requested, 201 with data. The API returned nothing for CASHCAT,
  CHIP and GRAM, each of which has **zero** 1h candles in the train window, so
  empty is expected.
- 1,119,096 records. Per coin: min 1,143 / median 5,856 / max 5,856 (5,856 =
  the window's hours). Coverage is 93.68% of coin × window-hours. Against each
  coin's own 1h-candle hours it is min 99.91%, median 100%. Internal gaps: 0.
  NaNs: 0. Duplicate hours: 0. Every timestamp sits on the hour (raw offset
  ≤ 261 ms).
- funding_rate: min −0.02263 (AZTEC 2026-02-20 09:00), median +0.0000125, max
  +0.00997 (LAUNCHCOIN 2025-10-25 07:00). **246 coin-hours exceed the
  documented 0.5%/hour cap**; reported as found, not patched. 54.0% of all
  coin-hours sit at exactly +0.0000125; 131 of 201 coins are at that value in
  ≥ 50% of their hours, 3 in ≥ 90%, none in 100%.
- **Sign gates PASS:** (1) the modal rate is exactly +0.0000125 (the interest
  component "paid to short"); (2) for |premium| ≥ 0.001 (110,410 coin-hours),
  sign(rate) = sign(premium) in 100.000%. Descriptive: the documented formula,
  read hourly ((P + clamp(0.0001 − P, ±0.0005)) / 8), matches 95.79% of
  coin-hours to 1e-9.

**Part 2: engine controls (amendment 1b) — PASS.**
- `null_random`, `null_random_4h` and `null_random_15m` reproduce their recorded
  runs **exactly**: counts, diffs and CIs, and identical events/baseline dumps
  for 15m.
- Integrity holds for every event and draw of every run: |total − (price +
  funding)| ≤ 4.4e-16, and the independent sparse re-derivation matches the
  engine's accrual to 1.0e-16 with 0 missing-count mismatches.
- 1h nulls, hour-clustered CI95 of the TOTAL diff:

| control | n | 24h | 48h | 72h |
|---|---|---|---|---|
| `null_random_1h_long` | 3,620 | +0.0769% [−0.1689, +0.3103] ✓ | +0.2275% [−0.0886, +0.5166] ✓ | +0.1806% [−0.1459, +0.4949] ✓ |
| `null_random_1h_short` | 3,545 | −0.0805% [−0.3080, +0.1545] ✓ | +0.0835% [−0.2287, +0.3958] ✓ | +0.0070% [−0.3251, +0.3427] ✓ |

The short control behaves as registered. Random shorts earn +0.50/+1.14/+1.65%
raw (the alt drawdown), and the same-direction baseline neutralises it.
Diagnostic only (not gating): the short null's 24h funding diff, +0.0079%
[+0.0002, +0.0156], excludes 0 by a hair. Every other component interval
straddles 0.

**Event counts** (243 days).
- **Long:** fired 118,393 → in-universe 61,729 → executable 61,722 (254.0/day)
  → **post-dedup 3,139 (12.92/day)**, 196 coins. Half1 1,469, half2 1,686.
- **Short:** fired 17,724 → in-universe 12,717 → executable 12,713 (52.3/day)
  → **post-dedup 970 (3.99/day)**, 147 coins. Half1 776, half2 195.
- **POWER GATE: passed for both.**
- Power pre-check, computed from the funding parquets alone after the runs, at
  the operator's request, as a cross-check. It applies no universe or entry
  filter, so it is an upper bound. Qualifying coin-hours: long 118,524 (197
  coins), short 17,888 (161 coins). Those with a 1h bar equal the engine's
  "fired" counts exactly (118,393 / 17,724). After the 72h de-overlap: at most
  5,627 (23.2/day) long and at most 1,265 (5.2/day) short.

Decision table (diff = event − mean of its 20 same-direction draws; CI =
hour-clustered 97.5%, the decision interval; iid and day-clustered intervals
are reference only):

| dir | h | total diff | CI97.5 hour (decision) | net @c2 | CI97.5 day (ref) | half1 / half2 total | price diff | funding diff [CI hour] |
|---|---|---|---|---|---|---|---|---|
| long | 24h | +0.3316% | [−0.0672, +0.7898] | +0.1816% | [−0.2041, +0.8198] | +0.6397 / **−0.0567** | +0.2210% | +0.1106% [+0.0828, +0.1383] |
| long | 48h | +0.9811% | [+0.1328, +2.0880] | +0.8311% | [−0.1854, +2.3172] | +1.6504 / +0.3322 | +0.8441% | +0.1370% [+0.1015, +0.1749] |
| long | **72h** | **+1.3607%** | **[+0.2867, +2.9932]** | **+1.2107%** | [−0.1351, +3.4557] | +1.9330 / +0.8862 | +1.2192% | +0.1416% [+0.0968, +0.1894] |
| short | 24h | +0.9217% | [+0.1452, +1.7211] | +0.7717% | [+0.0666, +1.7933] | +0.9544 / +0.7107 | +0.8931% | +0.0285% [+0.0106, +0.0434] |
| short | 48h | +1.6920% | [+0.1470, +3.0271] | +1.5420% | [+0.0056, +3.2345] | +1.7256 / +1.1761 | +1.6489% | +0.0431% [+0.0157, +0.0754] |
| short | 72h | +2.0140% | [−0.2842, +3.6154] | +1.8640% | [−0.3347, +3.9810] | +2.0849 / +1.1932 | +1.9646% | +0.0494% [+0.0156, +0.0866] |

Registered rule, PASS at h: (i) CI lower bound of the total diff > c2 = 0.15%,
and (ii) total diff > 0 in both halves.
- **Long:** (i) holds at 72h only (+0.2867%; 48h misses at +0.1328%). (ii)
  holds at 48h and 72h; 24h's half2 is −0.0567%.
- **Short:** (i) fails at every horizon: +0.1452% and +0.1470% miss c2 by
  0.0048 and 0.0030 points, and 72h is negative. (ii) holds everywhere.
- **CARRY-CONFIRMED** fails at every horizon in both directions. The funding
  diff is significant but below c2 (long ≤ +0.142%, short ≤ +0.049%), and the
  price diff is positive, not negative.

**Verdicts (registered rule, unchanged by anything below):
`funding_carry_long` — PASS at 72h. `funding_carry_short` — FAIL.**

This is the program's first PASS. It makes the long direction **eligible** for
nomination; it does not nominate it. The readings below bear directly on that
human decision.

**DESCRIPTIVE ONLY (registered; did not and must not influence the verdict).**
- (a) **The long trade lost money in absolute terms.** Event totals were
  −0.46/−0.39/−0.73% at 24/48/72h, i.e. −0.88% at 72h net of c2. The PASS is
  relative: the matched baseline did worse (−2.10%). The carry received is
  real and large in absolute terms (+0.68% over 72h), but the baseline also
  received +0.53%. **The PASS is carried by the price leg** (+1.22% of the
  +1.36%), not the carry. Short events: +1.14/+2.27/+3.13% total vs baseline
  +0.22/+0.57/+1.16%.
- (b) **Funding mean-reverts fast.**
  - Long: the signal-hour rate averages −2.29 bp/h (median −0.72). The
    realised mean over the hold is −0.94 bp/h (0.41× the signal), and only
    33.1% of events stay beyond the threshold.
  - Short: +1.10 → +0.27 bp/h (0.24×), 13.2% stay beyond.
  - Mean-rate profile, long, k = hours after t: k=1 −2.53, 3 −1.86, 6 −1.45,
    24 −1.10, 72 −0.70 bp.
  - Mean-rate profile, short: k=1 +0.67, 3 +0.48, 24 +0.28, 72 +0.21 bp.
- (c) **Excursions within 72h** (price, log). Long: MFE p50 +5.39%, MAE p50
  −7.33%, p10 −20.1%, p1 −45.0%, worst −162% (low = 0.20× entry). Short: MFE
  p50 +9.10%, MAE p50 −5.72%, p10 −22.5%, p5 −31.3%, p1 −58.5%, worst −143%
  (a high 4.2× entry, i.e. a 317% loss on notional).
- (d) **Concentration.** Long: top-10 UTC-hours hold 5.1% (largest 68 events,
  2025-10-10 22:00); top-5 coins 8.5% (BERA, IP, TRUMP, AVNT, ZORA). Short:
  8.0% (largest 27 events, same hour); top-5 coins 15.6% (PURR, ZEREBRO,
  FARTCOIN, HYPE, STBL).
- (e) **Funding coverage.** Events with any missing hour: long 0.26/0.58/0.71%,
  short 0.00/0.21/0.10%. Every missing hour is the sealed 2026-04-01 00:00
  settlement of an exit truncated at the period end; none falls inside the
  period.

**POST-HOC DIAGNOSTIC — not registered, changes no verdict**
(`backtest/exp10_posthoc.py`, written after the verdicts to test one mechanism
named in advance).

The ±7d baseline keeps the bars *before* an event (amendment 1a), and their
forward windows cover the move *into* the event. That biases against a
continuation signal (a breakout's run-up inflates its baseline), which is the
conservative direction. It biases **in favour of a signal that bets against
the prior move**, and both carry signals do: long fires after drops (trailing
72h into entry −3.25% vs −1.58% for its draws), short after rallies (+2.62%
vs +0.08%).

The test splits each event's draws by entry time. 72h total diff, hour-clustered
97.5% CI, on the events having draws on both sides:

| run | vs all draws | vs draws before entry | vs draws at/after entry | vs draws ≥ 72h after |
|---|---|---|---|---|
| null long | +0.185% [−0.218, +0.591] | −0.125% [−0.548, +0.296] | +0.350% [−0.080, +0.778] | +0.381% [−0.195, +0.962] |
| null short | +0.021% [−0.387, +0.432] | +0.289% [−0.194, +0.770] | −0.103% [−0.559, +0.361] | −0.173% [−0.711, +0.420] |
| **long** (n 2,531) | +1.479% [+0.243, +3.301] | +1.822% [+0.318, +3.989] | **+1.065% [−0.048, +2.769]** | +1.306% [−0.059, +3.251] |
| **short** (n 869) | +2.000% [−0.082, +3.611] | +3.960% [+1.420, +5.753] | **+0.076% [−1.683, +1.505]** | +0.212% [−1.876, +2.081] |

The diagnostic reads ~0 on random entries. The short's diff is essentially
all look-back: +3.96% against earlier draws, +0.08% against later ones. The
draws' 72h short return is −1.0 to −1.8% when entered 1–7 days before the
event and +2.5 to +3.5% when entered 0–4 days after it. The long keeps about
+1.1% against later draws, but that interval includes 0. In its offset
profile, draws entered in the 3 days before the event lose −3.1 to −4.1%,
against −1.5 to −2.9% elsewhere. And **one day carries over half the long
result**: dropping the 106 events of 2025-10-10 (the liquidation crash) cuts
the 72h diff from +1.36% to +0.61%. The next two most influential days
(2025-10-11, 2025-12-01) move it by 0.13 and 0.08 points.

Reading it:
- **Under the registered rule the long PASS stands.** On this evidence it
  should **not** be nominated for the single-use holdout. Its absolute return
  is negative, its edge is price-led rather than carry-led, the day-clustered
  interval includes 0, and half the effect comes from one crash day. Against
  look-back-free draws it is not significant. That is a recommendation; the
  decision is the operator's.
- **Program-level finding:** the no-exclusion ±7d baseline is not neutral for
  contrarian signals. The same mechanism may explain part of the
  positive-but-sub-cost diffs of the dip-buy family (experiments 1 and 8);
  not measured here. A forward-only (or look-back-matched) baseline for
  contrarian hypotheses would need its own amendment and must be registered
  before the next such experiment.
- Carry is real but small against the matched baseline (+0.11–0.14%, under
  the 0.15% round trip) and decays to a quarter to two-fifths of its entry
  level within the hold. At this threshold, an unhedged hold does not capture
  it.

---

## Combined verdict table

Signs are of the **net-of-cost diff**; where the raw diff sign differs across
halves that is called out, since criterion (b) is about the effect itself.

Experiment 9 is 15m-native with horizons 1h/6h. Experiments 1–3 are 5m-native (horizons 15m/1h/6h); experiment 4 is 4h-native
(horizons 24h/48h/72h), so its columns report the 48h/72h pair; experiment 7 is
4h-native with registered horizons 24h/48h, reported as that pair. Experiment 8
is 5m-native, reported at 1h/6h (its decision horizons). Experiment 10 is
1h-native (horizons 24h/48h/72h), reported as the 48h/72h pair, one row per
direction; its diffs are of TOTAL return (price + funding).

| signal | full-train net diff (short) | full-train net diff (long) | half1 sign | half2 sign | events/day | verdict |
|---|---|---|---|---|---|---|
| `legacy_dipbuy` (calibration) | −0.0612% (1h) | −0.0398% (6h) | − (6h +0.004%) | − | 136.05 | **FAIL** |
| `breakout_24h` (exp 2) | −0.1240% (1h) | −0.3545% (6h) | − | − | 142.74 | **FAIL** |
| `rel_strength_btc` (exp 3) | −0.2034% (1h) | −0.4646% (6h) | − | − | 1547.70 | **FAIL** |
| `trend_pullback_4h` (exp 4) | −1.9404% (48h) | −2.4813% (72h) | − | − | 8.10 | **FAIL** |
| `extreme_dip_5m` (exp 5) | −0.2740% (1h) | −0.5220% (6h) | − | − (1h +0.007%, CI∋0) | 33.76 | **FAIL** |
| `extreme_dip_liq` (exp 6, A−B) | +0.3048% (1h) | −0.8950% (6h) | + (1h) | + (1h) | n_A 2,352 | **FAIL** (amendment-4 addendum; nothing survives clustering) |
| `breakout_retest_4h` (exp 7) | −0.4180% (24h) | −0.7320% (48h) | − | − | 11.70 | **FAIL** (hour-clustered CI; null control ~0) |
| `legacy_dipbuy_loose` (exp 8) | −0.1273% (1h) | −0.0430% (6h) | − (raw + at 1h/6h) | − (raw + at 1h/6h) | 1595.56 | **FAIL** (clustered CI ∋ 0; net@c2 < 0) |
| `ema_cross_15m` (exp 9) | −0.1737% (1h) | −0.1495% (6h) | − | − | 187.56 | **FAIL** (hour-clustered CI; all three nulls ok) |
| `funding_carry_long` (exp 10) | +0.8311% (48h) | +1.2107% (72h) | + | + | 12.92 | **PASS at 72h** (registered rule). Absolute return negative; post-hoc look-back check not significant; not recommended for nomination (see exp 10) |
| `funding_carry_short` (exp 10) | +1.5420% (48h) | +1.8640% (72h) | + | + | 3.99 | **FAIL** (CI lower bound < c2 at every h; post-hoc: essentially all look-back) |

Criterion detail:

| signal | (a) net diff > 0, CI excl. 0 | (b) same sign both halves | (c) power / rate |
|---|---|---|---|
| `breakout_24h` | ✗ | ✗ (raw 1h: +0.067% vs −0.032%) | ✓ 142.7/day |
| `rel_strength_btc` | ✗ | ✓ (consistently negative) | ✓ 1547.7/day |
| `trend_pullback_4h` | ✗ (−1.94% / −2.48%) | ✓ (consistently negative) | ✓ 1,969 ≥ 300 post-dedup |
| `extreme_dip_5m` | ✗ (raw diff negative before costs) | ✗ (half1 −0.25%, half2 +0.007% CI∋0 @1h) | ✓ 8,204 ≥ 300 post-dedup |
| `breakout_retest_4h` | ✗ (48h CI wholly negative) | ✗ (raw diff negative in both halves) | ✓ 2,843 ≥ 300 post-dedup |
| `legacy_dipbuy_loose` | ✗ (clustered CI ∋ 0; net@c2 −0.127% / −0.043%) | ✓ (raw diff + in both halves) | ✓ 1,595.6/day |
| `ema_cross_15m` | ✗ (net@c2 CI wholly negative at 1h and 6h) | ✗ (1h both −; 6h +0.023% / −0.040%) | ✓ 45,578 ≥ 300 post-dedup |
| `funding_carry_long` | ✓ at 72h only (CI97.5 lower bound +0.287% > c2; 48h +0.133% misses) | ✓ at 72h (+1.93% / +0.89%) | ✓ 3,139 ≥ 300 post-dedup |
| `funding_carry_short` | ✗ (CI97.5 lower bound ≤ c2 at every h: +0.145%, +0.147%, −0.284%) | ✓ (positive in both halves at every h) | ✓ 970 ≥ 300 post-dedup |

One registered PASS (`funding_carry_long` at 72h). It is eligible but has not
been nominated, and the experiment-10 write-up recommends against nominating
it. No candidate is declared. The holdout stays sealed.

---

## Multiplicity budget status

| # | signal | status |
|---|---|---|
| — | `legacy_dipbuy` | calibration, not budgeted — FAIL (no net-of-cost edge) |
| — | `null_random`, `null_random_4h`, `null_random_15m`, `null_random_1h_long`, `null_random_1h_short` | engine controls, not budgeted — all read ~0 |
| 2 | `breakout_24h` | FAIL |
| 3 | `rel_strength_btc` | FAIL |
| 4 | `trend_pullback_4h` | FAIL (power gate passed: 1,969 ≥ 300) |
| 5 | `extreme_dip_5m` | FAIL (power gate passed: 8,204 ≥ 300) |
| 6 | `extreme_dip_liq` | **FAIL** — triggered PASS@1h and FALSIFIED@6h under iid inference; amendment-4 resolution rule FAILED condition (a), so the 6h MECHANISM-FALSIFIED record stands |
| 7 | `legacy_dipbuy_loose` (exp 8) | **FAIL**, run 2026-10-27 (`backtest/output/exp8_report.txt`): clustered CI includes 0 and net@c2 < 0 at 1h/6h (write-up added 2026-11-09) |
| 8 | `breakout_retest_4h` (exp 7) | **FAIL** (power gate passed: 2,843 ≥ 300; all 9 descriptive grid cells negative) |
| 9 | `ema_cross_15m` (exp 9) | **FAIL** (power gate passed: 45,578 ≥ 300; engine controls incl. new 15m null ~0) |
| 10 | `funding_carry_long` / `_short` (exp 10) | long **PASS at 72h** (registered rule; eligible, NOT nominated, nomination not recommended per the post-hoc look-back check); short **FAIL**. Power gates passed (3,139 / 970); 1h nulls ~0 |

Nine budget slots spent (2–10; ten scored variants counting experiment 10's
two directions), one registered PASS, no candidate nominated, holdout
untouched. Per the pre-registration's multiplicity rule, any future PASS must
clear either a Bonferroni-adjusted threshold reflecting the running count of
tested variants, or the cross-sub-period consistency requirement used here.
With ten variants now spent, a Bonferroni-adjusted alpha would be alpha/10 or
tighter.

A pattern worth naming, though it is an observation and not a registered
finding: every entry trigger tested so far — dip-buy, breakout, relative
strength, trend pullback, and now a 3-sigma extreme dip — underperforms a
matched random entry in the same coin and window on the mean, and the
underperformance generally grows with horizon. Both directions have now been
tested: momentum/continuation (exps 2–4) and mean reversion (exps 1, 5). It is
NOT a licence to invert any of them; each inversion is a new hypothesis
requiring its own registration.

*Note added 2026-11-09 (amendment 10, check 10g; the paragraph above stands as
written).* For the up-move signals, part of this pattern is the look-back
artefact of the legacy baseline, the third baseline defect. Its size grows with
the horizon H, and that alone produces underperformance that grows with
horizon. Corrected for it, experiment 2's 6h diff goes from −0.205% to about
+0.09%, and experiment 3's from −0.315% to about −0.17%. Experiments 4 and 7,
the long-horizon continuation signals, are not yet measured: the baseline
registered to measure them failed its gate, and at their 48–72h horizons the
artefact's factor H / 2W is three to five times its 6h value. Until they are
measured, the pattern is not evidence of a market property.

*Addendum, 2026-11-10.* Corrected for the reference overlap that the 10g table
missed (see the 10g erratum), experiment 2's 6h diff is about +0.15% rather than
+0.09%, and experiment 3's about −0.03%. For both up-move signals, the 6h
underperformance essentially disappears. The note's conclusion is stronger, not
weaker.

*Addendum, 2026-11-10 (amendment 11, measured).* Experiments 4 and 7 have now been
measured under the same-time cross-sectional baseline. They read +0.16% at 72h and
+0.12% at 48h, both with CIs that include zero, against −2.33% and −0.58% under the
legacy baseline. For the long-horizon triggers measured, the underperformance was
the baseline, not the market.

What experiment 5 adds to that picture is *why* the mean is negative in at
least one case: not a uniformly bad entry, but a mildly positive median paired
with a fat left tail (median MAE −2.28% against median MFE +1.97%, mean MAE
−5.49%). Any future hypothesis in this space should probably be framed around
a bounded-loss payoff rather than raw forward return — but framing it is a
registration, not a re-score of this experiment.

**Experiment 6 looked like the first crack in that pattern and was not.** Under
iid inference the same dips appeared to separate sharply by whether forced
selling accompanied them (+0.45% at 1h, surviving Bonferroni). Under a block
bootstrap clustered by UTC-hour, the separation disappears — as does the 6h
falsification. The events are not 2,353 observations but ~462, because a
liquidation cascade hits 40–112 coins in the same hour and those are one event.

That is the durable methodological lesson of this program so far, and it has now
appeared twice in different guises: **the ±6h baseline exclusion fabricated an
edge by conditioning on the future, and iid inference fabricated one by
conditioning on independence that market-wide events do not have.** Both were
caught by asking what the number would look like if it were wrong, rather than
by finding the number implausible. Any future cross-sectional signal on this
dataset must be scored with cluster-robust inference from the start, and any
future registration should say so before the first run.

The execution study closes the remaining escape hatch. `legacy_dipbuy`'s raw
edge was real but sub-cost, so the natural hope was that paying the maker fee
instead of the taker fee would close a ~0.09pp gap. It cannot: adverse selection
costs **0.52–0.66%** at every offset tested, an order of magnitude more than the
fee saving, because a resting bid under a falling price is filled exactly when
the fall continues. Cost was never the binding constraint — the edge does not
survive contact with the mechanics of getting filled at all.

**Experiment 10 produced the first registered PASS, and the same question —
what would this number look like if it were wrong? — weakens it.** The
no-exclusion baseline that amendment 1a adopted is neutral for random entries.
It is not neutral for a signal that conditions on the move into the event,
because the draws placed before the event carry that move in their forward
windows. That biases continuation signals down and contrarian signals up, more
so at longer horizons.

Part of the pattern above may therefore be this bias rather than the triggers
themselves: continuation triggers (experiments 2–4 and 7) trailing their
baselines by more as the horizon grows. That is unmeasured. For experiment 10,
whose two signals are both contrarian, it was measured post-hoc. Against draws
entered at or after the event, the short's edge vanishes and the long's PASS
loses significance.

A look-back-free baseline, for example forward-only draws, should be
registered before the next experiment whose signal conditions on the prior
move, in either direction.

---

## Amendment 10 — buffered two-sided baseline: gate FAILED, not adopted (2026-11-09)

**Registered before implementing** — `docs/backtest_preregistration.md`
amendment 10, written 2026-11-09 14:41 UTC, before the engine change, before any
run under it, and before any number its gate uses existed. It was written
*after* the legacy-baseline results of experiments 4, 7 and 10 were known; its
section 10a says so. Two choices the operator's specification left open were
settled with the operator before it was written:
- the gate's "|mean| well under 0.1%" became an exact design-bias test (G1);
- the excluded zone is mirrored on both sides of the event.

**The defect: the program's third baseline-validity defect**, recorded here
beside the other two.
1. The ±6h event-keyed exclusion (amendment 1a; "Methodology correction"
   above). It conditioned the pool on the future and fabricated edge for up-move
   signals.
2. iid inference (amendments 4b and 4c-bis; experiment 6). It treated one
   market-wide cascade as dozens of independent observations.
3. Look-back overlap (this amendment). The ±W pool that 1a adopted keeps
   draws whose forward windows overlap the event's defining move. Down-move
   signals get a depressed baseline, up-move signals an inflated one.
   - Size: about M × H / (2W), where M is the event's excess move into entry.
   - H / (2W) is at most 0.042 in the 5m/15m modes (6h, W = 3d). In the 1h/4h
     modes (W = 7d) it is 0.071, 0.143 and 0.214 at 24h, 48h and 72h.
   - Experiment 10 long at 72h: M = −1.67%, so the bias is about +0.36% of
     its +1.36% diff.

**The fix tested: `--baseline-mode buffered`.**
- Every draw within B = D + H of the event is excluded, mirrored on both sides.
- 10 + 10 draws come from two equal bands beyond that buffer. Each band is as
  long as the timeframe's half-window, and both are shortened equally near data
  edges.
- D is each signal's new `DEFINING_LOOKBACK_HOURS` (amendment 10d): 0 for the
  nulls, 72h for funding_carry, 200h for trend_pullback_4h and 768h for
  breakout_retest_4h.

Reproduce:
- The 15 engine runs: `python -m backtest.amend10_runs`. It runs one process
  at a time, and the five legacy re-runs must reproduce their recorded runs
  exactly. `--dry-run` lists the commands. Buffered runs need
  `--i-understand-buffered-failed-gate` (see the decision below); the runner
  passes it.
- G1: `python -m backtest.baseline_bias`.
- The gate report: `python -m backtest.amend10_score --gate-only` writes
  `backtest/output/amend10_gate.txt`. 10g: `--short-only` writes
  `amend10_short.txt`.

The 15 engine runs went one process at a time: 8–44 s and 259–469 MB peak each,
and none was killed. One extra reproduction check, of `null_random_1h_long`,
was first run without experiment 10's `--mfe-mae` flags. That was my mistake;
it was re-run with the recorded flags and the wrong output deleted. A second
scorer run, meant only to refresh the gate report's summary wording, was stopped
by host memory pressure. The gate numbers below come from the first, complete
gate run. 10g was then run on its own, in the operator's terminal.

**Amendment 1b — legacy mode is unchanged: PASS.** `null_random`,
`null_random_4h` and `null_random_15m`, plus both 1h nulls as an extra check,
reproduce their recorded runs exactly under `--baseline-mode legacy`: counts,
diffs and CIs, with identical event and baseline dumps.

**G1 — exact design bias under random entry: FAIL.** Every eligible bar is
treated as an event, with full band means and no sampling, so each cell is one
exact number with no noise. 51 of the 68 buffered cells are at or above 0.05%.
Legacy is under 0.05% in every cell; its largest is +0.043%. Long side shown;
the short side mirrors it exactly, because a short's total return is minus the
long's.

| configuration | D | full 48h / 72h | half1 48h / 72h | half2 48h / 72h | legacy 72h full / h1 / h2 |
|---|---|---|---|---|---|
| 5m (null_random's mode) | 0 | 6h +0.0005% | — | — | 6h +0.0010% |
| 15m | 0 | 6h +0.0015% | — | — | 6h +0.0009% |
| 1h long + funding | 0 | −0.054 / **−0.110** | −0.094 / −0.129 | −0.224 / −0.270 | +0.014 / −0.006 / +0.041 |
| 1h long + funding | 72h | −0.106 / −0.196 | −0.295 / −0.539 | −0.244 / −0.265 | same |
| 4h long | 0 | −0.044 / **−0.101** | −0.073 / −0.112 | −0.208 / −0.243 | +0.017 / −0.003 / +0.043 |
| 4h long | 200h | −0.122 / −0.172 | −0.277 / −0.404 | +0.041 / +0.141 | same |
| 4h long | 768h | −0.326 / −0.563 | −0.634 / −1.100 | −1.959 / **−2.817** | same |

(%, buffered bias. The 24h cells fail too in most halves; see the gate report.)
The 5m and 15m modes pass easily. Every long-horizon configuration fails, even
D = 0, where the buffer is just the 72h horizon.

**G2 — named nulls: PASS, but only because they are noisy.** Every buffered
null's hour-clustered CI95 straddles 0. On the same events the two baselines
differ by about what G1 predicts, so the engine's own buffered sampling
confirms G1 independently:

| null | D | change at 48h | change at 72h | G1 prediction at 72h |
|---|---|---|---|---|
| `null_random_1h_long` | 0 | −0.136% [−0.274, −0.002] | −0.229% [−0.415, −0.056] | −0.124% |
| `null_random_1h_long` | 72h | −0.212% [−0.405, −0.027] | −0.268% [−0.524, −0.017] | −0.210% |
| `null_random_1h_short` | 72h | +0.061% [−0.130, +0.250] | +0.125% [−0.110, +0.371] | +0.210% |
| `null_random_4h` (exp-4 flags) | 0 | −0.029% [−0.190, +0.130] | −0.119% [−0.344, +0.091] | −0.118% |
| `null_random_4h` (exp-7 flags) | 768h | −0.372% [−0.610, −0.142] | −0.605% [−0.925, −0.278] | −0.580% |

(change = buffered − legacy on the same events, hour-clustered CI95;
prediction = buffered − legacy G1 bias, full period.) Nine of the 29 buffered
null cells read |mean| ≥ 0.1%, the largest −0.45% (experiment-7 flags, 72h).
The legacy 1h long null already read +0.23% at 48h. So the operator's literal
criterion would have failed as well.

**Decision: NOT ADOPTED**, under the registered rule (10e).
- Legacy stays the engine default. `--baseline-mode buffered` stays only to
  reproduce this gate. At the operator's instruction, since a warning is not
  enough for an instrument that failed its gate, the engine refuses it unless
  `--i-understand-buffered-failed-gate` is also given. `process_coin` likewise
  raises unless `allow_failed_baseline=True`.
- 10f was not run. Experiments 4, 7 and 10 were not re-measured, and their
  registered verdicts stand as recorded under the legacy baseline.
- Nothing is nominated, and the holdout stays sealed.

**Why it failed — post-hoc diagnostic, NOT registered**
(`backtest/amend10_posthoc.py`, written after the gate result).

The legacy ±W baseline is unbiased under random entry only on average. Each
event's own bias is far from zero. For example, legacy reads +1.5% at 72h over
the 1h-long events near period edges and −0.07% over the rest. These pieces
cancel only because every bar is drawn about as often as it appears as an
event.

The buffered design breaks that balance in two ways:
- **Distance.** Its draws sit B to B + L from the event: 3–10 days for D = 0,
  35–42 days for experiment 7. Take only the events whose bands are full
  length. Buffered still reads −0.27% at 72h for 1h long with D = 0, and −0.79%
  for 4h with D = 768h. Legacy on the same events reads −0.07% and +0.06%. The
  train window's drift changes too much over weeks to cancel.
- **Edges.** No event can sit within B of a period edge, a listing or a
  coin's last bar, yet draws reach right up to those points. The shortened-band
  events near edges carry −4.0% to +2.6% at 72h.

Both effects grow with B, so D = 768h fails worst. The 5m and 15m modes pass
because their B (6h) and L (3d) are short compared with how fast the drift
changes.

The lesson: excluding the look-back means drawing the baseline from other
times, and in this train window other times are different. A design that moves
its draws away from the event must match time some other way. One option is
draws at the same hour from other coins; another is an explicit drift
correction. Either must pass this same exact-bias gate before use, and it would
be a new amendment.

**What this leaves for experiments 4, 7 and 10.** The defect is real and has
no remedy yet.
- **Experiment 10 (contrarian).** The legacy baseline inflates its diffs. The
  post-hoc look-back split is still the only measurement of how much. Against
  draws entered at or after the event, the long's diff is +1.07% with a CI that
  includes 0, and the short's is +0.08%. The long's registered PASS stands,
  with that caveat and the recommendation against nomination.
- **Experiments 4 and 7 (continuation).** The legacy baseline deflates their
  diffs, by an amount not measured. Their FAILs stand as registered. How far a
  valid baseline would move them is an open question, and the reason to try
  another design.

**10g — the short-horizon experiments (1, 2, 3, 5, 6, 8, 9) need no re-run.**
The legacy bias is about M × H / (2W). At their decision horizons H / (2W) is
at most 0.042 (6h against W = 3d). That is a fifth of the 1h/4h modes' 72h
factor (0.214), and under a third of their 48h factor (0.143). The sign is
known in each case:
- For the dip signals (experiments 1, 5, 8, and both of experiment 6's
  populations) pre-event draws depress the baseline. A correction would lower
  their diffs, so it cannot turn their FAILs into PASSes.
- For the up-move signals (2, 3, 9) a correction would raise their diffs, by
  at most M × H / (2W).
Experiment 8 was not in the operator's list but is in the same position, so it
is included.

The registered descriptive check measures M for each experiment from its
recorded events (`backtest/output/amend10_short.txt`). M is the events' trailing
log price change into entry over min(D, W), minus its mean over the event's
legacy ±W pool. The corrected diff is about the recorded diff + M × H / (2W),
with H / (2W) = 0.0069 at 1h and 0.0417 at 6h. Raw diffs against the legacy
baseline, in %:

| exp | signal | kind | M | 1h: recorded → corrected | 6h: recorded → corrected | can the verdict flip? |
|---|---|---|---|---|---|---|
| 1 | `legacy_dipbuy` (calibration) | dip | −1.64% | +0.089 → +0.078 | +0.110 → +0.042 | no: the correction lowers it |
| 2 | `breakout_24h` | up | +7.07% | +0.026 → +0.075 | **−0.205 → +0.089** | no: reaching c2 at 6h needs at least +0.41 pt; the correction is +0.29 |
| 3 | `rel_strength_btc` | up | +3.40% | −0.053 → −0.029 | **−0.315 → −0.173** | no: needs at least +0.48 pt; the correction is +0.14 |
| 5 | `extreme_dip_5m` | dip | −0.24% | −0.124 → −0.126 | −0.372 → −0.382 | no: lowers |
| 6 | `extreme_dip_liq` A | dip | −4.90% | +0.706 → +0.672 | −0.603 → −0.807 | no: lowers A, and lowers A−B by about 0.03 pt at 1h |
| 6 | `extreme_dip_liq` B | dip | −0.40% | +0.211 → +0.208 | −0.081 → −0.097 | (comparison population) |
| 8 | `legacy_dipbuy_loose` | dip | −1.89% | +0.023 → +0.010 | +0.107 → +0.028 | no: lowers |
| 9 | `ema_cross_15m` | up | +0.42% | −0.024 → −0.021 | +0.001 → +0.018 | no: needs at least +0.18 pt; the correction is +0.02 |

"At least" because the distance to c2 is measured from the iid CI95 lower
bound, the narrowest interval each run has; a clustered bound sits lower. The
15m corrections are at most 0.012 pt. No verdict among the seven can change, so
none is re-run. Two readings follow from the table:
- For the up-move signals the artefact is not small at 6h. It accounts for all
  of experiment 2's 6h underperformance (−0.205% to about +0.09%) and almost
  half of experiment 3's.
- For the dip-buy family it removes most of the positive but sub-cost 6h diff:
  experiment 1 goes from +0.110 to about +0.04, experiment 8 from +0.107 to about
  +0.03. That is the mechanism the experiment-10 write-up suspected.
These are estimates from the M × H / (2W) approximation, not re-measurements.

*Erratum, 2026-11-10 (amendment 11a(i); the text above stands as written).* The table
understates every correction. M's reference, the mean trailing move over the event's
±W pool, overlaps the event's own run-in, which shrinks M by the factor
(1 − m/(2W)), with m = min(D, W). That is a factor of 1/6 for experiment 2 (m = 24h,
W = 3d), 0.14 for experiments 1 and 8 (m = 20h), and 1/2 wherever D ≥ W (experiments
3, 5 and 6). The factor does not depend on the run-in's shape. Corrected:

| exp | 1h: recorded → corrected | 6h: recorded → corrected |
|---|---|---|
| 1 `legacy_dipbuy` | +0.089 → +0.076 | +0.110 → **+0.031** |
| 2 `breakout_24h` | +0.026 → +0.085 | −0.205 → **+0.149** |
| 3 `rel_strength_btc` | −0.053 → −0.006 | −0.315 → **−0.031** |
| 5 `extreme_dip_5m` | −0.124 → −0.127 | −0.372 → −0.392 |
| 6 `extreme_dip_liq` A | +0.706 → +0.638 | −0.603 → −1.012 |
| 6 `extreme_dip_liq` B | +0.211 → +0.206 | −0.081 → −0.114 |
| 8 `legacy_dipbuy_loose` | +0.023 → +0.008 | +0.107 → **+0.016** |
| 9 `ema_cross_15m` | −0.024 → −0.021 | +0.001 → +0.019 |

(%, raw diff against the legacy baseline.) With the correction, the 6h
underperformance of experiments 2 and 3 essentially disappears: about +0.15% and
−0.03%. The note under "pattern worth naming" therefore holds more strongly, not
less. The dip-buy family's sub-cost 6h edge also nearly vanishes: +0.03% and +0.02%.

No verdict changes.
- Experiment 2's corrected 6h point estimate reaches the cost line. Its iid lower
  bound would be about +0.09%, still below c2, and its half2 6h diff (−0.45%) stays
  negative after the correction, so two criteria still fail.
- When the trigger's dependence on the past reaches beyond the declared D
  (experiments 1, 2, 8 and 9, where D < W), M over D misses part of the reachable
  run-in. Their corrections may be larger still.

---

## Amendment 11 — same-time cross-sectional baseline: gate PASSED, adopted (2026-11-10)

**Registered before any code**: `docs/backtest_preregistration.md` amendment 11,
written 2026-11-09 16:56 UTC after the operator reviewed a draft and settled its
open choices. It was written after the legacy results of experiments 4, 7 and 10,
amendment 10's failed gate and 10g were known.

**Design (11b).** An event's baseline is the equal-weight mean return of every
other coin over exactly the event's own window [entry, entry + h]. A coin counts
only if, at the same decision time, it:
- is in the universe;
- has an entry under the event's rule;
- has a valid return at h;
- is not itself firing the same signal at that bar (same-bar co-firers are
  excluded).
Other rules:
- Positions are in the event's direction.
- Coins that delist inside the window are settled at their last close.
- At least 20 baseline coins are required.
- Every diff is computed in both log and simple returns.

The beta-adjusted fallback (11c) was computed in the same pass and written to a
sealed file. 11b passed, so that file was never read.

**Gate (11e): PASS.**
- Placebo: hourly log return = β_c × m(τ) + ε, as registered. It keeps the real
  market path, daily betas, per-day idiosyncratic volatility, real bar times,
  volumes and universe, and comes in both a log null and a simple null.
- Variance reduction: the exactly known shock part of each position's return is
  removed as a control variate.
- Calibration, seed 0 only. Experiment 10's price proxies per world:
  - log world: long q = +0.150, p = 0.0089; short q = −0.089, p = 0.0025.
  - simple world: long q = +0.187, p = 0.0086; short q = −0.081, p = 0.0026.
  - They match the real counts within 2 events and the real mean pre-entry moves
    within 0.02 points (long) and 0.02–0.11 points (short).
  - The first calibration run matched the counts but not the moves (−9.4% against
    −3.25%). Its bisection bracket stopped at the median. That was a bug, fixed
    before any gate seed ran.
  - The proxies are necessarily loose: the real funding events' pre-entry moves are
    mild next to the synthetic 72h spread.
- Pilot: seeds 1–5 gave a largest across-seed SD of 0.0449%, so S = 25 by the
  registered formula. Each world-seed run took about 8 s.

Mean control-variate-adjusted diff, with its 95% CI over 25 seeds:

| geometry | h | log world | simple world |
|---|---|---|---|
| exp 4 | 24h | −0.012% [−0.021, −0.004] | −0.013% [−0.022, −0.003] |
| exp 4 | 48h | −0.011% [−0.025, +0.003] | −0.014% [−0.027, −0.001] |
| exp 4 | 72h | −0.003% [−0.023, +0.016] | −0.009% [−0.027, +0.010] |
| exp 7 | 24h | +0.003% [−0.006, +0.012] | +0.001% [−0.007, +0.009] |
| exp 7 | 48h | +0.014% [+0.001, +0.027] | +0.008% [−0.002, +0.018] |
| exp 10 long (proxy) | 24h | +0.002% [−0.007, +0.011] | +0.001% [−0.007, +0.009] |
| exp 10 long (proxy) | 48h | +0.007% [−0.005, +0.018] | +0.003% [−0.008, +0.013] |
| exp 10 long (proxy) | 72h | −0.004% [−0.013, +0.006] | −0.008% [−0.017, +0.001] |
| exp 10 short (proxy) | 24h | −0.008% [−0.020, +0.004] | −0.006% [−0.018, +0.006] |
| exp 10 short (proxy) | 48h | −0.015% [−0.032, +0.001] | −0.010% [−0.026, +0.007] |
| exp 10 short (proxy) | 72h | −0.010% [−0.029, +0.009] | −0.003% [−0.022, +0.017] |

Every CI lies inside ±0.05%. The largest |mean| is 0.015%, a tenth of c2. Four
CIs exclude zero (experiment 4 at 24h in both worlds and at 48h in the simple
world; experiment 7 at 48h in the log world). These are small factor exposures
the design leaves, all inside the band.

Sanity run (β = 1, seeds 1–5): every |mean| ≤ 0.0012% and every CI inside
±0.006%.

Synthetic vs real events (means over seeds; log world / simple world):

| geometry | events, synthetic | events, real | trailing-72h move into entry, synthetic | real |
|---|---|---|---|---|
| exp 4 | 1,767 / 1,673 | 1,969 | +4.03% / +3.97% | +5.20% |
| exp 7 | 2,265 / 2,216 | 2,843 | +3.46% / +3.38% | +4.57% |
| exp 10 long | 3,070 / 3,075 | 3,139 | −3.08% / −3.03% | −3.24% |
| exp 10 short | 994 / 988 | 970 | +2.19% / +2.25% | +2.62% |

The inversions (11g) need no separate gate rows for their price part. Under a
same-direction baseline, a short's price diff is exactly minus the long's in both
spaces, so the experiment 4 and 7 rows cover it. Their funding part is untested,
as for experiment 10.

**Decision: 11b ADOPTED.**
- The engine runs `--baseline-mode xs`.
- It refuses `xs-beta`, which was not adopted.
- The two inversion modules refuse every other baseline.
- Legacy stays the default.

Reproduce, in order: `python -m backtest.amend11_placebo skeleton`, `calibrate`,
`run --seeds 1-25`, `run --seeds 1-5 --beta1`, `pilot`, `gate`.

**Lock.** The following are committed before any real signal is scored under 11b:
- this write-up;
- the placebo (`backtest/amend11_placebo.py`);
- the adopted design (`backtest/xs_baseline.py` and the engine hook);
- the scorer (`backtest/amend11_score.py`);
- the two inversion modules and the tests.
The measurement follows in the next section.

---

## Amendment 11 — measurement under the adopted baseline (2026-11-10)

**Run after the lock commit (d11356b).**
- `python -m backtest.amend11_runs` made 25 engine runs, one process at a time:
  6–24 s and 263–448 MB peak each, none killed.
- `python -m backtest.amend11_score` then wrote `backtest/output/amend11_report.txt`.

**Checks.**
- Experiment 4's legacy re-runs with dumps reproduce its recorded runs exactly.
- For all four re-measured experiments, the xs runs select exactly the same events
  as the legacy runs.
- G1 under xs is about 1e-20, i.e. identically zero, as expected.
- The four named nulls under xs straddle zero at every horizon in both spaces. The
  largest |mean| is 0.14%.

**Re-measured experiments (11f).** Diffs are against the same-time cross-section,
with the hour-clustered CI at each experiment's registered alpha. Old = the legacy
reading in log space.

| experiment | h | old (legacy) | xs log [CI] | xs simple [CI] | halves, log | rule met? |
|---|---|---|---|---|---|---|
| 4 `trend_pullback_4h` | 48h | −1.79% | +0.08% [−0.28, +0.44] | +0.12% [−0.23, +0.50] | +0.00 / +0.13 | no |
| 4 | 72h | −2.33% | +0.16% [−0.25, +0.62] | +0.23% [−0.21, +0.73] | +0.09 / +0.19 | no |
| 7 `breakout_retest_4h` | 24h | −0.27% | +0.10% [−0.12, +0.33] | +0.15% [−0.08, +0.39] | +0.14 / +0.07 | no |
| 7 | 48h | −0.58% | +0.12% [−0.15, +0.39] | +0.14% [−0.13, +0.44] | +0.12 / +0.13 | no |
| 10 `funding_carry_long` | 24h | +0.33% | −0.09% [−0.39, +0.23] | −0.04% [−0.43, +0.33] | +0.14 / −0.26 | no |
| 10 long | 48h | +0.98% | +0.06% [−0.30, +0.44] | +0.28% [−0.22, +1.02] | +0.40 / −0.26 | no |
| 10 long | 72h | **+1.36%** | **−0.06%** [−0.48, +0.37] | **+0.08%** [−0.41, +0.63] | −0.02 / −0.11 | no |
| 10 `funding_carry_short` | 24h | +0.92% | +0.08% [−0.55, +0.69] | −0.18% [−0.99, +0.53] | −0.01 / +0.44 | no |
| 10 short | 48h | +1.69% | +0.56% [−0.26, +1.38] | +0.02% [−1.03, +1.01] | +0.58 / +0.53 | no |
| 10 short | 72h | +2.01% | +0.64% [−0.39, +1.59] | +0.03% [−1.13, +1.00] | +0.65 / +0.56 | no |

(Experiment 4's CI is at 95%, experiment 7's at 95%, experiment 10's at 97.5%. The h-block
intervals are similar or wider, and the rule fails under them as well: see the report.)

**New hypotheses (11g).**

| hypothesis | h | xs log [CI95] | xs simple [CI95] | halves, log | rule met? |
|---|---|---|---|---|---|
| `trend_pullback_4h_short` (slot 11) | 48h | −0.15% [−0.51, +0.20] | −0.20% [−0.57, +0.15] | −0.08 / −0.20 | no |
| `trend_pullback_4h_short` | 72h | −0.25% [−0.71, +0.16] | −0.31% [−0.81, +0.12] | −0.18 / −0.27 | no |
| `breakout_retest_4h_short` (slot 12) | 24h | −0.17% [−0.39, +0.05] | −0.21% [−0.45, +0.02] | −0.21 / −0.14 | no |
| `breakout_retest_4h_short` | 48h | −0.20% [−0.48, +0.05] | −0.23% [−0.52, +0.03] | −0.20 / −0.22 | no |

(Total return including funding; the price-only readings are in the report.)

**Other readings, from the report:**
- **Unhedged** (simple event return minus c2, at the longest decision horizon):
  - longs: experiment 4 −2.49%, experiment 7 −1.12%, experiment 10 −0.09%;
  - shorts: experiment 10 +1.69%, experiment 4 short +1.99%, experiment 7 short +0.64%.
  The shorts' absolute gains are the train window's drawdown. Against same-direction
  shorts in the same hour they earn nothing.
- **Hedged** (simple diff minus 2 × c2): negative in every cell, from −0.02% to −0.61%.
- **Log minus simple.** Experiment 10 short: +0.25%, +0.54% and +0.61% at 24/48/72h.
  That is the predicted flattering of high-volatility shorts by log returns: in
  simple returns the short's diff is about zero. Experiment 10 long: −0.05% to
  −0.23%. Experiments 4 and 7 and both inversions: within ±0.07%.
- **CARRY-CONFIRMED (amendment 9b, hour-clustered CI97.5).**
  - Experiment 10 long meets it at 24h, 48h and 72h. Against the cross-section its
    funding diff is +0.31%, +0.49% and +0.65%, with lower bounds of +0.27%, +0.44%
    and +0.57%, and it is positive in both halves. Its price diff is −0.39%, −0.44%
    and −0.71%, which cancels it.
  - The h-block interval was not computed for this tier. CARRY-CONFIRMED confers no
    eligibility; at most it motivates a separately registered hedged-carry
    hypothesis.
  - Experiment 10 short does not meet it: its price diff is positive.
- **Dilution.** 12–34% of baseline weight comes from coins that fired the same
  signal in the h before the event, largest at 72h. A real effect would be
  attenuated by up to about a third. With diffs this close to zero that changes no
  reading, but experiment 10 long's funding advantage is probably understated.
- **Delisting settlements:** 0–5 event positions and 11–167 baseline positions per
  cell.
- **Events without a baseline** (fewer than 20 coins): 0–19 per cell, none on
  2025-10-10. They carried about 0% of the legacy diff.
- **Liquidity-matched readings** agree in sign and size with the primary readings.
  No reading meets its rule, so no flag arises.
- **10g cross-check** (descriptive). At the longest horizon, the corrected formula
  against new − old:

  | experiment | corrected formula | new − old |
  |---|---|---|
  | 4 | +2.13% | +2.50% |
  | 7 | +0.71% | +0.70% |
  | 10 long | −0.44% | −1.42% |
  | 10 short | −0.65% | −1.38% |

  The two are close where D ≥ W (experiments 4 and 7). For experiment 10 (D = 72h,
  below W) the formula catches about a third. That fits funding extremes following
  selloffs longer than the declared D, plus drift and beta differences between the
  two baselines.

**Status (11h).**
- None of the six readings meets its rule, in either return space or under either
  interval. Nothing gains screen status, and nothing is eligible from this
  amendment.
- Budget: slots 11 and 12 are spent, and neither hypothesis meets its rule. The
  program's count of scored variants is 12.
- The recorded verdicts stand as written: experiment 4 FAIL, experiment 7 FAIL,
  experiment 10 long PASS at 72h, experiment 10 short FAIL.

**What it means.**
- **Experiment 10 long.** Its registered PASS (+1.36% at 72h) was a reading of the
  legacy baseline, and the corrected instrument does not reproduce it: −0.06% in log
  returns and +0.08% in simple returns at 72h, with CIs wide around zero. The
  recorded verdict is not rewritten. But a nomination would now rest on a
  measurement the corrected baseline does not support. The earlier recommendation
  against nominating it is now backed by a direct measurement rather than a
  post-hoc split.
- **Experiments 4 and 7.** Their large legacy underperformance (−2.33% at 72h,
  −0.58% at 48h) was the baseline. Under xs they read +0.16% and +0.12%. Their
  inversions therefore have nothing to invert, and both fail.
- **The program-level pattern.** For the long-horizon triggers measured, "every
  long trigger underperforms, more so at longer horizons" was an artefact of the
  legacy baseline (see the dated addendum under "pattern worth naming"). Together
  with the 10g erratum, the same holds approximately for the short-horizon up-move
  signals.
- **The carry.** Experiment 10 long's carry is real against the cross-section
  (+0.65% at 72h, its CI clear of c2), and its price leg cancels it. A hedged carry
  would be a new hypothesis with its own registration and budget slot.
- **Holdout.** Nothing is nominated, and the holdout stays sealed.

## Amendment 12 — engine gates (12k): all four PASSED (2026-11-11)

Run on the committed engine (`backtest/a12_engine.py` at 52f914b, unchanged), before any
real-data run. No statistic of a real configuration was computed or read.

**Window.** E = [2020-09-01, 2026-04-01). The end is exclusive: the last 1h bar read is
2026-03-31 23:00 UTC (the last day is 2026-03-31), the last funding record is on
2026-03-31, and the loaders assert that no row is at or after 2026-04-01. 2,038 days.

| gate | what was run | result |
|---|---|---|
| 1 causality | 20 random cut times inside E (seed 42), all 122 configurations: states and warm masks, sizing sigma, membership recomputed from truncated daily volume, C5 selections | PASS, 0 mismatches at every cut |
| 2 alignment | unit tests, `backtest/tests/test_a12_engine.py` | PASS |
| 3 accounting | unit tests, same file (identities to 1e-12) | PASS |
| 4 null world | 10 seeds, zero costs and funding, real membership, all 122 configurations | PASS: largest \|mean Sharpe\| 0.274 against the ±0.55 tolerance |

Gates 2 and 3 with the scorer tests: 17 of 17 tests pass.

**Gate 4 detail.** Mean over configurations of the per-configuration mean Sharpe: +0.006.
SD across configurations of that mean: 0.104. Median SD of a configuration's Sharpe across
seeds: 0.389, so the SE of a 10-seed mean is about 0.12; the spread is what a zero-edge
world gives. Six of 122 configurations have |mean| above 0.2; none exceeds 0.274.

**Runtime.** Gate 1: 1,326 s (cuts 18–106 s each). Gate 4: 1,306 s (about 130 s per seed).
Peak memory 2.1 GB. Files: `backtest/output/a12/gate_causality.json`, `gate_null.json`
(not tracked).

**Next, in 12h's order.** The real-data run writes its outputs without printing any
statistic; the scorer then writes the required Sharpe (c) and the power block before any
configuration's mean is read.

## Amendment 12 — TA-system search on the point-in-time Binance top-10 universe: NEGATIVE (2026-11-11)

**Result.** No configuration meets condition 1, so none meets all seven. Under 12i the result is
negative and the amendment stops. Nothing is nominated and the holdout stays sealed.

**Window.** E = [2020-09-01, 2026-04-01), end exclusive: the last bar read is 2026-03-31 23:00 UTC.
2,038 days. Halves split at 2023-06-17.

**Order of work (12h, 12k).** Gates passed and were committed first (28584c2). The engine run wrote
210 runs (122 configurations, 87 veto-only neighbours, buy-and-hold) without printing a statistic.
The scorer then wrote the block below before any configuration's mean was read. Placebo and report
followed. The run, power, placebo and report steps were executed in the operator's terminal; an
earlier in-session run was stopped by the host for low memory at 102 of 209 and was re-run from the
start, not resumed.

**Bar and power, reproduced unchanged from `power_block.txt`:**

```
AMENDMENT 12 — BAR AND POWER (12h), written before any configuration's mean, Sharpe or P&L is printed
E: 2038 days; N = 122 configurations; stationary bootstrap B = 5000, mean block 10 days, seed 42

Max-of-N test (SPA_c recentring): required annualised net Sharpe c = 1.160   (14 configurations significantly negative, kept at their mean)
   power at true net Sharpe 1.0: 35.2%   at 1.5: 79.0%
DSR > 0.95 (reference): required annualised net Sharpe 1.443 (SR0 = 0.751, median skew 0.35, kurtosis 10.96)
   power at true net Sharpe 1.0: 14.6%   at 1.5: 55.4%
N_eff implied by c (independent configurations with the same 95th-percentile maximum): 29.1
```

**Condition 1 (family-wise max-of-N test).**
- Required annualised net Sharpe: c = 1.160.
- Best configuration: `c1_5_20_200|4h|LO`, Sharpe +0.714. It does not exceed c. No configuration passes.
- Reference only: reality check 1.171; mean block 5 days 1.151, 20 days 1.142. The best is below every one of them.
- Reference only: the highest DSR is 0.46 (SR0 = 0.751); the DSR > 0.95 bar is 1.443.
- Participation ratio of the correlation matrix: 4.7. N_eff implied by c: 29.1.

**Conditions, count of the 122 configurations meeting each.**

| condition | met |
|---|---|
| 1 Sharpe > c | 0 |
| 2 Sharpe > 0 in each half | 62 |
| 3 every neighbour net-positive | 72 |
| 4 net-positive on >= 8 of 13 long-standing members | 64 |
| 5 Sharpe > 0 at stress costs | 69 |
| 6 Sharpe > own placebo 95th percentile | 32 |
| 7 LO only: Sharpe > buy-and-hold | 37 of 62 LO |

Five configurations meet conditions 2–7 and fail only condition 1: `ema_9_21|4h|LO`, `ema_5_20|4h|LO`, `rsi_25_75|1d|LO`, `ema_20_50|1h|LO`, `c5_6|1h|LO`.
Their Sharpes are 0.51–0.62, about half the bar. This is reported for information; it gives no status.

**Buy-and-hold.** Sharpe +0.238, net +1.007, max drawdown 1.920. Capital is constant
at 1 and not compounded (12f), so net and drawdown are in units of that capital and a drawdown can exceed 1.

**Condition 4 members (>= 12 member-months in E).** BCHUSDT, BTCUSDT, ETHUSDT, LINKUSDT, LTCUSDT, XRPUSDT, BNBUSDT, ADAUSDT, DOGEUSDT, SOLUSDT, AVAXUSDT, 1000PEPEUSDT, SUIUSDT.

**Pattern (descriptive, not selected on).**

| direction | timeframe | configurations | median Sharpe | best | Sharpe > 0 |
|---|---|---|---|---|---|
| long-only | 1h | 20 | -0.23 | +0.64 | 5 |
| long-only | 4h | 22 | +0.42 | +0.71 | 19 |
| long-only | 1d | 20 | +0.43 | +0.67 | 20 |
| long/short | 1h | 20 | -0.74 | +0.59 | 3 |
| long/short | 4h | 20 | +0.20 | +0.59 | 13 |
| long/short | 1d | 20 | +0.19 | +0.43 | 15 |

- 1h configurations mostly lose: turnover of hundreds to over a thousand times capital per year, and costs take the result.
- 4h and 1d long-only configurations are mostly positive, at Sharpe 0.4–0.7, and 37 of 62 LO configurations beat buy-and-hold (0.24). None is distinguishable from the best of 122 zero-edge configurations.
- The test's power at a true Sharpe of 1.0 is 35%. The result does not rule out a modest edge; it shows none was demonstrated.

**Full table**, sorted by Sharpe. Columns 1–7 are the conditions (Y met). LS configurations show Y at 7 because it does not apply to them.
Sharpe, H1, H2 and stress are annualised net Sharpes; DSR is reference only; plc p95 is the 95th percentile of the configuration's 1,000 placebo Sharpes; net E and maxDD are in units of capital; gross is average gross exposure; turn/yr is turnover per year.

| config | Sharpe | H1 | H2 | stress | DSR | plc p95 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | net E | maxDD | trips | win | PF | gross | turn/yr |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `c1_5_20_200/4h/LO` | +0.71 | +0.89 | +0.50 | +0.51 | 0.46 | +0.71 | . | Y | Y | Y | Y | . | Y | +1.255 | 0.541 | 2103 | 0.27 | 1.25 | 0.31 | 79.4 |
| `bbbreak_20_2/1d/LO` | +0.67 | +0.64 | +0.72 | +0.63 | 0.42 | +0.96 | . | Y | Y | Y | Y | . | Y | +1.134 | 0.597 | 398 | 0.37 | 1.48 | 0.26 | 15.1 |
| `ema_50_200/1h/LO` | +0.64 | +0.74 | +0.52 | +0.54 | 0.39 | +0.78 | . | Y | Y | Y | Y | . | Y | +1.507 | 0.702 | 1453 | 0.29 | 1.30 | 0.47 | 53.5 |
| `ema_9_21/4h/LO` | +0.62 | +0.77 | +0.46 | +0.44 | 0.38 | +0.56 | . | Y | Y | Y | Y | Y | Y | +1.507 | 0.677 | 2714 | 0.27 | 1.21 | 0.48 | 98.6 |
| `c4_20_25_30_70/1d/LO` | +0.60 | +0.64 | +0.58 | +0.58 | 0.36 | +0.72 | . | Y | Y | Y | Y | . | Y | +1.049 | 0.603 | 265 | 0.45 | 1.59 | 0.28 | 9.7 |
| `ema_9_21/4h/LS` | +0.59 | +0.84 | +0.26 | +0.33 | 0.35 | +1.11 | . | Y | Y | Y | Y | . | Y | +2.021 | 0.504 | 5447 | 0.29 | 1.14 | 0.99 | 199.6 |
| `ema_20_50/4h/LO` | +0.59 | +0.64 | +0.53 | +0.51 | 0.35 | +0.82 | . | Y | Y | Y | Y | . | Y | +1.394 | 0.767 | 1195 | 0.28 | 1.29 | 0.46 | 44.1 |
| `ema_50_200/1h/LS` | +0.59 | +0.79 | +0.32 | +0.45 | 0.35 | +1.56 | . | Y | Y | Y | Y | . | Y | +2.026 | 0.477 | 2927 | 0.32 | 1.21 | 0.99 | 109.5 |
| `ema_12_26/4h/LO` | +0.58 | +0.74 | +0.39 | +0.44 | 0.34 | +0.62 | . | Y | Y | Y | Y | . | Y | +1.398 | 0.692 | 2137 | 0.27 | 1.21 | 0.48 | 77.7 |
| `donchian_20/4h/LO` | +0.58 | +0.56 | +0.59 | +0.45 | 0.34 | +0.63 | . | Y | Y | Y | Y | . | Y | +1.195 | 0.645 | 1658 | 0.34 | 1.21 | 0.37 | 60.8 |
| `ema_5_20/4h/LO` | +0.57 | +0.74 | +0.37 | +0.33 | 0.33 | +0.51 | . | Y | Y | Y | Y | Y | Y | +1.385 | 0.763 | 3636 | 0.26 | 1.17 | 0.49 | 131.6 |
| `rsi_25_75/1d/LO` | +0.54 | +0.57 | +0.51 | +0.53 | 0.31 | +0.51 | . | Y | Y | Y | Y | Y | Y | +0.427 | 0.165 | 48 | 0.75 | 3.44 | 0.06 | 2.3 |
| `ema_20_50/1h/LO` | +0.54 | +0.71 | +0.35 | +0.23 | 0.31 | +0.36 | . | Y | Y | Y | Y | Y | Y | +1.335 | 0.878 | 4697 | 0.27 | 1.14 | 0.49 | 171.0 |
| `ema_20_50/4h/LS` | +0.52 | +0.66 | +0.33 | +0.40 | 0.29 | +1.62 | . | Y | Y | Y | Y | . | Y | +1.798 | 0.517 | 2408 | 0.31 | 1.19 | 0.99 | 90.6 |
| `c5_6/4h/LO` | +0.51 | +0.58 | +0.44 | +0.37 | 0.29 | +0.64 | . | Y | Y | Y | Y | . | Y | +1.188 | 0.788 | 2109 | 0.27 | 1.19 | 0.47 | 76.1 |
| `ema_12_26/4h/LS` | +0.51 | +0.79 | +0.14 | +0.31 | 0.29 | +1.29 | . | Y | Y | Y | Y | . | Y | +1.783 | 0.527 | 4279 | 0.30 | 1.14 | 0.99 | 157.4 |
| `c5_6/1h/LO` | +0.51 | +0.79 | +0.18 | +0.26 | 0.28 | +0.45 | . | Y | Y | Y | Y | Y | Y | +1.181 | 0.753 | 3612 | 0.27 | 1.15 | 0.48 | 130.1 |
| `ema_5_20/4h/LS` | +0.51 | +0.79 | +0.14 | +0.16 | 0.28 | +0.85 | . | Y | Y | Y | Y | . | Y | +1.731 | 0.565 | 7294 | 0.29 | 1.10 | 1.00 | 265.3 |
| `ema_20_50/1h/LS` | +0.49 | +0.79 | +0.11 | +0.04 | 0.27 | +0.65 | . | Y | . | Y | Y | . | Y | +1.670 | 0.735 | 9417 | 0.29 | 1.09 | 1.00 | 343.8 |
| `tsmom_60/4h/LO` | +0.49 | +0.51 | +0.47 | +0.25 | 0.27 | +0.64 | . | Y | Y | Y | Y | . | Y | +1.184 | 0.859 | 3501 | 0.31 | 1.17 | 0.48 | 128.6 |
| `macd_12_26_9/1d/LO` | +0.48 | +0.65 | +0.27 | +0.43 | 0.26 | +0.66 | . | Y | Y | Y | Y | . | Y | +1.153 | 0.777 | 791 | 0.33 | 1.23 | 0.49 | 30.1 |
| `donchian_55/4h/LO` | +0.48 | +0.37 | +0.64 | +0.42 | 0.26 | +0.89 | . | Y | Y | Y | Y | . | Y | +0.989 | 0.809 | 728 | 0.34 | 1.26 | 0.37 | 27.1 |
| `supertrend_10_2/1d/LO` | +0.47 | +0.55 | +0.38 | +0.44 | 0.26 | +0.77 | . | Y | Y | Y | Y | . | Y | +1.047 | 0.839 | 464 | 0.35 | 1.32 | 0.43 | 17.6 |
| `rsi_30_70/1d/LO` | +0.47 | +0.49 | +0.45 | +0.45 | 0.25 | +0.54 | . | Y | Y | Y | Y | . | Y | +0.647 | 0.490 | 124 | 0.66 | 2.02 | 0.13 | 5.4 |
| `bbbreak_20_2/4h/LO` | +0.46 | +0.32 | +0.63 | +0.26 | 0.25 | +0.69 | . | Y | Y | Y | Y | . | Y | +0.800 | 0.552 | 2204 | 0.32 | 1.14 | 0.27 | 81.3 |
| `ema_20_50/1d/LO` | +0.46 | +0.40 | +0.58 | +0.44 | 0.25 | +0.79 | . | Y | Y | Y | Y | . | Y | +1.298 | 1.323 | 277 | 0.38 | 1.63 | 0.52 | 12.4 |
| `ema_9_21/1d/LO` | +0.46 | +0.41 | +0.54 | +0.42 | 0.25 | +0.86 | . | Y | Y | Y | Y | . | Y | +1.112 | 1.158 | 503 | 0.31 | 1.39 | 0.44 | 19.3 |
| `ema_5_20/1d/LO` | +0.44 | +0.45 | +0.45 | +0.40 | 0.23 | +0.77 | . | Y | Y | Y | Y | . | Y | +1.048 | 1.056 | 643 | 0.28 | 1.29 | 0.44 | 23.7 |
| `psar_0.02_0.02_0.2/1d/LO` | +0.44 | +0.57 | +0.27 | +0.38 | 0.23 | +0.66 | . | Y | Y | Y | Y | . | Y | +0.980 | 0.965 | 811 | 0.38 | 1.19 | 0.46 | 30.3 |
| `c3_20_25/4h/LO` | +0.43 | +0.39 | +0.49 | +0.33 | 0.23 | +0.66 | . | Y | Y | Y | Y | . | Y | +0.652 | 0.616 | 964 | 0.33 | 1.18 | 0.23 | 35.5 |
| `ema_20_50/1d/LS` | +0.43 | +0.46 | +0.39 | +0.39 | 0.22 | +1.32 | . | Y | Y | Y | Y | . | Y | +1.398 | 1.431 | 542 | 0.42 | 1.35 | 0.98 | 24.2 |
| `tsmom_60/4h/LS` | +0.42 | +0.54 | +0.26 | +0.09 | 0.22 | +1.06 | . | Y | . | Y | Y | . | Y | +1.452 | 0.776 | 7020 | 0.32 | 1.11 | 0.99 | 259.7 |
| `donchian_20/1d/LO` | +0.41 | +0.52 | +0.27 | +0.38 | 0.21 | +0.79 | . | Y | Y | Y | Y | . | Y | +0.878 | 0.901 | 345 | 0.37 | 1.38 | 0.37 | 13.2 |
| `macd_12_26_9/1d/LS` | +0.41 | +0.75 | -0.05 | +0.33 | 0.21 | +1.30 | . | . | Y | Y | Y | . | Y | +1.348 | 0.752 | 1593 | 0.37 | 1.14 | 0.99 | 61.7 |
| `supertrend_10_3/4h/LO` | +0.40 | +0.41 | +0.40 | +0.31 | 0.21 | +0.65 | . | Y | Y | Y | Y | . | Y | +1.003 | 0.758 | 1404 | 0.34 | 1.16 | 0.49 | 51.3 |
| `c3_20_25/1d/LO` | +0.38 | +0.48 | +0.24 | +0.36 | 0.19 | +0.79 | . | Y | Y | . | Y | . | Y | +0.636 | 0.639 | 216 | 0.37 | 1.40 | 0.24 | 7.9 |
| `ema_50_200/4h/LO` | +0.38 | +0.36 | +0.42 | +0.35 | 0.19 | +0.75 | . | Y | Y | Y | Y | . | Y | +0.961 | 1.235 | 445 | 0.31 | 1.40 | 0.47 | 17.5 |
| `rsi_25_75/4h/LO` | +0.37 | +0.07 | +0.82 | +0.31 | 0.19 | +0.16 | . | Y | . | Y | Y | Y | Y | +0.569 | 0.525 | 529 | 0.63 | 1.41 | 0.11 | 19.9 |
| `ema_9_21/1d/LS` | +0.36 | +0.42 | +0.29 | +0.31 | 0.18 | +1.36 | . | Y | Y | Y | Y | . | Y | +1.219 | 1.225 | 1021 | 0.35 | 1.21 | 0.98 | 40.6 |
| `tsmom_60/1d/LO` | +0.35 | +0.20 | +0.59 | +0.32 | 0.18 | +0.73 | . | Y | Y | Y | Y | . | Y | +1.033 | 1.431 | 610 | 0.34 | 1.40 | 0.55 | 25.0 |
| `supertrend_10_2/4h/LO` | +0.35 | +0.18 | +0.55 | +0.19 | 0.17 | +0.51 | . | Y | Y | Y | Y | . | Y | +0.871 | 1.069 | 2444 | 0.35 | 1.11 | 0.49 | 88.5 |
| `c5_6/1h/LS` | +0.34 | +0.68 | -0.11 | +0.03 | 0.17 | +0.94 | . | . | Y | Y | Y | . | Y | +1.169 | 0.971 | 6627 | 0.29 | 1.08 | 0.99 | 239.7 |
| `donchian_20/4h/LS` | +0.34 | +0.50 | +0.13 | +0.17 | 0.17 | +2.16 | . | Y | Y | Y | Y | . | Y | +1.074 | 0.594 | 3337 | 0.36 | 1.10 | 0.73 | 122.0 |
| `donchian_55/1h/LO` | +0.34 | +0.22 | +0.47 | +0.13 | 0.16 | +0.57 | . | Y | . | Y | Y | . | Y | +0.702 | 0.939 | 2725 | 0.34 | 1.10 | 0.38 | 98.6 |
| `c4_20_25_30_70/4h/LO` | +0.34 | +0.21 | +0.48 | +0.21 | 0.16 | +0.46 | . | Y | Y | . | Y | . | Y | +0.611 | 0.822 | 1398 | 0.41 | 1.13 | 0.31 | 51.0 |
| `ema_5_20/1d/LS` | +0.33 | +0.45 | +0.19 | +0.27 | 0.16 | +1.35 | . | Y | Y | . | Y | . | Y | +1.122 | 1.158 | 1307 | 0.32 | 1.15 | 0.98 | 50.2 |
| `supertrend_10_2/1d/LS` | +0.33 | +0.56 | +0.02 | +0.28 | 0.16 | +1.15 | . | Y | Y | Y | Y | . | Y | +1.079 | 0.761 | 962 | 0.38 | 1.15 | 0.99 | 38.2 |
| `ema_12_26/1d/LO` | +0.33 | +0.28 | +0.40 | +0.30 | 0.16 | +0.74 | . | Y | Y | Y | Y | . | Y | +0.829 | 1.196 | 424 | 0.33 | 1.33 | 0.46 | 16.6 |
| `tsmom_20/1d/LO` | +0.32 | +0.31 | +0.33 | +0.24 | 0.15 | +0.77 | . | Y | Y | Y | Y | . | Y | +0.749 | 1.179 | 1086 | 0.31 | 1.17 | 0.45 | 41.3 |
| `bbbreak_20_2/4h/LS` | +0.31 | +0.46 | +0.12 | +0.05 | 0.15 | +2.43 | . | Y | Y | Y | Y | . | Y | +0.876 | 0.584 | 4492 | 0.34 | 1.08 | 0.55 | 164.4 |
| `ema_50_200/1d/LO` | +0.30 | +0.31 | +0.30 | +0.29 | 0.15 | +0.47 | . | Y | Y | Y | Y | . | Y | +0.919 | 1.118 | 145 | 0.38 | 1.52 | 0.60 | 8.4 |
| `supertrend_10_3/4h/LS` | +0.30 | +0.40 | +0.18 | +0.17 | 0.14 | +1.41 | . | Y | Y | Y | Y | . | Y | +1.032 | 0.713 | 2798 | 0.38 | 1.09 | 0.99 | 104.2 |
| `c4_20_25_30_70/1d/LS` | +0.30 | +0.89 | -0.57 | +0.26 | 0.14 | +0.71 | . | . | . | Y | Y | . | Y | +0.577 | 0.656 | 487 | 0.47 | 1.10 | 0.49 | 19.2 |
| `psar_0.02_0.02_0.2/1d/LS` | +0.30 | +0.59 | -0.10 | +0.21 | 0.14 | +1.20 | . | . | Y | Y | Y | . | Y | +0.957 | 1.225 | 1655 | 0.41 | 1.08 | 0.99 | 63.0 |
| `supertrend_10_3/1d/LO` | +0.29 | +0.46 | +0.06 | +0.27 | 0.14 | +0.59 | . | Y | Y | Y | Y | . | Y | +0.693 | 1.111 | 324 | 0.37 | 1.33 | 0.44 | 13.0 |
| `ema_50_200/4h/LS` | +0.27 | +0.36 | +0.16 | +0.23 | 0.13 | +1.25 | . | Y | Y | Y | Y | . | Y | +0.907 | 1.353 | 895 | 0.35 | 1.20 | 0.98 | 36.1 |
| `tsmom_60/1d/LS` | +0.24 | +0.10 | +0.43 | +0.17 | 0.11 | +1.33 | . | Y | Y | . | Y | . | Y | +0.781 | 1.354 | 1184 | 0.37 | 1.19 | 0.97 | 48.6 |
| `macd_12_26_9/4h/LO` | +0.23 | +0.07 | +0.42 | -0.05 | 0.11 | +0.18 | . | Y | Y | Y | . | Y | . | +0.614 | 1.270 | 4752 | 0.34 | 1.05 | 0.52 | 172.4 |
| `bbfade_20_2/1d/LO` | +0.21 | +0.06 | +0.43 | +0.18 | 0.10 | +0.06 | . | Y | Y | Y | Y | Y | . | +0.458 | 0.817 | 376 | 0.65 | 1.24 | 0.28 | 15.7 |
| `supertrend_10_2/4h/LS` | +0.21 | +0.05 | +0.43 | -0.03 | 0.10 | +1.04 | . | Y | Y | Y | . | . | Y | +0.687 | 1.068 | 4905 | 0.37 | 1.04 | 0.99 | 179.1 |
| `bbbreak_20_2/1d/LS` | +0.20 | +0.32 | +0.04 | +0.15 | 0.10 | +2.02 | . | Y | Y | . | Y | . | Y | +0.536 | 0.766 | 774 | 0.36 | 1.09 | 0.54 | 30.8 |
| `tsmom_20/4h/LO` | +0.20 | +0.42 | -0.05 | -0.20 | 0.10 | +0.28 | . | . | Y | Y | . | . | . | +0.505 | 0.972 | 6353 | 0.29 | 1.05 | 0.50 | 230.0 |
| `ema_50_200/1d/LS` | +0.20 | +0.35 | -0.02 | +0.18 | 0.10 | +0.56 | . | . | Y | Y | Y | . | Y | +0.632 | 1.084 | 258 | 0.43 | 1.20 | 0.91 | 13.7 |
| `c5_6/4h/LS` | +0.19 | +0.24 | +0.14 | +0.01 | 0.09 | +1.19 | . | Y | Y | Y | Y | . | Y | +0.667 | 0.688 | 3928 | 0.28 | 1.05 | 0.99 | 143.7 |
| `ema_12_26/1d/LS` | +0.17 | +0.24 | +0.09 | +0.13 | 0.09 | +1.19 | . | Y | Y | Y | Y | . | Y | +0.567 | 1.313 | 849 | 0.36 | 1.13 | 0.99 | 34.7 |
| `c3_20_25/1d/LS` | +0.16 | +0.39 | -0.20 | +0.13 | 0.08 | +1.38 | . | . | Y | . | Y | . | Y | +0.352 | 0.721 | 392 | 0.38 | 1.11 | 0.41 | 15.3 |
| `tsmom_20/1d/LS` | +0.15 | +0.27 | -0.02 | +0.03 | 0.08 | +1.21 | . | . | Y | . | Y | . | Y | +0.480 | 1.219 | 2187 | 0.34 | 1.05 | 0.99 | 84.9 |
| `donchian_55/4h/LS` | +0.13 | +0.19 | +0.05 | +0.05 | 0.07 | +2.50 | . | Y | Y | Y | Y | . | Y | +0.396 | 0.755 | 1495 | 0.37 | 1.05 | 0.72 | 56.2 |
| `donchian_55/1d/LO` | +0.11 | -0.05 | +0.37 | +0.10 | 0.07 | +0.56 | . | . | Y | Y | Y | . | . | +0.277 | 1.541 | 205 | 0.39 | 1.20 | 0.43 | 9.0 |
| `supertrend_10_3/1d/LS` | +0.11 | +0.48 | -0.43 | +0.07 | 0.07 | +0.76 | . | . | Y | . | Y | . | Y | +0.363 | 1.518 | 639 | 0.40 | 1.11 | 0.99 | 27.0 |
| `psar_0.02_0.02_0.2/4h/LO` | +0.11 | -0.27 | +0.56 | -0.20 | 0.06 | +0.28 | . | . | . | . | . | . | . | +0.269 | 1.464 | 4863 | 0.36 | 1.02 | 0.50 | 176.0 |
| `macd_12_26_9/4h/LS` | +0.07 | -0.06 | +0.26 | -0.37 | 0.05 | +0.09 | . | . | Y | . | . | . | Y | +0.254 | 1.289 | 9510 | 0.35 | 1.01 | 1.00 | 346.0 |
| `c5_6/1d/LO` | +0.07 | +0.06 | +0.10 | +0.04 | 0.05 | +0.65 | . | Y | Y | Y | Y | . | . | +0.200 | 1.507 | 434 | 0.31 | 1.04 | 0.50 | 17.7 |
| `donchian_20/1d/LS` | +0.07 | +0.31 | -0.28 | +0.02 | 0.05 | +1.63 | . | . | . | . | Y | . | Y | +0.194 | 1.277 | 686 | 0.36 | 1.05 | 0.71 | 27.3 |
| `ema_12_26/1h/LO` | +0.05 | +0.03 | +0.08 | -0.49 | 0.05 | +0.03 | . | Y | . | . | . | Y | . | +0.125 | 1.386 | 8703 | 0.26 | 1.01 | 0.50 | 313.7 |
| `tsmom_20/4h/LS` | -0.00 | +0.38 | -0.52 | -0.58 | 0.04 | +0.24 | . | . | Y | . | . | . | Y | -0.015 | 1.436 | 12708 | 0.31 | 1.00 | 1.00 | 461.7 |
| `supertrend_10_3/1h/LO` | -0.01 | -0.08 | +0.08 | -0.34 | 0.04 | +0.26 | . | . | . | . | . | . | . | -0.013 | 1.343 | 5339 | 0.33 | 1.00 | 0.49 | 192.9 |
| `rsi_30_70/4h/LO` | -0.02 | -0.16 | +0.20 | -0.10 | 0.03 | -0.06 | . | . | Y | . | . | Y | . | -0.039 | 0.743 | 947 | 0.60 | 1.00 | 0.18 | 35.3 |
| `donchian_55/1d/LS` | -0.04 | -0.09 | +0.04 | -0.06 | 0.03 | +1.01 | . | . | Y | . | . | . | Y | -0.106 | 1.625 | 337 | 0.38 | 1.03 | 0.67 | 15.1 |
| `donchian_55/1h/LS` | -0.05 | -0.13 | +0.06 | -0.33 | 0.03 | +2.19 | . | . | . | . | . | . | Y | -0.145 | 1.188 | 5550 | 0.35 | 0.99 | 0.72 | 199.9 |
| `c3_20_25/4h/LS` | -0.05 | +0.06 | -0.21 | -0.18 | 0.03 | +2.02 | . | . | . | . | . | . | Y | -0.119 | 0.810 | 1929 | 0.34 | 0.98 | 0.43 | 71.1 |
| `c5_6/1d/LS` | -0.11 | +0.10 | -0.41 | -0.15 | 0.02 | +1.17 | . | . | Y | . | . | . | Y | -0.361 | 2.341 | 807 | 0.33 | 0.93 | 0.97 | 33.4 |
| `c2_40_55_200/4h/LO` | -0.13 | -0.16 | -0.09 | -0.22 | 0.02 | +0.23 | . | . | . | Y | . | . | . | -0.249 | 0.691 | 1001 | 0.62 | 0.92 | 0.24 | 38.7 |
| `ema_9_21/1h/LO` | -0.13 | -0.20 | -0.04 | -0.81 | 0.02 | -0.18 | . | . | . | . | . | Y | . | -0.340 | 1.537 | 11190 | 0.25 | 0.98 | 0.50 | 403.4 |
| `psar_0.02_0.02_0.2/4h/LS` | -0.13 | -0.59 | +0.46 | -0.62 | 0.02 | +0.31 | . | . | . | . | . | . | Y | -0.432 | 1.793 | 9772 | 0.38 | 0.98 | 1.00 | 353.9 |
| `rsi_30_70/1d/LS` | -0.14 | -0.01 | -0.33 | -0.17 | 0.02 | -0.76 | . | . | . | . | . | Y | Y | -0.292 | 0.640 | 348 | 0.62 | 0.89 | 0.32 | 13.2 |
| `bbbreak_20_2/1h/LO` | -0.15 | -0.20 | -0.10 | -0.95 | 0.02 | -0.31 | . | . | . | . | . | Y | . | -0.275 | 1.067 | 8992 | 0.32 | 0.98 | 0.27 | 326.5 |
| `ema_12_26/1h/LS` | -0.21 | -0.13 | -0.32 | -1.00 | 0.01 | -0.41 | . | . | . | . | . | Y | Y | -0.737 | 1.441 | 17422 | 0.28 | 0.97 | 1.00 | 628.9 |
| `donchian_20/1h/LO` | -0.22 | -0.25 | -0.19 | -0.72 | 0.01 | +0.13 | . | . | Y | . | . | . | . | -0.470 | 1.535 | 6782 | 0.32 | 0.96 | 0.38 | 246.1 |
| `tsmom_60/1h/LO` | -0.22 | -0.10 | -0.36 | -1.15 | 0.01 | -0.34 | . | . | . | . | . | Y | . | -0.554 | 1.723 | 14667 | 0.26 | 0.96 | 0.50 | 533.5 |
| `rsi_30_70/1h/LO` | -0.25 | -0.06 | -0.53 | -0.56 | 0.01 | -0.22 | . | . | . | . | . | . | . | -0.434 | 0.946 | 3481 | 0.64 | 0.93 | 0.16 | 124.8 |
| `rsi_25_75/1h/LO` | -0.25 | +0.03 | -0.66 | -0.47 | 0.01 | -0.13 | . | . | . | . | . | . | . | -0.341 | 0.838 | 1845 | 0.60 | 0.91 | 0.10 | 66.4 |
| `rsi_25_75/1d/LS` | -0.26 | +0.02 | -0.63 | -0.29 | 0.01 | -0.41 | . | . | . | . | . | Y | Y | -0.387 | 0.677 | 204 | 0.60 | 0.77 | 0.19 | 7.6 |
| `rsi_25_75/4h/LS` | -0.28 | -0.30 | -0.26 | -0.38 | 0.01 | -1.15 | . | . | . | . | . | Y | Y | -0.524 | 0.911 | 1059 | 0.62 | 0.88 | 0.22 | 39.9 |
| `supertrend_10_3/1h/LS` | -0.30 | -0.29 | -0.31 | -0.79 | 0.01 | +0.32 | . | . | . | . | . | . | Y | -1.013 | 1.848 | 10697 | 0.35 | 0.96 | 1.00 | 387.8 |
| `supertrend_10_2/1h/LO` | -0.30 | -0.36 | -0.23 | -0.88 | 0.01 | -0.08 | . | . | . | . | . | . | . | -0.780 | 1.569 | 9657 | 0.33 | 0.95 | 0.49 | 347.2 |
| `bbfade_20_2/1d/LS` | -0.30 | -0.40 | -0.17 | -0.35 | 0.01 | -1.32 | . | . | . | . | . | Y | Y | -0.808 | 1.214 | 774 | 0.63 | 0.87 | 0.54 | 30.8 |
| `bbfade_20_2/4h/LO` | -0.35 | -0.59 | -0.00 | -0.51 | 0.00 | -0.01 | . | . | . | . | . | . | . | -0.812 | 1.365 | 2288 | 0.62 | 0.86 | 0.28 | 83.1 |
| `ema_5_20/1h/LO` | -0.40 | -0.41 | -0.38 | -1.32 | 0.00 | -0.46 | . | . | . | . | . | Y | . | -1.035 | 2.124 | 15340 | 0.24 | 0.94 | 0.51 | 553.1 |
| `c3_20_25/1h/LO` | -0.42 | -0.65 | -0.16 | -0.82 | 0.00 | +0.33 | . | . | . | . | . | . | . | -0.638 | 1.297 | 3895 | 0.31 | 0.92 | 0.22 | 141.9 |
| `macd_12_26_9/1h/LO` | -0.42 | -0.05 | -0.90 | -1.49 | 0.00 | -0.83 | . | . | . | . | . | Y | . | -1.175 | 2.172 | 19027 | 0.32 | 0.95 | 0.51 | 684.2 |
| `bbbreak_20_2/1h/LS` | -0.44 | -0.09 | -0.92 | -1.51 | 0.00 | +0.63 | . | . | . | . | . | . | Y | -1.201 | 1.926 | 18411 | 0.33 | 0.95 | 0.56 | 667.0 |
| `ema_9_21/1h/LS` | -0.47 | -0.45 | -0.52 | -1.47 | 0.00 | -0.89 | . | . | . | . | . | Y | Y | -1.647 | 2.138 | 22399 | 0.27 | 0.95 | 1.00 | 808.4 |
| `c4_20_25_30_70/1h/LO` | -0.50 | -0.65 | -0.33 | -0.98 | 0.00 | +0.05 | . | . | . | . | . | . | . | -0.899 | 1.596 | 5361 | 0.40 | 0.91 | 0.30 | 192.9 |
| `c4_20_25_30_70/4h/LS` | -0.51 | -0.13 | -1.15 | -0.73 | 0.00 | +0.59 | . | . | . | . | . | . | Y | -0.943 | 1.372 | 2452 | 0.43 | 0.90 | 0.52 | 90.5 |
| `tsmom_20/1h/LO` | -0.57 | -0.41 | -0.77 | -2.08 | 0.00 | -1.20 | . | . | . | . | . | Y | . | -1.520 | 2.382 | 25622 | 0.26 | 0.93 | 0.51 | 926.5 |
| `rsi_30_70/4h/LS` | -0.61 | -0.52 | -0.75 | -0.74 | 0.00 | -2.05 | . | . | . | . | . | Y | Y | -1.457 | 1.767 | 1865 | 0.62 | 0.80 | 0.36 | 69.1 |
| `tsmom_60/1h/LS` | -0.61 | -0.33 | -0.98 | -1.92 | 0.00 | -1.31 | . | . | . | . | . | Y | Y | -2.145 | 2.738 | 29349 | 0.27 | 0.93 | 1.00 | 1068.6 |
| `donchian_20/1h/LS` | -0.73 | -0.81 | -0.64 | -1.44 | 0.00 | +0.92 | . | . | . | . | . | . | Y | -2.222 | 2.631 | 13687 | 0.34 | 0.91 | 0.73 | 493.4 |
| `supertrend_10_2/1h/LS` | -0.75 | -0.70 | -0.83 | -1.65 | 0.00 | -0.65 | . | . | . | . | . | . | Y | -2.474 | 2.880 | 19336 | 0.35 | 0.92 | 1.00 | 696.0 |
| `psar_0.02_0.02_0.2/1h/LO` | -0.81 | -0.66 | -1.01 | -1.93 | 0.00 | -0.80 | . | . | . | . | . | . | . | -2.188 | 2.755 | 19511 | 0.36 | 0.91 | 0.51 | 699.5 |
| `bbfade_20_2/4h/LS` | -0.83 | -0.91 | -0.75 | -1.09 | 0.00 | -2.29 | . | . | . | . | . | Y | Y | -2.326 | 2.598 | 4492 | 0.64 | 0.82 | 0.55 | 164.4 |
| `ema_5_20/1h/LS` | -0.89 | -0.78 | -1.05 | -2.25 | 0.00 | -1.63 | . | . | . | . | . | Y | Y | -3.063 | 3.444 | 30699 | 0.26 | 0.92 | 1.00 | 1107.7 |
| `rsi_25_75/1h/LS` | -0.89 | -0.45 | -1.44 | -1.24 | 0.00 | -1.93 | . | . | . | . | . | Y | Y | -1.466 | 1.608 | 3677 | 0.61 | 0.81 | 0.20 | 133.7 |
| `macd_12_26_9/1h/LS` | -0.97 | -0.26 | -1.93 | -2.68 | 0.00 | -2.64 | . | . | . | . | . | Y | Y | -3.309 | 3.728 | 38057 | 0.34 | 0.93 | 1.00 | 1368.6 |
| `bbfade_20_2/1h/LO` | -0.97 | -1.25 | -0.62 | -1.68 | 0.00 | -0.64 | . | . | . | . | . | . | . | -2.073 | 2.309 | 9419 | 0.61 | 0.83 | 0.28 | 340.6 |
| `c3_20_25/1h/LS` | -1.01 | -1.48 | -0.41 | -1.54 | 0.00 | +1.10 | . | . | . | . | . | . | Y | -2.283 | 2.760 | 7717 | 0.33 | 0.85 | 0.42 | 279.6 |
| `rsi_30_70/1h/LS` | -1.06 | -0.84 | -1.38 | -1.57 | 0.00 | -2.78 | . | . | . | . | . | Y | Y | -2.309 | 2.354 | 6790 | 0.63 | 0.82 | 0.33 | 246.0 |
| `tsmom_20/1h/LS` | -1.16 | -0.77 | -1.73 | -3.43 | 0.00 | -3.60 | . | . | . | . | . | Y | Y | -3.991 | 4.314 | 51277 | 0.28 | 0.91 | 1.00 | 1853.7 |
| `psar_0.02_0.02_0.2/1h/LS` | -1.66 | -1.32 | -2.13 | -3.53 | 0.00 | -2.65 | . | . | . | . | . | Y | Y | -5.380 | 5.703 | 39040 | 0.37 | 0.89 | 1.00 | 1399.3 |
| `bbfade_20_2/1h/LS` | -1.75 | -1.87 | -1.63 | -2.88 | 0.00 | -3.71 | . | . | . | . | . | Y | Y | -4.667 | 4.688 | 18411 | 0.63 | 0.81 | 0.56 | 667.0 |
| `c4_20_25_30_70/1h/LS` | -1.86 | -2.22 | -1.43 | -2.69 | 0.00 | -0.68 | . | . | . | . | . | . | Y | -3.360 | 3.447 | 9592 | 0.40 | 0.82 | 0.51 | 347.2 |

**Status (12l).** Slot 13 is spent. The program's count of scored variants is 134. No candidate, no
nomination; the holdout stays sealed. Files (not tracked): `backtest/output/a12/report.txt`,
`report.json`, `power_block.txt`, `runs/`, `placebo/`.

## Amendment 14 — run log (2026-12-11)

Pre-outcome steps only; no combination's expectancy, take-profit rate or P&L has been computed for
reading. Registration: e6960f8 (amendment text), a221bfc (data note 14p).

DATA (14c). 5m download by the operator: 92/93 symbols over REST, SXPUSDT from the Binance archive
(14p); 6,255,154 of 6,262,560 planned bars. Timestamps at/after 2026-04-01: 0. Duplicates: 0. OHLC
violations and non-positive prices: 0. Missing bars: 7,406 (0.118%), all LUNAUSDT after its May-2022
collapse (longest gap 37,030 min), handled by the registered data-stop rule. 5m aggregated to 1h vs
A12's 1h klines: 521,262 complete hours compared; 41 price cells differ by more than 1e-9, almost all
on 2024-10-28 20:00–21:59 UTC across 12 coins (worst: WIFUSDT high, 4.56%), plus 2022-05-28 17:00
opens (APE, NEAR, ZIL; ≤ 2.1 bps) and SOL 2023-11-10 15:00 high (0.30%). Reported, not altered: 1h
signals use A12's 1h klines and barrier paths use 5m, as registered.

WORLD. 488,672 member coin-bars inside E (1 without a 5m entry bar), 119 condition columns
(49 registered + 70 veto-only neighbours).

GATE 1 (causality), 20 cuts x (5 sampled symbols + BTC). Run 1: 3 differences, all one BTCUSDT trade
(entry 2022-12-28 17:00) whose 7-day time stop fell exactly on the cut 2023-01-04 17:00: the full data
exits at the open of the bar opening at the cut; truncated data excludes that bar by construction and
records a data stop at the same exit time. A fault in the gate's comparison (exit <= cut instead of
exit < cut), not look-ahead in the engine; fixed in the gate. Run 2 (same seed and cuts): 1,283,798
condition rows and 1,282,683 closed outcomes compared, 0 failures. PASS.
GATE 2 (barrier unit tests, backtest/tests/test_a14_engine.py): 13 passed. PASS.
GATE 3 (accounting): every identity error <= 3.5e-15 (threshold 1e-12). PASS.
GATE 4 (null world): not run; see the operator's decision on its two clauses.

EFFECTIVE N (14d, entry-set overlap only): Li–Ji M_eff = 1,201 of 1,776 non-empty sampled
combinations (2,000 drawn, seed 20261211) over 335,311 stage-1 coin-bars; about 46,000 if scaled to
N = 68,200. Reported only.

DISCLOSURES. (1) While timing the world build on BTCUSDT, SOLUSDT and SXPUSDT, the counts of exit
types over all their coin-bars (both stages, unconditional, before costs) were printed: 36,329
take-profit, 54,378 stop, 534 time, 31 cutoff exits. No combination or baseline statistic was printed.
(2) The screen was timed on 3,000 random combinations of the real world; its statistics were
discarded unread.

GATE 4 PRE-CHECK (2026-12-11, before any registered seed). A smoke run of the gate-4 pipeline (2
coins, the first 40 combinations, 10 null seeds, written to a scratch folder) failed clause 1: pooled
z mean −0.91, SD 2.87, 77.5% with |z| > 2. Diagnosis on null-world BTC: the null paths are iid by
hour (lag-1 autocorrelation of 1h returns −0.0006, of |r| −0.0044); over 20 seeds, combination
take-profit rates against the PLAIN unconditional stream show no bias (t between −0.8 and +1.6 for
own-path and foreign-path signals). The bias comes from the coin-month MATCHED baseline (14e, Q7):
a combination's trade count in a coin-month depends on signals produced by that month's realized
path, and the same path sets the month's baseline outcome, so the matched baseline is biased even
when signals carry no information (trend-following combinations below it, contrarian ones above).
Gate 4 is not run until the operator decides on the baseline.
GATE 4 SMOKE WITH THE 14r BASELINE (same 2 coins, 40 combinations, 10 null seeds, scratch folder):
pooled z mean −0.161, SD 0.681, share |z| > 2 0.00%; clause 1 max |z| 1.957 vs bar 3.227; no BH
discovery in any seed. No bias. SD < 1 because the baseline contains the combination's own coin-bars
(positively correlated errors, variances added): conservative, not biased. Registered gate 4 handed to
the operator's terminal.
GATE 4 FIRST ATTEMPT (operator's terminal): stopped at start-up on a missing VETUSDT 5m file; nothing
computed, no output written (backtest/output/a14 holds no gate-4 file). Cause and fix in note 14s;
pre-flight now passes (93 symbols, 280 inputs).
GATE 4 (null world, 14q; operator's terminal, seeds 0-4 and 5-9, pre-flight 93 symbols / 280 inputs,
about 7.5 min per seed). Seeds' eligible combinations (>= 300 trades): 43,159-43,777; BH discoveries
per seed: 0,0,0,0,0,0,0,0,0,0. Evaluated from the saved per-seed files (python -m backtest.a14_run
gate4eval): M = 41,871 combinations with >= 300 trades in all 10 seeds; Bonferroni bar
Phi^-1(1 - 0.05/(2 x 41,871)) = 4.857. Clause 1: max |pooled z| 3.692 <= 4.857, PASS. Clause 2: 0 of 10
seeds with a discovery (<= 3), PASS. Report only: pooled z mean +0.058, SD 0.943, share |z| > 2 3.41%.
GATE 4: PASS. All four engine gates passed; real outcomes may now be read.

DETECTION TABLE (14j), stage 1 at the real trade counts, written to backtest/output/a14/
detection_stage1.txt BEFORE any stage-1 outcome was printed (python -m backtest.a14_run detect; screen
68,200 combinations in 224 s). Combinations with >= 300 trades: 37,141; trades per such combination
p10 425, median 1,389, p90 5,405. Design effect (week clustering, 500 sampled): median 2.02 (p10 1.37,
p90 3.05). Stage-1 bar z = 4.68. Take-profit-first rate needed (against 43.4%): 300 trades 62.4%; 425
59.4%; 1,389 52.2%; 2,000 50.8%; 5,405 47.9%. Power at the median count: true 46% 0%, 48% 1%, 50% 12%,
52% 45%. Stage-2 bar (Holm over 20) z = 2.81.

STAGE 1 (14f with 14r), [2020-09-01, 2024-07-01) — python -m backtest.a14_run stage1. Plain baseline
(335,311 member coin-bars): net -26.66 bp per bar, take-profit-first 38.06%. Of 68,200 combinations,
37,141 have >= 300 trades. Smallest p 2.7e-05 (t 4.04) vs the BH single-discovery threshold
0.10/68,200 = 1.47e-06 (z 4.68): condition 1 (BH) 0. For context only: condition 2 holds for 894,
conditions 2-4 for 220; t over eligible combinations mean +0.26, SD 1.10, 5.06% above 2, 77 above 3
(highly overlapping combinations; the gate-4 null gave a max |z| of 3.69 on 41,871). Best by p:
#26250 adx<20@1h & macd_x3 & vz>1.5 & btc24h>=3, 364 trades, net +45.8 bp, TP 52.7% vs break-even
43.6%, t 4.04 — below the bar. STAGE 1 PASS: 0; kept: 0.
STAGE 2 (14g): no candidate to check. Weekly reporting (14i), the coin-selection/timing split (14r.3)
and the 2024-10-28 exclusion (14q) apply only to surviving candidates: none.
RESULT: NEGATIVE. Stop rule 14l applies: the indicator-combination hypothesis is closed for this
geometry (stop -2%, take-profit +3%, 7-day time stop, long only) on these markets; no new indicators,
thresholds or exits on this data without a new amendment. The holdout stays sealed (not read, not
spent). Budget slot 14 used.

---

## Amendment 15 — Stage 0 (can't-pass bound) — 2026-12-11

Registered as commit dc66a2f before any A15 data was read. Train only; holdout sealed (not read, not
spent). No account data read. Tools: backtest/a15_data.py, a15_stage0.py, a15_check.py (no engine).

DATA (python -m backtest.a15_data, 10.5 min, over the 5-min estimate because of the API weight limit):
HL funding HYPE 11,558 h from 2024-12-05, BTC/ETH/SOL 24,750 h each from 2023-05-12, all to
2026-03-31 23:00; 1d candles (perps; spot @107/@142/@151/@156), 0 rows dropped by the cut; HLP
vaultDetails allTime 105 points, 20 dropped by the cut in memory, 85 kept (14-day spacing); DefiLlama:
no pool with project ~hyperliquid and symbol HLP, so the soft external check is unavailable. Holdout
assert PASS (17 files), re-run independently by a15_check: PASS.

UNIVERSE (15c): HYPE/HYPE, UBTC/BTC, UETH/ETH, USOL/SOL all present in Reservoir 2025-08-01; K_p = 250.
WINDOW: settlements in (2025-08-01 00:00, 2026-03-31 23:00] = 5,831 h. Midpoint 2025-11-30 11:30;
nearest HLP point 2025-11-26 23:44 -> M = 2025-11-26 23:00. Half 1: 2,831 h; half 2: 3,000 h.

HLP (15f; points nearest each boundary; flow-corrected): full 2025-08-06 -> 2026-03-18, +19.22%,
annualized +31.32%; half 1 -> 2025-11-26, +10.82%, ann. +35.27%; half 2, +7.58%, ann. +24.71%.
b3 (internal only): both series at all 85 points, max spacing 14.01 d, CONSISTENT.

CHECKS: b1 monthly re-pagination identical hour by hour for all four perps (a first run reported
False from an index-resolution bug in the comparison; the data had 0 differences; fixed, re-run).
b2 modal rate exactly 0.0000125 for all four; share of hours at it HYPE 73.8%, BTC 58.3%, ETH 53.5%,
SOL 39.8%; 0 missing, 0 duplicated hours. c PASS (bound per pair and period, HLP, shortfalls, verdict
reproduced to 1e-6). d funding part / interest-only anchor (18.22 USD on K_p): HYPE 1.24, BTC 0.80,
ETH 0.80, SOL 0.61 — SOL's gap over a third is its funding regime: 35.9% negative hours (removed by
the bound) and only 39.8% at the anchor.

BOUND per pair (USD on K_p = 250; basis allowance a = 1% floor in every period, every pair):
            full    half1   half2
  HYPE     25.17    15.40   12.43
  UBTC     17.08    11.44    8.25
  UETH     17.05    10.66    9.00
  USOL     13.63     9.89    6.34
STOP RULE (15e):     U      VPS    U-VPS   max(HLP,0)xK   shortfall
  full             72.93   87.87  -14.93       208.49      +223.42  > 10 -> STOP
  half 1           47.39   42.66    4.73       113.97      +109.24  > 10 -> STOP
  half 2           36.02   45.21   -9.19        84.61       +93.80  > 10 -> STOP
(U annualized on K: 10.96% / 14.66% / 10.52%; hurdle 31.32% / 35.27% / 24.71%.)
VERDICT: STOPPED. Amendment 15 FAILS at Stage 0 in all three periods; no engine is built and the
amendment is closed. Even with free perfect-foresight exits from negative hours, zero fees and
spreads and a basis allowance, the carry earned about a third of HLP, and at K = 1,000 the VPS alone
exceeds the full-window bound.

CONTEXT (report only):
- Capacity: r_U - max(r_HLP, 0) < 0, so there is no break-even capital even for the bound.
- Median daily spot volume in the window: HYPE 97.2 M, UBTC 59.0 M, UETH 23.3 M, USOL 11.4 M USD;
  first spot days 2024-11-29, 2025-02-03, 2025-03-26, 2025-05-10.
- Own longest windows (annualized on K_p): HYPE 32.74% (from 2024-12-05, a 1.79%); USOL 9.94%
  (a 1.08%); UETH 92.54% and UBTC 594,041% are not meaningful: their allowance is set by listing-day
  spot prints (UBTC spot up to 83x the perp on 11 days 2025-02-03..13; UETH one day at 2025-03-26).
- Funding-only, notional 1, annualized mean / positive-only / negative-hour share / their cost:
  HYPE all 24.89% / 25.87% / 4.9% / -0.99% (2025 22.07%, 2026 Q1 8.58%); BTC all 15.36% / 16.85% /
  11.4% / -1.49% (2025 10.63%, 2026 Q1 3.54%); ETH all 15.42% / 17.20% / 12.7% / -1.78% (2025 8.53%,
  2026 Q1 4.21%); SOL all 13.54% / 18.88% / 22.9% / -5.34% (2025 5.31%, 2026 Q1 -7.76%).
- Primary window negative hours and their cost on K_p: HYPE 7.2% / -2.41, UBTC 15.2% / -1.91,
  UETH 15.2% / -2.25, USOL 35.9% / -11.16 USD.

b1 note (2026-12-12): the comparison fix in a15_stage0.py was made before its first commit. Old:
A = f.loc[present, "rate_str"]; Bb = fb.rate_str.reindex(g).dropna(); b1_ok = A.index.equals(Bb.index)
and (A == Bb).all() — False only because the two indexes had different time resolutions (us vs ns).
New: both series reindexed to the settlement grid; b1_ok = same presence and equal values. Sensitivity:
in a temporary copy, ETH 2025-12-15 13:00 changed from 0.0000125 to 0.0000126 in the monthly
pagination; the fixed check flagged exactly that hour and nothing else (stage-0 run on the copy: ETH
b1 False, the other three True). The copy was deleted. The same test is now
python -m backtest.a15_check --selftest-b1 (PASS); the independent b1 recheck finds 0 differing hours.

---

## Close-out — 2026-12-12

- DIRECTIONAL RESEARCH IS CLOSED. Ten event studies, A12 (122 technical systems) and A14 (68,200
  indicator combinations) found no edge. Live trading from 2026-05-06 to 2026-11-14 lost USD 48.31 of
  USD 129.39 deposited (operator's figures).
- FUNDING CARRY (A15) IS CLOSED AT STAGE 0. At K = USD 1,000 even the best-case bound (10.96% a year:
  perfect-foresight exits from negative hours, zero fees and spreads, a basis allowance) did not cover
  the VPS over the full window, and it earned about a third of HLP's return over the same months
  (31.32% a year).
- NO RESEARCH IS OPEN. The holdout (2026-04-01 onward) has never been used for a test and stays
  sealed; the earlier partial exposure is recorded in the breach note (prereg, "Holdout log —
  2026-12-11"). Any future hypothesis must come from outside evidence, not from further searching this
  train data, and needs a new pre-registered amendment.
- The live bot was stopped by the operator on 11 December 2026.

---

## Amendment 16 — published Donchian trend ensemble: FAIL (2026-12-30)

Registered in 29fbdb8 before any data or code; engine and gates committed before the real run. TRAIN only,
holdout not read. Data: 441 symbols, 471,042 daily bars, 616,217 funding rows, 0 rows at/after 2026-04-01.
The archive starts in 2020-01, so with the 365-day rule the window is 2021-02-01 .. 2026-03-31 (1,885 days,
111 symbols ever a member). 1.8% of symbol-days have no funding record and count as zero.

GATES: causality 0 mismatches in 150 cuts; scrambled future prices change no past return; zero state gives
zero P&L and the accounting identity is asserted daily; null world (12 seeds) mean Sharpe -0.057, SE 0.134.

RESULT (16e): net Sharpe +0.522, 3.7% a year, volatility 7.5%, max drawdown 14.0%.
| condition | value | met |
|---|---|---|
| 1 one-sided 95% lower bound > 0 | -0.317 (P(Sharpe <= 0) = 0.158) | no |
| 2 both halves > 0 | +0.068 / +0.916 | yes |
| 3 stress costs and funding > 0 | +0.391 | yes |
| 4 above the always-long timing control | +0.522 vs +0.328 | yes |
VERDICT: FAIL. The hypothesis is closed under 16e; nothing is proposed for the holdout.

INDEPENDENT CHECK: a second script written from 16d without importing the engine, rebalancing fully every
day instead of using the 20% band, gives Sharpe +0.509; daily returns correlate 0.9997 with the engine's.

REPORT ONLY:
```
window 2021-02-01 2026-03-31 1885 days; symbols 111 missing funding share 0.0177
PRIMARY                           sharpe=+0.522 cagr=0.037 vol=0.075 mdd=0.140 gross=0.081 turn_yr=4.098 cost_yr=0.003 fund_yr=-0.013
  bootstrap 5% / 50% / 95%: [-0.317  0.507  1.317]  P(Sharpe<=0) 0.1584
half1                             sharpe=+0.068 cagr=0.002 vol=0.069 mdd=0.140
half2                             sharpe=+0.916 cagr=0.073 vol=0.080 mdd=0.096
stress 2x cost, 1.5x funding      sharpe=+0.391 cagr=0.027 vol=0.075 mdd=0.150 gross=0.081 turn_yr=4.099 cost_yr=0.007 fund_yr=-0.020
timing control (always long)      sharpe=+0.328 cagr=0.045 vol=0.189 mdd=0.250 gross=0.259 turn_yr=1.899 cost_yr=0.002 fund_yr=-0.020
PASS: {'c1': np.False_, 'c2': np.True_, 'c3': np.True_, 'c4': np.True_}
--- report only
after paper 2025-04..2026-03      sharpe=-0.323 cagr=-0.019 vol=0.056 mdd=0.068
  control same period             sharpe=-0.372 cagr=-0.090 vol=0.201 mdd=0.250
2021                              sharpe=+0.981 cagr=0.098 vol=0.100 mdd=0.071
  control                         sharpe=+1.078 cagr=0.211 vol=0.195 mdd=0.132
2022                              sharpe=-1.339 cagr=-0.044 vol=0.033 mdd=0.047
  control                         sharpe=-1.054 cagr=-0.177 vol=0.171 mdd=0.187
2023                              sharpe=+1.691 cagr=0.136 vol=0.077 mdd=0.078
  control                         sharpe=+1.777 cagr=0.359 vol=0.182 mdd=0.137
2024                              sharpe=+0.794 cagr=0.072 vol=0.093 mdd=0.090
  control                         sharpe=+0.750 cagr=0.135 vol=0.193 mdd=0.183
2025                              sharpe=-0.500 cagr=-0.032 vol=0.061 mdd=0.052
  control                         sharpe=-0.383 cagr=-0.092 vol=0.199 mdd=0.173
2026                              sharpe=-2.664 cagr=-0.069 vol=0.027 mdd=0.027
  control                         sharpe=-1.723 cagr=-0.304 vol=0.199 mdd=0.145
no cost, no funding               sharpe=+0.736 cagr=0.054 vol=0.075 mdd=0.126 gross=0.081 turn_yr=4.097 cost_yr=0.000 fund_yr=0.000
look-back 5 alone                 sharpe=+0.327 cagr=0.028 vol=0.100 mdd=0.186 gross=0.111 turn_yr=17.721 cost_yr=0.014 fund_yr=-0.014
look-back 10 alone                sharpe=+0.788 cagr=0.070 vol=0.091 mdd=0.124 gross=0.095 turn_yr=8.992 cost_yr=0.007 fund_yr=-0.014
look-back 20 alone                sharpe=+0.822 cagr=0.071 vol=0.089 mdd=0.102 gross=0.084 turn_yr=4.765 cost_yr=0.004 fund_yr=-0.013
look-back 30 alone                sharpe=+0.747 cagr=0.063 vol=0.086 mdd=0.108 gross=0.078 turn_yr=3.400 cost_yr=0.003 fund_yr=-0.013
look-back 60 alone                sharpe=+0.430 cagr=0.035 vol=0.089 mdd=0.165 gross=0.080 turn_yr=2.164 cost_yr=0.002 fund_yr=-0.013
look-back 90 alone                sharpe=+0.304 cagr=0.023 vol=0.086 mdd=0.216 gross=0.076 turn_yr=1.667 cost_yr=0.001 fund_yr=-0.013
look-back 150 alone               sharpe=+0.268 cagr=0.020 vol=0.087 mdd=0.208 gross=0.074 turn_yr=1.266 cost_yr=0.001 fund_yr=-0.013
look-back 250 alone               sharpe=+0.118 cagr=0.006 vol=0.075 mdd=0.183 gross=0.064 turn_yr=0.922 cost_yr=0.001 fund_yr=-0.012
look-back 360 alone               sharpe=+0.326 cagr=0.021 vol=0.073 mdd=0.168 gross=0.063 turn_yr=0.770 cost_yr=0.001 fund_yr=-0.012
long/short                        sharpe=+0.250 cagr=0.019 vol=0.090 mdd=0.149 gross=0.121 turn_yr=8.899 cost_yr=0.007 fund_yr=-0.012
top 10                            sharpe=+0.484 cagr=0.037 vol=0.082 mdd=0.169 gross=0.097 turn_yr=4.488 cost_yr=0.004 fund_yr=-0.012
  top 10, USD 1000, min order 10  sharpe=+0.398 cagr=0.031 vol=0.086 mdd=0.202 gross=0.096 turn_yr=2.196 cost_yr=0.002 fund_yr=-0.012
top 5                             sharpe=+0.265 cagr=0.020 vol=0.091 mdd=0.199 gross=0.117 turn_yr=5.060 cost_yr=0.004 fund_yr=-0.018
  top 5, USD 1000, min order 10   sharpe=+0.270 cagr=0.021 vol=0.091 mdd=0.200 gross=0.117 turn_yr=3.737 cost_yr=0.003 fund_yr=-0.018
BTC+ETH                           sharpe=+0.455 cagr=0.049 vol=0.122 mdd=0.170 gross=0.180 turn_yr=6.713 cost_yr=0.004 fund_yr=-0.027
  control BTC+ETH                 sharpe=+0.370 cagr=0.063 vol=0.245 mdd=0.374 gross=0.423 turn_yr=0.779 cost_yr=0.001 fund_yr=-0.041
  BTC+ETH after paper             sharpe=+0.012 cagr=-0.004 vol=0.106 mdd=0.143
  BTC+ETH USD 1000 min 10         sharpe=+0.455 cagr=0.049 vol=0.122 mdd=0.169 gross=0.180 turn_yr=6.671 cost_yr=0.004 fund_yr=-0.027
top 20, USD 1000, min order 10    sharpe=+0.507 cagr=0.033 vol=0.069 mdd=0.121 gross=0.064 turn_yr=0.913 cost_yr=0.001 fund_yr=-0.012
contribution top/bottom: {'LTCUSDT': -0.013, 'BCHUSDT': -0.009, 'CRVUSDT': -0.007, 'BNBUSDT': 0.026, 'ETCUSDT': 0.027, 'ADAUSDT': 0.036} positive share 0.45
beta to control 0.31, alpha/yr 0.020, IR +0.43
```
Look-backs 10 to 30 alone read 0.75 to 0.82. That is a pick after the fact among nine and gives no status.
Budget slot 15 used.

---

## Amendment 17 — closed-hours HIP-3 stock perps: FAIL at stage 1 (2026-12-30)

Registered in 2f16afe, data note before outcomes, study code committed before the run. No orders, no money.
373 HIP-3 perps, 218 names matching a US ticker, 98 ever above the volume floor; 49 usable weekends.
```
dropped as another instrument: ['xyz:GOLD', 'xyz:SNDK', 'xyz:SKHX', 'xyz:JPY', 'xyz:CL', 'xyz:SNXX', 'flx:GOLD', 'hyna:BTC', 'hyna:ETH', 'km:GOLD', 'cash:GOLD', 'cash:WTI', 'io:SNDK', 'io:SKHX']
weekends 49; discovery 29 (2025-11-28..2026-07-24), confirmation 20 (unread); rows 1702, discovery rows 778, coins 63
b = -0.2832 (se 0.1533, t -1.85); intercept +35.4 bp
median cost bp round trip: fee 1.8 spread 1.7
RULE {'trades': 345, 'weekends': 26, 'gross_bp': np.float64(12.94), 'net_bp': np.float64(7.74), 'lo95_bp': np.float64(-43.42), 'hi95_bp': np.float64(62.57), 'win': np.float64(0.5)}
3x spread {'trades': 345, 'weekends': 26, 'gross_bp': np.float64(12.94), 'net_bp': np.float64(2.9), 'lo95_bp': np.float64(-48.31), 'hi95_bp': np.float64(57.83), 'win': np.float64(0.5)}
FAIL
```
VERDICT: FAIL. The rule's mean net result is +7.7 bp a weekend, but the one-sided 95% bound is -43 bp and only
half the weekends are positive. Funding was not fetched (17e). CONFIRMATION (20 weekends) was never summarised.
Closed under 17d: no other hours, thresholds or directions on this data.

CHECK: a second script (backtest/a17_check.py) reproduces 778 rows, b -0.2832, 345 trades and +7.74 bp.
SENSITIVITY: the instrument check dropped SNDK, whose Yahoo closes do not match the perp. With SNDK kept the
mean is -11.3 bp, so the sign itself rests on one coin's exclusion.
POWER: weekend results are noisy (worst -238 bp, best +349 bp); only an edge above roughly 55 bp a weekend could
have been shown. This rejects a strong edge, not a small one.

HOLDOUT DISCLOSURE: the ticker match also picked crypto perps on the hyna deployer, because names such as BTC
and ETH are also US ETF tickers. Their HIP-3 candles after 2026-04-01 were downloaded (1d for 11 coins, 1h and
4h for BTC and ETH) against 17a. The code compared BTC's and ETH's Friday prices with the ETF closes and dropped
both; no price, return or statistic of theirs was printed or used. The files were deleted. No standard crypto
perp was requested. Budget slot 16 used.

---

## Amendment 18 — three published market-neutral portfolios: stage 1 (2026-12-30)

Registered in 5f717a4 before any data; engine and gates committed in b6573d5 before any real return. TRAIN only,
holdout not read. 668 Binance contracts including delisted ones.

| rule set | net Sharpe | 1.67% lower bound | halves | stress | without best coin | 2024-01..2026-03 | stage 1 |
|---|---|---|---|---|---|---|---|
| S1 carry + momentum ensemble | +1.498 | +0.601 | +1.59 / +1.41 | +1.33 | +1.35 | +1.35 | **PASS** |
| S2 funding z-score, 3 days | +1.334 | +0.376 | +1.74 / +0.75 | +0.76 | +1.20 | +0.69 | **PASS** |
| S3 CTREND (28 technical indicators) | -0.026 | -1.127 | -0.47 / +0.17 | -0.15 | -0.12 | +0.05 | **FAIL**, closed |

These are the first passes of the program under a multiplicity-adjusted rule. INDEPENDENT CHECK (a18_check.py, no
shared code): S1 +1.501, daily correlation 0.9997; S2 +1.320, correlation 0.9948.

HOW MUCH THIS PROVES. It is a replication on the same exchange and mostly the same years the authors used (S1's author
reports 1.42), so it shows that the published numbers are real arithmetic, not that they will continue. The author's
own later months, 2026-04..2026-11, add up to about +1% with -12.9% in November. In S1 about half of the profit is
funding collected (69% a year in 2026 Q1), which pays for short positions in coins that can squeeze; the test has no
intraday liquidation. S2 lost 10% in 2024 and pays about 10.6% a year in costs (turnover 166x), so it depends on cheap execution.

```
===== s1 2020-08-01 2026-03-31 2069 days
PRIMARY                           sharpe=+1.498 ann=+0.283 vol=+0.189 mdd=+0.207 price=+0.162 fund=+0.143 cost=-0.022 turn=+35.279
  boot 1.67% / 5% / 50% : 0.601 0.788 1.480  P(<=0) 0.0002
half1                             sharpe=+1.589 ann=+0.298 vol=+0.187 mdd=+0.125
half2                             sharpe=+1.407 ann=+0.267 vol=+0.190 mdd=+0.207 price=+0.104 fund=+0.186 cost=-0.022 turn=+34.572
STRESS slip 5bp + 1 day late      sharpe=+1.331 ann=+0.249 vol=+0.187 mdd=+0.185 price=+0.149 fund=+0.135 cost=-0.035 turn=+35.321
without THETAUSDT (+0.17)         sharpe=+1.345 ann=+0.253 vol=+0.188 mdd=+0.207
2024-01..2026-03                  sharpe=+1.349 ann=+0.269 vol=+0.199 mdd=+0.207 price=+0.116 fund=+0.174 cost=-0.022 turn=+34.396
CONDITIONS [True, True, True, True, True] STAGE 1: PASS
--- report only
2020                              sharpe=+2.792 ann=+0.646 vol=+0.231 mdd=+0.106 price=+0.497 fund=+0.171 cost=-0.022 turn=+35.478
2021                              sharpe=+2.152 ann=+0.505 vol=+0.235 mdd=+0.117 price=+0.421 fund=+0.109 cost=-0.024 turn=+38.591
2022                              sharpe=+0.072 ann=+0.009 vol=+0.130 mdd=+0.125 price=-0.042 fund=+0.073 cost=-0.021 turn=+33.916
2023                              sharpe=+1.576 ann=+0.212 vol=+0.134 mdd=+0.076 price=+0.070 fund=+0.164 cost=-0.022 turn=+35.231
2024                              sharpe=+1.570 ann=+0.271 vol=+0.173 mdd=+0.143 price=+0.230 fund=+0.063 cost=-0.022 turn=+34.829
2025                              sharpe=+0.773 ann=+0.155 vol=+0.201 mdd=+0.207 price=+0.018 fund=+0.158 cost=-0.022 turn=+34.183
2026                              sharpe=+2.580 ann=+0.719 vol=+0.279 mdd=+0.085 price=+0.048 fund=+0.692 cost=-0.021 turn=+33.502
weekday/phase Sharpes [1.45, 1.68, 1.51, 1.23, 1.41, 1.1, 1.38]
worst / best coins {'XLMUSDT': -0.08, 'MYXUSDT': -0.07, 'SXPUSDT': -0.05, 'ONTUSDT': -0.05} {'TRBUSDT': 0.13, 'RIVERUSDT': 0.15, 'SOLUSDT': 0.16, 'THETAUSDT': 0.17}
worst intraday mark (all coins at their adverse extreme) -0.271
worst day -0.058, worst 30 days -0.108
beta to BTC -0.040
  only carry_7                    sharpe=+1.180 ann=+0.285 vol=+0.242 mdd=+0.480 price=+0.102 fund=+0.218 cost=-0.035 turn=+54.652
  only mom_7                      sharpe=+0.150 ann=+0.038 vol=+0.250 mdd=+0.503 price=+0.051 fund=+0.039 cost=-0.053 turn=+83.615
  only carry_14                   sharpe=+1.329 ann=+0.340 vol=+0.255 mdd=+0.496 price=+0.144 fund=+0.222 cost=-0.026 turn=+41.432
  only mom_14                     sharpe=+0.872 ann=+0.259 vol=+0.297 mdd=+0.285 price=+0.245 fund=+0.055 cost=-0.041 turn=+65.088
  only carry_30                   sharpe=+1.402 ann=+0.369 vol=+0.263 mdd=+0.393 price=+0.171 fund=+0.218 cost=-0.020 turn=+31.628
  only mom_30                     sharpe=+0.816 ann=+0.249 vol=+0.306 mdd=+0.251 price=+0.193 fund=+0.088 cost=-0.031 turn=+48.812
  only combo_14                   sharpe=+1.447 ann=+0.364 vol=+0.252 mdd=+0.221 price=+0.239 fund=+0.161 cost=-0.036 turn=+57.132

===== s2 2020-06-17 2026-03-31 2114 days
PRIMARY                           sharpe=+1.334 ann=+0.301 vol=+0.226 mdd=+0.294 price=+0.225 fund=+0.183 cost=-0.106 turn=+166.494
  boot 1.67% / 5% / 50% : 0.376 0.574 1.332  P(<=0) 0.0012
half1                             sharpe=+1.743 ann=+0.486 vol=+0.279 mdd=+0.203
half2                             sharpe=+0.750 ann=+0.116 vol=+0.155 mdd=+0.258 price=+0.015 fund=+0.210 cost=-0.109 turn=+168.292
STRESS slip 5bp + 1 day late      sharpe=+0.756 ann=+0.180 vol=+0.238 mdd=+0.490 price=+0.208 fund=+0.139 cost=-0.167 turn=+166.653
without ETCUSDT (+0.18)           sharpe=+1.195 ann=+0.271 vol=+0.227 mdd=+0.292
2024-01..2026-03                  sharpe=+0.690 ann=+0.112 vol=+0.163 mdd=+0.258 price=-0.003 fund=+0.223 cost=-0.108 turn=+167.140
CONDITIONS [True, True, True, True, True] STAGE 1: PASS
--- report only
2020                              sharpe=+3.907 ann=+1.260 vol=+0.322 mdd=+0.150 price=+1.100 fund=+0.258 cost=-0.098 turn=+159.041
2021                              sharpe=+1.988 ann=+0.613 vol=+0.308 mdd=+0.154 price=+0.553 fund=+0.164 cost=-0.104 turn=+164.660
2022                              sharpe=+0.683 ann=+0.177 vol=+0.260 mdd=+0.147 price=+0.161 fund=+0.124 cost=-0.108 turn=+168.147
2023                              sharpe=+0.150 ann=+0.019 vol=+0.125 mdd=+0.135 price=-0.001 fund=+0.128 cost=-0.108 turn=+169.265
2024                              sharpe=-0.826 ann=-0.100 vol=+0.121 mdd=+0.170 price=-0.070 fund=+0.073 cost=-0.104 turn=+160.753
2025                              sharpe=+1.346 ann=+0.259 vol=+0.193 mdd=+0.124 price=+0.086 fund=+0.285 cost=-0.111 turn=+172.044
2026                              sharpe=+2.179 ann=+0.380 vol=+0.174 mdd=+0.065 price=-0.089 fund=+0.581 cost=-0.112 turn=+173.231
weekday/phase Sharpes [0.89, 1.35, 1.04]
worst / best coins {'XRPUSDT': -0.18, 'ONTUSDT': -0.1, 'XLMUSDT': -0.07, 'RSRUSDT': -0.07} {'BNBUSDT': 0.13, 'AVAXUSDT': 0.13, 'ALPACAUSDT': 0.14, 'ETCUSDT': 0.18}
worst intraday mark (all coins at their adverse extreme) -0.357
worst day -0.080, worst 30 days -0.139
beta to BTC -0.008

===== s3 2022-07-24 2026-03-31 1347 days
PRIMARY                           sharpe=-0.026 ann=-0.004 vol=+0.139 mdd=+0.281 price=+0.023 fund=-0.003 cost=-0.024 turn=+37.891
  boot 1.67% / 5% / 50% : -1.127 -0.923 0.019  P(<=0) 0.4892
half1                             sharpe=-0.467 ann=-0.037 vol=+0.079 mdd=+0.111
half2                             sharpe=+0.165 ann=+0.030 vol=+0.181 mdd=+0.281 price=+0.067 fund=-0.013 cost=-0.025 turn=+39.269
STRESS slip 5bp + 1 day late      sharpe=-0.151 ann=-0.025 vol=+0.168 mdd=+0.361 price=+0.043 fund=-0.031 cost=-0.038 turn=+37.851
without XRPUSDT (+0.05)           sharpe=-0.119 ann=-0.017 vol=+0.140 mdd=+0.281
2024-01..2026-03                  sharpe=+0.053 ann=+0.009 vol=+0.171 mdd=+0.281 price=+0.046 fund=-0.010 cost=-0.027 turn=+42.502
CONDITIONS [False, False, False, False, True] STAGE 1: FAIL
--- report only
2022                              sharpe=+0.174 ann=+0.017 vol=+0.100 mdd=+0.059 price=+0.050 fund=-0.007 cost=-0.026 turn=+41.134
2023                              sharpe=-0.945 ann=-0.041 vol=+0.044 mdd=+0.072 price=-0.040 fund=+0.015 cost=-0.016 turn=+26.090
2024                              sharpe=-0.141 ann=-0.016 vol=+0.112 mdd=+0.116 price=+0.010 fund=+0.011 cost=-0.036 turn=+57.839
2025                              sharpe=+0.283 ann=+0.064 vol=+0.226 mdd=+0.281 price=+0.113 fund=-0.029 cost=-0.020 turn=+32.111
2026                              sharpe=-1.305 ann=-0.112 vol=+0.086 mdd=+0.073 price=-0.080 fund=-0.018 cost=-0.014 turn=+22.268
weekday/phase Sharpes [0.46, 0.56, -0.6, -0.01, -0.94, 0.84, 1.21]
worst / best coins {'MYXUSDT': -0.31, 'SUIUSDT': -0.04, 'ETHUSDT': -0.03, 'TAOUSDT': -0.03} {'FARTCOINUSDT': 0.03, 'AIAUSDT': 0.03, 'ENAUSDT': 0.04, 'XRPUSDT': 0.05}
worst intraday mark (all coins at their adverse extreme) -0.655
worst day -0.157, worst 30 days -0.305
beta to BTC -0.014

```
Budget slots 17-19 used.

### Amendment 18, stage 2: Hyperliquid (2026-12-30)

1,514,966 hourly funding rows, 162 coins. S2 FAILS (net Sharpe -0.54, -13% a year, correlation with Binance 0.03): closed.
S1 meets the three registered conditions (+0.456; USD 1,000 account +0.028; correlation 0.64), but the letter of that rule
was too weak: the USD 1,000 account made 0.4% a year, USD 4, against USD 132 of VPS, with a 31% drawdown. S1 as registered is
therefore NOT recommended for real money and not proposed for the holdout. That is stated here although the rule says PASS.

DIAGNOSTICS (a18_diag.py, after the fact, nothing selected), 2024-01..2026-03, net Sharpe:
Binance own universe +1.35; Binance restricted to coins Hyperliquid listed at the time +1.10; Hyperliquid prices with the
signal taken from BINANCE funding +0.79; Hyperliquid as registered +0.46. On the same coin and day Hyperliquid funding is
0.029% a day on average against 0.005% on Binance. Shorting what is expensive on Hyperliquid collected 19 to 20% a year of
funding and lost 14 to 39% on price. Of Binance's advantage, part is coins that Hyperliquid does not list.
```
members without funding record: 0.0000
===== s1 Hyperliquid 2024-01-01 2026-03-31 821 days; slip bp [0.54 1.67]
PRIMARY                           sharpe=+0.456 ann=+0.070 vol=+0.153 mdd=+0.296 price=-0.004 fund=+0.093 cost=-0.020 turn=+33.163  boot 5% -0.99 P(<=0) 0.314
Binance, same days                sharpe=+1.349 ann=+0.269 vol=+0.199 mdd=+0.207  correlation 0.642
one account USD 1000, min order 10sharpe=+0.028 ann=+0.004 vol=+0.150 mdd=+0.306 price=-0.072 fund=+0.089 cost=-0.012 turn=+20.663  worst intraday -0.184
one account USD 1000, min order 0 sharpe=+0.373 ann=+0.056 vol=+0.151 mdd=+0.284 price=-0.018 fund=+0.096 cost=-0.022 turn=+36.293  worst intraday -0.200
one account USD 300, min order 10 sharpe=+0.412 ann=+0.052 vol=+0.126 mdd=+0.139 price=-0.004 fund=+0.060 cost=-0.004 turn=+6.793  worst intraday -0.115
CONDITIONS [True, True, True] STAGE 2: PASS
--- report only
stress slip 5bp + 1 day late      sharpe=+0.285 ann=+0.043 vol=+0.152 mdd=+0.304 price=-0.015 fund=+0.090 cost=-0.032 turn=+33.130
USD 1000 2024 Q1                  sharpe=-1.565 ann=-0.241 vol=+0.154 mdd=+0.114
USD 1000 2024 Q2                  sharpe=-5.098 ann=-0.520 vol=+0.102 mdd=+0.124
USD 1000 2024 Q3                  sharpe=-4.046 ann=-0.470 vol=+0.116 mdd=+0.137
USD 1000 2024 Q4                  sharpe=+4.203 ann=+0.680 vol=+0.162 mdd=+0.033
USD 1000 2025 Q1                  sharpe=+2.677 ann=+0.594 vol=+0.222 mdd=+0.074
USD 1000 2025 Q2                  sharpe=-0.175 ann=-0.024 vol=+0.136 mdd=+0.096
USD 1000 2025 Q3                  sharpe=+1.421 ann=+0.189 vol=+0.133 mdd=+0.069
USD 1000 2025 Q4                  sharpe=-0.355 ann=-0.051 vol=+0.144 mdd=+0.059
USD 1000 2026 Q1                  sharpe=-0.804 ann=-0.119 vol=+0.148 mdd=+0.058
USD 1000: P&L per year before VPS 4, after USD 132 of VPS -128
worst / best coins {'WIF': -0.07, 'kBONK': -0.07, 'APT': -0.06, 'kPEPE': -0.04} {'ARB': 0.05, 'PENGU': 0.05, 'GOAT': 0.06, 'SUI': 0.07}
worst day -0.028, worst 30 days -0.116

===== s2 Hyperliquid 2024-03-02 2026-03-31 760 days; slip bp [0.54 1.67]
PRIMARY                           sharpe=-0.543 ann=-0.134 vol=+0.247 mdd=+0.380 price=-0.135 fund=+0.088 cost=-0.087 turn=+148.584  boot 5% -1.39 P(<=0) 0.839
Binance, same days                sharpe=+0.871 ann=+0.144 vol=+0.165 mdd=+0.258  correlation 0.033
one account USD 1000, min order 10sharpe=-0.533 ann=-0.130 vol=+0.245 mdd=+0.380 price=-0.132 fund=+0.088 cost=-0.087 turn=+148.309  worst intraday -0.390
one account USD 1000, min order 0 sharpe=-0.535 ann=-0.130 vol=+0.243 mdd=+0.383 price=-0.130 fund=+0.088 cost=-0.089 turn=+152.540  worst intraday -0.394
one account USD 300, min order 10 sharpe=-0.500 ann=-0.123 vol=+0.247 mdd=+0.384 price=-0.127 fund=+0.085 cost=-0.081 turn=+138.457  worst intraday -0.291
CONDITIONS [False, False, False] STAGE 2: FAIL
--- report only
stress slip 5bp + 1 day late      sharpe=-0.351 ann=-0.085 vol=+0.242 mdd=+0.354 price=-0.006 fund=+0.062 cost=-0.141 turn=+148.325
USD 1000 2024 Q1                  sharpe=+0.508 ann=+0.241 vol=+0.474 mdd=+0.084
USD 1000 2024 Q2                  sharpe=+1.297 ann=+0.293 vol=+0.226 mdd=+0.075
USD 1000 2024 Q3                  sharpe=-1.230 ann=-0.106 vol=+0.086 mdd=+0.056
USD 1000 2024 Q4                  sharpe=-0.768 ann=-0.187 vol=+0.244 mdd=+0.149
USD 1000 2025 Q1                  sharpe=-2.706 ann=-0.801 vol=+0.296 mdd=+0.255
USD 1000 2025 Q2                  sharpe=-0.308 ann=-0.098 vol=+0.318 mdd=+0.110
USD 1000 2025 Q3                  sharpe=+0.105 ann=+0.024 vol=+0.225 mdd=+0.090
USD 1000 2025 Q4                  sharpe=-1.053 ann=-0.221 vol=+0.209 mdd=+0.073
USD 1000 2026 Q1                  sharpe=-0.447 ann=-0.076 vol=+0.171 mdd=+0.092
USD 1000: P&L per year before VPS -130, after USD 132 of VPS -262
worst / best coins {'kBONK': -0.16, 'XRP': -0.15, 'POPCAT': -0.15, 'AAVE': -0.1} {'TRUMP': 0.08, 'ONDO': 0.09, 'PENGU': 0.11, 'FTM': 0.12}
worst day -0.066, worst 30 days -0.184
```

### Amendment 19 (2026-12-30): R1, R2 and R3 all FAIL stage 2. No nominee, holdout stays sealed.

Stage 1 (Binance, 2021-12..2026-03): R1 retail +1.22 and R2 blend +1.40 PASS all five conditions; R3's long history is S1.
Stage 2 (USD 1,000 on Hyperliquid, 2024-01..2026-03): R1 -0.38; R2 +0.36; R3 +0.71 but its second half is -0.58 and it makes
USD 113 a year against USD 132 of VPS. R3 misses two of four conditions and its P(Sharpe <= 0) is 0.19. Not proposed.
Gates: causality 0 of 12 cuts, null world mean Sharpe 0.03 (SE 0.14), 48 to 50 members with the ratio every day.

DIAGNOSTICS (a19_check.py, after the result, nothing selected). All 41,050 universe coin-days map to a Hyperliquid
contract and daily returns agree (120 pairs, median correlation 0.9997, lowest 0.980), so this is not a mapping fault.
On BINANCE prices, restricted to coins Hyperliquid lists, R1 falls from +0.87 to -0.31 and S1 from +1.35 to +1.10.
R1's edge came from coins Hyperliquid does not list. S1's loss is partly universe, partly the small account.
```
===== R1 retail 2021-12-06 2026-03-31 1577
PRIMARY                           sharpe=+1.218 ann=+0.306 vol=+0.251 mdd=+0.281 price=+0.190 fund=+0.139 cost=-0.024 turn=+37.481
  boot 0.83% 0.082 5% 0.430 P(<=0) 0.0049
half1                             sharpe=+1.701 ann=+0.378 vol=+0.222 mdd=+0.136
half2                             sharpe=+0.844 ann=+0.234 vol=+0.277 mdd=+0.281
STRESS                            sharpe=+1.172 ann=+0.291 vol=+0.248 mdd=+0.285
without MYXUSDT                   sharpe=+1.045 ann=+0.246 vol=+0.235 mdd=+0.306
2024-01..2026-03                  sharpe=+0.910 ann=+0.250 vol=+0.275 mdd=+0.281
CONDITIONS [True, True, True, True, True] STAGE 1: PASS
  2021                            sharpe=+1.955 ann=+0.357 vol=+0.182 mdd=+0.045 price=+0.379 fund=+0.005 cost=-0.027 turn=+43.701
  2022                            sharpe=+1.390 ann=+0.322 vol=+0.232 mdd=+0.136 price=+0.322 fund=+0.024 cost=-0.024 turn=+37.917
  2023                            sharpe=+1.916 ann=+0.409 vol=+0.214 mdd=+0.100 price=+0.274 fund=+0.160 cost=-0.025 turn=+39.393
  2024                            sharpe=-0.106 ann=-0.024 vol=+0.232 mdd=+0.270 price=-0.019 fund=+0.019 cost=-0.025 turn=+39.788
  2025                            sharpe=+0.914 ann=+0.262 vol=+0.286 mdd=+0.281 price=+0.102 fund=+0.181 cost=-0.021 turn=+33.261
  2026                            sharpe=+3.542 ann=+1.323 vol=+0.374 mdd=+0.130 price=+0.462 fund=+0.882 cost=-0.021 turn=+33.888
===== R2 blend 2021-12-06 2026-03-31 1577
PRIMARY                           sharpe=+1.404 ann=+0.247 vol=+0.176 mdd=+0.172 price=+0.124 fund=+0.143 cost=-0.020 turn=+32.064
  boot 0.83% 0.266 5% 0.621 P(<=0) 0.0014
half1                             sharpe=+1.502 ann=+0.239 vol=+0.159 mdd=+0.092
half2                             sharpe=+1.333 ann=+0.255 vol=+0.191 mdd=+0.172
STRESS                            sharpe=+1.354 ann=+0.235 vol=+0.173 mdd=+0.166
without RIVERUSDT                 sharpe=+1.200 ann=+0.207 vol=+0.172 mdd=+0.172
2024-01..2026-03                  sharpe=+1.383 ann=+0.263 vol=+0.190 mdd=+0.172
CONDITIONS [True, True, True, True, True] STAGE 1: PASS
  2021                            sharpe=-0.441 ann=-0.062 vol=+0.141 mdd=+0.051 price=-0.069 fund=+0.030 cost=-0.023 turn=+37.125
  2022                            sharpe=+1.025 ann=+0.169 vol=+0.164 mdd=+0.092 price=+0.141 fund=+0.048 cost=-0.021 turn=+32.589
  2023                            sharpe=+2.010 ann=+0.311 vol=+0.155 mdd=+0.065 price=+0.171 fund=+0.162 cost=-0.022 turn=+34.391
  2024                            sharpe=+0.764 ann=+0.128 vol=+0.167 mdd=+0.145 price=+0.107 fund=+0.041 cost=-0.021 turn=+33.555
  2025                            sharpe=+1.208 ann=+0.211 vol=+0.175 mdd=+0.172 price=+0.059 fund=+0.169 cost=-0.018 turn=+28.465
  2026                            sharpe=+3.370 ann=+1.025 vol=+0.304 mdd=+0.100 price=+0.254 fund=+0.789 cost=-0.017 turn=+27.563
S1 same days                      sharpe=+1.074 ann=+0.183 vol=+0.170 mdd=+0.207  corr with R1 0.37
R3 long history = S1: 0.83% bound 0.461

names in universe per day, min/median 50 50
===== R1 retail USD 1000 on Hyperliquid
PRIMARY                           sharpe=-0.380 ann=-0.076 vol=+0.200 mdd=+0.359 price=-0.070 fund=+0.011 cost=-0.017 turn=+28.881  boot 5% -1.48 P(<=0) 0.693
half1                             sharpe=-0.319 ann=-0.071 vol=+0.222 mdd=+0.359
half2                             sharpe=-0.462 ann=-0.081 vol=+0.176 mdd=+0.195
STRESS                            sharpe=-0.250 ann=-0.050 vol=+0.198 mdd=+0.324 price=-0.034 fund=+0.012 cost=-0.028 turn=+29.285
CONDITIONS [False, False, False, False] STAGE 2: FAIL  USD/yr -76, after VPS -208
  no minimum order                sharpe=-0.223 ann=-0.045 vol=+0.201 mdd=+0.316
  2024Q1 -0.044  2024Q2 -0.099  2024Q3 +0.033  2024Q4 -0.104  2025Q1 +0.143  2025Q2 -0.027  2025Q3 -0.102  2025Q4 +0.033  2026Q1 -0.004
  worst day -0.057 worst 30d -0.231 worst intraday -0.309 {'kSHIB': -0.07, 'kBONK': -0.06, 'GALA': -0.06} {'ETH': 0.05, 'FARTCOIN': 0.06, 'SUI': 0.09}
===== R2 blend USD 1000 on Hyperliquid
PRIMARY                           sharpe=+0.361 ann=+0.050 vol=+0.140 mdd=+0.171 price=+0.033 fund=+0.028 cost=-0.011 turn=+18.661  boot 5% -0.77 P(<=0) 0.310
half1                             sharpe=+0.833 ann=+0.132 vol=+0.159 mdd=+0.171
half2                             sharpe=-0.265 ann=-0.031 vol=+0.118 mdd=+0.098
STRESS                            sharpe=+0.199 ann=+0.028 vol=+0.141 mdd=+0.203 price=+0.018 fund=+0.027 cost=-0.018 turn=+18.666
CONDITIONS [False, False, False, True] STAGE 2: FAIL  USD/yr 50, after VPS -82
  no minimum order                sharpe=+0.377 ann=+0.054 vol=+0.143 mdd=+0.164
  2024Q1 -0.013  2024Q2 -0.076  2024Q3 +0.033  2024Q4 +0.042  2025Q1 +0.171  2025Q2 -0.029  2025Q3 -0.030  2025Q4 +0.029  2026Q1 -0.015
  worst day -0.031 worst 30d -0.149 worst intraday -0.187 {'kBONK': -0.05, 'kSHIB': -0.04, 'EIGEN': -0.03} {'FARTCOIN': 0.04, 'GOAT': 0.06, 'SUI': 0.07}
===== R3 transfer USD 1000 on Hyperliquid
PRIMARY                           sharpe=+0.707 ann=+0.113 vol=+0.160 mdd=+0.151 price=+0.077 fund=+0.050 cost=-0.014 turn=+23.450  boot 5% -0.50 P(<=0) 0.188
half1                             sharpe=+1.783 ann=+0.310 vol=+0.174 mdd=+0.143
half2                             sharpe=-0.575 ann=-0.083 vol=+0.144 mdd=+0.151
STRESS                            sharpe=+0.719 ann=+0.114 vol=+0.158 mdd=+0.166 price=+0.088 fund=+0.048 cost=-0.022 turn=+23.173
CONDITIONS [True, False, False, True] STAGE 2: FAIL  USD/yr 113, after VPS -19
  no minimum order                sharpe=+0.892 ann=+0.145 vol=+0.163 mdd=+0.151
  2024Q1 +0.028  2024Q2 -0.072  2024Q3 -0.004  2024Q4 +0.173  2025Q1 +0.201  2025Q2 -0.036  2025Q3 +0.041  2025Q4 -0.004  2026Q1 -0.071
  worst day -0.034 worst 30d -0.082 worst intraday -0.178 {'APT': -0.05, 'TURBO': -0.04, 'kBONK': -0.03} {'SUI': 0.05, 'WIF': 0.06, 'GOAT': 0.06}
             R1 retail  R2 blend  R3 transfer
R1 retail         1.00      0.83         0.23
R2 blend          0.83      1.00         0.69
R3 transfer       0.23      0.69         1.00
```

### Amendment 20 (2026-12-30): F2 passes EDGE, fails MONEY. F1 fails EDGE on one liquidation. No nominee, holdout sealed.

F2 (always short Hyperliquid, long Binance, 10 largest coins): net Sharpe +3.82, 0.63% lower bound +1.43, both halves and the
last 12 months positive, stress +3.56, no liquidation. This is the first rule in this file to clear its edge conditions with
Hyperliquid execution. It is SMALL and SHRINKING: 5.5% a year on USD 1,000 (USD 55), 2.7% over the last 12 months, 0.2% in 2026Q1,
against USD 132 of VPS. Break-even USD 2,402 at the full-period rate, about USD 4,900 at the last-12-month rate.
F1 (selective): 9.8% a year, 4.7% in the last 12 months, but the Binance account is liquidated once: on 2025-10-10 its longs
could have lost 73% of total equity at that day's lows, taken all at once. F2 could have lost 57% the same day.
Not modelled: auto-deleveraging, exchange failure, withdrawal delays, minimum lot sizes. A Sharpe near 4 measures daily noise and
says nothing about those risks.

INDEPENDENT CHECK (a20_check.py, raw files, no engine; fixed USD 100 legs, no trims or transfers), USD a year:
F1 fund 183.9, basis 1.2, cost -24.9; F2 fund 121.8, basis 0.2, cost -3.4; coins positive 71 of 90 and 22 of 25.
Same sign and source of profit. The simulator earns less because it trims legs that grow, and pays USD 2 per transfer
(23 and 34 transfers), which weighs heavily on USD 1,000.
```
causality mismatches 0 of 12
===== F1 pairs held 10.0 gross per leg 0.92 moves 34 leg changes 475
PRIMARY                           sharpe=+6.362 ann=+0.098 vol=+0.015 mdd=+0.005 basis +0.001 fund +0.147 cost -0.050
  boot 0.63% 3.73 5% 4.50 P(<=0) 0.0000
half1                             sharpe=+9.170 ann=+0.153 vol=+0.017 mdd=+0.004
half2                             sharpe=+3.209 ann=+0.043 vol=+0.013 mdd=+0.005
last 12 months                    sharpe=+3.468 ann=+0.047 vol=+0.014 mdd=+0.005
STRESS                            sharpe=+4.751 ann=+0.075 vol=+0.016 mdd=+0.008
EDGE [True, True, True, True, False] FAIL  MONEY USD/yr 98 FAIL, liquidations 1 (stress 1)
  break-even capital USD 1351
  quarters {20241: 0.089, 20242: 0.019, 20243: 0.011, 20244: 0.047, 20251: 0.006, 20252: 0.017, 20253: 0.019, 20254: 0.004, 20261: 0.006}
  worst day -0.0052; coins {'OPUSDT': -1.0, 'DOTUSDT': -0.7, 'IPUSDT': -0.7, 'MERLUSDT': -0.6} {'DOGEUSDT': 17.0, 'SEIUSDT': 17.6, 'FTMUSDT': 18.2, '1000PEPEUSDT': 28.4}
===== F2 pairs held 10.0 gross per leg 0.79 moves 23 leg changes 72
PRIMARY                           sharpe=+3.822 ann=+0.055 vol=+0.014 mdd=+0.012 basis +0.000 fund +0.077 cost -0.022
  boot 0.63% 1.43 5% 2.12 P(<=0) 0.0000
half1                             sharpe=+7.295 ann=+0.088 vol=+0.012 mdd=+0.003
half2                             sharpe=+1.379 ann=+0.022 vol=+0.016 mdd=+0.012
last 12 months                    sharpe=+1.605 ann=+0.027 vol=+0.017 mdd=+0.012
STRESS                            sharpe=+3.562 ann=+0.052 vol=+0.014 mdd=+0.012
EDGE [True, True, True, True, True] PASS  MONEY USD/yr 55 FAIL, liquidations 0 (stress 0)
  break-even capital USD 2402
  quarters {20241: 0.039, 20242: 0.019, 20243: 0.003, 20244: 0.032, 20251: 0.003, 20252: 0.007, 20253: 0.014, 20254: 0.005, 20261: 0.002}
  worst day -0.0113; coins {'PUMPUSDT#1': -0.3, 'XPLUSDT': -0.1, 'ADAUSDT': -0.0, '0GUSDT': 0.0} {'DOGEUSDT': 17.0, 'SOLUSDT': 19.8, 'BTCUSDT': 20.7, '1000PEPEUSDT': 21.5}
```

### Amendment 21 (2026-12-30): T1 is the best book so far and misses one condition by USD 14 a year; T2, T3, T4 FAIL. No nominee.

T1 (four sleeves: trend channel, funding, taker flow, low volatility): stage 1 PASS on all conditions (+1.25; 0.42% bound +0.12;
2025-01..2026-03, the part its author had held out, +1.02). Stage 2, USD 1,000 on Hyperliquid: net Sharpe +0.80, halves +0.63 and
+0.98, stress +0.96, drawdown 12%, USD 118 a year: MISSES the USD 132 condition, so the recorded verdict is FAIL. The bar
is not moved after the fact. That condition measures account size against the VPS bill, not the signal: the same
return clears it from about USD 1,120. The evidence is still thin: P(Sharpe <= 0) is 0.08 on Hyperliquid and 12 rule sets were tried.
T2 loses since 2024 (-0.14 on Binance, -0.35 on Hyperliquid): the published 1.3 came from 2020-21 and 2023. T3 does not
reproduce at all (-0.41; its costs alone are 12% a year). T4 is T1 diluted by T2.
SECOND IMPLEMENTATION (a21_check.py; own code, only the raw panels shared): T1 weights agree to 1e-7; second P&L +1.06 on
Binance 2024-01..2026-03 (primary +1.05) and +0.76 on Hyperliquid without minimum orders (primary +0.75).
Null world: T1 -0.07 (SE 0.12). T3 +0.35 (SE 0.13), not zero because T3 is not dollar neutral; it fails regardless.
```
members with flow: min 37 median 50.0 BTC share mean 0.498
causality: mismatching cuts of 4 {'T1 four sleeves': 0, 'T2 regime momentum': 0, 'T3 volatility reversal': 0, 'T4 mix': 0}
null world T1 four sleeves -0.066 SE 0.119
null world T3 volatility reversal 0.353 SE 0.131

===== T1 four sleeves
PRIMARY                           sharpe=+1.253 ann=+0.160 vol=+0.128 mdd=+0.169 price=+0.112 fund=+0.063 cost=-0.015 turn=+24.452
  boot 0.42% 0.124 5% 0.558 P(<=0) 0.0018
half1                             sharpe=+1.414 ann=+0.188 vol=+0.133 mdd=+0.169
half2                             sharpe=+1.081 ann=+0.132 vol=+0.122 mdd=+0.111
STRESS                            sharpe=+1.062 ann=+0.135 vol=+0.127 mdd=+0.178
without BTCUSDT                   sharpe=+1.051 ann=+0.137 vol=+0.131 mdd=+0.158
2024-01..2026-03                  sharpe=+1.048 ann=+0.126 vol=+0.121 mdd=+0.111
  2025-01..2026-03 1.02; years {2020: 5.86), 2021: 1.42), 2022: 0.39), 2023: 0.99), 2024: 1.09), 2025: 1.15), 2026: 0.39)}
CONDITIONS [True, True, True, True, True, True] STAGE 1: PASS
===== T2 regime momentum
PRIMARY                           sharpe=+0.740 ann=+0.195 vol=+0.264 mdd=+0.269 price=+0.208 fund=+0.002 cost=-0.015 turn=+24.621
  boot 0.42% -0.460 5% -0.010 P(<=0) 0.0527
half1                             sharpe=+1.284 ann=+0.332 vol=+0.258 mdd=+0.211
half2                             sharpe=+0.218 ann=+0.059 vol=+0.269 mdd=+0.269
STRESS                            sharpe=+0.565 ann=+0.151 vol=+0.267 mdd=+0.443
without SOLUSDT                   sharpe=+0.661 ann=+0.170 vol=+0.257 mdd=+0.253
2024-01..2026-03                  sharpe=-0.142 ann=-0.038 vol=+0.265 mdd=+0.269
  2025-01..2026-03 -0.65; years {2020: 3.23), 2021: 2.07), 2022: -1.16), 2023: 1.24), 2024: 0.32), 2025: -0.72), 2026: nan)}
CONDITIONS [False, True, True, True, True, False] STAGE 1: FAIL
===== T3 volatility reversal
PRIMARY                           sharpe=-0.406 ann=-0.159 vol=+0.392 mdd=+0.841 price=+0.013 fund=-0.055 cost=-0.117 turn=+185.328
  boot 0.42% -1.473 5% -1.076 P(<=0) 0.8390
half1                             sharpe=-0.727 ann=-0.284 vol=+0.390 mdd=+0.714
half2                             sharpe=-0.086 ann=-0.034 vol=+0.394 mdd=+0.595
STRESS                            sharpe=-0.522 ann=-0.209 vol=+0.401 mdd=+0.898
without MYXUSDT                   sharpe=-0.538 ann=-0.206 vol=+0.382 mdd=+0.875
2024-01..2026-03                  sharpe=-0.066 ann=-0.027 vol=+0.413 mdd=+0.595
  2025-01..2026-03 -0.17; years {2020: -2.98), 2021: -1.16), 2022: 0.38), 2023: -0.37), 2024: 0.11), 2025: -0.91), 2026: 2.6)}
CONDITIONS [False, False, False, False, False, False] STAGE 1: FAIL
===== T4 mix
PRIMARY                           sharpe=+1.220 ann=+0.178 vol=+0.146 mdd=+0.158 price=+0.160 fund=+0.033 cost=-0.015 turn=+23.726
  boot 0.42% 0.041 5% 0.490 P(<=0) 0.0031
half1                             sharpe=+1.765 ann=+0.260 vol=+0.147 mdd=+0.158
half2                             sharpe=+0.665 ann=+0.096 vol=+0.144 mdd=+0.126
STRESS                            sharpe=+0.989 ann=+0.144 vol=+0.145 mdd=+0.184
without SOLUSDT                   sharpe=+1.120 ann=+0.157 vol=+0.140 mdd=+0.147
2024-01..2026-03                  sharpe=+0.327 ann=+0.045 vol=+0.138 mdd=+0.126
  2025-01..2026-03 -0.14; years {2020: 5.31), 2021: 2.35), 2022: -0.46), 2023: 1.48), 2024: 0.74), 2025: -0.2), 2026: 0.39)}
CONDITIONS [True, True, True, True, True, True] STAGE 1: PASS
                        T1 four sleeves  T2 regime momentum  T3 volatility reversal  T4 mix
T1 four sleeves                    1.00               -0.01                   -0.21    0.43
T2 regime momentum                -0.01                1.00                   -0.07    0.90
T3 volatility reversal            -0.21               -0.07                    1.00   -0.15
T4 mix                             0.43                0.90                   -0.15    1.00

===== T1 four sleeves USD 1000 on Hyperliquid
PRIMARY                           sharpe=+0.803 ann=+0.118 vol=+0.148 mdd=+0.118 price=+0.116 fund=+0.012 cost=-0.009 turn=+15.827  boot 5% -0.13 P(<=0) 0.077
half1                             sharpe=+0.627 ann=+0.093 vol=+0.149 mdd=+0.103
half2                             sharpe=+0.982 ann=+0.143 vol=+0.146 mdd=+0.118
STRESS                            sharpe=+0.963 ann=+0.146 vol=+0.152 mdd=+0.118
  no minimum order                sharpe=+0.754 ann=+0.097 vol=+0.128 mdd=+0.100
CONDITIONS [True, True, False, True] STAGE 2: FAIL  USD/yr 118, after VPS -14
  quarters {'2024Q1': 0.011), '2024Q2': 0.021), '2024Q3': -0.02), '2024Q4': 0.002), '2025Q1': 0.107), '2025Q2': 0.008), '2025Q3': 0.09), '2025Q4': 0.083), '2026Q1': -0.035)} worst day -0.041, intraday -0.385
  coins {'XRP': -0.06, 'kSHIB': -0.04, 'NEAR': -0.03} {'BNB': 0.04, 'BTC': 0.04, 'SUI': 0.05}
===== T2 regime momentum USD 1000 on Hyperliquid
PRIMARY                           sharpe=-0.351 ann=-0.086 vol=+0.244 mdd=+0.341 price=-0.023 fund=-0.046 cost=-0.017 turn=+29.456  boot 5% -1.39 P(<=0) 0.727
half1                             sharpe=-0.654 ann=-0.183 vol=+0.279 mdd=+0.341
half2                             sharpe=+0.055 ann=+0.011 vol=+0.203 mdd=+0.137
STRESS                            sharpe=-0.353 ann=-0.087 vol=+0.248 mdd=+0.328
  no minimum order                sharpe=-0.356 ann=-0.087 vol=+0.245 mdd=+0.339
CONDITIONS [False, False, False, False] STAGE 2: FAIL  USD/yr -86, after VPS -218
  quarters {'2024Q1': -0.012), '2024Q2': -0.128), '2024Q3': -0.103), '2024Q4': 0.095), '2025Q1': -0.087), '2025Q2': -0.01), '2025Q3': 0.143), '2025Q4': -0.091), '2026Q1': 0.0)} worst day -0.095, intraday -0.266
  coins {'BCH': -0.07, 'TRB': -0.06, 'PENDLE': -0.06} {'SUI': 0.08, 'DOGE': 0.1, 'XRP': 0.13}
===== T3 volatility reversal USD 1000 on Hyperliquid
PRIMARY                           sharpe=-0.759 ann=-0.224 vol=+0.295 mdd=+0.535 price=-0.107 fund=-0.015 cost=-0.102 turn=+170.999  boot 5% -1.62 P(<=0) 0.925
half1                             sharpe=+0.062 ann=+0.020 vol=+0.317 mdd=+0.276
half2                             sharpe=-1.724 ann=-0.467 vol=+0.271 mdd=+0.493
STRESS                            sharpe=-1.243 ann=-0.354 vol=+0.285 mdd=+0.609
  no minimum order                sharpe=-0.829 ann=-0.246 vol=+0.297 mdd=+0.560
CONDITIONS [False, False, False, False] STAGE 2: FAIL  USD/yr -224, after VPS -356
  quarters {'2024Q1': -0.141), '2024Q2': 0.125), '2024Q3': 0.096), '2024Q4': -0.065), '2025Q1': -0.056), '2025Q2': -0.059), '2025Q3': -0.315), '2025Q4': -0.061), '2026Q1': -0.027)} worst day -0.071, intraday -0.349
  coins {'kPEPE': -0.16, 'PNUT': -0.08, 'HBAR': -0.08} {'EIGEN': 0.05, 'INJ': 0.09, 'kFLOKI': 0.1}
===== T4 mix USD 1000 on Hyperliquid
PRIMARY                           sharpe=+0.032 ann=+0.004 vol=+0.139 mdd=+0.179 price=+0.037 fund=-0.022 cost=-0.010 turn=+17.985  boot 5% -1.05 P(<=0) 0.498
half1                             sharpe=-0.303 ann=-0.050 vol=+0.165 mdd=+0.179
half2                             sharpe=+0.548 ann=+0.059 vol=+0.107 mdd=+0.087
STRESS                            sharpe=+0.065 ann=+0.009 vol=+0.139 mdd=+0.149
  no minimum order                sharpe=+0.041 ann=+0.005 vol=+0.128 mdd=+0.191
CONDITIONS [False, False, False, True] STAGE 2: FAIL  USD/yr 4, after VPS -128
  quarters {'2024Q1': 0.021), '2024Q2': -0.06), '2024Q3': -0.065), '2024Q4': 0.059), '2025Q1': -0.019), '2025Q2': -0.006), '2025Q3': 0.119), '2025Q4': -0.031), '2026Q1': -0.008)} worst day -0.032, intraday -0.314
  coins {'NEAR': -0.04, 'PENDLE': -0.04, 'SOL': -0.03} {'PENGU': 0.04, 'DOGE': 0.05, 'SUI': 0.06}
                        T1 four sleeves  T2 regime momentum  T3 volatility reversal  T4 mix
T1 four sleeves                    1.00               -0.22                   -0.04    0.21
T2 regime momentum                -0.22                1.00                   -0.09    0.87
T3 volatility reversal            -0.04               -0.09                    1.00   -0.07
T4 mix                             0.21                0.87                   -0.07    1.00
```
