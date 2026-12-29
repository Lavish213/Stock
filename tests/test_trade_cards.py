"""The creator's real post format. Wording is shortened from real posts to the parts that carry the trade."""
from datetime import date
from unittest.mock import patch

import pytest

import lavish_core.trading.alert_handler as ah
from lavish_core.trading import trade_cards as tc
from lavish_core.trading.creator_exits import exit_fraction

DAY = date(2025, 12, 2)

REAL = [
    ("SPY TRADE : $685 call strike Dec 5th.", [("SPY", "CALL", 685, "2025-12-05")]),
    ("134K Call buyer On ASML . Strike $1130 Dec 5th.\nIt's up to you if you want to take it.", [("ASML", "CALL", 1130, "2025-12-05")]),
    ("A whale is targeting GS today . Set a stop loss of $812.00. Trade : strike $830 Dec 5th", [("GS", "CALL", 830, "2025-12-05")]),
    ("The ticker can be found if you search. Trade: COGT STRIKE $50 Expiration Jan /16/2026", [("COGT", "CALL", 50, "2026-01-16")]),
    ("A whale loaded $330K on this stock called ASAN . Trade: $13.5 strike 12/26/2025\n"
     "Another whale loaded $1.4 on this stock called HUN\nTRADE: strike $12 Exp Feb 20th 2026",
     [("ASAN", "CALL", 13.5, "2025-12-26"), ("HUN", "CALL", 12, "2026-02-20")]),
    ("SPY TRADE: 676 strike puts . Exp 12/05\nStop loss $683.00", [("SPY", "PUT", 676, "2025-12-05")]),
    ("I started a long on Netflix . $100 strike March 20th 2026.", [("NFLX", "CALL", 100, "2026-03-20")]),
    ("Whale buys $250k on VRTX calls. Strike $520 Exp March /20/2026", [("VRTX", "CALL", 520, "2026-03-20")]),
    ("Someone just put $13 million on Tesla .\nStrike $550 Exp Jan 16 2026", [("TSLA", "CALL", 550, "2026-01-16")]),
    ("Trade: (SNOW) Strike $285 Exp Dec 05th 2025", [("SNOW", "CALL", 285, "2025-12-05")]),
    ("Spy trade\nTrade $687 strike call buy\nExp Dec 5th Take profits when green", [("SPY", "CALL", 687, "2025-12-05")]),
    ("TRADE: MLTX Strike $20 Call buy Exp Jan 16th 2026", [("MLTX", "CALL", 20, "2026-01-16")]),
    ("a whale put up $316k on this trade Stock: LRCX STRIKE $190 Exp 1-16-2026", [("LRCX", "CALL", 190, "2026-01-16")]),
    ("Risky Whale trade\nTrade| RKLB\nCall STRIKE $80\nJan 9", [("RKLB", "CALL", 80, "2026-01-09")]),
    ("a whale put up $600k on this trade .\nTrade : ARM\nSTRIKE $130\nExp Feb 20th", [("ARM", "CALL", 130, "2026-02-20")]),
]


@pytest.mark.parametrize("text,want", REAL)
def test_real_format(text, want):
    assert [(c["ticker"], c["side"], c["strike"], c["expiry"]) for c in tc.trade_cards(text, today=DAY)] == want


@pytest.mark.parametrize("verb", ["put up", "put in", "just put", "put $5 million on", "put 450K in"])
def test_money_put_into_a_trade_is_not_a_put_option(verb):
    assert tc.trade_cards(f"A whale {verb} this. Stock: LRCX strike $190 exp Dec 19", today=DAY)[0]["side"] == "CALL"


@pytest.mark.parametrize("text", [
    "Stock: LRCX strike $190 exp Dec 19 hit for 80%",
    "Stock: LRCX strike $190 exp Dec 19. Not touching this one",
    "Don't take this trade. Stock: LRCX strike $190 exp Dec 19",
    "I sold my LRCX strike $190 exp Dec 19",
    "Stock: LRCX strike $190 exp Dec 19 no longer valid",
    "Stock: LRCX strike $190 exp Dec 19. I like it at $185",
    "Stock: LRCX strike $190 exp Dec 19. Entry above $185 or above $187",
    "Stock: LRCX strike $190 call exp Dec 19. Entry below $185",
    "Stock: LRCX strike $190 exp Dec 19. Wait for confirmation",
    "SNDK SET UP INVALIDATED. Stock: SNDK strike $900 exp Dec 19",
    "Congrats to everyone in LRCX strike $190 exp Dec 19",
    "LRCX strike $190 call and strike $180 put exp Dec 19",
    "Stock: LRCX strike $190",
    "Stock: LRCX exp Dec 19",
    "Strike $190 exp Dec 19",
    "AMD or LRCX strike $190 exp Dec 19",
    "Stock: LRCX strike $190 exp Feb 20th 2036",
    "Stock: LRCX strike $190 exp Dec 1 2025",
    "see comments",
    "Stock: LRCX strike $190 exp Dec 19? thoughts",
    "Stock: LRCX strike $190 calls exp Dec 19 on a breakout",
    "Tomorrow only. Stock: LRCX strike $190 exp Dec 19. Entry above $185",
])
def test_anything_unclear_is_left_alone(text):
    assert tc.trade_cards(text, today=DAY) == []


def _route(text, **kw):
    with patch.object(ah, "trade_cards", lambda text, today: tc.trade_cards(text, today=DAY)), patch.object(ah, "execute_trade_from_post") as buy, \
         patch.object(ah.alert_tracker, "observe") as track, patch.object(ah, "_route_exit", return_value=False):
        ah.handle_alert_text(text, source=kw.pop("source", "patreon_email"), **kw)
    return buy, track


def test_her_own_trade_is_bought_and_whale_trade_is_only_tracked():
    buy, track = _route("SPY TRADE: 676 strike puts . Exp 12/05\nStop loss $683.00")
    assert buy.call_args.args[0]["side"] == "PUT" and buy.call_args.args[0]["stop_hint"] == 683 and track.call_count == 1
    buy, track = _route("A whale put up $316k. Stock: LRCX STRIKE $190 Exp 1-16-2026")
    assert not buy.called and track.call_count == 1
    with patch.object(tc, "BUY_WHALE_TRADES", "buy"):
        buy, _ = _route("A whale put up $316k. Stock: LRCX STRIKE $190 Exp 12-19-2025")
    assert buy.call_count == 1


def test_long_dated_and_two_trade_posts_and_review_mode_are_only_tracked():
    assert not _route("I started a long on Netflix . $100 strike March 20th 2026.")[0].called
    buy, track = _route("Stock: ASAN strike $13.5 exp 12/26/2025\nStock: HUN strike $12 exp 12/19/2025")
    assert not buy.called and track.call_count == 2
    assert not _route("SPY TRADE: 676 strike puts . Exp 12/05", track_only=True)[0].called


def test_a_trade_for_tomorrow_is_not_bought_today():
    buy, track = _route("I am giving trades to fulfill tomorrow.\nTrade: (SNOW) Strike $285 Exp Dec 05th 2025")
    assert not buy.called and track.call_count == 1


def test_other_sources_keep_the_normal_reader():
    with patch.object(ah, "trade_cards") as cards:
        _route("Stock: LRCX strike $190 exp Dec 19", source="discord")
    cards.assert_not_called()


def test_sell_spy_trade_for_a_profit_closes_it():
    assert exit_fraction("Sell spy trade for a profit. Spy reached target .") == 1.0
    assert exit_fraction("When it hits 690 sell spy trade for a profit") is None


@pytest.mark.parametrize("words", [
    "Entry trigger: $185", "Entry above $185", "Break and hold above $185", "Entry trigger: Break $185 and hold above it.",
    "Enter if the five minute candle closes above $185", "Reclaim the $183-$185 range and hold above this area", "once it breaks $185",
])
def test_a_trade_that_waits_is_armed_and_never_bought_now(words):
    text = f"LRCX SET UP\nStrike $190 calls\nExp 12/19/2025\n{words}\nStop loss $178\nTarget 1: $195\nTarget 2: $200"
    assert tc.trade_cards(text, today=DAY)[0]["condition"] == {"direction": "above", "level": 185}
    with patch.object(ah, "_arm_card") as arm:
        buy, _ = _route(text)
    assert not buy.called and arm.call_args.args[1]["level"] == 185 and arm.call_args.kwargs["track_only"] is False
    with patch.object(ah, "_arm_card") as arm:
        _route("A whale put up $316k\n" + text)
    assert arm.call_args.kwargs["track_only"] is True


def test_a_year_is_not_a_strike():
    assert tc.trade_cards("LRCX Exp Dec 19 2025 strike 190 call", today=DAY)[0]["strike"] == 190


def test_unreadable_trade_tells_the_owner_and_buys_nothing():
    with patch.object(ah, "post_discord") as note:
        buy, track = _route("Stock: LRCX strike $190 exp Dec 19. I like it at $185")
    assert not buy.called and not track.called and "couldn't read" in note.call_args.args[0]


@pytest.mark.parametrize("text,tickers,rest", [
    ("SNDK SET UP INVALIDATED - NEW SET UP NOW.\nStrike $900 exp Dec 19", ["SNDK"], "Strike $900 exp Dec 19"),
    ("SPY setup is cancelled", ["SPY"], ""),
    ("Tesla trade is no longer valid", ["TSLA"], ""),
])
def test_called_off(text, tickers, rest):
    got = tc.invalidation(text)
    assert got[0] == tickers and got[1].strip(" .\n") == rest


@pytest.mark.parametrize("text", ["SNDK set up is invalidated below $870", "If it drops the SNDK trade is off", "The SNDK set up is not invalidated"])
def test_a_rule_about_calling_off_is_not_calling_off(text):
    assert tc.invalidation(text)[0] == []


def test_calling_off_stops_the_waiting_setup_and_arms_the_new_one(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from lavish_core.db.hybrid_store import HybridStore
    import lavish_core.trade.broker as broker
    import lavish_core.trading.trade_handler as th
    monkeypatch.setattr(th, "DEFAULT_DB", tmp_path / "x.duckdb")
    monkeypatch.setattr(ah, "post_discord", lambda *_: None)
    monkeypatch.setattr(broker, "get_clock", lambda: {"is_open": True, "next_close": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()})
    _route("SNDK SET UP\nStrike $900 exp Dec 19\nEntry above $885")
    _route("SNDK SET UP INVALIDATED - NEW SET UP NOW.\nStrike $950 exp Dec 19\nEntry above $930")
    store = HybridStore(tmp_path / "x.duckdb")
    assert dict(store.fetchall("SELECT level, status FROM armed_setups")) == {885: "cancelled", 930: "armed"}
    store.con.close()


@pytest.mark.parametrize("text,fraction", [
    ("Sell Instacart and Take profits today on this one today.", 1.0),
    ("MSTR printed. If you didn’t sell Friday, you can sell at the open.", 1.0),
    ("We sold just in time .", 1.0),
    ("10 cent away from the target, sell 95% and leave the rest remaining", .95),
    ("Go ahead and sell 90% at the opening and ride the rest.", .9),
    ("You should always sell 85% and ride the rest out unless it reaches the stop loss.", None),
    ("Our target is $729.00 then we sell 85% of contracts for profit", None),
    ("If it runs up before the close, sell it.", None),
    ("You can sell if you want.", None),
    ("Sell SPY 685 calls to open", None),
])
def test_her_real_sell_posts(text, fraction):
    assert exit_fraction(text) == fraction


def one(text, today=DAY):
    cards = tc.trade_cards(text, today=today)
    return (cards[0]["expiry"], cards[0]["buy"]) if len(cards) == 1 else None


@pytest.mark.parametrize("text,want", [
    ("SPY TRADE: $685 call strike Dec 2", ("2025-12-02", True)),
    ("SPY TRADE: $685 call strike Dec 1", ("2026-12-01", False)),
    ("SPY TRADE: $685 call strike Jan 16", ("2026-01-16", True)),
    ("SPY TRADE: $685 call strike Jan 17", ("2026-01-17", False)),
    ("SPY TRADE: $685 call strike 1/16/26", ("2026-01-16", True)),
    ("SPY TRADE: $685 call strike 1/16/2026", ("2026-01-16", True)),
    ("SPY TRADE: $685 call strike 1/16/2036", None),
    ("SPY TRADE: $685 call strike 12/01/2025", None),
])
def test_expiry_edges(text, want):
    assert one(text) == want


@pytest.mark.parametrize("text", [
    "SPY calls or puts today. $685 strike Dec 5",
    "Stock: AAA strike $1 Dec 5\nStock: BBB strike $2 Dec 5\nStock: CCC strike $3 Dec 5\nStock: DDD strike $4 Dec 5",
    "Trade: SPY strike $0 Dec 5",
])
def test_too_much_or_too_little_is_left_alone(text):
    assert tc.trade_cards(text, today=DAY) == []


def test_three_trades_are_the_most_one_post_can_hold():
    text = "Stock: AMD strike $210 Dec 5\nStock: GS strike $820 Dec 5\nStock: ARM strike $130 Dec 5"
    assert [c["ticker"] for c in tc.trade_cards(text, today=DAY)] == ["AMD", "GS", "ARM"]


@pytest.mark.parametrize("text,side", [("Trade: SPY 685c exp Dec 5", "CALL"), ("Trade: SPY 685p exp Dec 5", "PUT")])
def test_short_contract_form(text, side):
    assert [(c["side"], c["strike"]) for c in tc.trade_cards(text, today=DAY)] == [(side, 685)]


@pytest.mark.parametrize("level,armed", [(342.5, True), (342.4, False), (1027.5, True), (1027.6, False)])
def test_trigger_must_be_near_the_strike(level, armed):
    cards = tc.trade_cards(f"Entry trigger: ${level}\nSPY $685 call strike Dec 5", today=DAY)
    assert bool(cards and cards[0]["condition"]) == armed


def test_called_off_names_only_the_setup_on_that_line():
    assert tc.invalidation("QQQ looks fine\nSNDK SET UP INVALIDATED")[0] == ["SNDK"]


def test_bad_whale_setting_stops_the_bot():
    import subprocess, sys, os
    run = subprocess.run([sys.executable, "-c", "import lavish_core.trading.trade_cards"], capture_output=True, text=True,
                         env=dict(os.environ, CREATOR_WHALE_TRADES="maybe"))
    assert run.returncode != 0 and "CREATOR_WHALE_TRADES must be" in run.stderr
