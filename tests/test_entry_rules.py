# The bot's own account-level entry rules: open positions, entries per day,
# no entries near the close, no late 0DTE entries; fail closed without data.
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

import lavish_core.trade.entry_rules as er
from lavish_core.db.hybrid_store import HybridStore

pytestmark = pytest.mark.real_entry_rules


@pytest.fixture
def store(tmp_path):
    s = HybridStore(tmp_path / "rules.duckdb")
    yield s
    s.con.close()


def _clock(minutes_left):
    return lambda: {"is_open": True,
                    "next_close": (datetime.now(timezone.utc) + timedelta(minutes=minutes_left)).isoformat()}


def _fill(store, symbol):
    oid = store.submit_order(symbol, "buy", 1)
    store.log_fill(oid, symbol, "buy", 1, 1.0)


def test_allows_entry_within_limits(store):
    assert er.entry_rules_ok(store, get_clock=_clock(300)) == (True, "ok")


def test_max_open_positions(store):
    for sym in ("AAA", "BBB", "CCC"):
        _fill(store, sym)
    ok, reason = er.entry_rules_ok(store, get_clock=_clock(300))
    assert not ok and reason.startswith("max_open_positions")


def test_max_entries_per_day_counts_closed_trades_too(store):
    for sym in ("AAA", "BBB", "CCC"):
        _fill(store, sym)
        oid = store.submit_order(sym, "sell", 1)
        store.log_fill(oid, sym, "sell", 1, 1.0)
    ok, reason = er.entry_rules_ok(store, get_clock=_clock(300))
    assert not ok and reason.startswith("max_entries_per_day")


def test_rejected_and_unfilled_canceled_orders_do_not_count(store):
    for status in ("rejected", "canceled", "rejected"):
        oid = store.submit_order("AAA", "buy", 1)
        store.set_order_status(oid, status)
    assert er.entry_rules_ok(store, get_clock=_clock(300))[0]


def test_no_entries_near_the_close(store):
    ok, reason = er.entry_rules_ok(store, get_clock=_clock(10))
    assert not ok and reason.startswith("too_close_to_close")


def test_no_late_zero_dte(store):
    today = datetime.now(er.NY).date()
    assert not er.entry_rules_ok(store, expiry=today, get_clock=_clock(60))[0]
    assert er.entry_rules_ok(store, expiry=today + timedelta(days=1), get_clock=_clock(60))[0]
    assert er.entry_rules_ok(store, expiry=today, get_clock=_clock(200))[0]


def test_fails_closed_without_clock_data(store):
    ok, reason = er.entry_rules_ok(store, get_clock=lambda: {"is_open": True})
    assert not ok and "unavailable" in reason


def test_wired_into_option_entries(tmp_path, monkeypatch):
    import lavish_core.trading.trade_handler as th
    from unittest.mock import patch
    monkeypatch.setattr(th, "TRADE_MODE", "paper")
    monkeypatch.setattr(th, "DEFAULT_DB", tmp_path / "w.duckdb")
    monkeypatch.setattr(th, "latest_quote", lambda *a: 200.)
    monkeypatch.setattr(th, "get_clock", _clock(10))
    contract = {"symbol": "AAPL270116C00200000", "mid_price": 1.5, "bid": 1.48, "ask": 1.52}
    expiry = (date.today() + timedelta(days=5)).isoformat()
    with patch.object(th, "resolve_and_price_contract", return_value=contract), \
         patch.object(th, "_market_closed_reason", return_value=None), \
         patch.object(th, "circuit_breaker_check_ok", return_value=(True, "ok")), \
         patch.object(th, "check_correlation_ok", return_value=(True, "ok")), \
         patch.object(th, "check_pdt_ok", return_value=(True, "ok")), \
         patch.object(th, "place_option_order") as place:
        assert th._execute_option_trade({"ticker": "AAPL", "side": "CALL", "strike": 200.0, "expiry": expiry,
                                         "confidence": 0.9, "amount_usd": 500.0}) is True
    place.assert_not_called()
    s = HybridStore(tmp_path / "w.duckdb")
    try:
        meta = s.fetchall("SELECT meta FROM orders WHERE status='rejected'")[0][0]
        assert "too_close_to_close" in meta
    finally:
        s.con.close()
