# The paper/live approval's max_trade_usd is a dollar cap per entry. It used to
# be written into max_pos_per_symbol (a share/contract COUNT), so a $250 cap
# allowed 250 contracts. It is now its own limit, enforced in reserve_entry.
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lavish_core.db.hybrid_store import HybridStore
from lavish_core.trade.paper_readiness import enforce
from lavish_core.trade.trade_agent import load_risk_limits


def _limits(**kw):
    base = dict(max_gross_exposure=1e9, max_pos_per_symbol=1e9, max_leverage=10.0, max_trade_notional=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_option_entry_over_notional_cap_is_refused(tmp_path):
    store = HybridStore(duckdb_path=tmp_path / "db.duckdb")
    # 3 contracts x $1.00 x 100 = $300 > $250
    reason = store.reserve_entry("c1", "AAPL260101C00200000", 3, 1.0, _limits(max_trade_notional=250), multiplier=100)
    assert reason == "max_trade_notional exceeded"
    assert store.fetchall("SELECT count(*) FROM risk_reservations")[0][0] == 0


def test_entry_within_notional_cap_is_reserved(tmp_path):
    store = HybridStore(duckdb_path=tmp_path / "db.duckdb")
    assert store.reserve_entry("c1", "AAPL260101C00200000", 2, 1.0, _limits(max_trade_notional=250), multiplier=100) is None


def test_no_notional_cap_keeps_previous_behaviour(tmp_path):
    store = HybridStore(duckdb_path=tmp_path / "db.duckdb")
    assert store.reserve_entry("c1", "AAPL", 100, 100.0, _limits()) is None


def test_load_risk_limits_reads_notional_cap(tmp_path):
    store = HybridStore(duckdb_path=tmp_path / "db.duckdb")
    assert load_risk_limits(store).max_trade_notional is None
    store.set_risk_limit("max_trade_notional_usd", 250)
    assert load_risk_limits(store).max_trade_notional == 250


@pytest.mark.parametrize("unset", ["DEFAULT_TRADE_DOLLARS", "DEFAULT_OPTION_TRADE_DOLLARS"])
def test_unset_budget_is_checked_at_its_code_default(monkeypatch, unset):
    # trade_handler sizes equity entries at $500 and options at $200 when the
    # variables are unset; the gate must compare those, not 0.
    import lavish_core.trade.paper_readiness as pr
    monkeypatch.setenv("TRADE_MODE", "paper")
    monkeypatch.setenv("DEFAULT_TRADE_DOLLARS", "100")
    monkeypatch.setenv("DEFAULT_OPTION_TRADE_DOLLARS", "100")
    monkeypatch.delenv(unset)
    monkeypatch.setattr(pr, "validate_approval", lambda *a, **k: {
        "paper_ready": True, "limits": {"max_trade_usd": 150, "max_gross_exposure": 1000, "max_daily_loss_usd": 100}})
    db = Mock()
    db.get_risk_limits.return_value = {"circuit_breaker_day_baseline_equity": 10000}
    result = enforce(db, account={"id": "a", "equity": 10000}, path="x")
    assert not result["paper_ready"]
    db.set_kill_switch.assert_called_once()
