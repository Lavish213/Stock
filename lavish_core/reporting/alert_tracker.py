from __future__ import annotations

import logging
import os
import random
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from lavish_core.db.hybrid_store import DEFAULT_DB, HybridStore
from lavish_core.trading import skip_rules
from lavish_core.utils.safety import valid_positive

log = logging.getLogger("alert_tracker")

NY = ZoneInfo("America/New_York")
POLL_SECONDS = float(os.getenv("ALERT_TRACKER_POLL_SECONDS", "60"))
MIN_ALERTS = int(os.getenv("ALERT_TRACKER_MIN_ALERTS", "100"))
FEE_PER_SHARE = 0.0065
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS alert_tracks (id TEXT PRIMARY KEY, dedupe TEXT UNIQUE, seen_at TEXT, source TEXT, "
    "ticker TEXT, side TEXT, strike DOUBLE, expiry TEXT, contract TEXT, posted DOUBLE, entry_at TEXT, entry_bid DOUBLE, "
    "entry_ask DOUBLE, hour_bid DOUBLE, day_bid DOUBLE, week_bid DOUBLE, last_bid DOUBLE, peak_bid DOUBLE, "
    "her_exit_at TEXT, her_exit_bid DOUBLE, status TEXT)")
_active = False


def enabled() -> bool:
    return os.getenv("ALERT_TRACKER_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")


def active() -> bool:
    return _active


def activate() -> None:
    global _active
    _active = enabled()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _store() -> HybridStore:
    store = HybridStore(duckdb_path=str(DEFAULT_DB))
    store.execute(SCHEMA)
    return store


def record(store, signal: Dict[str, Any], *, now: Optional[datetime] = None) -> Optional[str]:
    now = now or _now()
    ticker, side = str(signal.get("ticker") or "").upper(), str(signal.get("side") or "").upper()
    if not ticker or side not in ("CALL", "PUT") or not signal.get("strike") or not signal.get("expiry"):
        return None
    if date.fromisoformat(str(signal["expiry"])) < now.astimezone(NY).date():
        return None
    dedupe = f"{ticker}|{side}|{float(signal['strike']):g}|{signal['expiry']}|{now.astimezone(NY).date()}"
    if store.fetchall("SELECT 1 FROM alert_tracks WHERE dedupe=?", (dedupe,)):
        return None
    track_id = uuid.uuid4().hex
    posted = signal.get("posted_premium")
    store.execute("INSERT INTO alert_tracks(id,dedupe,seen_at,source,ticker,side,strike,expiry,posted,status) "
                  "VALUES (?,?,?,?,?,?,?,?,?,'waiting') ON CONFLICT DO NOTHING",
                  (track_id, dedupe, now.isoformat(), str(signal.get("source") or "") + ("/whale" if signal.get("whale") else ""), ticker, side,
                   float(signal["strike"]), str(signal["expiry"]), float(posted) if valid_positive(posted) else None))
    return track_id


def record_exit(store, text: str, *, quote: Callable, now: Optional[datetime] = None) -> int:
    from lavish_core.trading.creator_exits import exit_fraction, named_tickers
    if exit_fraction(text) is None:
        return 0
    rows = store.fetchall("SELECT id,ticker,contract FROM alert_tracks WHERE status='open' AND her_exit_at IS NULL")
    named = named_tickers(text, sorted({r[1] for r in rows}))
    if len(named) != 1:
        return 0
    done = 0
    for track_id, ticker, contract in rows:
        if ticker != named[0]:
            continue
        price = quote(contract)
        if price and price.get("bid") is not None:
            store.execute("UPDATE alert_tracks SET her_exit_at=?, her_exit_bid=? WHERE id=?",
                          ((now or _now()).isoformat(), float(price["bid"]), track_id))
            done += 1
    return done


def update(store, *, resolve: Callable, quote: Callable, market_open: bool, now: Optional[datetime] = None) -> None:
    now = now or _now()
    today = now.astimezone(NY).date()
    for track_id, expiry, status in store.fetchall("SELECT id,expiry,status FROM alert_tracks WHERE status IN ('waiting','open')"):
        if date.fromisoformat(expiry) < today:
            store.execute("UPDATE alert_tracks SET status=? WHERE id=?", ("closed" if status == "open" else "no_quote", track_id))
    if not market_open:
        return
    rows = store.fetchall("SELECT id,ticker,side,strike,expiry,contract,entry_at,status FROM alert_tracks WHERE status IN ('waiting','open')")
    for track_id, ticker, side, strike, expiry, contract, entry_at, status in rows:
        try:
            if status == "waiting":
                found = resolve(ticker, date.fromisoformat(expiry), side, float(strike))
                if not found or not valid_positive(found.get("ask")) or not valid_positive(found.get("bid")):
                    continue
                bid = float(found["bid"])
                store.execute("UPDATE alert_tracks SET contract=?,entry_at=?,entry_bid=?,entry_ask=?,day_bid=?,last_bid=?,"
                              "peak_bid=?,status='open' WHERE id=? AND status='waiting'",
                              (found["symbol"], now.isoformat(), bid, float(found["ask"]), bid, bid, bid, track_id))
                continue
            price = quote(contract)
            if not price or price.get("bid") is None:
                continue
            bid = float(price["bid"])
            entered = datetime.fromisoformat(entry_at)
            held = now - entered
            store.execute(
                "UPDATE alert_tracks SET last_bid=?, peak_bid=greatest(peak_bid,?), "
                "day_bid=CASE WHEN ? THEN ? ELSE day_bid END, "
                "hour_bid=CASE WHEN ? THEN coalesce(hour_bid,?) ELSE hour_bid END, "
                "week_bid=CASE WHEN ? THEN coalesce(week_bid,?) ELSE week_bid END WHERE id=?",
                (bid, bid, entered.astimezone(NY).date() == today, bid, held >= timedelta(hours=1), bid,
                 held >= timedelta(days=5), bid, track_id))
        except Exception as exc:
            log.warning("Could not update tracked %s alert (%s)", ticker, type(exc).__name__)


def _result(ask: float, bid: float) -> float:
    return (bid - FEE_PER_SHARE) / (ask + FEE_PER_SHARE) - 1


def _interval(values: List[float]) -> tuple:
    rng = random.Random(0)
    means = sorted(sum(rng.choices(values, k=len(values))) / len(values) for _ in range(2000))
    return means[50], means[1949]


def summary(store) -> str:
    rows = store.fetchall("SELECT posted,entry_ask,hour_bid,day_bid,week_bid,last_bid,peak_bid,her_exit_bid,status,entry_at,source "
                          "FROM alert_tracks WHERE entry_ask IS NOT NULL")
    waiting = store.fetchall("SELECT count(*) FROM alert_tracks WHERE status='waiting'")[0][0]
    missed = store.fetchall("SELECT count(*) FROM alert_tracks WHERE status='no_quote'")[0][0]
    lines = [f"Alerts priced: {len(rows)}. Waiting for a price: {waiting}. Never priced: {missed}."]
    gaps = sorted(r[1] / r[0] - 1 for r in rows if r[0])
    if gaps:
        lines.append(f"Your price vs her price: {gaps[len(gaps) // 2]:+.1%} (middle of {len(gaps)} alerts with a posted price).")
    finished = [r for r in rows if r[8] == "closed" or r[7] is not None]
    outcomes = {
        "Sold after 1 hour": [_result(r[1], r[2]) for r in rows if r[2] is not None],
        "Sold same day": [_result(r[1], r[3]) for r in rows if r[3] is not None and
                          (r[8] == "closed" or datetime.fromisoformat(r[9]).astimezone(NY).date() < _now().astimezone(NY).date())],
        "Sold after 5 days": [_result(r[1], r[4]) for r in rows if r[4] is not None],
        "Followed her": [_result(r[1], r[7] if r[7] is not None else r[5]) for r in finished],
    }
    for name, values in outcomes.items():
        if values:
            low, high = _interval(values)
            wins = sum(v > 0 for v in values) / len(values)
            lines.append(f"{name}: {sum(values) / len(values):+.1%} per trade, {wins:.0%} won, {len(values)} trades, range {low:+.1%} to {high:+.1%}.")
    followed = outcomes["Followed her"]
    whale = [str(r[10] or "").endswith("/whale") for r in finished]
    if any(whale) and not all(whale):
        for name, flag in (("Whale posts", True), ("Her own trades", False)):
            values = [v for v, w in zip(followed, whale) if w is flag]
            lines.append(f"{name}: {sum(values) / len(values):+.1%} per trade, {len(values)} trades.")
    kept = [r for r in finished if not skip_rules.skip_reason(
        r[1], rules=frozenset(skip_rules.RULES), now=datetime.fromisoformat(r[9]))]
    if kept and len(kept) < len(finished):
        values = [_result(r[1], r[7] if r[7] is not None else r[5]) for r in kept]
        lines.append(f"Followed her, with skip rules: {sum(values) / len(values):+.1%} per trade, {len(kept)} of {len(finished)} trades kept.")
    if len(followed) < MIN_ALERTS:
        lines.append(f"Verdict: too early. {len(followed)} of {MIN_ALERTS} finished alerts.")
    else:
        low, high = _interval(followed)
        lines.append("Verdict: copying her has made money so far." if low > 0 else
                     "Verdict: copying her has lost money so far." if high < 0 else
                     "Verdict: no clear edge yet.")
    return "\n".join(lines)


def _run_async(work: Callable) -> None:
    def guarded():
        try:
            work()
        except Exception as exc:
            log.warning("Alert tracker skipped an update (%s)", type(exc).__name__)
    threading.Thread(target=guarded, name="alert-tracker-event", daemon=True).start()


def _tick(store) -> None:
    from lavish_core.trade.broker import get_clock, latest_option_quote, resolve_and_price_contract
    update(store, resolve=resolve_and_price_contract, quote=latest_option_quote,
           market_open=bool(get_clock().get("is_open")))


def observe(signal: Dict[str, Any]) -> None:
    if not _active:
        return
    copied = dict(signal)

    def work():
        store = _store()
        try:
            if record(store, copied):
                _tick(store)
        finally:
            store.con.close()
    _run_async(work)


def observe_exit(text: str) -> None:
    if not _active:
        return

    def work():
        from lavish_core.trade.broker import latest_option_quote
        store = _store()
        try:
            record_exit(store, text, quote=latest_option_quote)
        finally:
            store.con.close()
    _run_async(work)


def report_path() -> Path:
    return Path(DEFAULT_DB).with_name("alert_tracker_report.txt")


def run_loop() -> None:
    from lavish_core.utils.alerts import post_discord
    from lavish_core.utils.worker_health import WORKER_HEALTH
    posted_on = None
    while True:
        try:
            from lavish_core.trading import post_check
            post_check.drain()
            store = _store()
            try:
                _tick(store)
                text = summary(store)
            finally:
                store.con.close()
            report_path().write_text(text + "\n")
            local = _now().astimezone(NY)
            if local.weekday() == 4 and local.hour >= 17 and posted_on != local.date():
                post_discord("📊 Alert tracker\n" + text)
                posted_on = local.date()
        except Exception as exc:
            log.warning("Alert tracker loop error (%s)", type(exc).__name__)
        WORKER_HEALTH.beat("alert-tracker")
        time.sleep(POLL_SECONDS)


def main() -> int:
    path = report_path()
    print(path.read_text() if path.exists() else "No report yet. Start the bot with an alert source first.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
