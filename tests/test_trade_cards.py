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
    "Stock: LRCX strike $190 exp Dec 19 if it breaks $185",
    "Stock: LRCX strike $190 exp Dec 19 once above $185",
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


def test_other_sources_keep_the_normal_reader():
    with patch.object(ah, "trade_cards") as cards:
        _route("Stock: LRCX strike $190 exp Dec 19", source="discord")
    cards.assert_not_called()


def test_sell_spy_trade_for_a_profit_closes_it():
    assert exit_fraction("Sell spy trade for a profit. Spy reached target .") == 1.0
    assert exit_fraction("When it hits 690 sell spy trade for a profit") is None
