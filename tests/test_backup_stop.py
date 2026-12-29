"""A stop resting at the broker must protect a crash without ever causing a double sell."""
import random
from datetime import date, timedelta

import pytest

import lavish_core.trade.backup_stop as bs
import lavish_core.trade.broker as broker_module
import lavish_core.trade.exit_state as exit_state
import lavish_core.trade.options_exit_monitor as oem
import lavish_core.trade.reconcile as reconcile
from lavish_core.db.hybrid_store import HybridStore
from lavish_core.trade.broker_errors import BrokerOrderRejected

SYM = "TSLA270115C00100000"
DONE = ("filled", "canceled", "expired", "rejected")


class Broker:
    """Holds the position, refuses oversells, and fires stops on its own."""

    def __init__(self, qty, rng=None, fault=0.0, tifs=("gtc", "day")):
        self.held, self.orders, self.bid, self.tick = qty, {}, 10.0, 0
        self.rng, self.fault, self.tifs, self.path, self.crash_at = rng or random.Random(0), fault, tifs, None, None
        self.fill_limits = True
        self.max_sell_orders = 0

    def _maybe_fail(self):
        if self.rng.random() < self.fault:
            raise TimeoutError("synthetic outage")

    def reserved(self):
        return sum(o["qty"] - o["filled_qty"] for o in self.orders.values() if o["status"] not in DONE)

    def step(self):
        self.tick += 1
        assert self.tick < 900, "the bot never got out"
        if self.path:
            self.bid = self.path(self.tick)
        if self.crash_at is not None and self.tick >= self.crash_at:
            self.crash_at = None
            raise KeyboardInterrupt
        for order in self.orders.values():
            if order["type"] == "stop" and order["status"] not in DONE and self.bid <= order["stop"]:
                self._fill(order, order["qty"] - order["filled_qty"] if self.rng.random() < .7 else 1)

    def _fill(self, order, qty):
        qty = min(qty, order["qty"] - order["filled_qty"])
        price = max(self.bid, .01)
        total = order["filled_qty"] + qty
        order["filled_avg_price"] = ((order["filled_avg_price"] or 0) * order["filled_qty"] + price * qty) / total
        order["filled_qty"] = total
        self.held -= qty
        assert self.held >= 0, "sold more than was held"
        order["status"] = "filled" if total == order["qty"] else "partially_filled"

    def place(self, *, contract_symbol, side, qty, order_type, client_order_id, limit_price=None, stop_price=None,
              time_in_force="day"):
        assert side == "sell"
        before = self.rng.random() < self.fault
        if before:
            raise TimeoutError("lost before the broker saw it")
        if order_type == "stop" and time_in_force not in self.tifs:
            raise BrokerOrderRejected(422, "time in force")
        if qty > self.held - self.reserved():
            raise BrokerOrderRejected(403, "insufficient qty available")
        order = dict(id=f"o{len(self.orders)}", symbol=contract_symbol, side=side, qty=int(qty), type=order_type, stop=stop_price,
                     client_order_id=client_order_id, status="new", filled_qty=0, filled_avg_price=None)
        self.orders[order["id"]] = order
        self.max_sell_orders = max(self.max_sell_orders, sum(o["status"] not in DONE for o in self.orders.values()))
        if order_type == "limit" and self.fill_limits:
            self._fill(order, qty if self.rng.random() < .8 else 1)
        self._maybe_fail()
        return self.view(order)

    def view(self, order):
        return {k: v for k, v in order.items() if k not in ("type", "stop")}

    def get(self, oid):
        self._maybe_fail()
        order = self.orders[oid]
        if order["type"] == "limit" and order["status"] == "partially_filled" and self.rng.random() < .5:
            self._fill(order, order["qty"])
        return self.view(order)

    def by_client(self, cid):
        self._maybe_fail()
        return next((self.view(o) for o in self.orders.values() if o["client_order_id"] == cid), None)

    def cancel(self, oid):
        self._maybe_fail()
        if self.orders[oid]["status"] not in DONE:
            self.orders[oid]["status"] = "canceled"
        return True


@pytest.fixture
def world(tmp_path, monkeypatch):
    def build(qty=4, **kw):
        path = tmp_path / f"{random.random()}.duckdb"
        b = Broker(qty, **kw)
        clock = {"t": 0.0}

        def sleep(seconds=0):
            clock["t"] += seconds
            b.step()
        for module in (oem, reconcile):
            monkeypatch.setattr(module, "DEFAULT_DB", path)
            monkeypatch.setattr(module, "post_discord", lambda *a: b.__dict__.setdefault("notes", []).append(a[0]))
        monkeypatch.setenv("TRADE_MODE", "paper")
        monkeypatch.setattr(exit_state, "LOST_ORDER_SECONDS", 0)
        monkeypatch.setattr(oem, "BACKUP_STOP_PCT", .65)
        monkeypatch.setattr(oem, "time", type("T", (), {"time": staticmethod(lambda: clock["t"]), "sleep": staticmethod(sleep)}))
        monkeypatch.setattr(bs, "time", type("T", (), {"monotonic": staticmethod(lambda: clock["t"]), "sleep": staticmethod(sleep)}))
        monkeypatch.setattr(bs.BackupStop.__init__, "__defaults__", None, raising=False)
        monkeypatch.setattr(bs.BackupStop.__init__, "__kwdefaults__", {"sleep": sleep})
        monkeypatch.setattr(oem, "latest_quote", lambda *_: 100.0)
        monkeypatch.setattr(oem, "latest_option_quote", lambda *_: {"bid": b.bid, "ask": b.bid})
        monkeypatch.setattr(oem, "_market_open", lambda: True)
        monkeypatch.setattr(oem, "place_option_order", b.place)
        monkeypatch.setattr(oem, "get_order", b.get)
        monkeypatch.setattr(oem, "cancel_order", b.cancel)
        for module in (oem, reconcile, broker_module):
            monkeypatch.setattr(module, "get_order_by_client_id", b.by_client)
        store = HybridStore(path)
        oid = store.submit_order(SYM, "buy", qty)
        store.log_fill(oid, SYM, "buy", qty, 10.0)
        store.con.close()

        def watch(count):
            return oem.watch_and_exit("TSLA", SYM, count, "call", 10.0, expiry=date.today() + timedelta(days=30))

        def ledger():
            s = HybridStore(path)
            try:
                position = s.get_position(SYM)
                sold = s.fetchall("SELECT coalesce(sum(qty),0) FROM fills WHERE side='sell'")[0][0]
                return (position["qty"] if position else 0), sold, s.get_kill_switch()
            finally:
                s.con.close()
        return b, watch, ledger
    return build


def stops(b):
    return [o for o in b.orders.values() if o["type"] == "stop"]


def test_price_steps_down_to_a_valid_tick():
    assert bs.stop_price(10, .65) == 3.5
    assert bs.stop_price(1.23, .65) == .40
    assert bs.stop_price(.10, .65) is None


def test_normal_exit_cancels_the_stop_first(world):
    b, watch, ledger = world()
    b.path = lambda t: 10.0 if t < 5 else 4.9
    result = watch(4)
    assert result["reason"] == "our_stop_loss" and result["filled_qty"] == 4
    assert [o["status"] for o in stops(b)] == ["canceled"] and stops(b)[0]["stop"] == 3.5
    assert b.max_sell_orders == 1 and b.held == 0 and ledger()[:2] == (0, 4)


def test_scale_out_shrinks_the_stop(world):
    b, watch, ledger = world(qty=5)
    b.path = lambda t: 10.0 if t < 5 else 12.5 if t < 90 else 9.0
    result = watch(5)
    assert result["status"] == "exited" and [o["qty"] for o in stops(b)] == [5, 1]
    assert b.held == 0 and ledger()[:2] == (0, 5)


def test_gap_through_both_levels_is_booked_once(world):
    b, watch, ledger = world()
    b.path = lambda t: 10.0 if t < 8 else 2.0
    b.rng.random = lambda: .5
    result = watch(4)
    assert result["reason"] == "backup_stop" and result["option_price"] == 2.0
    assert b.held == 0 and ledger()[:2] == (0, 4)


def test_stop_protects_the_position_while_the_bot_is_dead(world):
    b, watch, ledger = world()
    b.crash_at = 10
    with pytest.raises(KeyboardInterrupt):
        watch(4)
    b.path = lambda t: 1.0
    while b.held:
        b.step()
    reconcile.reconcile_pending_orders()
    assert ledger()[:2] == (0, 4)


def test_restart_adopts_the_stop_instead_of_adding_one(world):
    b, watch, ledger = world()
    b.crash_at = 10
    with pytest.raises(KeyboardInterrupt):
        watch(4)
    b.path = lambda t: 10.0 if t < 40 else 4.9
    watch(4)
    assert len(stops(b)) == 1 and b.held == 0 and ledger()[:2] == (0, 4)


def test_day_order_is_used_when_gtc_is_refused(world):
    b, watch, _ = world(tifs=("day",))
    b.path = lambda t: 10.0 if t < 8 else 4.9
    watch(4)
    assert len(stops(b)) == 1


def test_refused_stop_warns_and_the_bot_still_exits(world):
    b, watch, ledger = world(tifs=())
    b.path = lambda t: 10.0 if t < 40 else 4.9
    assert watch(4)["status"] == "exited"
    assert sum("no backup" in n for n in b.notes) == 1 and ledger()[:2] == (0, 4)


def test_off_by_default():
    assert bs.configured_pct() == 0


def run_random(world, seed):
    rng = random.Random(seed)
    qty = rng.randint(1, 8)
    b, watch, ledger = world(qty=qty, rng=rng, fault=rng.choice((0, .05, .15)))
    price = {"p": 10.0}

    def path(_):
        price["p"] = max(.3, price["p"] * (1 + rng.gauss(0, .05)) * (rng.choice((.25, .6, 1.4)) if rng.random() < .02 else 1))
        return round(price["p"], 2)
    b.path = path
    for _ in range(4):
        if not b.held:
            break
        b.crash_at = b.tick + rng.randint(5, 60) if rng.random() < .3 else None
        try:
            watch(b.held)
        except KeyboardInterrupt:
            b.fault, keep = 0, b.fault
            for _ in range(rng.randint(0, 30)):
                b.step()
            reconcile.reconcile_pending_orders()
            b.fault = keep
    b.fault = 0
    for _ in range(3):
        reconcile.reconcile_pending_orders()
    held, sold, halt = ledger()
    assert held == b.held and sold == qty - b.held, (seed, held, b.held, sold, qty, halt)
    assert b.held == 0 or halt[0], (seed, b.held)
    return b, halt


@pytest.mark.parametrize("seed", range(20))
def test_random_prices_outages_and_crashes_never_oversell_or_lose_a_fill(world, seed):
    run_random(world, seed)
