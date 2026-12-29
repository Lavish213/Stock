from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import pytest

import lavish_core.reporting.alert_tracker as at
import lavish_core.trading.alert_handler as ah
import lavish_core.trading.trade_handler as th
from lavish_core.db.hybrid_store import HybridStore
from lavish_core.trading.creator_language import posted_premium

START = datetime(2027, 1, 4, 15, 30, tzinfo=timezone.utc)
SIGNAL = dict(source="patreon", ticker="TSLA", side="CALL", strike=440.0, expiry="2027-01-15", posted_premium=1.0)


@pytest.fixture
def store(tmp_path):
    s = HybridStore(duckdb_path=str(tmp_path / "t.duckdb"))
    s.execute(at.SCHEMA)
    yield s
    s.con.close()


def tick(store, now, bid, ask=None, market_open=True):
    quote = {"bid": bid, "ask": ask or bid}
    at.update(store, resolve=lambda *a: dict(symbol="TSLA270115C00440000", **quote), quote=lambda c: quote,
              market_open=market_open, now=now)


def row(store, *cols):
    return store.fetchall(f"SELECT {','.join(cols)} FROM alert_tracks")[0]


@pytest.mark.parametrize("text,price", [
    ("TSLA $440 call. Cheap at .72 a contract", .72), ("AMD $240 call 1/8 @ 1.20", 1.2), ("PYPL $78 call, under .50", .5),
    ("SOFI $30 call. Less than $50 a contract", .5), ("COIN $300 call 1/8, contract is about 2.10", 2.1),
    ("It's $1.60 a contract. AMD $240 call", 1.6), ("TSLA $440 call 1/8", None), ("TSLA $440 call up 20%", None),
    ("TSLA $440 call @ 1.20, under .90", None),
])
def test_posted_price(text, price):
    assert posted_premium(text) == price


def test_full_life_of_an_alert(store):
    assert at.record(store, SIGNAL, now=START)
    assert at.record(store, SIGNAL, now=START) is None
    tick(store, START, 1.0, 1.1)
    tick(store, START + timedelta(hours=1), 1.4)
    tick(store, START + timedelta(hours=4), 1.2)
    tick(store, START + timedelta(days=5), 3.0)
    tick(store, START + timedelta(days=8), 0.5)
    tick(store, START + timedelta(days=12), 9.0, market_open=False)
    assert row(store, "posted", "entry_ask", "hour_bid", "day_bid", "week_bid", "last_bid", "peak_bid", "status") == \
        (1.0, 1.1, 1.4, 1.2, 3.0, 0.5, 3.0, "closed")
    text = at.summary(store)
    assert "Your price vs her price: +10.0%" in text
    assert "too early. 1 of 100" in text


def test_closed_market_alert_is_priced_at_the_next_open(store):
    at.record(store, SIGNAL, now=START)
    tick(store, START, 1.0, market_open=False)
    assert row(store, "status", "entry_ask") == ("waiting", None)
    tick(store, START + timedelta(hours=18), 2.0, 2.2)
    assert row(store, "status", "entry_ask") == ("open", 2.2)


def test_her_exit_is_recorded_once_for_the_named_ticker(store):
    at.record(store, SIGNAL, now=START)
    tick(store, START, 1.0, 1.1)
    quote = lambda c: {"bid": 1.5, "ask": 1.6}
    assert at.record_exit(store, "AMD close it", quote=quote) == 0
    assert at.record_exit(store, "Tesla trade up", quote=quote) == 0
    assert at.record_exit(store, "Close the Tesla trade", quote=quote) == 1
    assert at.record_exit(store, "Close the Tesla trade", quote=lambda c: {"bid": 9.0}) == 0
    assert row(store, "her_exit_bid") == (1.5,)


@pytest.mark.parametrize("bid,verdict", [(2.0, "made money"), (0.5, "lost money")])
def test_verdict_needs_enough_alerts(store, bid, verdict):
    for i in range(at.MIN_ALERTS):
        at.record(store, dict(SIGNAL, strike=400.0 + i), now=START)
    tick(store, START, 1.0, 1.0)
    tick(store, START + timedelta(days=1), bid)
    at.update(store, resolve=None, quote=None, market_open=False, now=START + timedelta(days=20))
    assert verdict in at.summary(store)


def test_no_quote_is_reported_not_hidden(store):
    at.record(store, SIGNAL, now=START)
    at.update(store, resolve=None, quote=None, market_open=False, now=START + timedelta(days=20))
    assert "Never priced: 1" in at.summary(store)


def test_inactive_by_default_and_track_only_never_trades():
    assert not at.active()
    friday = date.today() + timedelta((4 - date.today().weekday()) % 7 + 7)
    with patch.object(ah, "execute_trade_from_post") as trade, patch.object(ah, "_route_exit") as sell, \
         patch.object(ah, "_arm_conditional") as arm, patch.object(ah.alert_tracker, "observe") as seen:
        exp = f"{friday.month}/{friday.day}"
        ah.handle_alert_text(f"TSLA $440 call {exp} @ 1.20", source="patreon", track_only=True)
        ah.handle_alert_text(f"TSLA over $435, $440 calls {exp}", source="patreon", track_only=True)
        ah.handle_alert_text("Close the TSLA trade", source="patreon", track_only=True)
        ah.handle_alert_text("BUY TSLA now", source="patreon", track_only=True)
    trade.assert_not_called(), sell.assert_not_called()
    assert arm.call_count == 1 and arm.call_args.args[-1] is True
    assert seen.call_count == 1
    assert seen.call_args.args[0]["posted_premium"] == 1.2


@pytest.mark.parametrize("mid,posted,bought", [(1.05, 1.0, True), (1.06, 1.0, False), (0.8, 1.0, True), (9.0, None, True)])
def test_price_limit(mid, posted, bought, caplog):
    signal = {"source": "patreon"} if posted is None else {"source": "patreon", "posted_premium": posted}
    contract = dict(symbol="TSLA270115C00440000", mid_price=mid, bid=mid, ask=mid)
    with patch.object(th, "TRADE_MODE", "dry"), patch.object(th, "resolve_and_price_contract", return_value=contract), \
         patch.object(th, "_kill_switch_reason", return_value=None), patch.object(th, "_market_closed_reason", return_value=None), \
         patch.object(th.log, "info") as info, patch.object(th.log, "warning") as warning:
        th._finish_option_entry(signal, "TSLA", "CALL", 440, date.today() + timedelta(days=5), .9, None, None, 2000, "", True)
    assert any("would BUY" in c.args[0] for c in info.call_args_list) == bought
    assert any("premium_over_posted" in str(c.args) for c in warning.call_args_list) != bought
