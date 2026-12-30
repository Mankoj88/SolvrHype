"""Guard: tests must never write into the real data/ folder."""
import pytest

pytestmark = pytest.mark.unit


def test_ctx_snapshots_and_oi_history_go_to_tmp(tmp_path):
    import config
    from monitoring.ctx_snapshot import write_ctx_snapshot
    from strategy.indicators_derivative import OITracker

    assert config.CTX_SNAPSHOT_DIR.is_relative_to(tmp_path)
    write_ctx_snapshot([("BTC", {"markPx": "1", "prevDayPx": "1"})])
    assert list((tmp_path / "ctx_snapshots").glob("*.jsonl"))

    t = OITracker()
    assert t._state_file.is_relative_to(tmp_path)
    t.record("BTC", 1.0)
    t.save()
    assert (tmp_path / "oi_history.json").exists()
