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
