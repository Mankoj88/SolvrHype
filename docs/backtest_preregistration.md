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
