from datetime import date, timedelta
from unittest.mock import patch
import os
import subprocess
import sys

import pytest

import lavish_core.trade.options_exit_monitor as oem
from lavish_core.db.hybrid_store import HybridStore


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(seconds, 1)


def position(symbol, price=2.0, qty=4):
    store = HybridStore(oem.DEFAULT_DB)
    try:
        order = store.submit_order(symbol, "buy", qty)
        store.log_fill(order, symbol, "buy", qty, price)
        return store.get_position_epoch(symbol)
    finally:
        store.con.close()


def run(symbol, epoch, quotes, is_open, *, held=0.0, expiry=None, hours=312.0, clock=None):
    clock = clock or Clock()
    sold = []

    def place(contract_symbol, side, qty, order_type="limit", limit_price=None, client_order_id=None):
        sold.append((clock.now, qty, limit_price))
        return {"id": f"o{len(sold)}-{symbol}", "status": "filled", "filled_avg_price": str(limit_price), "filled_qty": str(qty)}

    with patch.object(oem, "time") as mocked, patch.object(oem, "latest_quote", return_value=100.0), \
         patch.object(oem, "latest_option_quote", side_effect=lambda s: dict(zip(("bid", "ask"), (quotes(clock.now),) * 2))), \
         patch.object(oem, "place_option_order", side_effect=place), patch.object(oem, "post_discord"), \
         patch.object(oem, "get_order_by_client_id", return_value=None), \
         patch.object(oem, "get_clock", side_effect=lambda: {"is_open": is_open(clock.now), "next_close": "2100-01-01T00:00:00Z"}), \
         patch.object(oem, "_held_seconds", return_value=held), patch.object(oem, "POLL_INTERVAL_SEC", 3600.0), \
         patch.multiple(oem, MAX_MONITOR_HOURS=hours, OUR_STOP_LOSS_PCT=1.0, OUR_TRAIL_TRIGGER_PCT=9.0,
                        SCALE_OUT_GAIN_PCT=1.0, SCALE_OUT_FRACTION=0.5, RUNNER_BREAKEVEN_STOP=False):
        mocked.time.side_effect = clock.time
        mocked.sleep.side_effect = clock.sleep
        result = oem.watch_and_exit("TSLA", symbol, 4, "call", 2.0, expiry=expiry, position_epoch=epoch)
    return result, sold, clock


def test_position_is_held_past_eight_hours_until_the_limit():
    symbol = "TSLA300118C00100000"
    result, sold, clock = run(symbol, position(symbol), lambda now: 2.0, lambda now: True)
    assert result["reason"] == "max_hold_timeout"
    assert clock.now - 1_000_000 >= 312 * 3600


def test_restart_does_not_restart_the_hold_limit():
    symbol = "TSLA300118C00101000"
    result, sold, clock = run(symbol, position(symbol), lambda now: 2.0, lambda now: True, held=310 * 3600)
    assert result["reason"] == "max_hold_timeout"
    assert clock.now - 1_000_000 < 3 * 3600


def test_nothing_is_sold_while_the_market_is_closed():
    symbol = "TSLA300118C00102000"
    opens = 1_000_000 + 40_000
    result, sold, _ = run(symbol, position(symbol), lambda now: 9.0, lambda now: now >= opens)
    assert sold and min(when for when, _, _ in sold) >= opens
    assert sold[0][1] == 2


def test_hold_limit_reached_overnight_waits_for_the_open():
    symbol = "TSLA300118C00103000"
    opens = 1_000_000 + 40_000
    result, sold, _ = run(symbol, position(symbol), lambda now: 2.0, lambda now: now >= opens, held=311.9 * 3600)
    assert result["reason"] == "max_hold_timeout"
    assert sold[0][0] >= opens


def test_expired_contract_is_not_held_open():
    symbol = "TSLA200117C00104000"
    result, sold, _ = run(symbol, position(symbol), lambda now: 2.0, lambda now: False, expiry=date.today() - timedelta(days=1))
    assert result["reason"] == "expiry_force_close"


def test_peak_survives_a_restart_and_never_drops():
    symbol = "TSLA300118C00105000"
    epoch = position(symbol)
    store = HybridStore(oem.DEFAULT_DB)
    try:
        store.save_position_peak(symbol, epoch, 0.8)
        store.save_position_peak(symbol, epoch, 0.3)
        assert store.get_position_peak(symbol, epoch) == pytest.approx(0.8)
        assert store.get_position_peak(symbol, "other") is None
    finally:
        store.con.close()


@pytest.mark.parametrize("profile,expected", [("tight", "8.0 0.5 0.8"), ("patient", "312.0 1.0 0.5")])
def test_profiles(profile, expected):
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPTIONS_")}
    env["OPTIONS_EXIT_PROFILE"] = profile
    code = ("import lavish_core.trade.options_exit_monitor as m;"
            "print('RESULT',m.MAX_MONITOR_HOURS,m.OUR_STOP_LOSS_PCT,m.SCALE_OUT_FRACTION)")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True).stdout
    assert f"RESULT {expected}" in out
