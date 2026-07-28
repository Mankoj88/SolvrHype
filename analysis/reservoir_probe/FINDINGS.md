# Hydromancer Reservoir S3 — Feasibility Probe Findings

Probe date: 2026-07-22. Read-only check; no bulk download performed.
Sources: https://hydromancer.xyz/historical-data, https://docs.hydromancer.xyz/reservoir.md,
https://docs.hydromancer.xyz/reservoir/hyperliquid.md, https://docs.hydromancer.xyz/reservoir/schema-reference/candles.md,
plus a live LIST attempt against the bucket (see `probe_list.py`).

## 1. Access

| Item | Value |
|---|---|
| Bucket | `s3://hydromancer-reservoir` |
| Region | `ap-northeast-1` (Tokyo) |
| Auth model | **Requester-pays** — any AWS account works; no Hydromancer signup or API key needed |
| Anonymous access | **Impossible** — empirically confirmed: `403 AccessDenied: "Anonymous users cannot invoke requests against Requester Pays buckets. Please authenticate."` |
| Cost model | Free from Hydromancer; we pay AWS request fees + data egress from ap-northeast-1 (~$0.114/GB to internet; GET requests ~$0.0004/1k) |

Empirical status: the bucket exists and is confirmed requester-pays. LIST with
`--request-payer requester` could not be tested because **this machine has no AWS
credentials** (`~/.aws` absent, no `AWS_*` env vars). Per probe rules, stopped
without signing up for anything.

**To unblock:** configure any AWS access key locally (`aws configure` or
`AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` env vars), then rerun
`probe_list.py` (venv with boto3/pyarrow/pandas already scripted). Charges land
on that AWS account; a LIST + one-file probe is well under $0.10.

## 2. Coverage (from docs — NOT yet empirically verified)

- **Earliest date:** 2025-07-28, "complete data from this date onward", updated daily.
  One docs page also says "candlesticks are backfilled before the cutoff date (August 2025)"
  — whether candles extend earlier than 2025-07-28 is an open question.
  As of today that is ~12 months of history — enough for multi-month backtests.
- **Markets:** "350+ perp markets, 280+ spot pairs" on Hyperliquid; no exclusions documented.
  Small-alt coverage (SUI, ENA, NEAR, kBONK) is *claimed* by the all-markets design but
  **not confirmed** — files are partitioned per day, not per coin, so coin presence can only
  be verified by opening a file (blocked on credentials).
- **Datatypes:** fills (incl. liquidations/ADL/TWAP/builder), 1s OHLCV candles,
  daily position/balance snapshots, 20-level L2 orderbook at 1-minute cadence.
- **Candle interval:** 1s only; docs state larger intervals (1m/5m/1h) are meant to be
  aggregated from the 1s data.

## 3. Format (from docs — NOT yet empirically verified)

- **Layout:** one parquet file per day containing ALL markets for the dex:
  - `by_dex/hyperliquid/candles/1s/date=YYYY-MM-DD/candles.parquet`
  - `by_dex/hyperliquid/fills/perp/all/date=YYYY-MM-DD/`
  - `by_dex/hyperliquid/orderbook/...` (L2-1m), `.../snapshots/perp/date=.../`
  - also a `global/` tree aggregating across dexes (e.g. `global/candles/1s/date=.../candles.parquet`)
- **Candle schema (13 cols):** `coin` (str), `dex` (str), `asset_class` (perp|spot),
  `base_symbol`, `quote_symbol`, `timestamp` (ms, UTC, candle open), `open/high/low/close`
  (decimal 20,10), `volume` (base), `volume_quote`, `trade_count` (uint32).
- **Compression:** parquet (codec not documented).
- Raw sample + 5m/1h resample demo: **not done — blocked on credentials** (step 3 of probe).

## 4. Verdict: **BLOCKED-ON-CREDENTIALS (provisionally VIABLE)**

Everything documented matches our need: ~12 months of 1s OHLCV for all Hyperliquid
perps including small alts, aggregatable to 5m/1h/4h, free apart from AWS egress,
no vendor signup. Nothing found suggests NOT-VIABLE; nothing is empirically proven yet.

**Single biggest open question:** the size of the daily all-markets 1s candle file.
It bounds the real cost — if it's ~0.5–2 GB/day, pulling a full year naively is
~180–730 GB ≈ **$20–85 of egress**, repeated per full re-download. Mitigations to
test once unblocked: (a) parquet range reads with row-group predicate pushdown on
`coin` (docs show DuckDB examples, suggesting this is the intended pattern — works
well only if files are sorted/clustered by coin), (b) download once, aggregate to
5m/1h/4h locally, keep only aggregates (~1000x smaller), discard the 1s raws.

## 5. What stopped the probe

Auth: requester-pays bucket + no AWS credentials on this machine. Not a data or
format problem. Next step is a user decision: provide/configure an AWS account
key (any account, ~cents of cost for the probe), then rerun steps 2–3
(`probe_list.py`, then pull one day's candle file, verify SUI + kBONK presence,
check file size, and run the 1s→5m/1h resample demo).

**Resolved 2026-07-28** — credentials provided, see section 6.

## 6. Empirical verification

Credentialed rerun 2026-07-28 (`probe_step2.py`; raw output in
`step2_output.txt`). Total transfer: **20.1 MiB** (cap was 2 GB); ~10 S3
requests. Total AWS cost ≈ **$0.003**.

### 6.1 Sizes and real egress cost

LIST of `by_dex/hyperliquid/candles/1s/`: **361 date partitions,
earliest 2025-07-31, latest 2026-07-26** (2 days behind probe date — daily
updates lag ~1–2 days; docs' claimed 2025-07-28 start is 3 days optimistic).
One `candles.parquet` per day. HeadObject content-lengths:

| date | size |
|---|---|
| 2026-07-24 | 20,950,020 B (20.0 MiB) |
| 2026-07-25 | 17,168,122 B (16.4 MiB) |
| 2026-07-26 | 19,183,280 B (18.3 MiB) |

Avg **18.2 MiB/day** — the section-4 fear of 0.5–2 GB/day was off by ~30–100×,
because 1s candles exist only for seconds with ≥1 trade (sparse). Projected
egress @ $0.114/GB for one full download:

| span | GB | cost |
|---|---|---|
| 90 days | 1.60 | **$0.18** |
| 180 days | 3.20 | **$0.37** |
| 365 days | 6.49 | **$0.74** |

Cost is a non-issue. Even quarterly full re-downloads of the entire history
round to ~$3/yr.

### 6.2 One-day download

`date=2026-07-25` (smallest of the 3): actual bytes transferred
**17,168,122** — exact match with content-length; 5.2 s @ 3.2 MiB/s. Saved to
`backtest/data_local/reservoir/date=2026-07-25/candles.parquet`.

### 6.3 Content verification

- **Schema: exact 13/13 match with docs.** `coin/dex/asset_class/base_symbol/quote_symbol`
  string, `timestamp` timestamp[ms, **tz=UTC**], OHLC + `volume`/`volume_quote`
  decimal128(20,10), `trade_count` uint32. Writer: parquet-rs 57.0.0.
- 693,737 rows for the day. `asset_class` split: perp 633,403, spot 52,934,
  **`outcome` 7,400 — an undocumented third value** (HIP-3-style outcome
  markets); filter on `asset_class == 'perp'`, don't assume perp/spot binary.
- Unique coins that day: **177 perp, 95 spot** (docs say "350+ perp markets"
  — presumably global/all-dex/all-time; a day-file only contains coins that
  traded).
- **All 5 target coins present as perps** (share = % of the day's 86,400
  seconds having a candle): BTC 47,470 rows (54.9%), SUI 5,927 (6.9%),
  ENA 3,950 (4.6%), NEAR 6,066 (7.0%), kBONK 4,053 (4.7%). No spot rows match
  these base symbols (HL spot uses e.g. `UBTC`), fine for our perp-named use.
- **Timestamps sane:** min 2026-07-25 00:00:00, max 23:59:59 UTC (exactly
  within the day), every value on a whole-second boundary → candle-open, ms,
  UTC as documented.
- **OHLC sane:** zero nulls in all price/volume/timestamp/coin columns; zero
  violations of high≥low, high≥max(open,close), low≤min(open,close), volume≥0.

### 6.4 Selective reads / predicate pushdown

- Parquet footer is readable via plain S3 **Range** requests (requester-pays):
  1 request, 64 KiB (0.38% of file) fetched the full metadata.
- **Each day-file is a single row group** (693,737 rows) with coin stats
  min=`#5100`, max=`kSHIB` — i.e. every coin in one row group, time-ordered.
- **Row-group predicate pushdown on `coin` is therefore impossible — it saves
  nothing.** Per-coin "selective" reads still cost 100% of the file.
- Column projection *does* work: remote read of 3 columns
  (`coin,timestamp,close`) = 3.8 MB = 22% of the file (3 range requests).
- **Plain statement: full-file download is the only real access pattern; filter
  by coin locally.** At 18 MiB/day this is entirely acceptable — the
  section-4 mitigation concern is moot.

### 6.5 Aggregation demo (SUI, 1s → 5m/1h)

SUI perp has candles for only 6.9% of the day's seconds — **the 1s data is
sparse; empty seconds are simply absent** (no zero/phantom rows in the file).
Resample with OHLC=first/max/min/last, volume/trade_count=sum, then **drop
empty bins** (no forward-fill → no phantom candles):

- 5,927 × 1s rows → **288 × 5m candles** (21× reduction; 300× only if dense) →
  **24 × 1h candles**. Zero empty 5m bins that day (SUI trades at least once
  per 5 minutes), so bin-dropping had nothing to drop but is required for
  thinner coins/intervals.
- Decimal128 cast to float64 for aggregation; volumes are base-denominated.

Sample 5m rows (first/middle/last):

```text
2026-07-25 00:00:00+00:00  o=0.71063 h=0.71063 l=0.70961 c=0.71053 vol=63933.3 trades=111
2026-07-25 12:00:00+00:00  o=0.70458 h=0.70480 l=0.70420 c=0.70471 vol=57480.4 trades=52
2026-07-25 23:55:00+00:00  o=0.71043 h=0.71067 l=0.71034 c=0.71064 vol=15383.4 trades=40
```

Sample 1h rows (first/middle/last):

```text
2026-07-25 00:00:00+00:00  o=0.71063 h=0.71156 l=0.70947 c=0.71043 vol=202389 trades=553
2026-07-25 12:00:00+00:00  o=0.70458 h=0.70621 l=0.70400 c=0.70590 vol=199195 trades=268
2026-07-25 23:00:00+00:00  o=0.71309 h=0.71314 l=0.71025 c=0.71064 vol=200792 trades=510
```

### 6.6 Verdict upgrade

**VIABLE — EMPIRICALLY CONFIRMED** (supersedes section 4's
BLOCKED-ON-CREDENTIALS). ~12 months of clean, sparse 1s OHLCV for all traded
Hyperliquid perps incl. our small alts, correct schema, trivial cost
(~$0.74 for the full year, ~$0.02/day incremental). Recommended pipeline:
download day-files whole, filter to our coin universe, aggregate to 5m/1h/4h
locally, keep aggregates, discard raws.

---

## 7. Fills probe

Probe date: 2026-07-28. Read-only feasibility check for liquidation-based
research. Scripts: `probe_fills.py` (explore/sizes/download), `probe_fills_agg.py`
(samples, 5m aggregation, superset check). Full log: `fills_output.txt`.
**Total transfer for this entire probe: 195.1 KiB download + 64 KiB of range
requests ≈ $0.00003.** No pipeline built.

### 7.1 Actual sub-structure — docs were incomplete, and that is good news

`by_dex/hyperliquid/` holds four datasets: `candles/`, `fills/`, `orderbook/`,
`snapshots/`. Under fills there is **only `perp/`** (no spot fills), and under
that are **five sibling prefixes, not one**:

```
by_dex/hyperliquid/fills/perp/
├── adl/            date=YYYY-MM-DD/fills.parquet   (auto-deleveraging only)
├── all/            date=YYYY-MM-DD/fills.parquet   (every fill — the docs' path)
├── builder_fills/  date=YYYY-MM-DD/fills.parquet
├── liquidations/   date=YYYY-MM-DD/fills.parquet   ← liquidations-only subset
└── twap_fills/     date=YYYY-MM-DD/fills.parquet
```

The docs' `fills/perp/all/date=YYYY-MM-DD/` is confirmed, but they did not
mention the other four. **A dedicated `liquidations/` prefix exists**, which
answers the "if fills are too big, is there a liquidations-only subset?"
question up front — we never need the `all/` files for this research.

Partitioning: exactly **one `fills.parquet` per date** in every prefix — no
multi-part splits, no hour sub-partitions.

Coverage: `liquidations/` has **365 date partitions, 2025-07-28 → 2026-07-27**
— continuous, and it spans the whole pre-registered train window.
`adl/` has only **16 partitions ever** (2025-08-26, 2025-10-08/10/22,
2025-11-04/05/12, 2025-12-11/16/25/26, 2026-01-10, 2026-04-02/08, 2026-07-12/17)
— ADL is a rare tail event, which makes that prefix a ready-made extreme-stress
event list at essentially zero cost.

### 7.2 Sizes and cost projection

HeadObject, 3 recent dates and 3 dates in 2025-08, both prefixes:

| date | `liquidations/` | `all/` |
|---|---|---|
| 2025-08-01 | 3,238,980 B (3.1 MiB) | 599,014,173 B (571.3 MiB) |
| 2025-08-02 | 1,069,144 B (1.0 MiB) | 324,316,385 B (309.3 MiB) |
| 2025-08-03 | 199,762 B (195.1 KiB) | 251,077,648 B (239.4 MiB) |
| 2026-07-25 | 205,644 B (200.8 KiB) | 167,085,139 B (159.3 MiB) |
| 2026-07-26 | 422,496 B (412.6 KiB) | 199,884,034 B (190.6 MiB) |
| 2026-07-27 | 362,096 B (353.6 KiB) | 185,633,059 B (177.0 MiB) |

Averages: `liquidations/` 1.4 MiB/day (2025-08) vs 322 KiB/day (recent);
`all/` 373.3 MiB/day (2025-08) vs 175.7 MiB/day (recent).

Projected egress @ $0.114/GB over the 243-day train window (2025-08-01 →
2026-03-31) and over all 365 days:

| dataset | train span | cost | full history | cost |
|---|---|---|---|---|
| `liquidations/` @ blended rate | 0.21 GB | **$0.02** | 0.31 GB | **$0.04** |
| `liquidations/` @ 2025-08 rate (worst case) | 0.34 GB | **$0.04** | 0.51 GB | **$0.06** |
| `all/` @ blended rate | 65.14 GB | $7.43 | 97.84 GB | $11.15 |

**Caveat on the direction of the trend.** Volumes at both ends were sampled
with only 3 days each, and 2025-08-01 is a clear outlier (571 MiB vs 239 MiB
two days later). The honest reading is that fills volume did **not** obviously
grow — if anything the recent files are smaller — but a 3+3-day sample cannot
establish a trend. The blended figure is the planning number; even the worst
case is $0.06.

### 7.3 Schema

26 columns, identical in `liquidations/` and `all/` (verified from the `all/`
footer). Writer parquet-rs, `timestamp` is `timestamp[ms, tz=UTC]`.

```
coin, dex, asset_class, base_symbol, quote_symbol        string
price, size                                              decimal128(20,10)
side, direction                                          string
timestamp                                                timestamp[ms, UTC]
realized_pnl, fee, builder_fee, start_position           decimal128(20,10)
tx_hash, fee_token, address, client_order_id, builder    string
order_id, trade_id, twap_id                              uint64
crossed                                                  bool
is_liquidation                                           bool
liquidation_mark_px                                      decimal128(20,10)
liquidation_method                                       string
```

### 7.4 Liquidation identifiability — unambiguous

Three independent mechanisms, all present:

1. **The `liquidations/` prefix is pre-filtered.** All 2,962 rows in the sample
   day have `is_liquidation = True`. Nothing to filter client-side.
2. **`is_liquidation` (bool)** exists in `all/` too, so the subset is
   reproducible from the full dataset if ever needed. Footer stats on the
   `all/` file for the same date show all 4 row groups contain *both* True and
   False, so predicate pushdown on this column would skip nothing — another
   reason to use the dedicated prefix rather than filter `all/`.
3. **`liquidation_method`** and **`liquidation_mark_px`** (the mark price that
   triggered it) give method and trigger level.

> **CORRECTION (2026-07-28, from the full 2025-07-28..2026-03-31 download).**
> The single-day sample above was NOT representative, exactly as the caveat
> warned. Over 3,725,687 fills the real value sets are:
>
> | `liquidation_method` | fills | `direction` values |
> |---|---|---|
> | `market` | 3,667,247 | `Close Long` (2,813,881), `Close Short` (853,366) |
> | `backstop` | 58,440 | `Liquidated Cross Long` (44,555), `Liquidated Isolated Long` (10,927), `Liquidated Isolated Short` (2,544), `Liquidated Cross Short` (414) |
>
> The counts match exactly, so `Liquidated *` ⇔ backstop and `Close *` ⇔ market.
> **Six `direction` values, not two.** All six name the side of the liquidated
> position, so long/short classification is still clean — but code that tests
> `direction == 'Close Long'` silently drops every backstop liquidation. See
> `LONG_DIRECTIONS`/`SHORT_DIRECTIONS` in `backtest/aggregate_liquidations.py`,
> which asserts membership so an unseen value aborts the build.

**Direction is recoverable**, which matters more than the flag itself:
`direction` is `Close Long` / `Close Short`, i.e. whether a *long* or a *short*
was liquidated. Long liquidations are forced selling, short liquidations forced
buying — these must never be pooled in a signal.

Sample rows (from `date=2025-08-03`):

```text
timestamp                        coin side   direction    price      size  notional  liq_method  mark_px    realized_pnl
2025-08-03 00:01:09.483+00:00    PUMP buy    Close Short  0.002786   73654   205.20  market      0.002784    -17.235
2025-08-03 00:01:09.483+00:00    PUMP buy    Close Short  0.002786  219665   611.99  market      0.002784    -51.402
2025-08-03 00:22:14.648+00:00    TON  sell   Close Long   3.494200    56.8   198.47  market      3.494200    -10.945
2025-08-03 00:22:14.648+00:00    TON  sell   Close Long   3.494200   582.6  2035.72  market      3.494200   -112.267
2025-08-03 00:22:14.648+00:00    TON  sell   Close Long   3.494200   250.2   874.25  market      3.494200    -48.214
```

Note the repeated identical timestamps: one liquidation event is emitted as
several fills as it walks the book. Any per-event analysis must group by
(coin, timestamp, address) first; per-bar *notional* aggregation is unaffected.

### 7.5 Can we derive "liquidation notional per coin per 5m bar"? — Yes

Demonstrated on the sample day. `notional = price × size`; group by coin and a
5-minute floor of `timestamp`:

- 2,962 fills → **231 non-empty (coin, 5m-bar) bins across 39 coins**.
- Total liquidation notional that day: **$26,887,052**.
- Top coins by notional: BTC $14.05M (976 fills), ETH $9.13M (583), SOL $1.07M,
  DOGE $0.72M, XRP $0.58M, ENA $0.26M, BNB $0.23M, SUI $0.15M, HYPE $0.11M.
- Directional split works: the largest bin, BTC 00:35, is $10.07M of which
  $10.07M is long-liquidation and $12 short — a one-sided cascade, exactly the
  structure a signal would key on.
- Timestamps carry true sub-second ms precision (60 distinct ms remainders), so
  5m binning is exact with no boundary ambiguity.

**Sparsity is the one thing a pipeline must handle.** Even BTC — the most
liquidated coin — has liquidations in only **27 of the day's 288 5m bins
(9.4%)**. Empty bins are *absent*, not zero-valued. Joining onto the candle
grid must fill missing bins with **0, not NaN** (a NaN would silently drop
those bars from any indicator, and "no liquidations" is a real observation, not
missing data). This is the same drop-empty-bins discipline §6.5 established for
1s candles, but with the opposite fill rule.

### 7.6 Verdict

**VIABLE — and far cheaper than the candles dataset.** We can build
"liquidation notional per coin per 5m bar" (with long/short split, fill counts,
and mark-price context) for the entire pre-registered train window from
`fills/perp/liquidations/` for **~0.21 GB ≈ $0.02**, worst case $0.04. The
whole 365-day history is $0.04–0.06. The `all/` fills dataset ($7.43 for the
train span) is **not needed** — using the dedicated prefix avoids 239 MiB of
egress on the sample day alone, a ~1,250× reduction.

Recommended shape when a pipeline is eventually built (not built here): mirror
`download_reservoir.py` — download day-files whole, aggregate to per-(coin, 5m)
notional/count/long/short, store aggregates, discard raws, and fill absent bins
with 0 at join time. `adl/` (16 days ever) is worth grabbing wholesale as a
separate rare-event marker.

Caveats carried forward: schema/method values verified on a **single day**
(2025-08-03); `liquidation_method` may take other values elsewhere. Nothing
here has been tested against the holdout window, and this probe generated no
hypothesis — any signal built on this data needs its own pre-registration.
