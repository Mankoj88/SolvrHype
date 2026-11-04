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
