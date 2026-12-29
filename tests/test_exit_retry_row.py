from lavish_core.db.hybrid_store import HybridStore
from lavish_core.trade.exit_state import ExitState

SYM = "TSLA270115C00100000"


def test_retry_after_an_outage_reuses_its_row(tmp_path):
    path = tmp_path / "x.duckdb"
    store = HybridStore(path)
    oid = store.submit_order(SYM, "buy", 2)
    store.log_fill(oid, SYM, "buy", 2, 1.0)
    state = ExitState(2, db_path=path, symbol=SYM)
    calls = []

    def submit(qty, client_id):
        calls.append(client_id)
        if len(calls) == 1:
            raise TimeoutError
        return dict(id="b1", status="filled", filled_qty=2, filled_avg_price=2.0, client_order_id=client_id)
    attempt = lambda: state.attempt(submit, lambda cid: None, lambda oid: {}, lambda oid: True, 1, lambda: None)
    assert attempt() is None
    assert attempt()["status"] == "exited"
    assert calls[0] == calls[1]
    assert store.fetchall("SELECT status, count(*) FROM orders WHERE side='sell' GROUP BY 1") == [("filled", 1)]
    store.con.close()


def test_restart_gives_up_on_a_sell_the_broker_never_got(tmp_path, monkeypatch):
    import lavish_core.trade.exit_state as module
    path = tmp_path / "y.duckdb"
    store = HybridStore(path)
    oid = store.submit_order(SYM, "buy", 2)
    store.log_fill(oid, SYM, "buy", 2, 1.0)
    store.submit_order(SYM, "sell", 2, venue="paper", status="submission_unknown", client_id="exit_lost",
                       meta={"exit_state": True, "position_epoch": store.get_position_epoch(SYM)})
    state = ExitState(2, db_path=path, symbol=SYM)
    sent = []

    def submit(qty, client_id):
        sent.append(client_id)
        return dict(id="b1", status="filled", filled_qty=2, filled_avg_price=2.0, client_order_id=client_id)
    attempt = lambda: state.attempt(submit, lambda cid: None, lambda oid: {}, lambda oid: True, 1, lambda: None)
    for _ in range(4):
        assert attempt() is None
    assert not sent
    monkeypatch.setattr(module, "LOST_ORDER_SECONDS", 0)
    assert [r for r in (attempt() for _ in range(3)) if r][0]["status"] == "exited"
    assert len(sent) == 1
    store.con.close()
