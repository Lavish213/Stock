# An ambiguous entry submission is held as submission_unknown (never assumed
# rejected). Reconciliation must release it only once the broker has
# definitively had no such order for a grace period, and must never touch
# closing (ExitState) journals or orders with broker identity.
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from lavish_core.db.hybrid_store import HybridStore
from lavish_core.trade import reconcile
from lavish_core.trade.trade_agent import RiskLimits


def _store_with_unknown(tmp_path, *, age_s, status="submission_unknown", meta=None, side="buy"):
    store = HybridStore(duckdb_path=tmp_path / "t.duckdb")
    assert store.reserve_entry("cid-1", "AAPL260116C00200000", 1, 1.5, RiskLimits(), multiplier=100) is None
    oid = store.submit_order("AAPL260116C00200000", side, 1, order_type="limit", limit_price=1.5,
                             venue="paper", status=status, client_id="cid-1", meta=meta or {})
    store.execute("UPDATE orders SET ts=? WHERE id=?", (datetime.now(timezone.utc) - timedelta(seconds=age_s), oid))
    return store, oid


def _run(store):
    with patch.object(reconcile, "get_order_by_client_id", return_value=None), \
         patch.object(reconcile, "post_discord") as alert:
        reconcile.reconcile_pending_orders(store)
    status = store.fetchall("SELECT status FROM orders")[0][0]
    reserved = store.fetchall("SELECT count(*) FROM risk_reservations")[0][0]
    return status, reserved, alert


@pytest.mark.parametrize("status", ["submission_unknown", "pending_submit"])
def test_absent_entry_is_released_after_grace(tmp_path, status):
    store, _ = _store_with_unknown(tmp_path, age_s=reconcile.UNKNOWN_SUBMISSION_GRACE_SECONDS + 5, status=status)
    state, reserved, alert = _run(store)
    assert (state, reserved) == ("rejected", 0)
    alert.assert_called_once()


def test_absent_entry_is_held_inside_grace(tmp_path):
    store, _ = _store_with_unknown(tmp_path, age_s=30)
    assert _run(store)[:2] == ("submission_unknown", 1)


def test_closing_journal_is_never_auto_released(tmp_path):
    store, _ = _store_with_unknown(tmp_path, age_s=10_000, meta={"exit_state": True})
    assert _run(store)[0] == "submission_unknown"


def test_order_with_known_broker_identity_is_never_auto_released(tmp_path):
    store, _ = _store_with_unknown(tmp_path, age_s=10_000, meta={"broker_id": "abc"})
    assert _run(store)[:2] == ("submission_unknown", 1)


def test_tradier_cannot_prove_absence(tmp_path, monkeypatch):
    import lavish_core.trade.broker as broker
    monkeypatch.setattr(broker, "BROKER_PROVIDER", "tradier")
    store, _ = _store_with_unknown(tmp_path, age_s=10_000)
    assert _run(store)[:2] == ("submission_unknown", 1)


def test_late_appearing_order_is_adopted_not_released(tmp_path):
    store, oid = _store_with_unknown(tmp_path, age_s=10_000)
    remote = {"id": "brk-1", "status": "filled", "symbol": "AAPL260116C00200000", "side": "buy",
              "client_order_id": "cid-1", "qty": "1", "filled_qty": "1", "filled_avg_price": "1.40"}
    with patch.object(reconcile, "get_order_by_client_id", return_value=remote), \
         patch.object(reconcile, "post_discord"):
        reconcile.reconcile_pending_orders(store)
    assert store.fetchall("SELECT status FROM orders WHERE id=?", (oid,))[0][0] == "filled"
    assert store.get_position("AAPL260116C00200000")["qty"] == 1
