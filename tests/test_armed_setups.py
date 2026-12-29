# Conditional creator setups ("break and hold above X") wait for the market:
# HOLD_MINUTES closed 1-minute candles beyond her level, after arming, before
# the normal entry path runs; unconfirmed setups expire at the close.
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

import lavish_core.trading.armed_setups as arm
from lavish_core.db.hybrid_store import HybridStore

SIGNAL = {"source": "patreon", "action": "BUY", "ticker": "SPY", "side": "CALL", "strike": 605.0,
          "expiry": "2027-01-16", "confidence": 0.75}


@pytest.fixture
def store(tmp_path):
    s = HybridStore(tmp_path / "armed.duckdb")
    yield s
    s.con.close()


def _clock(hours=3):
    return lambda: {"is_open": True, "next_close": (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()}


def _arm(store, condition=None, signal=SIGNAL, clock=None):
    notes = []
    sid = arm.arm_setup(store, dict(signal), condition or {"direction": "above", "level": 600.0},
                        get_clock=clock or _clock(), notify=notes.append)
    return sid, notes


def _bars(closes, end_minutes_ago=1):
    """Closed 1-minute bars ending `end_minutes_ago` minutes ago, plus an in-progress bar."""
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    out = []
    for i, c in enumerate(closes):
        t = now - timedelta(minutes=end_minutes_ago + len(closes) - 1 - i)
        out.append({"t": t.isoformat(), "o": c, "h": c + .2, "l": c - .2, "c": c, "v": 1000})
    out.append({"t": now.isoformat(), "o": closes[-1], "h": closes[-1], "l": closes[-1], "c": closes[-1], "v": 1})
    return out


def _backdate(store, minutes=30):
    store.execute("UPDATE armed_setups SET armed_at=?",
                  ((datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(),))


def _check(store, bars, now=None):
    fired, notes = [], []
    out = arm.check_armed_setups(store, get_bars=lambda *a, **k: bars, fire=fired.append,
                                 notify=notes.append, now=now)
    return out, fired, notes


def test_arms_complete_call_above_setup(store):
    sid, notes = _arm(store)
    assert sid and store.fetchall("SELECT status, level FROM armed_setups")[0] == ("armed", 600.0)


@pytest.mark.parametrize("condition,signal", [
    ({"direction": "below", "level": 600.0}, SIGNAL),                       # call with a "below" trigger
    ({"direction": "above", "level": 600.0}, dict(SIGNAL, side="PUT")),     # put with an "above" trigger
    (None, SIGNAL),                                                         # no measurable level
    ({"direction": "above", "level": 600.0}, dict(SIGNAL, strike=None)),    # incomplete contract
])
def test_refuses_unclear_or_contradictory_setups(store, condition, signal):
    notes = []
    assert arm.arm_setup(store, dict(signal), condition or {}, get_clock=_clock(), notify=notes.append) is None
    assert store.fetchall("SELECT count(*) FROM armed_setups")[0][0] == 0


def test_clock_failure_does_not_arm(store):
    def broken():
        raise RuntimeError("clock down")
    sid, notes = _arm(store, clock=broken)
    assert sid is None and notes


def test_five_closes_above_level_fire_once_with_level_as_reference(store):
    _arm(store)
    _backdate(store)
    out, fired, _ = _check(store, _bars([600.5, 601, 600.8, 601.2, 601.5]))
    assert [o["status"] for o in out] == ["triggered"]
    assert fired[0]["_alert_time_price"] == 600.0 and fired[0]["strike"] == 605.0
    out, fired, _ = _check(store, _bars([600.5, 601, 600.8, 601.2, 601.5]))
    assert out == [] and fired == []


@pytest.mark.parametrize("closes", [
    [600.5, 601, 599.9, 601.2, 601.5],   # one close back below: not a hold
    [601, 601.2, 601.5, 601.8],          # only 4 closed bars
])
def test_no_hold_no_entry(store, closes):
    _arm(store)
    _backdate(store)
    _, fired, _ = _check(store, _bars(closes))
    assert fired == []


def test_move_before_she_posted_does_not_count(store):
    _arm(store)  # armed now; bars below all closed before arming
    _, fired, _ = _check(store, _bars([601, 601.2, 601.5, 601.8, 602]))
    assert fired == []


def test_stale_bars_wait_instead_of_firing(store):
    _arm(store)
    _backdate(store, 60)
    _, fired, _ = _check(store, _bars([601, 601.2, 601.5, 601.8, 602], end_minutes_ago=20))
    assert fired == []


def test_put_setup_needs_closes_below(store):
    _arm(store, {"direction": "below", "level": 430.0}, dict(SIGNAL, ticker="TSLA", side="PUT", strike=420.0))
    _backdate(store)
    _, fired, _ = _check(store, _bars([429.5, 429, 429.2, 428, 427.5]))
    assert fired and fired[0]["side"] == "PUT"


def test_unconfirmed_setup_expires_at_the_close(store):
    _arm(store)
    later = datetime.now(timezone.utc) + timedelta(hours=4)
    out, fired, notes = _check(store, _bars([599, 598, 597, 596, 595]), now=later)
    assert out == [{"id": out[0]["id"], "status": "expired"}] and not fired and notes


def test_signal_content_cannot_claim_confirmation(monkeypatch, tmp_path):
    import lavish_core.trading.trade_handler as th
    monkeypatch.setattr(th, "DEFAULT_DB", tmp_path / "claims.duckdb")
    seen = []
    monkeypatch.setattr(th, "_execute_option_trade", lambda sig: seen.append(sig) or True)
    monkeypatch.setattr(th, "latest_quote", lambda *a: 600.0)
    th.execute_trade_from_post(dict(SIGNAL, _conditional_confirmed=True, strike=606.0))
    assert "_conditional_confirmed" not in seen[0]
    th.execute_trade_from_post(dict(SIGNAL, strike=607.0), conditional_confirmed=True)
    assert seen[1]["_conditional_confirmed"] is True


def test_alert_handler_arms_instead_of_trading(monkeypatch):
    import lavish_core.trading.alert_handler as ah
    armed = []
    monkeypatch.setattr(ah, "_arm_conditional", lambda *a, **k: armed.append(a[1]["condition"]))
    monkeypatch.setattr(ah, "_arm_card", lambda signal, condition, **k: armed.append(condition))
    monkeypatch.setattr(ah, "execute_trade_from_post", lambda sig: pytest.fail("conditional traded immediately"))
    ah.handle_alert_text("If SPY can break and hold above 600, I like the SPY 605C exp 1/16/2027", source="patreon")
    assert len(armed) == 1 and armed[0] == {"direction": "above", "level": 600.0}


@pytest.mark.parametrize("text", [
    "Don't buy SPY even if it can break and hold above 600, SPY 605C exp 1/16/2027",
    "Maybe if SPY can break and hold above 600, SPY 605C exp 1/16/2027",
    "If SPY can break and hold above 600, SPY 605C exp 1/16/2027? thoughts",
    "Cancelled: if SPY can break and hold above 600, SPY 605C exp 1/16/2027",
])
def test_negated_or_hedged_setups_are_not_armed(monkeypatch, text):
    import lavish_core.trading.alert_handler as ah
    from lavish_core.trading import armed_setups
    monkeypatch.setattr(armed_setups, "arm_setup", lambda *a, **k: pytest.fail("armed a negated setup"))
    monkeypatch.setattr(ah, "execute_trade_from_post", lambda sig: pytest.fail("traded"))
    ah.handle_alert_text(text, source="patreon")


def test_tomorrow_setup_is_refused_while_market_is_open(monkeypatch, tmp_path):
    import lavish_core.trading.alert_handler as ah
    import lavish_core.trading.trade_handler as th
    import lavish_core.trade.broker as broker
    monkeypatch.setattr(th, "DEFAULT_DB", tmp_path / "t.duckdb")
    monkeypatch.setattr(ah, "post_discord", lambda *a, **k: None)
    monkeypatch.setattr(broker, "get_clock", lambda: {"is_open": True, "next_close": (
        datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()})
    ah.handle_alert_text("Tomorrow: if SPY can break and hold above 600, SPY 605C exp 1/16/2027", source="patreon")
    s = HybridStore(tmp_path / "t.duckdb")
    try:
        assert s.fetchall("SELECT count(*) FROM armed_setups")[0][0] == 0
    finally:
        s.con.close()


def test_end_to_end_post_arms_a_setup(monkeypatch, tmp_path):
    import lavish_core.trading.alert_handler as ah
    import lavish_core.trading.trade_handler as th
    import lavish_core.trade.broker as broker
    monkeypatch.setattr(th, "DEFAULT_DB", tmp_path / "t.duckdb")
    monkeypatch.setattr(ah, "post_discord", lambda *a, **k: None)
    monkeypatch.setattr(broker, "get_clock", _clock())
    ah.handle_alert_text("If SPY can break and hold above 600, I like the SPY 605C exp 1/16/2027", source="patreon")
    s = HybridStore(tmp_path / "t.duckdb")
    try:
        row = s.fetchall("SELECT ticker, side, strike, direction, level, status FROM armed_setups")
        assert row == [("SPY", "CALL", 605.0, "above", 600.0, "armed")]
    finally:
        s.con.close()


@pytest.mark.parametrize("confirmed,gated", [(True, False), (False, True)])
def test_confirmed_setup_skips_gatekeeper_but_keeps_drift_check(monkeypatch, confirmed, gated):
    import lavish_core.trading.trade_handler as th
    finished, threads = [], []
    monkeypatch.setattr(th, "TRADE_MODE", "paper")
    monkeypatch.setattr(th, "GATEKEEPER_ENABLED", True)
    monkeypatch.setattr(th, "_kill_switch_reason", lambda: None)
    monkeypatch.setattr(th, "_market_closed_reason", lambda: None)
    monkeypatch.setattr(th, "_finish_option_entry", lambda *a, **k: finished.append(k) or True)
    monkeypatch.setattr(th.threading, "Thread", lambda *a, **k: threads.append(k) or type("T", (), {"start": lambda self: None})())
    sig = dict(SIGNAL, _alert_time_price=600.0)
    if confirmed:
        sig["_conditional_confirmed"] = True
    th._execute_option_trade(sig)
    assert bool(threads) is gated
    if confirmed:
        assert finished == [{"skip_drift_check": False}]
