from datetime import date, timedelta
from unittest.mock import patch

import pytest
import requests

import lavish_core.trading.alert_handler as ah
from lavish_core.feeds.research_context import classify
from lavish_core.trading.creator_exits import exit_fraction, named_tickers
from lavish_core.trading.creator_language import entry_text, entry_trigger, with_tickers

FRIDAY = date.today() + timedelta((4 - date.today().weekday()) % 7 + 7)
EXP = f"{FRIDAY.month}/{FRIDAY.day}"


def route(text):
    seen = {}
    with patch.object(requests, "get", side_effect=AssertionError), \
         patch.object(requests, "post", side_effect=AssertionError), \
         patch.object(ah, "post_discord"), \
         patch.object(ah, "_route_exit", return_value=False), \
         patch.object(ah, "_arm_conditional", side_effect=lambda i, tags, p, *a: seen.update(armed=(tags, p))), \
         patch.object(ah, "execute_trade_from_post", side_effect=lambda s: seen.update(bought=s)):
        ah.handle_alert_text(text, source="patreon")
    return seen


@pytest.mark.parametrize("text,ticker,side,strike,direction,level", [
    ("AMD over $235 I like the {e} $240 calls", "AMD", "CALL", 240, "above", 235),
    ("AMD $240 calls {e} over $235", "AMD", "CALL", 240, "above", 235),
    ("Tesla above $445 I like the $450 calls {e}", "TSLA", "CALL", 450, "above", 445),
    ("SPY under 662 I like the 660 puts {e}", "SPY", "PUT", 660, "below", 662),
    ("If Google breaks and holds above $346 I like the $350 calls {e}", "GOOGL", "CALL", 350, "above", 346),
    ("META needs to reclaim $725 and hold above it, then $735 calls {e}", "META", "CALL", 735, "above", 725),
])
def test_price_levels_wait_and_never_buy_immediately(text, ticker, side, strike, direction, level):
    seen = route(text.format(e=EXP))
    assert "bought" not in seen
    tags, parsed = seen["armed"]
    assert (parsed["ticker"], parsed["side"], parsed["strike"], parsed["expiry"]) == (ticker, side, strike, FRIDAY.isoformat())
    assert (tags["condition"]["direction"], tags["condition"]["level"]) == (direction, level)


@pytest.mark.parametrize("text", [
    "AMD $240 calls {e} under $235", "AMD $240 calls {e} over $235 or over $238",
    "AMD $240 calls {e} over $150", "Somebody bought $3 million of NVDA $200 calls {e}",
    "I'm not touching the Tesla $500 calls {e}", "AMD $240 calls {e} on a breakout",
    "The AMD $240 calls {e} are up 60%", "Remember the AMD $240 calls {e}",
    "AMD $240 calls {e} zooms by $235", "AMD at 238, $240 calls {e}", "SPY 770 calls {e}, watching 768",
])
def test_unclear_or_unsafe_posts_never_buy(text):
    seen = route(text.format(e=EXP))
    assert "bought" not in seen
    if "armed" in seen:
        assert not (seen["armed"][0].get("condition") and not seen["armed"][0].get("condition_error"))


@pytest.mark.parametrize("text,ticker,strike", [
    ("Tesla trade available. $440 call {e}. Cheap at .72 a contract.", "TSLA", 440),
    ("Meta trade available. $730 call {e}. Target $729 then we sell 85% of contracts", "META", 730),
    ("Buy the Intel $38 call for {e}. Less than 0.34 per contract", "INTC", 38),
    ("PayPal looking good. Grab the $78 call, {e} expiration, under .50", "PYPL", 78),
    ("CRWV $80 calls {e}, don't risk more than you can lose", "CRWV", 80),
])
def test_company_names_and_side_notes_still_trade(text, ticker, strike):
    signal = route(text.format(e=EXP))["bought"]
    assert (signal["ticker"], signal["side"], signal["strike"], signal["expiry"]) == (ticker, "CALL", strike, FRIDAY.isoformat())


VERBS = ["over", "above", "past", "if it clears", "once it breaks", "breaks", "gets over", "crosses", "pushes through",
         "pops over", "moves above", "after it breaks", "bounces off", "zooms by", "sees", "at"]


@pytest.mark.parametrize("verb", VERBS)
def test_no_level_wording_buys_immediately(verb):
    for text in (f"AMD {verb} $235 I like the {EXP} $240 calls", f"AMD $240 calls {EXP} {verb} $235",
                 f"{verb} 235, Tesla 240c {EXP}"):
        assert "bought" not in route(text), text


def test_ordinary_words_are_not_companies():
    assert with_tickers("my apple pie and some intel on the app") == "my apple pie and some intel on the app"
    assert with_tickers("Apple pie") == "Apple pie"
    assert with_tickers("Tesla's run") == "TSLA run"


def test_side_notes_are_only_removed_from_complete_contracts():
    assert entry_text("Take profits when you're green") == "Take profits when you're green"
    assert "sell" not in entry_text("$730 call. Target $729 then we sell 85%")
    assert "Sell 80%" in entry_text("Sell 80% of the $730 calls")


def test_trigger_contradicting_contract_is_an_error():
    assert entry_trigger("AMD $240 puts over $235") == (None, "trigger_contradicts_contract")
    assert classify("AMD $240 puts over $235")["condition_error"] == "trigger_contradicts_contract"


@pytest.mark.parametrize("text,fraction", [
    ("Tesla stop loss hit, no one should be in.", 1), ("SPY hit our stop loss", 1), ("Close the AMD trade", 1),
    ("I'm out of Amazon", 1), ("Take 90% off on QQQ", None), ("Stop loss is $663", None),
    ("Tesla has not hit our stop loss", None), ("No stop hit on TSLA", None), ("If the stop is hit we leave", None),
    ("I'm out of town", None), ("TSLA stop hit yesterday", None),
])
def test_stop_and_close_posts(text, fraction):
    if text.startswith("Take 90%"):
        assert exit_fraction(text) == pytest.approx(.9)
    else:
        assert exit_fraction(text) == fraction


def test_exit_posts_find_the_position_by_company_name():
    assert named_tickers("Close the Tesla trade", ["AMD", "TSLA"]) == ["TSLA"]


@pytest.mark.parametrize("text", [
    "Cheap trade The Stock Alley Just now New Unlock with membership Buy post $25 Let's ride RIOT Riot Platforms $16.75",
    "CART Buy Sell Call Put", "You can buy the trade individually. TSLA",
])
def test_page_buttons_are_not_orders(text):
    assert "bought" not in route(text)
