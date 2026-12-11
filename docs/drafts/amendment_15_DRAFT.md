# Amendment 15 — DRAFT v2 (not registered; nothing run)

This version folds in the operator's answers to Q1–Q10 and their corrections (2026-12-11).
Three points marked [R1]–[R3] are the assistant's proposed resolutions of conflicts with the locked sections or with the text itself. They wait for the operator's approval before registration.

## 15a. Question, status, departures
QUESTION. Over the train window, would a delta-neutral funding carry on Hyperliquid have earned more than max(HLP, 0) over the same months, after all costs and USD 11 per month of VPS cost? The carry is long spot plus short perp on the same asset. And at what capital does it break even?

This is an economic feasibility check of ONE fixed configuration:
- N = 1. No parameter, indicator, threshold or exit search.
- Amendment 14 stays closed under its stop rule 14l.

The amendment has three stages:
- Stage 0 is a can't-pass bound that can only stop the amendment.
- Stage 1 is the primary configuration, run only on the operator's word.
- A holdout evaluation happens only with the operator's explicit approval, under the LOCKED holdout pass criteria: same sign, and magnitude at least 50% of the train magnitude, on this amendment's primary metric (net P&L after costs and VPS minus max(HLP, 0) × K). Nothing here relaxes them.

DEPARTURES:
1. The metric is net P&L on total capital against an HLP hurdle, not the locked default metric.
2. Context figures (report only) use data before the locked TRAIN start of 2025-08-01: each pair's own longest window, and perp funding from 2023-05. This is as A12 and A14 did, and it is never a pass input. [R2]
3. The pair list is fixed by asset identity (15c), not by the bot's live volume filter. The liquidity rule is applied point in time. [R1]

## 15b. Holdout and data hygiene (overrides everything below)
- **Account data is off limits.** The operator's account was first funded on 2026-05-06, so all of its fills, funding and fees are inside the sealed holdout. This amendment reads none of them.
- **Request cutoff.** Every request sets endTime ≤ 2026-03-31T23:59:59.999Z.
- **Responses with later rows** (HLP vaultDetails, DefiLlama) are cut in memory before anything is stored or printed. Only the number of rows dropped is logged.
- **Raw API responses are never printed.**
- **Holdout assert.** Every stored file is checked after writing: any timestamp ≥ 2026-04-01T00:00Z fails the run.
- **Current snapshots** (spotMeta and similar) are not used. Pair identity and spot coin ids come from train-dated Reservoir files (base_symbol, coin).

## 15c. Pairs and windows
- **Pairs (Q1):**
  - HYPE spot / HYPE perp;
  - UBTC / BTC, UETH / ETH and USOL / SOL.
  - TRUMP, PUMP and PURR are excluded outright.
  - Each pair's first spot trading day is reported from the data: the first HL 1d spot candle with endTime ≤ cut.
- **Liquidity floor (Q1, point in time [R1]):**
  - A pair is eligible from day d if the median daily spot volume over the 30 days before d (spot candle volume × close, USD) is at least USD 1 M, and its perp has an hourly funding record.
  - Its start is the first such day; it then stays in until the cutoff. There is no volume exit, since Q5 allows no exits other than margin and the cutoff.
  - The median over the pair's whole train history is REPORTED, not used.
- **Common window (Q2):** from the later of 2025-08-01 00:00 UTC [R2] and the latest eligible pair's start, to 2026-03-31 23:00 UTC.
  - Primary = an equal-weight portfolio of the eligible pairs. Capital K = USD 1,000, so K_p = K / n_pairs.
- **Halves:** split at the HLP data point nearest the common window's midpoint. The strategy uses the same split.
- **Per-pair longest windows** (from each pair's own start, at daily resolution before 2025-08-01): REPORT ONLY.

## 15d. Trades (Stage 1; not built until the operator says so)
- **Legs:** long spot quantity q, short perp quantity q (equal quantity), isolated short margin at L = 2, with no spot credit as collateral.
  - Capital per pair = spot value + perp equity. At a (re)balance price R the capital is 1.5 q R.
- **Liquidation price** of the short, computed from the position at the start of each bar: P_liq = (e / q + P0) / (1 + mmr), where e is the margin and P0 the price at the last (re)balance.
  - Right after a (re)balance at R this is R × (1 + 1/L) / (1 + mmr) = 1.5 R / (1 + mmr).
  - mmr comes from a train-dated HL source if one exists. Otherwise it is the most conservative value documented for that asset, with the source named.
- **Bar logic, hourly primary (Q3 (a)):**
  - If the bar high ≥ P_liq, count a LIQUIDATION: the short's margin is lost, the pair is closed at the bar close with costs, and the event is reported.
  - Otherwise, if the high ≥ the upside trigger (halfway from R to P_liq), or the low ≤ the downside trigger (the short's leverage down to 1x, i.e. price 0.75 R), REBALANCE at the trigger price. Both legs trade the same quantity, with the freed or needed USDC moved between spot and perp, so the short is back at L = 2. Taker fees and the half-spread are charged on both legs.
- **Funding:** HL hourly rate × perp notional at each settlement in (entry, exit]. A positive rate is received by the short.
- **Exits (Q5):** always on. Exits only on liquidation or margin failure, and at the train cutoff (2026-03-31 23:00 UTC bar close). No funding exit.
- **Costs (Q6):**
  - HL published base tier for the whole window, every fill as taker: perp 0.045%, spot 0.070%. A fee schedule is not market data.
  - Half-spread 0.02% for HYPE, UBTC and UETH; 0.05% for USOL.
  - Stress: half-spreads × 3. If the verdict flips under the stress, the result is labelled FRAGILE.
- **VPS:** USD 11 per 730 hours, prorated by hours in every period.
- **Hedge P&L:** spot P&L + perp P&L. The spot–perp basis is measured, not assumed to be zero.

## 15e. Stage 0 — can't-pass bound (runs first; it can only STOP the amendment)
Same eligible pairs, common window, halves, HLP figures and VPS as the primary.

Per pair, an upper bound U_p on the primary's net P&L:
- FUNDING: only hours with a positive rate count, as if a free perfect-foresight exit had been taken. Perp notional in hour h equals the bound's own compounding capital B_h, where B_0 = K_p × (1 + a_p) and B_{h+1} = B_h × (1 + max(r_h, 0)). [R3]
- Zero fees and zero spread.
- BASIS ALLOWANCE: a_p × K_p, with a_p = max(1%, the widest range of the daily-close spot–perp basis (spot close / perp close − 1) within the window).
- U_p = (B_end − B_0) + a_p × K_p. The portfolio bound U is the sum of U_p.

WHY THE PRIMARY'S NOTIONAL NEVER EXCEEDS ITS CAPITAL (required by the operator):
- Between (re)balances the position is delta neutral, so capital stays 1.5 q R, apart from funding, costs and basis, while notional is q P.
- The ratio notional / capital = P / (1.5 R) is largest at the upside trigger P = R + (P_liq − R) / 2: (2/3 + 1/(1 + mmr)) / 2 ≤ 0.834 for any mmr ≥ 0.
- At the downside trigger the ratio is 0.5, and right after a rebalance it is 2/3.
- A bar whose high reaches P_liq ends the position, so no funding is charged beyond it. Even there the ratio is 1/(1 + mmr) ≤ 1.

[R3] The ratio is below 1 against the primary's CURRENT capital. That capital can grow above K_p through funding received and basis gains. A notional fixed at K_p would therefore not be a strict upper bound. B_h compounds the bound's own positive funding and starts from the allowance-inflated capital, so it stays at least as large as the primary's capital in every hour. To first order:
- the primary's capital ≤ K_p + basis gains + funding received;
- basis gains ≤ a_p × K_p by the allowance;
- funding received ≤ positive funding on a notional ≤ its capital.
The cost is tiny: about K_p × Σ r⁺ × (a_p + Σ r⁺ / 2), well under 1% of the bound for any plausible funding.

STOP RULE:
- In each of the three periods (full common window, first half, second half), compare U − VPS with max(HLP return, 0) × K.
- If U − VPS ≤ max(HLP, 0) × K in ANY period, Amendment 15 FAILS at Stage 0. No engine is built, and the amendment is closed.
- Otherwise Stage 0 says only "proceed". It never passes the amendment.

CONTEXT (report only, beside it):
- the same bound for each pair over its own longest window;
- funding-only figures for the four perps from 2023-05 (or each perp's first funding hour), on a notional of 1;
- per window, the share of hours with negative funding and the total they cost.

## 15f. Hurdle and pass rule (Stage 1)
- **HLP:** HLP's return per period from vaultDetails at the finest resolution the allTime series allows (at least monthly), corrected for HLP's own flows (b3), train months only. The 4-day withdrawal lockup is ignored for returns, and the conclusion says so.
- **PASS at K = USD 1,000:** net P&L after all costs and VPS > max(HLP return, 0) × K in the full common window AND in each half.
- **Break-even capital:** K* = 132 / (r_strategy − max(r_HLP, 0)) per year. If the denominator is ≤ 0, the report says "there is no break-even capital" in those words.
- **ADL stress (Q9, report only):** the short is ADL-closed at the 2025-10-10 perp low and the spot re-hedged one hour later, with taker costs. It is stated as the number of months of the median month's carry that one such event erases.

## 15g. Checks (nothing counts as a result until a–c pass; unchecked numbers are labelled UNVERIFIED)
a. **ACCOUNTING (Stage 1):**
   - (a1) with funding = 0 and no rebalance, the net equals minus the charged fees and spreads, to 1e-12;
   - (a2) with spot = perp price at every bar and fees and spreads = 0, hedge P&L is exactly 0 at every bar, including through rebalances;
   - (a3) total funding = the sum of rate × notional, to 1e-12.
b. **FUNDING AND HLP:**
   - (b1) per-asset funding totals equal the API's fundingHistory over the same hours. This is a download integrity check: totals from a second, independent pagination of the API.
   - (b2) UNITS: the most common hourly funding value in each pair's window must be exactly 0.0000125. If it isn't, the run STOPS and shows the operator. Reported: the share of hours at that value, and any missing or duplicated hours.
   - (b3) HLP's per-period return from accountValue, corrected for flows (flows = Δ accountValue − Δ pnl), against the same response's pnl series. INTERNAL ONLY: it checks the two series are consistent (aligned timestamps, no gaps, identity to the cent). It cannot catch an error common to both.
   - Soft external check: if DefiLlama has an HLP series, its train-month returns or APY are compared (cut at the cutoff in memory).
   - If Stage 1 is reached and the Reservoir AWS access works: HL's s3://hyperliquid-archive/asset_ctxs for train days only is used as the independent funding anchor. The report says whether it also gives minute-level mark prices for the margin check. Credential files are never opened or printed.
c. **INDEPENDENT RE-COMPUTATION:** a15_check.py, written only from this text, imports nothing from the a15 tools and reads the same stored files.
   - It reproduces the Stage 0 bound (per pair and in total, per period) and the HLP figures to 1e-6 relative.
   - At Stage 1 it also reproduces the headline numbers.
d. **PLAUSIBILITY, like with like:**
   - Stage 0: the bound's funding part per pair is compared with the interest-only anchor on notional = capital, 10.95% a year × years held. Gaps over a third are explained (expected sources: periods above the anchor, and negative hours removed).
   - Stage 1: on-capital figures are compared with 10.95% × L / (L + 1) = 7.30% a year at L = 2.
g. **RESOLUTION (Stage 1):** the primary's months are rerun at daily resolution with the same bar logic. The verdict must be the same as the hourly run's.

## 15h. Reference facts (to be confirmed against HL docs before Stage 1)
- **Funding** per 8 h = premium + clamp(interest − premium, −0.05%, +0.05%), with interest 0.01% per 8 h, paid hourly at 1/8.
  - It equals 0.01% while the premium is within [−0.04%, +0.06%].
  - It falls below the 0.01% anchor once the premium is below −0.04%, and turns negative below −0.05%.
  - It can be far higher in strong markets.
  - "About 11% a year" is the interest-only anchor, not a floor.
- **candleSnapshot** returns only the latest 5,000 bars per interval. 1d train bars remain available; 1h train bars do not.

## 15i. Practical
- **Stage 0 tools:**
  - backtest/a15_data.py: HL fundingHistory for HYPE, BTC, ETH and SOL from 2023-05; HL 1d candles, spot and perp; HLP vaultDetails; DefiLlama if available; all behind the cutoff, with the holdout assert;
  - backtest/a15_stage0.py;
  - backtest/a15_check.py.
  - a15_engine.py is NOT written until the operator says so.
- **Estimates:** funding about 60 pages in all, under 5 min at the A12 pacing; candles and HLP under 1 min; Stage 0 and the checks under 1 min; memory under 300 MB.
- One process at a time. A killed job is not restarted without asking. Results go to docs/backtest_experiments.md. New commits only.
