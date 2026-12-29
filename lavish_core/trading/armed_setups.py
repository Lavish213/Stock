"""Conditional creator setups: "if it breaks and holds above X, the Y calls".

Rules (see docs/TRADING_RULES.md):

* Armed only when the post gives a complete contract (ticker, CALL/PUT,
  strike, expiry) AND one unambiguous trigger level, and the direction
  matches the contract: calls need "above", puts need "below".
* "Hold" means HOLD_MINUTES consecutive closed 1-minute candles beyond the
  level, all closing after the setup was armed. A wick through the level
  does not count; an old move that happened before she posted does not
  count.
* No chasing: the entry runs through the normal drift check measured from
  her level (MAX_PRICE_DRIFT_SINCE_ALERT_PCT, 3% by default), plus every
  normal entry gate (kill switch, market hours, confidence, budget, risk
  reservation, spread, account caps).
* A setup lives until the close of the session it was armed for (the next
  close if posted outside market hours). Unconfirmed setups expire.
* A newer setup for the same contract replaces the older one.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from lavish_core.utils.safety import finite_number

log = logging.getLogger("armed_setups")

HOLD_MINUTES = int(os.getenv("CONDITIONAL_HOLD_MINUTES", "5"))
POLL_SECONDS = float(os.getenv("CONDITIONAL_POLL_SECONDS", "30"))
ENABLED = os.getenv("CONDITIONAL_SETUPS_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ts(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def arm_setup(store, signal: Dict[str, Any], condition: Optional[Dict[str, Any]], *,
              get_clock: Callable[[], Dict[str, Any]], notify: Callable[[str], None]) -> Optional[str]:
    """Arm a setup. Returns its id, or None (with the reason logged) if refused."""
    if not ENABLED:
        return None
    ticker = str(signal.get("ticker") or "").upper()
    side = str(signal.get("side") or "").upper()
    if not condition or condition.get("level") is None or condition.get("direction") not in ("above", "below"):
        log.info("Conditional %s %s not armed: no single measurable trigger level", ticker, side)
        return None
    if not (ticker and side in ("CALL", "PUT") and signal.get("strike") and signal.get("expiry")):
        log.info("Conditional setup not armed: contract incomplete")
        return None
    direction = condition["direction"]
    if (side == "CALL") != (direction == "above"):
        notify(f"⚠️ Conditional {ticker} {side} with a '{direction}' trigger contradicts itself; not armed.")
        return None
    level = finite_number(condition["level"], positive=True)
    try:
        clock = get_clock()
        expires_at = _ts(clock["next_close"])
    except Exception as exc:
        notify(f"⚠️ Could not read the market clock ({type(exc).__name__}); conditional {ticker} {side} not armed.")
        return None
    if expires_at <= _now():
        return None
    watch_only = bool(signal.get("track_only"))
    key = f"{ticker}|{side}|{signal['strike']}|{signal['expiry']}" + ("|track_only" if watch_only else "")
    setup_id = hashlib.sha256(key.encode()).hexdigest()[:20]
    payload = {k: v for k, v in signal.items() if not str(k).startswith("_")}
    store.execute(
        "INSERT INTO armed_setups VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
        "direction=excluded.direction, level=excluded.level, signal=excluded.signal, armed_at=excluded.armed_at, "
        "expires_at=excluded.expires_at, status=excluded.status, detail=excluded.detail",
        (setup_id, ticker, side, float(signal["strike"]), str(signal["expiry"]), direction, level,
         json.dumps(payload, default=str), _now().isoformat(), expires_at.isoformat(), "armed", ""))
    notify(f"🎯 {'[watch only] ' if watch_only else ''}Armed {ticker} {side} ${float(signal['strike']):g} exp {signal['expiry']}: "
           f"{'tracked, never bought,' if watch_only else 'enters only'} after "
           f"{HOLD_MINUTES} one-minute closes {direction} ${level:g}. Expires {expires_at:%Y-%m-%d %H:%M} UTC.")
    return setup_id


def cancel_setups(store, ticker: str) -> int:
    waiting = store.fetchall("SELECT count(*) FROM armed_setups WHERE ticker=? AND status='armed'", (ticker,))[0][0]
    store.execute("UPDATE armed_setups SET status='cancelled', detail='called off by the creator' WHERE ticker=? AND status='armed'", (ticker,))
    return waiting


def hold_confirmed(bars: List[Dict[str, Any]], direction: str, level: float, armed_at: datetime) -> bool:
    """HOLD_MINUTES consecutive closed 1-minute bars beyond level, all after arming."""
    if len(bars) < HOLD_MINUTES:
        return False
    window = bars[-HOLD_MINUTES:]
    stamps = [_ts(b["t"]) for b in window]
    if stamps[0] < armed_at - timedelta(seconds=1):
        return False
    if any((b - a) != timedelta(minutes=1) for a, b in zip(stamps, stamps[1:])):
        return False
    if direction == "above":
        return all(b["c"] > level for b in window)
    return all(b["c"] < level for b in window)


def check_armed_setups(store, *, get_bars: Callable, fire: Callable[[Dict[str, Any]], Any],
                       notify: Callable[[str], None], now: Optional[datetime] = None,
                       track: Callable[[Dict[str, Any]], Any] = lambda signal: None) -> List[Dict[str, Any]]:
    from lavish_core.trade.candle_gatekeeper import _validated_bars
    now = now or _now()
    outcomes = []
    rows = store.fetchall("SELECT id, ticker, side, strike, expiry, direction, level, signal, armed_at, expires_at "
                          "FROM armed_setups WHERE status='armed'")
    for sid, ticker, side, strike, expiry, direction, level, raw, armed_at, expires_at in rows:
        if now >= _ts(expires_at):
            store.execute("UPDATE armed_setups SET status='expired' WHERE id=?", (sid,))
            notify(f"⌛ Conditional {ticker} {side} ${strike:g} never held {direction} ${level:g}; expired, no trade.")
            outcomes.append({"id": sid, "status": "expired"})
            continue
        try:
            bars = _validated_bars(get_bars(ticker, limit=HOLD_MINUTES + 5) or [])
        except Exception as exc:  # stale/out of hours/bad data: just wait
            log.debug("armed setup %s: no usable bars (%s)", sid, type(exc).__name__)
            continue
        if not hold_confirmed(bars, direction, float(level), _ts(armed_at)):
            continue
        # Claim before firing so a crash or a second loop can't fire twice.
        store.execute("UPDATE armed_setups SET status='triggered', detail=? WHERE id=? AND status='armed'",
                      (f"held {direction} {level} through {bars[-1]['t']}", sid))
        signal = json.loads(raw)
        signal["_alert_time_price"] = float(level)
        if signal.get("track_only"):
            log.info("Watch only: %s %s held %s %s; tracking it, no order.", ticker, side, direction, level)
            try:
                track(signal)
            except Exception as exc:
                log.warning("Could not track conditional %s (%s)", ticker, type(exc).__name__)
            outcomes.append({"id": sid, "status": "tracked"})
            continue
        log.info("Conditional %s %s confirmed (%d closes %s %s); entering.", ticker, side, HOLD_MINUTES, direction, level)
        notify(f"✅ {ticker} held {direction} ${level:g} for {HOLD_MINUTES} minutes; entering {side} ${strike:g} {expiry}.")
        try:
            fire(signal)
        except Exception as exc:
            log.error("Conditional entry for %s failed: %s", ticker, exc)
            notify(f"🚨 Conditional entry for {ticker} failed ({exc}); no retry.")
        outcomes.append({"id": sid, "status": "triggered"})
    return outcomes


def run_loop() -> None:
    """Blocking loop - started from run_ingest.py."""
    from lavish_core.db.hybrid_store import HybridStore, DEFAULT_DB
    from lavish_core.trade.broker import get_bars
    from lavish_core.reporting import alert_tracker
    from lavish_core.trading.trade_handler import execute_trade_from_post
    from lavish_core.utils.alerts import post_discord
    from lavish_core.utils.worker_health import WORKER_HEALTH
    def fire(sig):
        alert_tracker.observe(sig)
        return execute_trade_from_post(sig, conditional_confirmed=True)

    while True:
        try:
            store = HybridStore(duckdb_path=str(DEFAULT_DB))
            try:
                check_armed_setups(store, get_bars=get_bars, notify=post_discord,
                                   fire=fire, track=alert_tracker.observe)
            finally:
                store.con.close()
        except Exception as exc:
            log.error("armed setup loop error: %s", exc)
        WORKER_HEALTH.beat("armed-setup-loop")
        time.sleep(POLL_SECONDS)
