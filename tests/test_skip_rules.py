from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from lavish_core.trading import skip_rules as rules
from lavish_core.trading import trade_handler as th

TUESDAY_10AM = datetime(2027, 1, 5, 15, 0, tzinfo=timezone.utc)
ALL = frozenset(rules.RULES)


@pytest.mark.parametrize("now,premium,expected", [
    (TUESDAY_10AM, 1.0, None),
    (TUESDAY_10AM, 0.50, None),
    (TUESDAY_10AM, 0.49, "cheap"),
    (TUESDAY_10AM + timedelta(days=3), 1.0, "friday"),
    (TUESDAY_10AM + timedelta(hours=3, minutes=59), 1.0, None),
    (TUESDAY_10AM + timedelta(hours=4), 1.0, "late_day"),
    (datetime(2027, 7, 6, 17, 59, tzinfo=timezone.utc), 1.0, None),
    (datetime(2027, 7, 6, 18, 0, tzinfo=timezone.utc), 1.0, "late_day"),
])
def test_rules(now, premium, expected):
    reason = rules.skip_reason(premium, rules=ALL, now=now)
    assert (reason is None) if expected is None else reason.startswith(f"skip_rule_{expected}:")
    assert rules.skip_reason(premium, rules=frozenset(), now=now) is None


def test_setting():
    assert rules.parse("") == rules.parse("off") == frozenset()
    assert rules.parse("ALL") == ALL
    assert rules.parse("friday, cheap") == {"friday", "cheap"}
    for bad in ("fridays", "all,cheap", "off,friday"):
        with pytest.raises(ValueError):
            rules.parse(bad)


@pytest.mark.parametrize("active,bought", [(frozenset(), True), (frozenset({"cheap"}), False)])
def test_buy_step_obeys_the_setting(active, bought):
    contract = dict(symbol="TSLA270115C00440000", mid_price=.4, bid=.4, ask=.4)
    with patch.object(rules, "ACTIVE", active), patch.object(th, "TRADE_MODE", "dry"), \
         patch.object(th, "resolve_and_price_contract", return_value=contract), \
         patch.object(th, "_kill_switch_reason", return_value=None), patch.object(th, "_market_closed_reason", return_value=None), \
         patch.object(th.log, "info") as info, patch.object(th.log, "warning") as warning:
        th._finish_option_entry({"source": "patreon"}, "TSLA", "CALL", 440, date.today() + timedelta(days=5), .9, None, None, 2000, "", True)
    assert any("would BUY" in c.args[0] for c in info.call_args_list) == bought
    assert any("skip_rule_cheap" in str(c.args) for c in warning.call_args_list) != bought


def test_report_compares_results_with_and_without_the_rules():
    import duckdb
    from lavish_core.reporting import alert_tracker as tracker

    class Store:
        con = duckdb.connect()

        def fetchall(self, sql, params=()):
            return self.con.execute(sql, params).fetchall()

    store = Store()
    store.con.execute(tracker.SCHEMA)
    for name, ask, exit_bid in (("a", 1.0, 1.5), ("b", .3, .1)):
        store.con.execute("INSERT INTO alert_tracks(id,entry_at,entry_ask,her_exit_bid,status) VALUES (?,?,?,?,'open')",
                          (name, TUESDAY_10AM.isoformat(), ask, exit_bid))
    text = tracker.summary(store)
    assert "Followed her, with skip rules: +48.4% per trade, 1 of 2 trades kept." in text
