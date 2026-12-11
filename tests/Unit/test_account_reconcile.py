"""analysis/account_reconcile.py against a fake info API (offline)."""
import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]
ME = "0x" + "ab" * 20
OTHER = "0x" + "cd" * 20


def _load():
    spec = importlib.util.spec_from_file_location("account_reconcile",
                                                  ROOT / "analysis" / "account_reconcile.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _ms(mo, d, h=0):
    return int(datetime(2026, mo, d, h, tzinfo=timezone.utc).timestamp() * 1000)


def _fill(t, side, px, sz, start, pnl, fee):
    return {"time": t, "coin": "BTC", "side": side, "px": str(px), "sz": str(sz),
            "startPosition": str(start), "fee": str(fee), "feeToken": "USDC", "tid": t,
            "closedPnl": str(pnl), "dir": "x", "hash": str(t), "oid": t}


def test_reconciles_flows_and_trading_pnl(monkeypatch, capsys):
    m = _load()
    fills = [_fill(_ms(7, 1, 1), "B", 100, 1, 0, 0, 0.05),
             _fill(_ms(7, 1, 5), "A", 98, 1, 1, -2.0, 0.05)]
    ledger = [{"time": _ms(5, 10), "hash": "d", "delta": {"type": "deposit", "usdc": "100"}},
              {"time": _ms(6, 1), "hash": "c", "delta": {"type": "accountClassTransfer",
                                                         "usdc": "5", "toPerp": False}},
              {"time": _ms(8, 1), "hash": "w", "delta": {"type": "withdraw", "usdc": "10",
                                                         "fee": "1"}},
              {"time": _ms(8, 2), "hash": "s", "delta": {"type": "spotTransfer", "token": "USDC",
                                                         "amount": "3", "usdcValue": "3",
                                                         "user": OTHER, "destination": ME,
                                                         "fee": "0"}}]
    funding = [{"time": _ms(7, 1, 3), "hash": "f", "delta": {"coin": "BTC", "usdc": "-0.1"}}]
    # equity now = 100 - 11 + 3 - 2 - 0.1 - 0.1 = 89.8 ; split perp 84.8 + spot 5
    av = [[_ms(5, 9), "0"], [_ms(6, 26), "100"], [_ms(12, 1), "89.8"]]

    def fake(payload, base_url=None, timeout=None):
        t = payload["type"]
        if t == "clearinghouseState":
            return {"marginSummary": {"accountValue": "84.8"}, "assetPositions": []}
        if t == "spotClearinghouseState":
            return {"balances": [{"coin": "USDC", "total": "5"}]}
        if t == "spotMetaAndAssetCtxs":
            return [{"tokens": [], "universe": []}, []]
        if t == "userNonFundingLedgerUpdates":
            return [x for x in ledger if x["time"] >= payload["startTime"]]
        if t == "userFillsByTime":
            return [f for f in fills if f["time"] >= payload["startTime"]]
        if t == "userFunding":
            return [x for x in funding if x["time"] >= payload["startTime"]]
        if t == "portfolio":
            return [["allTime", {"accountValueHistory": av, "pnlHistory": [[_ms(12, 1), "-2.2"]]}]]
        raise AssertionError(t)

    monkeypatch.setattr(m.F, "post_info", fake)
    out = m.main(["--account", ME, "--period", "2026-06-26"])
    assert out["net_flows"] == pytest.approx(100 - 11 + 3)
    assert out["fills_trading_pnl"] == pytest.approx(-2.0 - 0.1 - 0.1)
    assert out["implied_trading_pnl"] == pytest.approx(89.8 - 0 - 92)
    assert out["periods"][0]["round_trips"] == 1
    assert out["periods"][0]["net_pnl"] == pytest.approx(-2.2)
    assert "Reconciliation" in capsys.readouterr().out


def test_account_must_be_full_address():
    m = _load()
    with pytest.raises(SystemExit):
        m.main(["--account", "0xabc"])
