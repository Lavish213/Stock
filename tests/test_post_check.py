import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

import lavish_core.reporting.alert_tracker as at
import lavish_core.trading.alert_handler as ah
from lavish_core.db.hybrid_store import HybridStore
from lavish_core.trading import post_check as pc

NOW = datetime(2027, 1, 4, 16, 0, tzinfo=timezone.utc)
READ = ah.trade_cards


def on_day(now):
    return patch.object(ah, "trade_cards", lambda text, today: READ(text, today=now.date()))


@pytest.fixture(autouse=True)
def queue(tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "DEFAULT_DB", tmp_path / "brain.db")
    return tmp_path


@pytest.mark.parametrize("text,want", [
    ("SPY TRADE: $687 call strike Jan 8th", "BUY SPY $687 call expiring 2027-01-08"),
    ("A whale put up $316k on this trade Stock: LRCX STRIKE $190 Exp 1-15-2027", "TRACK ONLY LRCX $190 call expiring 2027-01-15"),
    ("Entry trigger: $885\nSPY $890 call strike Jan 8th. Stop loss $880", "WAIT THEN BUY SPY $890 call expiring 2027-01-08 (stop 880) when price does: above 885.0"),
    ("Sell half of SPY trade", "SELL 50% of the matching option, if you hold it"),
    ("SNDK SET UP INVALIDATED", "STOP WAITING on SNDK"),
    ("Good morning everyone", "NOTHING. The bot would leave this post alone"),
    ("SPY $687 call strike Jan 8th hit for 80%", "NOTHING. The bot would leave this post alone"),
])
def test_says_what_the_bot_would_do(text, want):
    with on_day(NOW):
        assert pc.check(text) == [want]


def test_check_reaches_nothing_real():
    with on_day(NOW), patch.object(ah, "execute_trade_from_post") as buy, patch.object(ah, "post_discord") as post, \
            patch.object(ah.alert_tracker, "observe") as track, patch.object(ah.alert_tracker, "observe_exit") as leave:
        for text in ("SPY TRADE: $687 call strike Jan 8th", "Sell SPY trade", "SNDK SET UP INVALIDATED", "SPY strike $687 maybe Jan 8"):
            pc.check(text)
    for real in (buy, post, track, leave):
        real.assert_not_called()


def test_check_does_not_write_research(tmp_path, monkeypatch):
    journal = tmp_path / "research.db"
    monkeypatch.setenv("RESEARCH_CONTEXT_DB", str(journal))
    pc.check("SPY TRADE: $687 call strike Jan 8th")
    assert not journal.exists()
    import os
    assert os.environ["RESEARCH_CONTEXT_DB"] == str(journal)


def test_pasted_post_is_tracked_once_and_never_bought():
    got = []
    with on_day(NOW), patch.object(ah, "execute_trade_from_post") as buy, \
            patch.object(ah.alert_tracker, "observe", got.append):
        pc.add_to_tracker("SPY TRADE: $687 call strike Jan 8th")
        assert (pc.drain(), pc.drain()) == (1, 0)
    buy.assert_not_called()
    assert [(s["ticker"], s["strike"], s["source"]) for s in got] == [("SPY", 687.0, "patreon_paste")]


def test_pasted_waiting_setup_is_watch_only():
    with on_day(NOW), patch.object(ah, "_arm_card") as arm:
        pc.add_to_tracker("Entry trigger: $885\nSPY $890 call strike Jan 8th")
        pc.drain()
    assert arm.call_args.kwargs == {"track_only": True}


def test_old_and_broken_lines_are_skipped():
    seen = []
    pc.add_to_tracker("old", now=NOW - timedelta(hours=13))
    with open(pc.queue_path(), "a") as f:
        f.write("{broken\n" + json.dumps({"at": NOW.isoformat()}) + "\n")
    pc.add_to_tracker("good", now=NOW)
    assert pc.drain(handle=lambda text, **k: seen.append((text, k)), now=NOW) == 1
    assert seen == [("good", {"source": "patreon_paste", "track_only": True})]


def test_a_post_left_by_a_crash_is_still_read():
    seen = []
    pc.add_to_tracker("first", now=NOW)
    pc.queue_path().rename(pc.queue_path().with_suffix(".reading"))
    pc.add_to_tracker("second", now=NOW)
    take = lambda text, **k: seen.append(text)
    pc.drain(handle=take, now=NOW)
    pc.drain(handle=take, now=NOW)
    assert seen == ["first", "second"]


def test_queue_is_private():
    pc.add_to_tracker("x")
    assert pc.queue_path().stat().st_mode & 0o077 == 0


def test_command(capsys):
    assert pc.main(["SPY", "TRADE:", "$687", "call", "strike", "Dec", "31"]) == 0
    assert not pc.queue_path().exists()
    assert pc.main(["--track", "Good morning"]) == 0
    assert "NOTHING" in capsys.readouterr().out and pc.queue_path().exists()


def test_report_splits_whale_posts_from_her_own(tmp_path):
    store = HybridStore(duckdb_path=str(tmp_path / "t.duckdb"))
    store.execute(at.SCHEMA)
    for ticker, whale, end in (("SPY", False, .5), ("GS", True, 2.0)):
        at.record(store, dict(source="patreon", ticker=ticker, side="CALL", strike=100, expiry="2027-01-15", whale=whale), now=NOW)
        store.execute("UPDATE alert_tracks SET entry_ask=1, entry_bid=1, last_bid=?, entry_at=?, status='closed' WHERE ticker=?",
                      (end, NOW.isoformat(), ticker))
    text = at.summary(store)
    store.con.close()
    assert "Whale posts: +98.1% per trade, 1 trades." in text
    assert "Her own trades: -51.0% per trade, 1 trades." in text


def test_card_marks_whale_posts():
    got = []
    with on_day(NOW), patch.object(ah.alert_tracker, "observe", got.append), patch.object(ah, "execute_trade_from_post"):
        ah.handle_alert_text("A whale is targeting GS. Trade: strike $830 Jan 8th", source="patreon_email")
        ah.handle_alert_text("SPY TRADE: $687 call strike Jan 8th", source="patreon_email")
    assert [s.get("whale", False) for s in got] == [True, False]
