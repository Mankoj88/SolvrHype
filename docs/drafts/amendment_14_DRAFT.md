# DRAFT — Amendment 14 (not registered; nothing run)

Draft of 2026-12-11 for the operator's review. Bracketed items [Qn] are open design questions.
Nothing in this file is binding until it is appended to docs/backtest_preregistration.md.
TRAIN only: no data dated 2026-04-01 or later is read, from any source, before stage 3 is approved.

## 14a. Hypothesis and departures
HYPOTHESIS: some combination of 2–4 standard technical conditions [Q3], used as a long-only entry
filter on 1h bars, raises the net expectancy of a fixed barrier trade (stop −2%, take-profit +3%,
time stop 7 days) above zero and above a matched random-entry baseline.

DEPARTURES, stated so they cannot be missed:
1. Same data as amendment 12. A12 searched 122 technical systems (EMA, Donchian, MACD, RSI, Bollinger,
   SuperTrend, PSAR, TSMOM, ADX filters) on the SAME point-in-time Binance top-10 universe over the
   SAME window E = [2020-09-01, 2026-04-01), and its per-half results were read. Both stage-1 and
   stage-2 windows below are therefore already examined with overlapping indicators. Stage 2 is a
   check, not a clean validation; only stage 3 is out of sample. [Q2]
2. Exits. A12 excluded TP/SL to keep them out of N. Here the geometry is fixed in advance (one
   geometry, not searched); it is not a dimension of N.
3. Metric. Primary statistic: net expectancy per trade (handles time-stop exits and costs exactly).
   The take-profit-first rate is a registered condition, not the test statistic. [Q4]
4. Holdout memory (as A12 departure 5): the operator has watched the market through part of the
   holdout; a pass is weaker than a clean out-of-sample test.

## 14b. Trades
- Signal at a 1h bar close (UTC lattice); 4h conditions use the last 4h bar closed at or before that
  time. Entry at the next 1h open. Long only; no short outcomes are computed. [Q9]
- One position per coin; a signal while that coin's position is open is ignored.
- Exit: first touch of entry × 0.98 (stop) or entry × 1.03 (take-profit) on 5m bars after entry;
  if both are touched in one 5m bar, the stop counts first. Fill at the barrier price, or at the 5m
  open if that open is already beyond the barrier (gap). [Q13] Otherwise exit at the 5m open
  7 × 24 h after entry.
- Membership: entries only while the coin is a member (A12 12c). A position open when the coin
  leaves the top 10 runs to its own exit; [Q8] a data stop closes it at the last 5m close.
- Costs per side: HL taker 0.045% + slippage 0.020% (BTC, ETH) or 0.040% (others), on notional;
  stage 2 also at 2×. Funding: A12 12b series (HL where it exists, else Binance), charged per
  settlement while open.
- BREAK-EVEN (all trades hitting a barrier): p* = (2 + c + f) / 5 with c the round-trip cost in %
  and f the funding paid in %: 42.6% (BTC/ETH, f = 0) to 43.4% (others, f = 0); about 43.2–44.6%
  with 0.03–0.06% funding per trade. The exact per-candidate break-even is computed from its own
  cost mix, funding and time-stop exits, and reported.
- REFERENCE: a driftless log-price hits +3% before −2% with probability 40.6%. The geometry adds
  nothing by itself; any edge must come from the filter (or from drift, which the baseline removes).

## 14c. Universe and data
- Universe: A12's point-in-time monthly top 10 (members.csv: 94 symbols, 670 member-months in E,
  213 spells, 5 delisted), unchanged.
- Signals: A12's Binance 1h klines (already on disk, train only); 4h aggregated as in A12 12b.
- Barrier path: Binance USDT-M 5m klines, NEW download, per member spell from spell start to spell
  end + 7 days, capped at 2026-03-31 23:59:59.999 UTC. REST fapi/v1/klines (A12 confirmed delisted
  symbols are served) behind a guard identical to download_binance.guard(); rows at/after the cutoff
  are dropped in memory and counted (must be 0). Size: ≈ 6.2 M rows, ≈ 4,200 requests, ≈ 250 MB.
- Quality report before any result: missing 5m bars per spell, OHLC violations, 5m vs 1h
  consistency (5m aggregated to 1h must equal the 1h klines).
- Venue check (optional, report-only [Q12]): the same rules on HL Reservoir agg/5m, read through the
  row filter timestamp < 2026-04-01, 2025-07-31 .. 2026-03-31.

## 14d. Search space (fixed now) and N
Conditions (standard parameters; each a state at the signal bar close):
- TREND (on 1h or 4h — 20 conditions): EMA20 > EMA50 / < ; close > EMA200 / < ; ADX(14) > 25 / < 20;
  SuperTrend(10, 3) up / down; Donchian(20) position in top third / bottom third.
- MOMENTUM (1h — 12): RSI(14) < 30 / 30–50 / 50–70 / > 70; MACD(12,26,9) histogram > 0 / < 0 /
  bullish cross within the last 3 bars; ROC(12) > 0 / < 0; Stochastic(14,3,3) %K < 20 / > 80 /
  bullish %K–%D cross below 20.
- VOLATILITY (1h — 9): ATR(14)/close percentile over the trailing 90 days < 33 / 33–67 / > 67;
  Bollinger(20, 2) %B < 0 / 0–0.5 / 0.5–1 / > 1; band-width percentile (90 days) ≤ 20 / ≥ 80.
- VOLUME (1h — 4): volume z-score(20) > 1.5 / < −0.5; OBV 20-bar slope > 0 / < 0.
A combination takes at most one condition per family and 2–4 conditions.
N = 692 (2) + 4,272 (3) + 8,640 (4) = 13,604. [Q3, Q6]
Alternatives: all families on 1h or 4h: 89,704; 1h only: 7,114; up to 3 conditions: 4,964;
a fifth family (BTC context, 4 states) to allow 5 conditions: 68,200.
CAP: N ≤ 13,604 as registered; nothing is added after results.
EFFECTIVE N: estimated BEFORE any outcome is computed, from the overlap of the combinations' entry
sets only (Li–Ji eigenvalue count on a seeded random sample of 2,000 combinations). Expected
somewhere between a few hundred and a few thousand.
NEIGHBOURS (veto-only, not in N): each threshold one step either way (RSI edges ±5, ADX 20/30 and
15/25, z-score 1.0/2.0, percentiles ±10, Stochastic 15/25 and 75/85, MACD cross window 2/4).

## 14e. Evaluation
- Per coin and 1h bar: the barrier outcome, holding time and net return of a long entry (one pass
  over 5m data). Each combination is a mask over those bars, then the one-position-per-coin rule is
  applied BEFORE any count or statistic, at every stage (overlapping bar-level outcomes are not
  independent trades).
- Inference is clustered by ISO week across all coins (the ten coins' daily returns have a
  participation ratio of about 2, so same-week trades are not independent).
- MATCHED BASELINE: the unconditional expectancy and TP-first rate of all bars (with the same
  one-position rule), reweighted to the combination's coin-month trade mix. [Q7]

## 14f. Stage 1 — discovery, [2020-09-01, 2024-07-01)
PASS iff all hold:
1. Net expectancy > 0 and > the matched baseline, significant under Benjamini–Hochberg at q = 0.10
   across all N, one-sided p-values from week-clustered t-statistics of (trade net return − matched
   baseline). [Q5]
2. TP-first rate > its own break-even and > the matched baseline rate.
3. ≥ 300 trades after the one-position rule.
4. Net expectancy > 0 in each half ([2020-09-01, 2022-08-01) and [2022-08-01, 2024-07-01), split at day floor(1,399/2)).
5. No neighbour's net expectancy changes sign.
KEEP: at most 20, ranked by the one-sided 95% lower confidence bound of net expectancy per trade
(week-clustered), ties by trade count.

## 14g. Stage 2 — check, [2024-07-01, 2026-04-01), the ≤ 20 only
PASS iff: net expectancy > 0 (Holm across the candidates, one-sided 5%, week-clustered); TP-first
rate > break-even; net expectancy > 0 at 2× costs. If none passes, the stop rule applies.

## 14h. Stage 3 — holdout, one candidate, only with the operator's explicit approval
[2026-04-01, the latest complete ISO week at approval]. PASS iff TP-first rate > break-even
(one-sided 5%, week-clustered) AND net P&L > 0. Fetched behind --i-am-evaluating-the-holdout.

## 14i. Detectable effects (planning values; the scorer recomputes them from real trade counts and
design effects before any outcome is printed)
TP-first rate needed against a 43.4% break-even:
- stage 1 (BH worst case, one discovery, N = 13,604, z = 4.33): 300 trades → 55.8% (61% with design
  effect 2); 2,000 trades, design effect 2 → 50.2%;
- stage 2 (Holm over 20, z = 2.81): 500 trades → 52.2%; 2,000 → 47.8% (design effect 2);
- stage 3 (one-sided 5%): 360 trades, design effect 2 → 49.5%; power at a true 46% is 17%, at 48% 34%.
The holdout can reject a broken candidate; it cannot confirm a working one.

## 14j. Weekly reporting (every stage, every surviving candidate)
25% of equity per position, at most 4 at once, equity NOT compounded within a stage [Q10]; when more
than 4 signals are open, earlier signals win, ties by the coin's monthly volume rank. Weekly P&L,
share of profitable weeks, worst week, max drawdown, longest losing streak (weeks), trades per week;
the same in R units (1R = loss at the stop incl. costs = 25% × (2% + 0.13–0.17%) ≈ 0.53–0.54% of equity).

## 14k. Engine gates (before any real outcome is read)
1. Causality: masks and outcomes on data truncated at 20 random cuts equal the full-data ones.
2. Barrier unit tests: same-bar stop-first, gap fills at the open, time stop, membership exit.
3. Accounting: net = price − costs + funding per trade to 1e-12.
4. Null world (A12 12k.4 method on 5m bars, 10 seeds, zero costs and funding): every combination's
   TP-first rate within ±4 SE of the driftless-walk value measured on the same resampled paths.

## 14l. Stop rule, budget, practical
- If no candidate passes stage 2: the indicator-combination hypothesis is closed for this geometry
  and these markets; no new indicators, thresholds or exits on this data without a new amendment.
- Budget: one slot; internal multiplicity N = 13,604 under stage 1's BH control.
- Runtime (estimates; re-timed once code exists; anything over an hour waits for the operator):
  data ≈ 25–35 min (resumable, offered for the operator's terminal); engine gates ≈ 15–25 min;
  outcomes ≈ 3 min; stage 1 ≈ 1–5 min; stage 2 < 5 min. Peak memory ≈ 1–2 GB (one symbol's 5m
  history at a time; masks ≈ 50 MB). One process at a time; a killed job is not restarted unasked.
