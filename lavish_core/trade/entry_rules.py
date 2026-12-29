"""Account-level entry rules (the bot's own, on top of the creator's calls).

Defaults are deliberately small for a copy-trading bot that is still
unproven (docs/TRADING_RULES.md):

* MAX_OPEN_POSITIONS (3): open positions plus in-flight entries.
* MAX_ENTRIES_PER_DAY (3): new entry orders per New York trading day.
* NO_ENTRY_LAST_MINUTES (20): no new entries this close to the bell - fills
  are worse and there is no time to manage the trade.
* ZERO_DTE_CUTOFF_MINUTES (120): no same-day-expiry option entries in the
  last two hours; theta and gamma make them lottery tickets.

Every check fails closed when the data it needs is unavailable, unless
RISK_CHECK_FAIL_OPEN=true. These run before the atomic risk reservation and
are not themselves atomic: two alerts racing can exceed a count by one.
"""
from __future__ import annotations

import os
from datetime import date, datetime, timezone
from typing import Callable, Optional, Tuple
from zoneinfo import ZoneInfo

MAX_OPEN_POSITIONS = int(os.getenv("MAX_OPEN_POSITIONS", "3"))
MAX_ENTRIES_PER_DAY = int(os.getenv("MAX_ENTRIES_PER_DAY", "3"))
NO_ENTRY_LAST_MINUTES = float(os.getenv("NO_ENTRY_LAST_MINUTES", "20"))
ZERO_DTE_CUTOFF_MINUTES = float(os.getenv("ZERO_DTE_CUTOFF_MINUTES", "120"))
RISK_CHECK_FAIL_OPEN = os.getenv("RISK_CHECK_FAIL_OPEN", "false").strip().lower() in ("1", "true", "yes", "on")
NY = ZoneInfo("America/New_York")

_COUNTED = ("filled", "partially_filled", "pending_submit", "submission_unknown", "fill_unverified",
            "submitted", "accepted", "new", "pending_new", "canceled")


def _minutes_to_close(get_clock: Callable) -> float:
    clock = get_clock()
    if not clock.get("is_open"):
        raise ValueError("market closed")
    close = datetime.fromisoformat(str(clock["next_close"]).replace("Z", "+00:00"))
    return (close - datetime.now(timezone.utc)).total_seconds() / 60


def entry_rules_ok(store, *, expiry: Optional[date] = None, get_clock: Optional[Callable] = None,
                   now: Optional[datetime] = None) -> Tuple[bool, str]:
    now = now or datetime.now(timezone.utc)
    try:
        held = {r[0] for r in store.fetchall("SELECT symbol FROM positions WHERE qty > 0")}
        held |= {r[0] for r in store.fetchall("SELECT symbol FROM risk_reservations")}
        if len(held) >= MAX_OPEN_POSITIONS:
            return False, f"max_open_positions: {len(held)} open (limit {MAX_OPEN_POSITIONS})"
        day_start = now.astimezone(NY).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        # A canceled entry counts only if part of it filled (it then shows a
        # fill); a canceled order that never filled is not an entry.
        entries = store.fetchall(
            "SELECT count(*) FROM orders o WHERE side='buy' AND qty > 0 AND ts >= ? "
            "AND list_contains(?, status) "
            "AND (status <> 'canceled' OR EXISTS (SELECT 1 FROM fills f WHERE f.order_id = o.id))",
            (day_start, list(_COUNTED)))[0][0]
        if entries >= MAX_ENTRIES_PER_DAY:
            return False, f"max_entries_per_day: {entries} today (limit {MAX_ENTRIES_PER_DAY})"
        if get_clock is not None:
            minutes = _minutes_to_close(get_clock)
            if minutes < NO_ENTRY_LAST_MINUTES:
                return False, f"too_close_to_close: {minutes:.0f} min left"
            if expiry is not None and expiry <= now.astimezone(NY).date() and minutes < ZERO_DTE_CUTOFF_MINUTES:
                return False, f"zero_dte_late: expires today, {minutes:.0f} min left"
    except Exception as exc:
        if RISK_CHECK_FAIL_OPEN:
            return True, f"entry rules unavailable ({type(exc).__name__}); fail-open configured"
        return False, f"entry rules unavailable ({type(exc).__name__})"
    return True, "ok"
