"""
Regression — the live bot must never auto-withdraw.

The bot holds only a Hyperliquid API (agent) wallet. withdraw3 must be signed by
the master wallet, so execute_withdraw() failed with "Must deposit before
performing actions" and was retried every scan cycle (one Telegram alert and one
`withdrawals` row each time). record_profit() only ever accumulated winners, so
its "pending profit" was never real profit either.

Guard: neither the scan loop (main.py) nor the close hooks
(execution/order_manager.py) may reference the withdraw pipeline again.
"""
from pathlib import Path

import pytest

pytestmark = pytest.mark.regression

ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN = ("execute_withdraw", "record_profit")


@pytest.mark.parametrize("rel_path", ["main.py", "execution/order_manager.py"])
def test_live_paths_do_not_reference_withdraw_pipeline(rel_path):
    src = (ROOT / rel_path).read_text(encoding="utf-8")
    for name in FORBIDDEN:
        assert name not in src, f"{rel_path} references {name} — auto-withdraw must stay disabled"
