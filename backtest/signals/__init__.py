"""Signal modules for the event-study engine (backtest.event_study).

Each module exposes:
    SIGNAL_NAME: str
    PARAMS: dict     (frozen; mirrors its source config, never re-tuned here)
    compute(df_5m, df_1h, df_4h) -> pd.Series[bool] on df_5m.index

compute() must be CAUSAL: the value at 5m bar t may use only bars whose data
is fully known at t's close — 5m bars up to and including t, and 1h/4h bars
CLOSED strictly before t's close (use event_study.join_higher_tf_asof; never
join a partial higher-TF bar). A True at bar t means: enter at the open of
the first bar after t. No bot modules (config/strategy/execution) may be
imported at runtime.
"""
