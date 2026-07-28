# Backtest Pre-Registration — Entry-Signal Research

Registered: 2026-07-28 (before any exploratory analysis was run on the dataset).
Data: Hydromancer Reservoir 1s OHLCV, aggregated locally to 5m/1h/4h, all Hyperliquid perp coins, span 2025-07-31 → latest.

## Train/Holdout split (LOCKED)
- TRAIN (exploration): 2025-08-01 00:00 UTC → 2026-03-31 23:59 UTC.
  All idea generation, event studies, parameter reading (MFE/MAE), and iteration happen ONLY here.
- HOLDOUT (confirmation): 2026-04-01 00:00 UTC → end of data.
  Never plotted, summarized, or queried until exactly ONE final candidate is declared from TRAIN.
  Single use: one evaluation per candidate, ever. A candidate that fails holdout is dead permanently —
  no adjust-and-retry against the same holdout.

## Holdout pass criteria (LOCKED)
A candidate passes only if, on holdout: (a) the effect is the same sign as in train, and
(b) magnitude >= 50% of the train-period magnitude, on the pre-registered primary metric of that experiment.

## Per-experiment discipline
Every entry-signal experiment must register, BEFORE computing results on train:
signal definition, primary metric (default: mean forward return net of round-trip cost ~0.15% at fixed
horizons 15m/1h/6h vs matched random-entry baseline), pass/kill thresholds, and the number of variants tested.
Multiplicity rule: testing N variants requires either Bonferroni-adjusted thresholds (alpha/N) or
consistency across train sub-periods as the pass criterion. Post-hoc sign-flipping of a failed
hypothesis is data mining and is prohibited.

## Universe rule
Analysis universe per experiment = coins passing the bot's live volume filter AS OF EACH POINT IN TIME
(no selection based on today's survivors; delisted/dead coins stay in the data).

## Amendment rule
This document may only be amended by a new dated section appended below; the sections above are immutable.
Any amendment made AFTER holdout data has been viewed cannot relax holdout rules.

---

## Amendment 1 — 2026-07-28

Made while the holdout is still sealed (no holdout data has been viewed, plotted, or queried).
This amendment relaxes no holdout rule; 1a and 1b tighten validity requirements, 1c registers a new experiment.

### 1a. Baseline sampling: event-keyed exclusion removed (validity defect, retroactive)
The engine's matched-random baseline originally excluded candidate bars within ±6h of any signal bar.
That rule was a VALIDITY DEFECT, not a tuning choice: it conditions baseline membership on the FUTURE
(whether a signal fires nearby), and so removes from the pool precisely those bars whose forward window
captures the run-up INTO an event. The surviving pool is negatively selected and any up-move signal
appears predictive. Measured 2026-07-28 on breakout_24h over SUI/ENA/NEAR: bars 0–6h BEFORE an event
averaged +2.19% 6h forward return, bars 0–6h AFTER +0.07%, surviving pool −0.56%, event bars themselves
+0.15%; the fabricated 6h "edge" scaled with the exclusion width (0h +0.01%, 1h +0.08%, 6h +0.56%,
12h +0.72%) while the event mean was invariant.

Effective immediately: baseline draws use NO event-keyed exclusion. The pool is every in-universe,
executable bar in the matching window. It may contain event bars (a few % of the pool); that residual
contamination dilutes a true effect toward the NULL, which is the conservative direction and is accepted.
Any result computed under the old exclusion is void and must be recomputed before it may be cited.
Superseded to date: experiment 1 (legacy_dipbuy, commit a33b310) — recomputed in docs/backtest_experiments.md.

### 1b. Mandatory null control
After ANY change to baseline sampling, universe filtering, or forward-return measurement — including the
addition of a new timeframe mode or horizon set — the null_random control MUST be re-run under the changed
configuration and must read approximately zero (CI95 straddling 0) at every horizon. Until it does, no
result from that configuration may be trusted, reported, or used to declare a candidate. The control is
not part of the multiplicity budget: it tests the engine, not a hypothesis.

### 1c. Registration — Experiment 4: trend_pullback_4h (multiplicity budget: 4 of N)
Registered BEFORE the experiment was run.

Timeframe: 4h native. Signal module backtest/signals/trend_pullback_4h.py.
PARAMS = {ema_fast: 20, ema_slow: 50, min_history_days: 20}. All on 4h closes, closed bars only:
  uptrend[t] = EMA20[t] > EMA50[t] AND close[t] > EMA50[t]
  trigger[t] = uptrend[t] AND low[t] <= EMA20[t] AND close[t] >= EMA20[t]   (touched the fast EMA and reclaimed it)
True at t iff trigger[t] and coin in-universe at t. No other conditions; no parameters added or tuned after
seeing results.

Measurement for this experiment: entry at the open of the NEXT 4h bar; forward horizons 24h / 48h / 72h
(this experiment's registered horizon set, replacing the document's 15m/1h/6h default); baseline K=20 matched
random in-universe 4h bars of the same coin within ±7 days, no event-keyed exclusion per 1a; cost 0.0015
round-trip; per-coin de-overlap suppressing further events on a coin for 72h after an accepted event,
keeping the FIRST event of each cluster.

  POWER GATE: post-dedup n_events >= 300 on full train, else verdict = UNDERPOWERED (not PASS, not FAIL —
  the concept may be re-registered once with relaxed trigger only if underpowered).
  PASS = net-of-cost diff > 0 with CI95 excluding 0 at 48h OR 72h, AND same-sign raw diff in both train
  halves (2025-08-01..2025-11-30 / 2025-12-01..2026-03-31) at that same horizon.
  FAIL = anything else. No post-hoc sign-flipping, no parameter re-tuning on train.
  Cost stays 0.0015 round-trip.

---

## Amendment 2 — 2026-07-28

Made while the holdout is still sealed. Relaxes no holdout rule.

### 2a. Registration — Experiment 5: extreme_dip_5m (multiplicity budget: 5 of N)
Registered BEFORE the experiment was run.

Motivation, stated up front for the record: across experiments 1–4 every long-side momentum/continuation
trigger underperformed a matched random entry, while the one mean-reversion trigger (legacy_dipbuy,
experiment 1) was the only signal whose RAW diff was positive with CI excluding zero at every horizon —
it failed solely because the edge was smaller than the 0.15% round-trip cost. Experiment 5 tests the
mean-reversion side deliberately and at a far more extreme threshold. This is a NEW hypothesis in the
same direction as a partially-positive prior result; it is NOT an inversion of any failed hypothesis,
which the prohibition on post-hoc sign-flipping would forbid.

Timeframe: 5m native. Signal module backtest/signals/extreme_dip_5m.py.
PARAMS = {ret_window_hours: 1, z_threshold: -3.0, vol_window_days: 30, min_history_days: 10}.
At each closed 5m bar t:
  r1h[t] = log(close[t] / close_at_or_before[t - 1h])
  z[t]   = (r1h[t] - rolling_mean(r1h, 30d)) / rolling_std(r1h, 30d)   (time-based windows; NA if < 10d history)
  True iff z[t] <= -3.0 AND coin in-universe at t.
No other conditions.

Measurement: entry at the open of the next 5m bar; horizons 15m/1h/6h; baseline K=20 matched random
in-universe 5m bars of the same coin within ±3 days, no event-keyed exclusion per amendment 1a;
per-coin de-overlap keeping the FIRST event per 6h window (matching the max horizon).

Costs are reported at TWO scenarios per horizon:
  c1 = 0.0009 round-trip — measured Hyperliquid taker fee 0.045%/leg; a fee-only floor.
  c2 = 0.0015 round-trip — conservative, including a spread/slippage allowance. c2 is the PASS threshold.

  POWER GATE: post-dedup n_events >= 300 on full train, else UNDERPOWERED (one re-registration allowed
  with z relaxed to -2.5, nothing else changed).
  PASS = at 1h OR 6h: raw diff > 0 with CI95 excluding 0, AND net at c2 (0.15%) > 0, AND same-sign raw
  diff in both halves at that horizon.
  WEAK-PASS = same but net positive only at c1 (fee-only): logged as "edge exists but execution-cost-bound;
  viable only with maker-side execution", NOT eligible for holdout until an execution-cost analysis
  justifies c < 0.15%.
  FAIL = anything else. No re-tuning after results.

An MFE/MAE profile of the events (max favorable / adverse excursion within 6h of entry, percentiles
25/50/75/90) is also produced. It is DESCRIPTIVE ONLY and may inform exit design only if the signal
passes; it must not be used to select entries or to adjust this experiment's thresholds.

---

## Amendment 3 — 2026-07-28

Made while the holdout is still sealed. Relaxes no holdout rule.

### 3a. The holdout seal covers auxiliary datasets
Explicit for the avoidance of doubt: the single-use holdout rule applies to EVERY dataset keyed by
time, not only the candle data. Liquidation fills, order books, funding, or any future auxiliary
source must not be downloaded, inspected, or aggregated for dates >= 2026-04-01 until a final
candidate is being evaluated. Holding holdout-period data locally is itself a leak risk, because it
can be consulted — deliberately or not — while exploring. backtest/download_liquidations.py enforces
this: its end date is pinned to 2026-03-31 and dates in the holdout require an explicit
--i-am-evaluating-the-holdout flag. As of this amendment NO holdout-period liquidation data has been
downloaded.

### 3b. Registration — Experiment 6: extreme_dip_liq (multiplicity budget: 6 of N)
Registered BEFORE the experiment was run.

A two-population separation test, not a new entry trigger. The dip condition is experiment 5's,
copied verbatim and NOT re-tuned; the new variable partitions those same dips by whether forced
selling accompanied them. The question is whether liquidation-driven dips mean-revert differently
from ordinary dips.

Signal module backtest/signals/extreme_dip_liq.py, 5m native. Dip condition identical to
experiment 5 (PARAMS copied, not re-tuned):
  r1h[t] = log(close[t] / close_at_or_before[t - 1h])
  z[t]   = (r1h[t] - rolling_mean(r1h, 30d)) / rolling_std(r1h, 30d)   (30d/10d-min, time-based)
  dip[t] = z[t] <= -3.0
Partition variable:
  liq_cond[t] = (long_liq_notional summed over the trailing 15m, absent bars filled ZERO)
                >= 0.001 * rolling_24h_quote_volume[t]
  Population A = dip AND liq_cond
  Population B = dip AND NOT liq_cond
Both populations are evaluated ONLY where liquidation-data coverage exists (2025-07-28 onward), so A
and B are drawn from an identical candidate pool and differ only in the partition variable.

Primary test: A-minus-B difference of mean forward returns at 1h and 6h, two-sample bootstrap CI95
(2000 iterations, fixed seed). Secondary: A versus its own matched random baseline via the standard
engine path. De-overlap 6h per coin; entry at the next 5m bar open; dual cost scenarios c1 = 0.0009
and c2 = 0.0015 as in experiment 5.

  POWER GATE: post-dedup n_A >= 200 on full train, else UNDERPOWERED (one re-registration allowed
  lowering the liq threshold to 0.0005, nothing else changed).
  PASS = A-minus-B > 0 with CI95 excluding 0 at 1h or 6h, AND A's own raw diff vs baseline > 0 with
  CI95 excluding 0 at that horizon, AND A net at c2 (0.15%) > 0, AND same-sign A-minus-B in both
  train halves.
  MECHANISM-FALSIFIED = A-minus-B CI95 excludes 0 on the NEGATIVE side, or both A and B negative vs
  baseline: logged as the liquidation-bounce mechanism failing in this market.
  FAIL = anything else. No re-tuning after results.

---

## Amendment 4 — 2026-07-28

Made while the holdout is still sealed. Relaxes no holdout rule. No holdout data of any kind — candles
or auxiliary — has been read, and this amendment authorises none.

### 4a. Provenance of this rule — read before weighing the result
**This rule was chosen AFTER the experiment-6 A-minus-B results were seen, and BEFORE the clustering,
concentration and execution analyses it governs were computed.** That is a weaker epistemic position
than experiment 6's own thresholds, which were registered before anything was run, and the difference
must not be papered over. Recording it here is what keeps the record honest; it does not upgrade the
rule to the status of a genuine pre-registration.

Two consequences follow and are binding:
- A CONTESTED PASS under this rule is NOT equivalent to a clean pre-registered PASS. The label carries
  the word "contested" permanently, in every citation of it.
- The rule was written to be able to FAIL. Its three conditions are stated in full below and are not
  adjustable after the numbers are seen; if the outcome is FAIL, the experiment-6 6h
  MECHANISM-FALSIFIED record stands unchanged and the matter is closed.

Motivation, stated plainly: experiment 6 triggered PASS at 1h and MECHANISM-FALSIFIED at 6h under the
same registered configuration, because experiment 6's own registration never set precedence between
horizons. That is a defect in the experiment-6 registration. This amendment resolves it with an
explicit, falsifiable rule rather than by choosing the more flattering label.

### 4b. The resolution rule
Experiment 6 is recorded as **CONTESTED PASS (single holdout candidate)** if and only if ALL THREE hold:

  (a) A-minus-B at 1h has a CI95 excluding 0 under a BLOCK BOOTSTRAP clustered by UTC-hour across
      coins — whole UTC-hours are resampled with replacement, so every coin's events within an hour
      move together (2000 iterations, seed 42).
  (b) A's own NET return versus its matched baseline at c2 = 0.0015 is > 0 with CI95 excluding 0 at 1h.
  (c) The top-10 clustered UTC-hours contain < 40% of all A events.

Otherwise experiment 6 is recorded as **FAIL**, and the 6h MECHANISM-FALSIFIED record stands.

Rationale for each: (a) the iid bootstrap treats simultaneous liquidations across 200 coins as
independent observations, which they plainly are not — a single market-wide cascade is closer to ONE
observation than to hundreds; (b) an effect that cannot clear realistic costs is not tradeable however
significant it is; (c) an effect carried by a handful of extreme hours is an anecdote about those
hours, not a strategy.

### 4c. What this amendment does NOT authorise
No candidate is declared by computing this rule. Even a CONTESTED PASS only makes experiment 6
ELIGIBLE to be nominated as the single holdout candidate; nominating it, and thereby consuming the
single-use holdout, remains a separate and explicit human decision. The holdout must not be read,
downloaded, or aggregated as part of evaluating this amendment.
