# Scale-out rules modelled on the creator's own trade management: at her
# target (or +20% premium without one) sell 80%, keep a runner whose stop is
# breakeven; her own "sell N% / closed" posts trim or close the position.
from __future__ import annotations

import itertools
from unittest.mock import patch

import pytest

import lavish_core.trade.options_exit_monitor as oem
from lavish_core.db.hybrid_store import HybridStore

SYM = "TSLA260101C00100000"


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "scale.duckdb"
    monkeypatch.setattr(oem, "DEFAULT_DB", path)
    return path


def _hold(db, qty):
    store = HybridStore(db)
    try:
        oid = store.submit_order(SYM, "buy", qty)
        store.log_fill(oid, SYM, "buy", qty, 10.0)
        return store.get_position_epoch(SYM)
    finally:
        store.con.close()


def _run(db, qty, underlying, premiums, **kw):
    """underlying/premiums: callables of the tick number."""
    tick = itertools.count()
    state = {"t": 0}
    sales = []

    def quote(_):
        state["t"] = next(tick)
        return underlying(state["t"])

    def option_quote(_):
        p = premiums(state["t"])
        return {"bid": p - .05, "ask": p + .05}

    def place(**order):
        sales.append(order["qty"])
        return {"id": f"x{len(sales)}", "status": "filled", "filled_qty": str(order["qty"]),
                "filled_avg_price": str(order["limit_price"])}

    with patch.object(oem, "time") as t, \
         patch.object(oem, "latest_quote", side_effect=quote), \
         patch.object(oem, "latest_option_quote", side_effect=option_quote), \
         patch.object(oem, "place_option_order", side_effect=place), \
         patch.object(oem, "get_order"), patch.object(oem, "cancel_order"), \
         patch.object(oem, "post_discord") as discord:
        t.sleep.side_effect = lambda *_: None
        t.time.side_effect = itertools.count()
        result = oem.watch_and_exit(underlying_symbol="TSLA", contract_symbol=SYM, qty=qty,
                                    option_side="call", entry_price=10.0, **kw)
    return result, sales, discord


def _position(db):
    store = HybridStore(db)
    try:
        return store.get_position(SYM)
    finally:
        store.con.close()


def test_her_target_sells_80_percent_then_runner_stops_at_breakeven(db):
    _hold(db, 5)
    # target hit on tick 1; premium then falls back to entry
    result, sales, _ = _run(db, 5, underlying=lambda i: 100 if i < 1 else 110,
                            premiums=lambda i: 14.0 if i < 3 else 9.9, target_underlying=105.0)
    assert sales == [4, 1]
    assert result["status"] == "exited" and result["reason"] == "runner_breakeven_stop"
    assert result["trims"] == [{"qty": 4, "price": 14.0, "reason": "her_target"}]
    assert _position(db) is None


def test_no_target_takes_profit_at_20_percent_and_keeps_runner(db):
    _hold(db, 10)
    result, sales, _ = _run(db, 10, underlying=lambda i: 100,
                            premiums=lambda i: 12.5 if i < 4 else 9.0)
    assert sales == [8, 2]
    assert result["trims"][0]["reason"] == "our_take_profit"
    assert result["reason"] == "runner_breakeven_stop"


def test_single_contract_take_profit_sells_it_all(db):
    _hold(db, 1)
    result, sales, _ = _run(db, 1, underlying=lambda i: 100, premiums=lambda i: 12.5)
    assert sales == [1]
    assert result["reason"] == "our_take_profit" and "trims" not in result


def test_her_stop_still_closes_the_whole_position(db):
    _hold(db, 5)
    result, sales, _ = _run(db, 5, underlying=lambda i: 90, premiums=lambda i: 10.0,
                            target_underlying=105.0, stop_underlying=95.0)
    assert sales == [5] and result["reason"] == "her_stop"


def test_restart_after_scale_out_does_not_trim_again(db):
    epoch = _hold(db, 1)
    store = HybridStore(db)
    store.mark_scaled_out(SYM, epoch)
    store.con.close()
    # Target is already exceeded; a restarted monitor must treat the 1 lot
    # as the runner, not sell it at the target.
    result, sales, _ = _run(db, 1, underlying=lambda i: 110,
                            premiums=lambda i: 14.0 if i < 5 else 9.95, target_underlying=105.0)
    assert result["reason"] == "runner_breakeven_stop" and sales == [1]


def test_her_trim_post_sells_her_fraction(db):
    _hold(db, 10)
    store = HybridStore(db)
    store.request_exit(SYM, 0.9, "sell 90% and ride the rest")
    store.con.close()
    result, sales, _ = _run(db, 10, underlying=lambda i: 100,
                            premiums=lambda i: 11.0 if i < 3 else 9.5)
    assert sales == [9, 1]
    assert result["trims"][0]["reason"] == "her_exit_post"


def test_her_close_post_closes_everything(db):
    _hold(db, 4)
    store = HybridStore(db)
    store.request_exit(SYM, 1.0, "trade closed")
    store.con.close()
    result, sales, _ = _run(db, 4, underlying=lambda i: 100, premiums=lambda i: 10.5)
    assert sales == [4] and result["reason"] == "her_exit_post"
    store = HybridStore(db)
    assert store.fetchall("SELECT count(*) FROM exit_requests")[0][0] == 0
    store.con.close()


def test_exit_request_from_an_earlier_position_is_ignored(db):
    store = HybridStore(db)
    store.execute("INSERT INTO exit_requests VALUES (?,?,?,?,?)", (SYM, "old-epoch", 1.0, "", None))
    store.con.close()
    _hold(db, 1)
    result, sales, _ = _run(db, 1, underlying=lambda i: 100,
                            premiums=lambda i: 10.0 if i < 3 else 4.0)
    assert result["reason"] == "our_stop_loss"


def test_request_exit_needs_a_confirmed_position(db):
    store = HybridStore(db)
    try:
        assert store.request_exit(SYM, 0.5) is None
        with pytest.raises(ValueError):
            store.request_exit(SYM, 1.5)
    finally:
        store.con.close()


@pytest.mark.parametrize("qty,expected", [(1, 1), (2, 1), (3, 2), (5, 4), (10, 8)])
def test_scale_out_quantity(qty, expected):
    assert oem.scale_out_qty(qty, 0.8) == expected
