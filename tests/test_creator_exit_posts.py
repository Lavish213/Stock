# Her own trim/close posts are queued for the exit monitor of the matching
# held position; plans ("target X then we sell 85%") and recaps are not.
from __future__ import annotations

import pytest

from lavish_core.db.hybrid_store import HybridStore
from lavish_core.trading.creator_exits import exit_fraction, route_exit_post

SPY = "SPY260116C00600000"
META = "META260116C00730000"


@pytest.mark.parametrize("text,fraction", [
    ("Go ahead and sell 90% at the opening and ride the rest.", 0.9),
    ("10 cent away from the target, sell 95% and leave the rest remaining...", 0.95),
    ("However, you should always sell 85% and ride the rest out unless it reaches the stop loss.", None),
    ("Spy is above my second target; take profits at the open and call it a week.", 1.0),
    ("Got you a free bag on a Friday. Take profits.", 0.85),
    ("Trim half here.", 0.5),
    ("Take 50% profits on SPY", 0.5),
    ("We got stopped out on SPY.", 1.0),
    ("SPY trade is closed.", 1.0),
])
def test_her_exit_wording(text, fraction):
    assert exit_fraction(text) == pytest.approx(fraction)


@pytest.mark.parametrize("text", [
    "Our target is $729.00 then we sell 85% of contracts for profit and ride the rest out.",
    "If it hits 450 sell 80%.",
    "Sell 50% at $2.40.",
    "Meta trade closed green today and currently up $6.00 in after hours.",
    "Cheap trade closed green",
    "If I entered a cheap trade, I bought a lot of contracts and sold 80% of them once they were up 20%.",
    "Told my client to sell 100 of these contracts out of the 200 she had.",
    "Swing trade up 161%. Shoutout to the 8 people who bought it",
    "BTO SPY 600C 1/16 @ 2.10",
])
def test_plans_recaps_and_entries_are_not_exits(text):
    assert exit_fraction(text) is None


@pytest.fixture
def store_factory(tmp_path):
    path = tmp_path / "exits.duckdb"

    def make():
        return HybridStore(path)

    s = make()
    for sym in (SPY, META):
        oid = s.submit_order(sym, "buy", 4)
        s.log_fill(oid, sym, "buy", 4, 2.0)
    s.con.close()
    return make


def _requests(make):
    s = make()
    try:
        return {r[0]: r[1] for r in s.fetchall("SELECT symbol, fraction FROM exit_requests")}
    finally:
        s.con.close()


def test_exit_queued_for_named_held_position_only(store_factory):
    notes = []
    out = route_exit_post("Spy is above my second target; take profits on spy today.", "patreon",
                          store_factory=store_factory, notify=notes.append)
    assert out["requests"] == [SPY]
    assert _requests(store_factory) == {SPY: 0.85}


def test_post_naming_no_held_position_sells_nothing_and_tells_operator(store_factory):
    notes = []
    out = route_exit_post("Sell Instacart and take profits today.", "patreon",
                          store_factory=store_factory, notify=notes.append)
    # Not claimed: falls through to the normal path (which never buys on it).
    assert not out["handled"] and out["requests"] == []
    assert _requests(store_factory) == {} and notes


def test_post_naming_two_held_tickers_is_not_guessed(store_factory):
    notes = []
    out = route_exit_post("Sell 90% of SPY and META now.", "patreon", store_factory=store_factory, notify=notes.append)
    assert out["reason"] == "ambiguous_ticker" and _requests(store_factory) == {}


def test_alert_handler_never_treats_an_exit_post_as_an_entry(monkeypatch):
    import lavish_core.trading.alert_handler as ah
    seen = []
    monkeypatch.setattr(ah, "_route_exit", lambda text, source: seen.append(text) or True)
    monkeypatch.setattr(ah, "execute_trade_from_post", lambda sig: pytest.fail("entry from exit post"))
    ah.handle_alert_text("SELL SPY 600C 1/16 - take 50% profits", source="patreon")
    assert seen


@pytest.mark.parametrize("text,share", [
    ("Sell half of SPY now", 0.5), ("Sell a quarter of SPY now", 0.25), ("Sell a third of SPY now", 1 / 3),
    ("Sell 100% of SPY now", 1.0), ("Sell 1% of SPY now", 0.01), ("Sell 0% of SPY now", None), ("Sell 101% of SPY now", None),
])
def test_share_sold(text, share):
    from lavish_core.trading.creator_exits import exit_fraction
    got = exit_fraction(text)
    assert got == share if share is None else got == pytest.approx(share)


@pytest.mark.parametrize("text,names", [
    ("Sell SPY", ["SPY"]), ("Sell $SPY", ["SPY"]), ("Sell SPYG", []), ("Sell XSPY", []), ("Sell SPY and QQQ", ["QQQ", "SPY"]),
])
def test_only_exact_names_match(text, names):
    from lavish_core.trading.creator_exits import named_tickers
    assert sorted(named_tickers(text, ["QQQ", "SPY"])) == names
