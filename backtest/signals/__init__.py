"""Signal modules for the event-study engine (backtest.event_study).

Each module exposes:
    SIGNAL_NAME: str
    PARAMS: dict     (frozen; mirrors its source config, never re-tuned here)
    compute(df_5m, df_1h, df_4h) -> pd.Series[bool] on df_5m.index
    DEFINING_LOOKBACK_HOURS: float   (amendment 10d) the longest window, in
                     hours, that the definition reads back from the signal
                     bar, as declared by its parameters (EMA/ATR: span x bar
                     width; data-hygiene history minimums excluded). 0 for the
                     null controls. The buffered baseline excludes every
                     draw within D + H of the event (H = the longest horizon).
                     That baseline failed its amendment-10 gate and is not
                     adopted; D stays declared for any future design.

Optional:
    TIMEFRAME = "4h"     -> the signal's NATIVE grid (default "5m"). compute()
                            must then return its series on df_4h.index, events
                            are evaluated on closed 4h bars, entry is the next
                            4h bar's open, and the horizon set becomes
                            24h/48h/72h. Universe membership still comes from
                            5m volume, taken as of the native bar's close.
    TIMEFRAME = "15m"    -> same, on 15m bars (agg/15m, derived from 5m by
                            backtest/aggregate_15m.py); horizons 1h/6h, entry
                            gap 45m, baseline +/-3d. compute() additionally
                            receives `df_15m=` and returns on df_15m.index.
    TIMEFRAME = "1h"     -> same, on 1h bars (amendment 9b); horizons
                            24h/48h/72h, entry gap 180m, baseline +/-7d.
                            compute() returns on df_1h.index.

    DIRECTION = "short"  -> position price return is -log(exit/entry), and the
                            matched baseline draws are shorts too (default
                            "long"; amendment 9b).
    NEEDS_FUNDING = True -> compute() receives `df_funding=` (the coin's hourly
                            settlements from agg/funding_1h, truncated to the
                            period; a missing hour is NO DATA, never filled),
                            and every position — event and baseline draw — is
                            scored on TOTAL return = price + funding accrued
                            hour by hour at each settlement's own rate.
                            Positive rate = longs pay shorts (docs-verified).

    NEEDS_VARIANT = True -> compute() is called with an extra `variant=`
                            keyword carrying --signal-variant. Used by
                            partition tests, where one module defines two
                            populations drawn from an identical candidate pool
                            and differing only in the partition variable.

Optional, for signals needing more than one coin's own frames:
    NEEDS_COIN = True    -> compute() is called with an extra `coin=` keyword,
                            so a signal can identify/skip a reference asset.
    setup(*, load_tf, period_start, period_end_exclusive)
                         -> called ONCE before the coin loop. Load shared
                            reference series here (e.g. BTC) using the passed
                            `load_tf` with the passed `period_end_exclusive`,
                            so a train run never reads a holdout row.

compute() must be CAUSAL: the value at 5m bar t may use only bars whose data
is fully known at t's close — 5m bars up to and including t, and 1h/4h bars
CLOSED strictly before t's close (use event_study.join_higher_tf_asof; never
join a partial higher-TF bar). A True at bar t means: enter at the open of
the first bar after t. No bot modules (config/strategy/execution) may be
imported at runtime.
"""
