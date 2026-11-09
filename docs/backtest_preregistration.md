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

### 4c-bis. Standing rule adopted after experiment 6 (2026-07-28)
Cross-sectional signals on this dataset MUST be scored with cluster-robust inference from the first
run, and the clustering unit must be registered before that run. Experiment 6's apparent effect was an
artifact of treating a market-wide liquidation cascade — one event striking 40-112 coins in the same
UTC hour — as 40-112 independent observations. Default clustering unit: the UTC hour across coins.

### 4c. What this amendment does NOT authorise
No candidate is declared by computing this rule. Even a CONTESTED PASS only makes experiment 6
ELIGIBLE to be nominated as the single holdout candidate; nominating it, and thereby consuming the
single-use holdout, remains a separate and explicit human decision. The holdout must not be read,
downloaded, or aggregated as part of evaluating this amendment.

---

## Amendment 5 — 2026-07-28

Made while the holdout is still sealed. Relaxes no holdout rule. TRAIN only.

### 5a. Registration — Execution study: maker-side entry for legacy_dipbuy
Registered BEFORE anything was computed.

**This is an EXECUTION study, not a signal hypothesis.** It proposes no new entry rule and tests no new
predictor. It asks whether an edge already measured on an EXISTING signal survives a different way of
getting filled. It therefore does NOT consume the signal multiplicity budget (which stands at 6), and
carries its own multiplicity control instead: 8 pre-registered grid cells, Bonferroni alpha = 0.05/8.

Motivation: experiment 1 (legacy_dipbuy), once rescored under the corrected baseline of amendment 1a,
was the one signal with a positive RAW diff versus a matched random entry and CI95 excluding zero at
every horizon (6h: +0.1102%). It failed only because the edge was smaller than the 0.15% round-trip
taker cost. The question is whether maker-side entry closes that gap, or whether adverse selection —
being filled preferentially when price keeps falling — eats the saving.

SUBJECT: signal = legacy_dipbuy, UNCHANGED. TRAIN only. The existing engine event set and its existing
matched random baseline draws; the baseline receives the IDENTICAL maker treatment, because the
decision-relevant quantity is EV_events minus EV_baseline, not EV_events alone.

MAKER FILL SIMULATION, applied identically to every event and every baseline draw:
  - reference price P0 = open of the next 5m bar (the existing taker entry convention);
  - place a limit buy at P_lim = P0 * (1 - offset) at that bar's open;
  - FILL RULE (deliberately conservative): filled iff min(1s low) over fill window W is STRICTLY BELOW
    P_lim. 1s OHLCV cannot model queue position, so the tape is required to trade THROUGH the level
    rather than merely touch it. Fill price = P_lim; fill timestamp = first 1s bar breaching it;
  - EXIT: fixed wall clock at (signal bar close + horizon), the same instant and the same exit price
    for the maker and taker paths, so the two differ only in entry price and fill probability;
  - horizons 1h and 6h, with 6h PRIMARY (experiment 1's positive raw diff was measured there);
  - not filled within W = no trade, contributing 0 to EV per signal.

GRID (pre-registered; ALL 8 cells reported, no cherry-picking):
  offset in {0.05%, 0.10%, 0.25%, 0.50%}  x  W in {5min, 15min}.

METRICS per cell, computed separately for events and for baseline draws:
  1. fill_rate
  2. mean return | filled (raw, P_lim to exit)
  3. mean return | NOT filled, counterfactual from P0 to exit — the adverse-selection yardstick:
     compare against (2)
  4. EV per signal = fill_rate * (mean return | filled); unfilled contribute 0
  5. EV per signal net of cost at 0.0006 (maker entry + taker exit) and 0.0003 (both maker), plus the
     taker path at 0.0009 and 0.0015 for reference
  6. EV_events minus EV_baseline

FEES — VERIFIED 2026-07-28 against the official Hyperliquid documentation
(https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees): base tier (Tier 0) perpetuals
**taker 0.045%, maker 0.015%** per leg, maker being a positive charge and not a rebate at base tier.
These MATCH the figures assumed above, so no substitution is needed: maker entry + taker exit =
0.015% + 0.045% = 0.060% = 0.0006; both maker = 0.030% = 0.0003; both taker = 0.090% = 0.0009. The
0.0015 reference retains the conservative spread allowance used since experiment 5. Rebates exist only
in top volume tiers and are not assumed here.

INFERENCE: cluster-robust block bootstrap resampling whole UTC-hours across coins (2000 iterations,
seed 42), per the standing rule of 4c-bis. iid intervals are reported alongside FOR COMPARISON ONLY
and carry no decision weight.

### 5b. Pre-registered decision rule
PASS if and only if, in AT LEAST ONE grid cell, all three hold:
  (i)   EV_events minus EV_baseline > 0 with cluster-robust CI excluding 0 at the Bonferroni-adjusted
        alpha of 0.05/8 (a 99.375% interval);
  (ii)  EV_events net at 0.0006 > 0 with cluster-robust CI95 excluding 0;
  (iii) the sign of (i) is the same in both train halves.
FAIL = anything else. No re-tuning of offsets or windows after seeing results.

A PASS here would mean only that the maker execution path is worth further study; it is NOT a signal
result, does NOT declare a holdout candidate, and does NOT resurrect experiment 1, whose own verdict
stands.

---

## Amendment 6 — 2026-10-27

Made while the holdout is still sealed. Relaxes no holdout rule. TRAIN only. No holdout data of any
kind — candles or auxiliary — has been read, and this amendment authorises none.

### 6a. Registration — Experiment 8: legacy_dipbuy_loose (multiplicity budget: 7 of N)
Registered BEFORE the experiment was run. Committed before any run of this signal.

Numbering: called "experiment 8" by the operator; it is the 7th budgeted signal hypothesis (the
calibration run, the null controls and the amendment-5 execution study do not consume budget slots).

Motivation, stated up front: in live logs the two momentum-confirmation conditions of the legacy
gate (stoch_xover, macd_turn) are the ones rejecting 20/20 otherwise-qualifying candidates. This
experiment asks whether the gate WITHOUT those two conditions has a tradeable edge over a matched
random entry. It is a NEW hypothesis (a relaxed gate) in the same direction as experiment 1's
positive-but-sub-cost raw diff; it is NOT an inversion of any failed hypothesis.

Signal module backtest/signals/legacy_dipbuy_loose.py, 5m native. IDENTICAL to legacy_dipbuy
(experiment 1, backtest/signals/legacy_dipbuy.py) EXCEPT that conditions 4 (stoch_xover) and
5 (macd_turn) are DROPPED. Remaining gate, all on the latest closed 5m bar t:
  1. below_ema60:         close[t] < EMA60[t]
  2. ema_fast_below_slow: EMA10[t] < EMA60[t]
  3. green:               close[t] > open[t]
  6. vol_burst:           within the 72 bars BEFORE t (t excluded), between 1 and 10 bars have
                          volume > 1.5x the mean volume of that same 72-bar window
  plus, unchanged: the live data-sufficiency rule (>= 73 closed bars inside the trailing 240-slot
  window) and the funding minute-of-hour veto (5 minutes).
PARAMS are legacy_dipbuy's values verbatim, minus the Stoch-RSI and MACD entries that no longer feed
any condition. No other condition is added, removed or re-tuned.

Measurement: the SAME engine settings as experiment 1 —
  python -m backtest.event_study --signal legacy_dipbuy_loose [--sub-period half1|half2]
i.e. entry at the next 5m bar open; horizons 15m/1h/6h; baseline K=20 matched random in-universe 5m
bars of the same coin within ±3 days, no event-keyed exclusion (amendment 1a); round-trip cost
c2 = 0.0015; no de-overlap (experiment 1 ran without it); seed 42; 2000 bootstrap iterations;
universe = rolling 24h quote volume >= $500k. The full-train run adds --dump-baseline, a purely
additive output, so each event's baseline mean can be rebuilt for the clustered bootstrap.

INFERENCE (standing rule 4c-bis, registered before the first run): the decision CI95 is a
cluster-robust block bootstrap of the mean paired diff (event return minus the mean of that event's
matched baseline draws), resampling whole UTC-hours of the signal bar across coins, 2000 iterations,
seed 42, computed by backtest/exp8_score.py (committed with this registration). The engine's iid
CI95 is reported alongside FOR COMPARISON ONLY and carries no decision weight.
Known limitation, disclosed in advance: with no de-overlap, the same coin can fire in adjacent UTC
hours whose 6h forward windows overlap; hourly clusters do not capture that dependence, so the 6h
clustered interval may still be somewhat too narrow. This biases toward PASS and is stated here so a
6h-only PASS is read with that in mind.

Multiplicity: with 7 budgeted hypotheses spent, the doc's multiplicity rule is satisfied through the
train sub-period consistency route (condition iii below), not a Bonferroni adjustment.

  PASS = at 1h OR 6h (all four conditions at the SAME horizon):
    (i)   full-train raw diff > 0 with the CLUSTERED CI95 excluding 0;
    (ii)  full-train net-of-cost diff at c2 = 0.15% > 0 (raw diff minus 0.0015);
    (iii) raw diff > 0 in BOTH train halves (half1 2025-08-01..2025-11-30, half2
          2025-12-01..2026-03-31), each from its own --sub-period run;
    (iv)  full-train events/day >= 5.
  FAIL = anything else. No re-tuning after results, no post-hoc sign-flipping, no substitution of
  the iid interval for the clustered one.

Experiment 1 is reported side by side for comparison, its clustered CI computed by the same scorer
from its existing --dump-baseline run. That comparison is DESCRIPTIVE ONLY; experiment 1's verdict
(FAIL) stands and is not re-scored.

A PASS makes experiment 8 ELIGIBLE for nomination as the single holdout candidate; it does not
nominate it. Nomination, consuming the single-use holdout, and any live change remain separate,
explicit human decisions.

---

## Amendment 7 — 2026-11-03

Made while the holdout is still sealed. Relaxes no holdout rule. TRAIN only. No holdout data of any
kind — candles or auxiliary — has been read, and this amendment authorises none.

### 7a. Registration — Experiment 7: breakout_retest_4h (multiplicity budget: 8 of N)
Registered BEFORE any computation. Written to this file before the signal module existed and before
any run of any kind on this hypothesis.

Numbering, stated so the record cannot be misread: the operator's instruction named this
"amendment 6" and "budget: experiment 7". Amendment 6 already exists (it registered experiment 8,
legacy_dipbuy_loose, at budget slot 7), and this document is append-only, so this registration is
amendment 7. The experiment keeps the operator's name "experiment 7"; it is the 8th budgeted signal
hypothesis (slots 2–7 are experiments 2, 3, 4, 5, 6 and 8; calibration, null controls and the
amendment-5 execution study consume no slots).

RATIONALE (operator's text, recorded verbatim): experiment 2 tested a bare 24h-high breakout and
FAILED. This hypothesis adds two structural elements never tested: (a) the level must have a prior
history of >=2 bounces, (b) entry occurs on the retest of the broken level, not on the break itself.
Parameter values are taken from the source material, not tuned.

Signal module backtest/signals/breakout_retest_4h.py, TIMEFRAME = "4h".
PARAMS (locked, not tuned after seeing results):
  level_lookback_days: 30, zone_tol_atr: 0.3, min_touches: 2,
  vol_sma: 20, retest_window_bars: 12, min_history_days: 35

Definition, all on CLOSED 4h bars:
  1. Candidate resistance levels = swing highs over the trailing 30 days (a bar j whose high strictly
     exceeds the highs of the 2 bars either side).
  2. Cluster candidates whose prices are within zone_tol = 0.3 * ATR(14, 4h) into one zone; zone
     price = mean of members.
  3. A zone is VALID iff it has >= 2 touches, where a touch = a bar whose high enters the zone and
     whose close stays below it. Touches must be >= 3 bars apart.
  4. BREAK at bar t: close[t] > zone_high AND volume[t] > SMA20(volume)[t-1].
  5. RETEST within the next 12 bars: a bar u whose low enters the zone AND whose close is back above
     zone_high. First qualifying u only.
  6. SIGNAL True at u. Entry = open of bar u+1 (engine convention). If price closes below zone_low
     before a valid retest, the setup is dead (no signal).

Implementation choices the operator's text leaves open, FIXED HERE before any computation (they are
part of the registered definition and may not be changed after results):
  - Causality: the zones tested for a break at bar t are built from information known at the CLOSE
    of bar t-1. A swing high at j is confirmed only once bar j+2 has closed, so candidates are swing
    highs with j+2 <= t-1 and open_time[j] >= open_time[t] - 30d. Touches are counted on bars inside
    the same trailing 30-day window, up to and including t-1.
  - ATR(14): true range with the previous close, Wilder smoothing (ewm alpha=1/14, adjust=False);
    the value at t-1 sets zone_tol for zones tested at t. SMA20(volume): simple mean of the 20 bars
    t-20..t-1. Both are standard bar-count indicators; the 30-day lookback, 35-day history
    requirement, touch spacing and retest window are time-based (below) because thin coins have gaps.
  - Clustering: candidate prices sorted ascending; a cluster is opened by its lowest member and
    takes every following price within zone_tol of that anchor; the next price beyond it opens a
    new cluster. So every zone's members span <= zone_tol.
  - Zone bounds: zone_low = P - zone_tol/2, zone_high = P + zone_tol/2, P = mean of members.
  - Touch: high >= zone_low AND close < zone_low. "Touches >= 3 bars apart" = greedy in time order,
    a touch is counted only if its open time is >= 12h (3 x 4h) after the last counted touch.
  - Break must be a CROSSING: close[t-1] <= zone_high AND close[t] > zone_high, plus the volume
    condition. If more than one valid zone is crossed at t, the HIGHEST zone is the setup's level.
  - Retest scan: bars u with open_time in (open_time[t], open_time[t] + 12 x 4h], in order. At each
    bar: if close < zone_low the setup is dead; else if low <= zone_high AND close > zone_high the
    signal fires at u and the setup ends; else continue. The zone is frozen at the break.
  - History: a break at t is eligible only if open_time[t] - (coin's first 4h bar) >= 35 days.
  - Setups are independent; overlapping setups may each fire. The engine's 48h de-overlap handles
    the resulting clustering.

MEASUREMENT
  python -m backtest.event_study --signal breakout_retest_4h --dedup-hours 48 --extra-cost 0.0009
      --dump-baseline [--sub-period half1|half2]
  Entry at the open of the next 4h bar; registered horizons 24h and 48h (the engine's 4h mode also
  computes 72h; that column is NOT registered, is excluded from the report and carries no weight).
  Baseline K=20 matched random in-universe 4h bars of the same coin within +/-7 days, no event-keyed
  exclusion (amendment 1a). De-overlap 48h per coin, first event kept. Universe = point-in-time
  rolling-24h quote volume >= $500k. Costs c1 = 0.0009, c2 = 0.0015 round trip. Seed 42.
  Scoring by backtest/exp7_score.py, committed with the results.

INFERENCE (standing rule 4c-bis, registered before the first run): decision CI95 = block bootstrap
of the mean paired diff (event return minus the mean of that event's matched baseline draws),
resampling whole UTC-hours of the signal bar across coins, 2000 iterations, seed 42. On a 4h grid
every signal bar opens on the 4h lattice, so each cluster is one 4h bar across all coins. The iid
CI95 is reported for comparison only. Known limitation, disclosed in advance: 24h/48h forward
windows of events in neighbouring 4h bars overlap, which hourly clusters do not capture, so the
decision interval may be somewhat too narrow (biasing toward PASS). A CI clustered by UTC DAY is
therefore also reported — DESCRIPTIVE ONLY, no decision weight.

NULL CONTROL (amendment 1b): null_random_4h is re-run under this experiment's configuration
(--dedup-hours 48, same other flags) and scored by the same clustered method at 24h/48h. It must
straddle 0 at both. If it does not, no exp-7 result may be reported as a verdict. No shared engine
code is changed by this experiment; if any were, the control would be re-run after the change.

DESCRIPTIVE ONLY (no decision weight): MFE/MAE percentiles (25/50/75/90) within 24h and 48h of
entry; distance from entry to zone_low, (entry - zone_low) / entry in %, i.e. the structural
stop-loss distance — to be used for R:R design ONLY IF the signal passes.

  POWER GATE: post-dedup n >= 300 on full train, else UNDERPOWERED (one re-registration allowed
  relaxing min_touches to 1, nothing else changed).
  PASS = at 24h OR 48h, all at the SAME horizon:
    (i)  net diff at c2 (raw paired diff - 0.0015) > 0, with the clustered CI95 of that net diff
         excluding 0 — i.e. clustered CI95 lower bound of the raw diff > 0.0015;
    (ii) raw diff > 0 in BOTH train halves (half1 2025-08-01..2025-11-30, half2
         2025-12-01..2026-03-31), each from its own --sub-period run.
  FAIL = anything else. No re-tuning, no post-hoc sign-flipping, no substitution of the iid or
  day-clustered interval for the hour-clustered one.

PARAMETER-SENSITIVITY GRID — DESCRIPTIVE ONLY: zone_tol_atr in {0.2, 0.3, 0.5} x retest_window_bars
in {8, 12, 20}, full train, everything else locked. It MUST NOT be used to select a passing cell;
only the locked cell (0.3, 12) is scored by the decision rule, and the log says so.

A PASS makes experiment 7 ELIGIBLE for nomination as the single holdout candidate; it does not
nominate it. Nomination, consuming the single-use holdout, and any live change remain separate,
explicit human decisions.

---

## Amendment 8 — 2026-11-04

Made while the holdout is still sealed. Relaxes no holdout rule. TRAIN only. No holdout data of any
kind — candles or auxiliary — has been read, and this amendment authorises none.

### 8a. Registration — Experiment 9: ema_cross_15m (multiplicity budget: 9 of N)
Registered BEFORE any computation: written before the 15m aggregates, the engine change, the signal
module or any run existed.

Numbering, stated so the record cannot be misread: amendments 1–7 exist, so this is amendment 8.
Experiments 1–8 exist (experiment 8 = legacy_dipbuy_loose, amendment 6, budget slot 7; experiment
7 = breakout_retest_4h, amendment 7, budget slot 8), so this is experiment 9 and the 9th budgeted
signal hypothesis: slots 2–6 are experiments 2–6, slot 7 is experiment 8, slot 8 is experiment 7,
slot 9 is this one. Calibration (experiment 1), null controls and the amendment-5 execution study
consume no slots. For the record: experiment 8 was RUN on 2026-10-27 (backtest/output/
exp8_report.txt) and its verdict is FAIL — at 1h and 6h the clustered CI95 of the raw diff includes
0 and the net-of-c2 diff is negative (−0.1273% / −0.0430%).

#### Part 1 — 15m aggregates (new timeframe)
backtest/data_local/agg/15m/{coin}.parquet is DERIVED from the existing 5m aggregates: 5m bins are
grouped by their floored 15m timestamp; open = first, high = max, low = min, close = last,
volume / volume_quote / trade_count = sum. Empty bins are not emitted (no forward-fill); same data
contract as the other timeframes (time-indexed with gaps; window logic time-based). Same file names
as the 5m files. Seal: 15m bars are derived ONLY for bins opening before 2026-04-01 00:00 UTC; the
holdout part can be derived later, mechanically, by the same script, if and when a candidate is
evaluated. Validation stats are reported for the train window only.
VALIDATION: one sample train day (2025-10-10) is rebuilt directly from the 1s raws into 15m bars
and compared with the 5m-derived bars, all perp coins: same bin set, OHLC and trade_count
identical, volumes identical. Any mismatch is reported, not patched. Floating-point summation order
differs between the two paths (1s→15m vs 1s→5m→15m), so a volume difference of the order of 1 ulp
is possible; it is reported as a count with the max relative difference, not hidden.
Also reported per timeframe (5m/15m/1h/4h, train window): coin count, row count, date range, OHLC
violations, duplicate timestamps — the last two must be zero.

#### Part 2 — engine support for TIMEFRAME = "15m"
The existing TIMEFRAME mechanism (5m, 4h) is generalised to accept "15m":
  - events on CLOSED 15m bars; entry = open of the NEXT 15m bar, which must open within 45 minutes
    of the signal bar's close (3 bar-widths, the same tolerance in bars as the 5m mode), else the
    event is dropped as unexecutable;
  - 15m horizon set = {1h, 6h};
  - universe membership = rolling 24h quote volume from 5m data, taken from the last 5m bar closing
    at or before the 15m bar's close (point-in-time; the existing coarser-than-5m mapping);
  - baseline: K = 20 matched random in-universe executable 15m bars, same coin, within +/-3 days,
    no event-keyed exclusion (amendment 1a);
  - signals declaring TIMEFRAME = "15m" receive the coin's 15m frame as an extra `df_15m` keyword.
The 5m and 4h code paths must be behaviour-neutral.
AMENDMENT 1b: this changes shared code, so BEFORE the real signal is run:
  (1) null_random (5m, default flags) and null_random_4h (--dedup-hours 72) are re-run and must
      reproduce their recorded numbers exactly (34,186 events, diffs −0.0036/−0.0064/+0.0062%;
      3,772 events, diffs −0.0361/−0.0692/−0.0121%, identical CIs);
  (2) a new 15m-native null control, null_random_15m (fires at uniformly random closed 15m bars with
      probability 0.04, fixed a priori before any computation; per-coin RNG keyed by (seed, coin)),
      is run under this experiment's exact flags (--dedup-hours 6 etc.) and must have an
      hour-clustered CI95 straddling 0 at 1h AND 6h. If it does not, no exp-9 result may be
      reported as a verdict.

#### Part 3 — signal backtest/signals/ema_cross_15m.py
TIMEFRAME = "15m". PARAMS (locked, taken from the user's spec, not tuned):
  {ema_fast: 5, ema_slow: 20, min_history_bars: 60}
On closed 15m bars: ema_f = EMA(close, 5), ema_s = EMA(close, 20), both pandas
ewm(span=..., adjust=False), computed over the coin's existing 15m bars in order (gaps are skipped,
not filled; EMA is a bar-count indicator).
TRUE at bar t iff ema_f[t] > ema_s[t] AND ema_f[t-1] <= ema_s[t-1] (fresh bullish cross on the
closed bar) AND the coin is in-universe at t (engine-applied).
min_history_bars: t is eligible only if it is at least the 60th 15m bar of the coin's series
(positional index >= 59), so both EMAs have warmed up.
No other conditions — no SAR, no volume filter beyond the universe rule, no trend gate. Parabolic
SAR is part of the exit design and is deliberately NOT part of this entry test.
De-overlap: 6h per coin, first event of each cluster kept (matching the max horizon).

#### Part 4 — measurement
  python -m backtest.event_study --signal ema_cross_15m --dedup-hours 6 --extra-cost 0.0009
      --dump-baseline [--sub-period half1|half2]
Horizons 1h and 6h. Costs c1 = 0.0009, c2 = 0.0015 round trip. Seed 42.
INFERENCE (standing rule 4c-bis, registered before the first run): decision CI95 = block bootstrap
of the mean paired diff (event return minus the mean of that event's matched baseline draws),
resampling whole UTC-hours of the signal bar across coins, 2000 iterations, seed 42. The iid CI95 is
reported FOR COMPARISON ONLY. Known limitation, disclosed in advance: 6h forward windows of events in
neighbouring UTC hours overlap, which hourly clusters do not capture, so the 6h interval may be
somewhat too narrow (biasing toward PASS); a UTC-DAY-clustered CI is therefore also reported —
DESCRIPTIVE ONLY, no decision weight. Full train and both halves (half1 2025-08-01..2025-11-30,
half2 2025-12-01..2026-03-31), each half from its own --sub-period run.
Reported: raw signal-bar count, in-universe count, executable count BEFORE de-overlap, post-dedup
count, and events/day both before and after de-overlap.
Scoring by backtest/exp9_score.py, committed with the results.

DESCRIPTIVE ONLY (never used for scoring; the log must say so):
  (a) MFE/MAE percentiles (25/50/75/90) within 6h of entry, from 5m bars (log returns from entry).
  (b) Path statistics for the user's intended geometry, walked on 5m bars from the entry bar
      (entry = the 15m next-bar open) through the last 5m bar closing at or before entry + 6h:
      for TP = +1.75% and TP = +2.5% (each with SL = −1%, simple returns from entry), the share of
      events that touch TP before SL, SL before TP, and neither within 6h. A 5m bar touching BOTH
      levels cannot be ordered at that resolution; it is counted as SL-first (conservative) and the
      number of such ambiguous events is reported.
  (c) Concentration: share of events in the top-10 UTC-hours (distinct clustered hours, as in
      amendment 4b(c)); top-5 coins' share of events.

PRE-REGISTERED THRESHOLDS (verbatim from the operator):
  POWER GATE: post-dedup n >= 300 on full train, else UNDERPOWERED.
  PASS = net diff vs matched baseline > 0 at c2, with cluster-robust CI95 excluding 0, at 1h OR 6h,
  AND same-sign raw diff in both train halves at that horizon.
  FAIL = anything else. No re-tuning of EMA periods, no post-hoc horizon or metric switching, no
  inversion of a failed result.
Operationalised exactly as experiment 7 did: at horizon h, (i) raw paired diff − 0.0015 > 0 AND the
hour-clustered CI95 lower bound of the raw diff > 0.0015 (so the CI95 of the net diff excludes 0),
and (ii) raw diff > 0 in BOTH halves (the same sign as the passing full-train diff).

A PASS makes experiment 9 ELIGIBLE for nomination as the single holdout candidate; it does not
nominate it. Nomination, consuming the single-use holdout, and any live change remain separate,
explicit human decisions. Holdout (2026-04-01 onward) untouched.

---

## Amendment 9 — 2026-11-09

Made while the holdout is still sealed. Relaxes no holdout rule. TRAIN only. No holdout data of any
kind — candles or auxiliary — has been read, and this amendment authorises none.
Written at 2026-11-09 06:50 UTC, BEFORE the funding downloader, the engine changes, the signal
modules or any run of this experiment existed, and before any funding data had been downloaded or
looked at (none was on this machine). The only external material consulted beforehand was the
official Hyperliquid documentation, for the sign convention and the API rate limits quoted below.

### 9a. Holdout note — auxiliary data already on this machine
Recorded at the operator's instruction. Two local directories of live-bot universe snapshots exist:
  - data/ctx_snapshots/ — 4 files, dated 2026-06-26 .. 2026-10-27;
  - backtest/data_local/ctx_snapshots/ — 11 files, dated 2026-06-26 .. 2026-07-06 (the directory
    that backtest/data.py's ctx loaders read).
Both lie ENTIRELY inside the holdout window (>= 2026-04-01). Under amendment 3a they are sealed: they
must NOT be used, opened, plotted or summarised for this or any exploratory work — in particular not
as a source of funding rates (the snapshots carry a `funding` field). Only their file NAMES were
listed, to state the date ranges above; no file was opened.
The funding data for experiment 10 comes from the Hyperliquid public API, fetched for the TRAIN
window only (part 1 below), behind a hard guard.

### 9b. Registration — Experiment 10: funding_carry (multiplicity budget: 10 of N)

Numbering, stated so the record cannot be misread: amendments 1–8 exist, so this is amendment 9.
Experiments 1–9 exist, so this is experiment 10. Budget slots 2–6 are experiments 2–6, slot 7 is
experiment 8 (legacy_dipbuy_loose), slot 8 is experiment 7 (breakout_retest_4h), slot 9 is
experiment 9 (ema_cross_15m); this is slot 10. Calibration (experiment 1), the null controls and the
amendment-5 execution study consume no slots. Experiment 10 has two directional variants; like
experiment 6's two populations it occupies ONE slot, its internal multiplicity (2 directions x 3
horizons) being controlled by the Bonferroni adjustment below. Counted per scored variant it adds
two to the program's running count, not one.

The first non-directional (carry) hypothesis of the program, the first to test the short side, and
the first to use funding data. Question: when hourly funding is extreme, does holding the side that
RECEIVES funding — net of the price move over the hold and of costs — beat a matched random entry
on the SAME side, in the same coin and fortnight?

#### Part 1 — funding data: backtest/download_funding.py
  - Source: POST https://api.hyperliquid.xyz/info, body
    {"type":"fundingHistory","coin":<coin>,"startTime":<ms>,"endTime":<ms>} (both bounds inclusive
    per the API docs). Returns [{coin, fundingRate, premium, time}], one record per hourly
    settlement. Cap: 500 records per response (operator-verified), so pages are chained with
    startTime = last returned time + 1 ms until the window is covered. A page shorter than the cap
    whose last record is not in the window's final hour is followed by one confirming request (a
    delisted coin then returns an empty page).
  - Coins: every coin with a file in backtest/data_local/agg/1h/ (204 files; coin names from the
    aggregation manifest's coin_filename_map). No survivorship filtering. A coin for which the API
    returns no records is recorded as such, not dropped silently.
  - Window: 2025-07-31 00:00:00.000 .. 2026-03-31 23:59:59.999 UTC ONLY. HARD GUARD: every request's
    endTime is checked before it is sent; endTime >= 2026-04-01 00:00:00.000 UTC aborts the run,
    mirroring download_liquidations.py (only --i-am-evaluating-the-holdout lifts it). A unit test
    asserts the guard fires and that no request is sent when it does.
  - Output: backtest/data_local/agg/funding_1h/{coin}.parquet, columns timestamp
    (datetime64[ms, UTC], the settlement hour = the record's raw `time` rounded to the nearest UTC
    hour), funding_rate (float64), premium (float64). The verbatim API records are kept alongside
    in backtest/data_local/funding_raw/{coin}.json.gz for audit.
  - Etiquette: >= 0.25 s between requests, plus a client-side weight budget for the documented REST
    limit (https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits:
    "REST requests share an aggregated weight limit of 1200 per minute"; info requests weigh 20 and
    fundingHistory carries "additional rate limit weight per 20 items returned", so a full page
    weighs 45). Retry with exponential backoff on 429, 5xx and network errors. Resumable: the
    "funding" section of backtest/data_local/manifest.json records per coin the window, row count,
    first/last hour and status; a coin complete for the same window whose parquet matches the
    recorded row count is skipped on re-run.
  - DATA CONTRACT (recorded in the manifest and the module docstring): a MISSING HOUR MEANS NO DATA
    (unknown), NOT ZERO FUNDING — the opposite of the liq_5m contract. The dataset is never
    zero-filled or forward-filled. (The P&L rule in part 2 credits 0 for a missing hour and COUNTS
    it; that is a reported accounting rule, not a fill of the data.)
  - Validation, train window: coins requested / with data / empty; records per coin; % of
    theoretical hours present (theoretical = the 5,856 hours of the window, and separately the
    coin's own 1h-candle hours in the window); internal gaps; min / median / max funding_rate;
    per coin the share of hours at exactly 0.0000125 and the count of coins pinned there (>= 50%,
    >= 90%, 100% of hours); NaN count (must be 0); hour alignment (every |raw time − hour| < 60 s;
    the docs' example record is 76 ms after the hour); duplicate hours (must be 0). Violations are
    reported, not patched.

SIGN CONVENTION — verified 2026-11-09 against the official Hyperliquid documentation, quoted:
  - https://hyperliquid.gitbook.io/hyperliquid-docs/trading/funding : "If the contract's price is
    higher than the oracle price, the premium and hence the funding rate will be positive, and the
    long position will pay the short position. Conversely, if the contract's price is lower than the
    spot price, the funding rate will be negative, and the short position will pay the long
    position." Same page: the "interest rate component is predetermined at 0.01% every 8 hours,
    which is 0.00125% every hour, or 11.6% APR paid to short"; "funding is paid every hour at one
    eighth of the computed rate for each hour"; the payment is "position_size * oracle_price *
    funding_rate".
  - https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals ,
    userFunding examples: a LONG (szi "49.1477" ETH) at fundingRate "0.0000417" shows usdc
    "-3.625312" (it paid); a SHORT (szi "-15.0") at fundingRate "0.00000625" shows usdc "2.378343"
    (it received).
  Therefore, for the API's fundingRate: POSITIVE -> LONGS PAY SHORTS; NEGATIVE -> SHORTS PAY LONGS.
  Per settled hour a long accrues −rate and a short accrues +rate, as a fraction of notional.
  DATA SANITY CHECKS (registered gates — if either fails no experiment-10 verdict is issued):
    (1) the interest-rate component, documented as "paid to short", must appear in the data as
        +0.0000125: the most frequent funding_rate value over all coin-hours must be exactly
        +0.0000125 (under a flipped convention calm hours would read −0.0000125);
    (2) among coin-hours with |premium| >= 0.001 — outside the ±0.0005 clamp band under either the
        hourly or the 8-hour reading of the formula — sign(funding_rate) must equal sign(premium)
        in >= 99% of them (docs: contract above oracle -> premium and funding positive).

#### Part 2 — engine changes (backtest/event_study.py)
  1. TIMEFRAME = "1h": events on CLOSED 1h bars (agg/1h); entry = open of the NEXT 1h bar, which
     must open within 180 minutes of the signal bar's close (3 bar-widths, the same tolerance in
     bars as the 5m and 15m modes), else the event is dropped as unexecutable; horizon set
     {24h, 48h, 72h} (the long-horizon set of the 4h mode); universe = rolling 24h 5m quote volume
     >= $500k, taken from the last 5m bar closing at or before the 1h bar's close (point-in-time,
     the existing coarser-than-5m mapping); baseline K = 20 matched random in-universe executable
     1h bars of the same coin within +/-7 days (the 4h mode's window for the same horizon set), no
     event-keyed exclusion (amendment 1a). Signals receive the coin's 1h frame as df_1h, as now.
  2. SHORT SIDE: a signal module may declare DIRECTION = "long" (default) or "short". For a short
     the position's price return is −log(close_exit / entry_open). Baseline draws take the SAME
     direction as their event. MFE/MAE become direction-aware (short: favourable = −log(min low /
     entry), adverse = −log(max high / entry)).
  3. FUNDING-AWARE TOTAL RETURN, active for signals declaring NEEDS_FUNDING = True: the engine loads
     agg/funding_1h/{coin}.parquet under the same period truncation as the candles (no record at or
     after the period's exclusive end), passes it to compute() as df_funding=, and measures
         total = direction-adjusted price return + accrued funding;   net = total diff − cost.
     Cost is charged once per event round trip, the program's established convention (the baseline
     is a benchmark, not a second trade).
     ACCRUAL, for every position — event or baseline draw — entered at E (the entry bar's open)
     whose horizon-h price exit is the close of the bar closing at X (X = E + h normally; earlier
     only where the engine's existing last-close-at-or-before rule picks an earlier bar):
         accrued = s × Σ rate[H] over settlement hours H with E < H <= X,
         s = −1 for a long (positive rate: longs pay), +1 for a short.
     One settlement per hour held: the settlement at H pays the funding of hour [H − 1h, H), so a
     position held over [E, X) takes the settlements at E + 1h … X, and the settlement at E (the
     hour before entry) is not credited. EACH HOUR USES ITS OWN RECORDED RATE — never the entry-hour
     rate held constant (funding mean-reverts; assuming persistence is the likeliest way to
     fabricate an edge here). A unit test asserts that a flat entry-rate shortcut is not used. An
     hour with no record contributes 0 and is COUNTED, per position and horizon; the share of
     events (and of baseline draws) with any missing hour is reported.
     Approximations, disclosed: rates are summed as fractions of the ENTRY notional (the real
     payment, size × oracle × rate, scales with the price path — a second-order effect, not
     modelled), and a simple funding sum is added to a log price return (the usual small-return
     approximation).
  4. OUTPUT: price, funding and total reported SEPARATELY (event mean, baseline mean, paired diff,
     iid CI) beside the combined number; events.csv and baseline_draws.csv carry, per row and
     horizon, the price return, funding accrual, total, exit time and missing-hour count. The
     engine's primary block is the total return.
  Every existing signal declares neither DIRECTION nor NEEDS_FUNDING; for them every code path must
  be behaviour-neutral.

AMENDMENT 1b — this changes shared code, so BEFORE either experiment-10 signal is run:
  (1) null_random (5m, default flags), null_random_4h (--dedup-hours 72) and null_random_15m
      (--dedup-hours 6 --extra-cost 0.0009 --dump-baseline) are re-run and must reproduce their
      recorded runs EXACTLY (20260728_151104Z, 20260728_113640Z, 20261104_092633Z): event counts,
      paired diffs and CIs at every horizon, and for null_random_15m identical event and
      baseline-draw dumps.
  (2) two NEW 1h-native controls, null_random_1h_long (DIRECTION long) and null_random_1h_short
      (DIRECTION short), both NEEDS_FUNDING (accrual active), each firing at uniformly random
      closed 1h bars with probability 0.01 — fixed here a priori as null_random_4h's per-hour rate
      (0.043 per 4h bar ~ 0.011/h), rounded — with INDEPENDENT firing patterns (per-coin RNG keyed by
      (seed 20260728, coin, direction)), run under experiment 10's exact flags. EACH must have an
      hour-clustered CI95 of the TOTAL-return paired diff straddling 0 at 24h, 48h AND 72h. If
      either does not, no experiment-10 result may be reported as a verdict. Their price and funding
      components are reported beside (diagnostic, not gating). The short control is what shows
      that a same-direction matched baseline neutralises the train window's broad alt drawdown:
      its raw event mean is expected to be positive and its diff ~0.
  (3) deterministic integrity checks, gating: price + funding = total for every event and
      baseline draw at every horizon; an independent re-computation of every accrual from the
      parquet in the scorer (sparse-record method, unlike the engine's dense hourly grid)
      reproduces the engine's to 1e-12, along with its missing-hour counts.

#### Part 3 — signals: backtest/signals/funding_carry.py (one shared implementation) and the thin
#### modules funding_carry_long.py / funding_carry_short.py
TIMEFRAME = "1h", NEEDS_FUNDING = True, PARAMS = {funding_threshold: 0.00005} (operator-locked: the
threshold 0.00005/hr ~ 0.12%/day of carry received was chosen a priori against the 0.15% round-trip
cost; LOCKED, no grid, no tuning after results).
  funding_carry_long  (DIRECTION = "long"):  True at closed 1h bar t iff funding_rate[t] <= -0.00005
                                             AND coin in-universe at t
  funding_carry_short (DIRECTION = "short"): True at closed 1h bar t iff funding_rate[t] >= +0.00005
                                             AND coin in-universe at t
Causality — "only funding known at or before t may enter the signal" — fixed here:
funding_rate[t] is the record whose settlement hour EQUALS bar t's open time t (the settlement made
at the start of bar t, computed from premiums sampled during the previous hour; published within
milliseconds of t, a full hour before the decision at t's close). Exact-hour match only: no as-of
fallback to an older record, so a missing record means no signal at t. The settlement at t + 1h
(computed during bar t) is NOT used: it is published a few milliseconds AFTER t's close. Universe
membership at t is applied by the engine. De-overlap: 72h per coin, first event of each cluster
(engine --dedup-hours 72).

#### Part 4 — runs
  null controls first (above), then for each of funding_carry_long and funding_carry_short:
    python -m backtest.event_study --signal <module> --dedup-hours 72 --extra-cost 0.0009
        --dump-baseline --mfe-mae --mfe-mae-hours 72 [--sub-period half1|half2]
  full train and both halves (half1 2025-08-01..2025-11-30, half2 2025-12-01..2026-03-31), each
  half from its own --sub-period run. Horizons 24h / 48h / 72h. Costs c1 = 0.0009 (fee-only) and
  c2 = 0.0015 (spread-inclusive) round trip. Seed 42.
  INFERENCE (standing rule 4c-bis, registered before the first run): the decision interval is a
  block bootstrap of the mean paired diff (event total return minus the mean of that event's matched
  baseline draws' total returns), resampling whole UTC-hours of the signal bar across coins, 2000
  iterations, seed 42, at the Bonferroni-adjusted two-sided alpha 0.05/2 = 0.025, i.e. a 97.5%
  interval. The iid interval at the same alpha is reported FOR COMPARISON ONLY; a UTC-day-clustered
  interval is DESCRIPTIVE ONLY. Known limitation, disclosed in advance: 24–72h forward windows of
  events in neighbouring hours overlap across coins, which neither hour nor day clusters fully
  capture, so the intervals may be somewhat too narrow (biasing toward PASS).
  Scoring by backtest/exp10_score.py, committed with the results.

PRE-REGISTERED THRESHOLDS (verbatim from the operator):
  POWER GATE: post-dedup n >= 300 per direction on full train, else UNDERPOWERED for that direction.
  MULTIPLICITY: two directions x three horizons. PASS requires the cluster-robust CI to exclude zero
  at a Bonferroni-adjusted alpha of 0.05/2 per direction (horizons are nested, so take the best
  horizon's CI at that alpha), AND same-sign total-return diff in both train halves at that horizon.
  PASS = total-return diff vs matched baseline > 0 at c2, meeting the above.
  CARRY-CONFIRMED (a distinct, weaker tier worth recording): the funding component alone is positive
  and exceeds costs, but the price component cancels it out — i.e. carry is real but not capturable
  with this holding rule.
  FAIL = anything else. No threshold re-tuning, no post-hoc sign-flipping, no horizon shopping.

Operationalised before any computation, per direction, at horizon h in {24h, 48h, 72h}, with "CI"
the hour-clustered 97.5% interval and "diff" the full-train mean paired diff:
  PASS at h            iff (i)  total diff − c2 > 0 AND CI lower bound of the total diff > c2 (the
                                interval of the net-of-c2 diff excludes 0);
                           (ii) total diff > 0 in BOTH halves (each from its own run).
  The direction PASSES iff its power gate passed and PASS holds at at least one h (equivalently, at
  its best horizon).
  CARRY-CONFIRMED at h iff (i)  funding-component diff − c2 > 0 AND CI lower bound of the funding
                                diff > c2;
                           (ii) funding diff > 0 in BOTH halves;
                           (iii) price-component diff < 0 (the price leg is what cancels the carry).
  The direction is CARRY-CONFIRMED iff its power gate passed, it does not PASS, and CARRY-CONFIRMED
  holds at at least one h.
  FAIL = power gate passed and neither of the above. UNDERPOWERED = post-dedup n < 300 on full
  train; no re-registration escape hatch is registered (a relaxed threshold would be a NEW
  hypothesis with its own slot). Controls failed (1b or the sign gates) -> NO VERDICT for both.
"Components" are read in the same matched-baseline frame as PASS: total diff = price diff + funding
diff, each event minus the mean of its own baseline draws.

DESCRIPTIVE ONLY (must not influence the verdict, and the log says so):
  - Decomposition per horizon: mean price return, mean funding accrued, mean total — for events and
    baseline separately. This is the finding even if the verdict is FAIL.
  - Distribution of entry-hour funding vs realised average funding over the hold (quantifies
    mean-reversion decay of the carry). Entry-hour funding = funding_rate[t], the rate the signal
    conditioned on; realised average = mean recorded rate over the accrued hours of the 72h hold;
    plus the mean rate profile by hours after the signal hour.
  - MFE/MAE percentiles at 72h (price only, log returns from entry, 1h bars, direction-aware);
    events/day before and after de-overlap; top-10 UTC-hour concentration; top-5 coin
    concentration.
  - For shorts: max adverse excursion percentiles out to the tail (p10/p5/p1/worst), since short
    loss is unbounded.
  - Funding coverage: share of events and of baseline draws with any missing funding hour, per
    horizon, split into hours missing inside the period and hours beyond its end.

A PASS makes that direction ELIGIBLE for nomination as the single holdout candidate; it does not
nominate it. CARRY-CONFIRMED does NOT confer eligibility — at most it motivates a new, separately
registered hypothesis (e.g. a hedged carry) with its own budget slot. Nomination, consuming the
single-use holdout, and any live change remain separate, explicit human decisions. Holdout
(2026-04-01 onward) untouched.

---

## Amendment 10 — 2026-11-09

Made while the holdout is still sealed. Relaxes no holdout rule. TRAIN only. No holdout data of any
kind — candles or auxiliary — has been read, and this amendment authorises none. It nominates
nothing. Written at 2026-11-09 14:41 UTC, BEFORE the engine change it specifies, before any run under
that change, and before any number its gate or its re-measurement uses had been computed.

### 10a. Provenance — read before weighing the result
This amendment was written AFTER the legacy-baseline results of experiments 4, 7 and 10 were known,
and one of them motivates it: experiment 10's post-hoc look-back diagnostic (backtest/exp10_posthoc.py,
not registered) and the operator's read-out of it. The defect, the fix, the gate that decides whether
the fix is adopted, the experiments re-measured and the decision rules applied are all fixed here
before any of them is computed, and the gate is written to be able to fail. The specification is the
operator's (quoted verbatim where marked). Two choices it left open were settled with the operator
before this text was written: how the gate's "|mean| well under 0.1%" is tested (10e, G1), and that
the excluded zone is mirrored (10c).

### 10b. The defect — the program's third baseline-validity defect
Operator's text (verbatim): "baseline draws whose forward window overlaps the event's own
defining-move window are not random with respect to the event. For down-move signals (dips, negative
funding) pre-event draws capture the run-down and depress the baseline; for up-move signals
(breakout, pullback) they capture the run-up and inflate it. The bias scales with horizon /
baseline-window ratio, so long-horizon experiments (4, 7, 10) are affected and short-horizon ones are
largely not."

Recorded beside the program's two earlier validity defects. All three were found the same way, by
asking what the number would look like if it were wrong:
  1. the ±6h event-keyed exclusion (amendment 1a): pool membership conditioned on the future, which
     removed the run-up bars and fabricated edge for up-move signals;
  2. iid inference (amendments 4b, 4c-bis): a market-wide cascade striking many coins in one UTC hour
     was treated as many independent observations;
  3. this one: the no-exclusion pool that 1a adopted keeps draws whose forward windows overlap the
     event's defining move (and the event's own forward window), so the baseline is not random with
     respect to what the signal conditioned on.

Size. Suppose an event's defining window [T − D, T] carries an excess move M relative to its pool. A
legacy draw taken uniformly within ±W then picks up M × H / (2W) of it on average when D + H <= W.
When D exceeds W, M is the excess over the last W only. Draws overlapping the event's own forward
window add a smaller bias toward the null. The factor H / 2W at the registered horizons:
  5m and 15m modes (W = 72h):   15m 0.0017    1h 0.0069    6h 0.042
  1h and 4h modes  (W = 168h):  24h 0.071     48h 0.143    72h 0.214
Experiment 10 long at 72h: the trailing 72h price change into entry was −3.25% for the events
against −1.58% for their draws, so M = −1.67%. That puts about +0.36% of its +1.36% diff on the
baseline. The post-hoc split put it near +0.4%.

### 10c. The fix — buffered two-sided baseline (engine --baseline-mode buffered)
Operator's text (verbatim): "Draw baseline bars from both sides, symmetric in expected count,
EXCLUDING any draw whose measurement window [s, s+H] intersects [t - D, t + H], where t is the signal
bar and D is the signal's declared defining-lookback (a new required field in each signal module;
e.g. funding_carry D = 72h, trend_pullback D = the EMA/ATR window, breakout_retest D = the level
lookback). Two-sided is required: a forward-only baseline is NOT acceptable — the readout already
shows the long null reads +0.35% under at-or-after comparison, i.e. forward-only carries its own
artefact from the period's downward trend. Symmetric draws cancel that trend; the buffer removes the
overlap."

Fixed here. Bar times are bar OPEN times, and entry stays at the next bar's open.
  t = the event's signal bar; s = a candidate draw's bar; b = the native bar width.
  H = the longest horizon the run computes: 6h in the 5m and 15m modes, 72h in the 1h and 4h modes.
      One draw set serves every horizon, so the longest horizon sets the exclusion.
  D = the signal module's DEFINING_LOOKBACK_HOURS (10d).
  B = D + H, the buffer. L = the timeframe's registered baseline half-window (5m/15m 3d, 1h/4h 7d).
  Exclusion, mirrored (operator's choice, 2026-11-09): every draw with |s − t| <= B is excluded, on
      both sides. This contains the operator's rule (exclude s in [t − D − H, t + H]) and extends it
      to t + D + H. The excluded zone, and hence the draws, are then symmetric about t, so a linear
      trend in the drift cancels exactly.
  Bands: before = [t − B − L', t − B) and after = (t + B, t + B + L'], with
      L' = min(L, (t − B) − S0, S1 − (t + B)). S0 is the later of the period start and the coin's
      first bar. S1 is the latest bar whose full H-window ends inside the run's data (last bar close
      − b − H). This mirror truncation keeps an event's two bands equal in length near period edges,
      listings and delistings. If L' <= 0, the event has no baseline.
  Pool: unchanged from amendment 1a (in-universe at s, inside the period, executable entry, no
      event-keyed exclusion). One addition: a draw's full H-window must lie inside the run's data, so
      no draw has a truncated exit.
  Draws: k = min(floor(K/2), n_before, n_after) from EACH band, without replacement (K = 20 gives
      10 + 10). If k = 0, the event has no baseline. Counts are equal on each side by construction.
      The RNG is keyed per (seed, coin, event) as now, with the before-band draws taken first.
The event set is identical in both modes. An event without a baseline drops out of the paired
statistics, as it already does. --baseline-mode legacy remains available and must reproduce every
earlier run exactly.

### 10d. Declared D per signal module (fixed here)
Rule: D = the longest window the signal's definition reads, back from the signal bar, as declared by
its parameters (for EMA and ATR: span × bar width). Pure data-hygiene history requirements
(min_history_*) and the engine's universe filter are not part of D.
  null_random, null_random_15m, null_random_4h, null_random_1h_long, null_random_1h_short:  0
  funding_carry_long, funding_carry_short:  72h (operator)
  trend_pullback_4h:  200h (EMA50 × 4h)
  breakout_retest_4h:  768h (the 30-day level lookback, counted from the break bar, plus up to
      12 × 4h from break to retest)
  breakout_24h:  24h
  rel_strength_btc:  732h (30-day percentile window of 12h relative returns)
  extreme_dip_5m, extreme_dip_liq:  721h (30-day z-score window of 1h returns)
  legacy_dipbuy, legacy_dipbuy_loose:  20h (the 240-candle fetch window bounds every input)
  ema_cross_15m:  5h (EMA20 × 15m)
Only the first four rows are used by this amendment. The others apply to any future buffered run of
those signals, and that run's registration may revisit them first. --defining-lookback-hours may
override D ONLY for modules declaring D = 0 (the nulls), to run a null at another signal's geometry.
The override is recorded in the run's metadata and output tag.

### 10e. Validation gate — decides whether the fix is adopted at all
Operator's text (verbatim): "Run null_random (5m), null_random_4h, null_random_15m,
null_random_1h_long and null_random_1h_short under the new baseline. EVERY total-return diff must
straddle zero at every horizon with |mean| well under 0.1%. If any null reads materially non-zero,
the design is wrong — report it and stop rather than adopting a baseline that fabricates a different
artefact. Also report each null under the OLD baseline side by side so the change is visible."

Operationalised with the operator before any number below was computed. A named null cannot test
|mean| < 0.1% at 24–72h. Its noise comes from the random events' own returns, which no baseline
change touches; the hour-clustered SE there is 0.14–0.19% under the legacy baseline. So the |mean|
test is made exact (G1), and the named nulls keep the straddle test (G2).

G1 — exact design bias, gating. For a configuration (timeframe, direction, funding accrual,
horizons, D, period) and a design X in {legacy, buffered}:
    bias_X(h) = mean over eligible bars t of [ r_h(t) − E_X[ b_h(t) ] ]
  eligible t: every pool bar (the amendment-1a pool: in-universe, inside the period, executable
    entry) with a valid own return at h and a non-empty baseline under X. These are the bars a
    random-entry null could fire on.
  r_h: the position's return at h as the engine measures it (direction-adjusted log price return,
    plus hour-by-hour funding where the configuration accrues it).
  E_legacy[b_h(t)] = the mean of r_h over the pool bars within ±W of t (what K uniform draws
    estimate).
  E_buffered[b_h(t)] = (the mean of r_h over the before band + the mean over the after band) / 2.
  Computed over all coins with the engine's own loaders, universe mask, entry and return functions.
  There is no resampling and no de-overlap, so each configuration, design and horizon gives one exact
  number with no event noise and no draw noise.
  Configurations:
    5m  long, no funding, 15m/1h/6h, D = 0 (null_random's mode), full train;
    15m long, no funding, 1h/6h, D = 0 (null_random_15m's mode), full train;
    4h  long, no funding, 24h/48h/72h, D in {0, 200h, 768h}, full train, half1 and half2;
    1h  long, funding, 24h/48h/72h, D in {0, 72h}, full train, half1 and half2;
    1h  short, funding, 24h/48h/72h, D in {0, 72h}, full train, half1 and half2.
  PASS iff |bias_buffered(h)| < 0.05% for every configuration and every horizon. bias_legacy is
  computed and reported beside it, but does not gate.
G2 — named nulls, gating. Each named null is run with --baseline-mode buffered at its own D = 0.
  The controls of the re-measured experiments are also run at that experiment's D:
    null_random                  as recorded, + --dump-baseline                          D = 0
    null_random_15m              --dedup-hours 6 --extra-cost 0.0009 --dump-baseline      D = 0
    null_random_4h               --dedup-hours 72 --dump-baseline                         D = 0, 200h
    null_random_4h               --dedup-hours 48 --extra-cost 0.0009 --dump-baseline     D = 0, 768h
    null_random_1h_long, _short  --dedup-hours 72 --extra-cost 0.0009 --dump-baseline     D = 0, 72h
  PASS iff, for every run and every horizon, the hour-clustered CI95 (2000 iterations, seed 42) of
  the total-return diff straddles 0. Each null's |mean| is reported against 0.1% but does not gate.
  It is shown beside the same null under the legacy baseline, with the change between them. Where
  the recorded legacy run has no baseline dump (null_random; null_random_4h --dedup-hours 72), it is
  re-run with --dump-baseline and must reproduce the recorded counts and diffs exactly.
Decision: if G1 and G2 both PASS, the buffered baseline is ADOPTED. It becomes the engine default for
every future run, and 10f proceeds. If either fails, the fix is NOT adopted: the failing
configuration is reported, legacy stays the default, and nothing in 10f is run.
Order: the null runs and the G1 computation come first. The gate report
(backtest/output/amend10_gate.txt) is written and read before any signal runs under the buffered
baseline. Amendment 1b also applies: after the change, null_random, null_random_4h and
null_random_15m must reproduce their recorded runs exactly under --baseline-mode legacy.

### 10f. Re-measurement — only if 10e adopts the fix. TRAIN only.
Each experiment runs under --baseline-mode buffered with its own registered flags plus
--dump-baseline, and is scored by its registered decision rule, unchanged:
  Experiment 10 (amendment 9b): funding_carry_long and funding_carry_short, D = 72h,
    --dedup-hours 72 --extra-cost 0.0009 --dump-baseline --mfe-mae --mfe-mae-hours 72, full train,
    half1, half2. PASS at h in {24h, 48h, 72h} iff total diff − c2 > 0, the hour-clustered CI97.5
    lower bound of the total diff > c2, and the total diff > 0 in both halves. CARRY-CONFIRMED as
    registered. The CI is at the registered Bonferroni alpha 0.05/2.
  Experiment 4 (amendment 1c): trend_pullback_4h, D = 200h, --dedup-hours 72 --dump-baseline, full
    train, half1, half2. PASS iff, at 48h or 72h, the net-of-c2 diff > 0 with CI95 excluding 0
    (CI95 lower bound of the raw diff > c2) and the raw diff > 0 in both halves. The registered
    "same-sign raw diff in both halves" is read, as for experiments 7 and 10, as positive in both.
    Experiment 4 was registered before standing rule 4c-bis and scored with the engine's iid CI95.
    Per that rule and the operator's instruction, its CI95 is read here as hour-clustered (2000
    iterations, seed 42), with the iid interval beside it. Its legacy side is re-run with
    --dump-baseline so that both sides get the same clustered inference. That re-run must reproduce
    the recorded runs 20260728_104532Z, _104537Z_half1 and _104548Z_half2 exactly.
  Experiment 7 (amendment 7a): breakout_retest_4h, D = 768h, --dedup-hours 48 --extra-cost 0.0009
    --dump-baseline, full train, half1, half2. PASS iff, at 24h or 48h, the hour-clustered CI95 lower
    bound of the raw diff > c2 and the raw diff > 0 in both halves. Legacy side: the recorded runs
    20261103_035509Z. The descriptive sensitivity grid is not re-run.
  Power gates as registered (post-dedup n >= 300 on full train). The paired n under each baseline
  (events that have a baseline) is reported beside it. The buffered bands cost events near period
  edges, most for experiment 7, whose buffer is B = 840h.
Report: old (legacy) and new (buffered) side by side for every cell: paired n, diff, the clustered CI
at the registered alpha, net at c1 and c2, and both halves. For each experiment, state whether the
verdict changes.
Status of the result: once the fix is adopted, the corrected re-measurement is the record for these
experiments' verdicts and eligibility, just as amendment 1a made the recomputation of experiment 1
the record. A verdict reached under the legacy baseline may be cited only together with its
corrected re-measurement. The legacy results stay in the experiments log as history. The
re-measurement consumes no budget slot (same hypotheses, corrected measurement).

### 10g. Experiments not re-run — 1, 2, 3, 5, 6, 8, 9 (5m and 15m modes)
Operator's text (verbatim): "Short-horizon experiments (1, 2, 3, 5, 6, 9) need not be re-run, but
say so explicitly and give the reasoning from the horizon/window ratio." Experiment 8
(legacy_dipbuy_loose, 5m, 1h/6h) is in the same position and is treated the same way.
Reasoning: the legacy bias is about M × H / (2W) (10b). At these experiments' decision horizons the
factor is at most 0.042 (6h against W = 72h). That is a fifth of the 72h factor (0.214), and under a
third of the 48h factor (0.143), of the 1h and 4h modes. Its sign is known:
  - For the dip signals (experiments 1, 5 and 8, and both of experiment 6's populations), pre-event
    draws depress the baseline. The correction therefore LOWERS their diffs and cannot turn their
    FAILs into PASSes.
  - For the up-move signals (2, 3, 9), it RAISES their diffs, by at most M × H / (2W).
Descriptive check, registered here and computed after the gate, with no decision weight. For each of
the seven experiments: M = the events' mean trailing log price change into entry over min(D, W),
minus the same quantity averaged over each event's legacy ±W pool. The implied correction
M × H / (2W) at each decision horizon is set against that experiment's margin to its PASS bar.

### 10h. Code
- backtest/event_study.py gains three flags:
  - --baseline-mode {legacy, buffered}: default legacy until 10e adopts the fix, then buffered;
  - --defining-lookback-hours: D = 0 modules only;
  - --out-tag: labels the legacy re-runs, so earlier scorers' newest-run selection is undisturbed.
- Run metadata records the mode, D, B and L. Buffered output directories carry a _bufD<D>h tag, and
  buffered dumps add a `side` column (−1 before, +1 after). Legacy outputs stay byte-identical.
- Every signal module declares DEFINING_LOOKBACK_HOURS.
- backtest/baseline_bias.py computes G1. backtest/amend10_score.py writes the gate report and the
  re-measurement report.
- Tests cover:
  - the buffered geometry: no draw within B, equal counts per side, mirror truncation, and no
    baseline when a band is empty;
  - legacy mode unchanged;
  - every module declares D;
  - the exact bias equals a brute-force average on synthetic data.

---

## Amendment 11 — 2026-11-09

Made while the holdout is still sealed. Relaxes no holdout rule. TRAIN only: no holdout-period data of
any kind is read, and every loader cuts at 2026-04-01 at read time. It nominates nothing. Written at
2026-11-09 16:56 UTC, before any code, placebo run or measurement of the design it specifies. It was
written after the legacy results of experiments 4, 7 and 10, amendment 10's failed gate and its 10g
check were known. The operator specified it, reviewed a draft, and settled its open choices before
this text was appended.

### 11a. Reasons
- Within the same coin, removing the look-back overlap means drawing the baseline at least D + H
  before the event (and at least H after; D + H on both sides when mirrored). Amendment 10 showed
  that in this train window that distance alone fabricates a bias larger than the one it removes:
  −0.27% at 72h for random 1h longs with D = 0 even on full-length bands, against −0.07% for legacy
  on the same events. That does not prove no same-coin design could work; it is why this amendment
  leaves that family.
- 10g's correction M × H / (2W) is not reliable at 24–72h, for three reasons:
  (i) M's reference, the pool's mean trailing move, overlaps the event's own run-in. That shrinks M
      by the factor (1 − m/(2W)), with m = min(D, W): 1/6 when m = 24h and W = 3d, 1/2 when D ≥ W.
      This holds whatever the run-in's shape inside the m window, and at every horizon; the 10g
      erratum in the experiments log restates 10g with it. Separately, when the trigger's dependence
      on the past runs beyond the declared D (D < W), M over D misses part of the reachable run-in.
      That understates the correction and affects only descriptive uses (10g, 11f's cross-check).
  (ii) The event's own forward effect also enters a same-coin baseline, through every draw whose
      window contains the effect: draws starting in the H before entry as well as those starting
      inside the event's window. If the effect persists through t + W, the baseline contains
      H/(2W) of it whatever its timing inside [t, t + H]: 0.071, 0.143 and 0.214 at 24h, 48h and
      72h. If it fully reverses before t + W, the share is zero; if the reversal overshoots, it is
      below zero.
  (iii) When H is a large fraction of W, the oldest part of the run-in is only partly reachable, so
      uniform capture overstates it there.
- An iid placebo with the real triggers does reproduce the look-back artefact, because the triggers
  select synthetic run-ins and legacy pre-event draws capture them. What it lacks is this window's
  multi-day drift variation (what broke amendment 10) and its cross-sectional structure. The placebo
  below keeps the real market path.
- A baseline taken from other coins over exactly the event's own window [entry, entry + H] has no
  same-coin look-back channel. Its remaining risks:
  - exposure to the market factor (11e tests it);
  - exposure to factors a one-factor placebo cannot see, such as size, liquidity or sector (the
    liquidity-matched reading of 11f);
  - other coins firing the same signal at or shortly before the event (11b);
  - in the fallback, a beta estimated over the run-in (11c);
  - the gap between log and simple returns, which no longer cancels when the event coin and its
    basket differ in volatility (11c-bis).

### 11b. Primary design — same-time cross-sectional baseline (engine --baseline-mode xs)
For an event of signal S on coin c, with signal bar t and entry T (the open of the first bar after t,
unchanged), at each registered horizon h:
  r_c(T, h)   the position's return under the engine's existing entry and exit rules. Direction-
              adjusted, plus funding accrued hour by hour where the experiment accrues it
              (experiment 10, and the inversions of 11g). It is computed in both return spaces of
              11c-bis.
  b_c(T, h)   the equal-weight mean of r_j(T, h), in the same space and direction, over every coin
              j ≠ c that at the same decision time:
              (i)   is in the point-in-time universe (rolling 24h quote volume ≥ $500k as of t's
                    close, the event's own rule);
              (ii)  has an entry under the event's rule: its first bar after bar t opens within the
                    entry-gap tolerance of t's close, at a positive price;
              (iii) has a valid return at h under the same exit rule;
              (iv)  is not itself firing S at bar t (in-universe, before de-overlap). Same-bar
                    co-firers are excluded so the event's own condition and effect stay out of its
                    baseline.
              For a short signal every r_j is a short's return, with a short's funding.
  diff        r_c − b_c. An event with fewer than 20 baseline coins at h has no baseline at h.
Missing data: the existing exit rule (last close at or before T + h, valid only within h/2 of it)
applies to the event and every baseline coin alike.
Delistings: a coin whose data stops for good inside the train window (its last train bar is before
2026-03-31 23:00) is settled at its last close whenever [T, T + h] runs past that bar, events and
baseline coins alike, with funding accrued up to it. 11 coins delist inside train: REQ, OGN, STG,
kDOGS (2025-08-04), MKR, NEIROETH, OMNI, LAUNCHCOIN, AI16Z, FXS, OM. The end of the train window is
not a delisting: windows crossing 2026-04-01 keep the existing rule, and nothing past it is read.
Reported, not gating, per experiment and horizon:
  - the number of event and baseline positions settled at a delisting;
  - the share of baseline weight from coins on which S fired (in-universe, before de-overlap) at
    any bar in (t − h, t), i.e. the dilution that remains;
  - for events left with fewer than 20 baseline coins: their count and the share of the legacy diff
    they carried, with 2025-10-10 shown separately.
Everything else (universe threshold, entry convention, horizons, de-overlap, costs) is each
experiment's registered setting. Legacy and buffered stay available and unchanged.

### 11c. Pre-registered fallback — beta-adjusted (--baseline-mode xs-beta), only if 11b fails 11e
  diff = r_c − β_c × b_c, with b_c as in 11b. For a total return, β_c multiplies the baseline's total.
  β_c = (2/3) × OLS slope + 1/3, i.e. shrunk toward 1. The slope is c's UTC-daily log returns
  regressed on the leave-one-out equal-weight daily log return of the in-universe coins. It is
  estimated over the 30 days that end where the defining window starts, [t − D − 30d, t − D), with
  D the signal's DEFINING_LOOKBACK_HOURS, so neither the run-in nor anything later enters it. It
  needs at least 20 daily observations; otherwise β_c = 1 (counted). The design estimates β_c from
  the data it is given, real or synthetic, using pre-entry data only.

### 11c-bis. Return spaces
The engine's returns are log returns. Against a cross-sectional basket of different volatility, a
log diff understates a long's simple-return P&L relative to the basket by about
(σ²_event − σ²_basket)/2, and overstates a short's by the same amount. At 72h on thin coins that can
exceed c2. Every diff is therefore computed in both spaces:
  log      the engine's definition: direction-adjusted log price return, plus funding.
  simple   P&L as a fraction of entry notional. A long's price return is exit/entry − 1 and a
           short's is 1 − exit/entry, plus funding. The basket is the equal-weight portfolio of its
           coins' simple returns.
  - A reading meets its rule only if it does so in BOTH spaces.
  - Hedged and unhedged readings use simple returns, since that is the P&L.
  - The log-minus-simple gap is reported in every cell.

### 11d. Inference
  - Registered: the hour-clustered block bootstrap of the mean paired diff, 2000 iterations, seed
    42, at each experiment's registered alpha, with de-overlap as registered.
  - Also, because events in different hours with overlapping windows share factor shocks: a block
    bootstrap over consecutive non-overlapping blocks of length h by entry time, aligned to the
    period start, at the same alpha, 2000 iterations, seed 42. Known limitation, disclosed in
    advance: neighbouring blocks still overlap, so this interval can also be somewhat narrow.
  - Screen status (11h) requires the rule to be met under both intervals, in both return spaces.

### 11e. Gate — placebo data only
No real signal is scored under 11b or 11c before that design passes this gate.
Placebo world (built once per seed, with one coin in memory at a time):
  m(τ)      the equal-weight mean of the real 1h log returns of the coins in the universe at τ.
  β_c       c's daily beta: the OLS slope of its real UTC-daily log returns on the daily sum of m,
            over the train window. It is daily because 1h betas of thin coins are biased toward
            zero by stale prices. Used only to build the placebo; the design under test never sees
            it.
  σ_c(d)    the SD of c's real 1h residuals (r − β_c m) on UTC day d, or c's whole-window residual
            SD if it has fewer than 6 hours that day.
  Synthetic 1h log return of c at τ: β_c m(τ) + ε, with z iid N(0, 1) keyed by (seed, coin), in two
  worlds:
    log null      ε = σ_c(d) z            zero-mean log shocks; gates the log diff
    simple null   ε = σ_c(d) z − σ_c(d)²/2   zero-mean simple shocks; gates the simple diff
  No predictability in either world, by construction.
  Bars exist only where c has real 1h bars, so real listings, gaps and delistings are kept. 1h OHLC
  comes from 12 Brownian-bridge sub-steps per hour, and 4h bars are aggregated from those 1h bars on
  the real 4h lattice. Volumes are real throughout (5m for the universe, native volume for
  triggers), so universe membership is the real one.
Geometries:
  experiment 4   the real trend_pullback_4h code on synthetic 4h bars; de-overlap 72h; 24/48/72h.
  experiment 7   the real breakout_retest_4h code (locked PARAMS) on synthetic 4h bars with real 4h
                 volume; de-overlap 48h; 24/48h.
  experiment 10  APPROXIMATION, since funding is not simulated; price only.
                 - Long fires at closed 1h bar t iff c's synthetic trailing-72h log return ≤ q_L
                   and an independent uniform draw < p_L.
                 - Short fires iff that return ≥ q_S and a draw < p_S.
                 - Coin in-universe; de-overlap 72h; 24/48/72h.
                 - (q, p) are calibrated per world on seed 0 to match the real runs, then fixed: the
                   post-dedup count and the events' mean trailing-72h price change into entry (long
                   3,139 and −3.25%; short 970 and +2.62%).
                 - Seed 0 is used only for this calibration, never in the gate.
  Synthetic vs real event counts and mean pre-entry moves are reported per geometry and world.
Variance reduction: control variates, known exactly in the placebo, with mean zero given everything up
to entry.
  log world: each position's return = β_c × (m over its realised window) + S_c, where S_c is the sum
  of its synthetic shocks over that window. The gate subtracts from each diff
  S_event − Σ w_j S_j, with w_j the design's baseline weights (β_c-scaled under 11c).
  simple world: a position's simple return = exp(β_c M) − 1 + exp(β_c M)(exp(S_c) − 1), with M the
  market log return over its window. The gate subtracts exp(β M)(exp(S) − 1) for the event, minus
  the same design-weighted terms for its baseline.
  Expectations are unchanged. Raw and adjusted values are both reported.
Statistic: for geometry g, horizon h, world w and seed s, A(g,h,w,s) is the mean adjusted diff over
that seed's events. The gate CI for (g,h,w) is the 95% t-interval of A over the gate seeds. Seeds are
independent replications given the real market path.
Seeds: an internal pilot runs seeds 1–5 in both worlds, which fixes the variance. Then
S = min(30, max(5, ceil((t(0.975,4) × SDmax / 0.025%)²))), where SDmax is the largest across-seed
SD of A over all (g,h,w) in the pilot. Seeds 6..S are then run, and the decision uses seeds 1..S. If
S = 30 cannot fit the CI inside the band, the design fails; seeds are not added.
PASS iff, in BOTH worlds, at every registered horizon of every geometry, the gate CI lies entirely
inside (−0.05%, +0.05%).
Sanity: the same construction with β_c = 1 for every coin, seeds 1–5, both worlds. Its adjusted CI
must lie inside ±0.05% at every (g,h,w). A sanity failure is an implementation fault: it is fixed,
the placebo is re-run before the gate is read, and the log records it.
Reported, not gating:
  - G1 on real data: amendment 10e's exact random-entry bias, computed without the co-firer rule
    (random entry has no signal). For an equal-weight leave-one-out design it is identically zero,
    so it checks bookkeeping only.
  - The named nulls on real data under the adopted design, beside legacy, in both spaces.
Decision:
  - If 11b passes the gate and the sanity run, 11b is adopted.
  - Otherwise 11c is gated on the same seeds and synthetic worlds, and adopted if it passes. The
    harness computes both designs' statistics in one pass, but 11c's are written to a separate file
    that is read only if 11b fails.
  - If both fail: stop and report. No third design without the operator.
Lock: the adopted design's code and the gate report are committed before any real signal is scored
under it.

### 11f. Measurement — only after 11e adopts a design and it is locked
Re-measured under the adopted design, on full train and both halves, with each experiment's
registered flags, horizons, decision rule and alpha unchanged:
  experiment 4   amendment 1c; decision at 48h/72h; CI95 read hour-clustered, as in amendment 10f.
  experiment 7   amendment 7a; 24h/48h; CI95 hour-clustered.
  experiment 10  long and short; amendment 9b; 24h/48h/72h; CI97.5 hour-clustered; total return.
Old vs new are shown side by side in both spaces. Old means the legacy readings: experiment 4 re-run
under legacy with --dump-baseline (it must reproduce its recorded runs exactly); experiments 7 and 10
from their recorded dumps.
The recorded verdicts are NOT rewritten. The new numbers are new readings under a corrected
instrument, with the status in 11h.
Reported in every cell, beside the registered criterion:
  - the event return net of c2 (unhedged, simple);
  - the diff net of 2 × c2 (hedged, simple: long the coin, short the basket); under 11c, net of
    (1 + β_c) × c2. Both are floors, since the basket is ~97 coins;
  - the log-minus-simple gap;
  - the H-block CI beside the hour-clustered one.
Liquidity-matched reading, registered use: the baseline is restricted to the other eligible coins in
the event coin's tercile of 24h quote volume at t, with terciles taken over the universe at t. It
needs at least 10 such coins; otherwise there is no reading (counted). If a reading meets its rule
under the adopted design but the liquidity-matched reading has the opposite sign or less than half
its magnitude, it is flagged "liquidity-sensitive" and is not nominated without a separate
registration.
Descriptive cross-check: 10g's formula applied to experiments 4, 7 and 10 against (new − old), both
as registered in 10g and with 11a(i)'s reference correction. New − old also contains drift and beta
differences between the two baselines, so agreement is rough by construction.

### 11g. New hypotheses, registered now — short-side inversions of experiments 4 and 7
trend_pullback_4h_short takes budget slot 11 and breakout_retest_4h_short slot 12. Each keeps its
registered trigger, de-overlap and horizons, with DIRECTION = short. Its registered criteria apply
with the sign flipped: the short's own diff against the same-direction (short) baseline must meet
them.
  experiment 4 short   PASS iff, at 48h or 72h, the CI95 lower bound of the diff > c2 and the diff
                       > 0 in both halves; power gate n ≥ 300.
  experiment 7 short   PASS iff, at 24h or 48h, the CI95 lower bound > c2 and the diff > 0 in both
                       halves; power gate n ≥ 300.
  - Return: total return, i.e. price plus funding accrued hour by hour (a short receives or pays
    it), with the price-only reading beside it.
  - Both spaces and both intervals (11c-bis, 11d), as for every reading.
  - Measured only under the design 11e adopts, never under legacy or buffered.
Status:
  - Both inversions were generated from this train data, after experiments 4 and 7 had failed in the
    long direction. A train PASS is a screen only: it makes the inversion eligible for nomination,
    and the holdout is the test.
  - Under a same-direction cross-sectional baseline, a short's log price diff is exactly minus the
    long's. Each inversion is therefore the re-measured long statistic read with the opposite sign,
    apart from funding and the simple-space gap. It is not independent evidence.

### 11h. Multiplicity and status
  - The two inversions are new hypotheses in slots 11 and 12. The program's count of scored
    variants rises from 10 to 12.
  - The four re-measurements consume no slot: same hypotheses, corrected instrument. They are
    second looks, so a re-measured reading that meets its rule is NOT a clean pre-registered PASS.
    It is labelled "meets its rule under the corrected instrument" and has screen status, like the
    inversions.
  - Screen status requires the rule to be met in both return spaces and under both intervals.
    Liquidity sensitivity (11f) restricts nomination further.
  - Nomination remains an explicit human decision. Recorded verdicts stand.

### 11i. Practical
  - A forward-return panel, built in one pass over the coins with one coin in memory at a time, per
    native timestamp and coin:
    - universe flag and entry validity;
    - r(T, h) per registered h, direction and space (price, plus long and short funding accrual on
      the 1h panel);
    - realised exit time, a delisting flag and the 24h quote volume.
    That is about 1,464 × 204 rows on the 4h grid and 5,856 × 204 on the 1h grid. The same builder
    serves the real data and every placebo seed.
  - Runtimes are estimated before running. Anything expected to exceed an hour waits for the
    operator. A job killed by the host is not restarted without asking. Engine runs go one process
    at a time.
  - The write-up is appended to docs/backtest_experiments.md, together with a dated erratum to 10g:
    with 11a(i)'s reference correction, the 6h underperformance of experiments 2 and 3 essentially
    disappears. New commits only.
