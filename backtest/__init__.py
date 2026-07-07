"""Offline backtest harness (STAGE 1): loaders + faithful replay of the
CURRENT spot strategy + validation against the live trades DB.

No network calls anywhere in this package — all inputs come from
backtest/data_local/ (gitignored):
    candles_5m/<ASSET>.json.gz   5m candles per asset
    ctx_snapshots/*.jsonl        per-refresh market ctx + regime snapshots
    solvira.db                   live trades DB (ground truth)

Entry decisions reuse the production gate directly
(strategy.spot_strategy.evaluate_entry); exit mechanics mirror
execution/order_manager.py as diagnosed in the STAGE-1 audit.
"""
