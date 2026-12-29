"""Optional rules that skip the kinds of copied option alerts that did worst in testing."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import FrozenSet, Optional
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
RULES = ("friday", "late_day", "cheap")
LATE_DAY_HOUR = 14
CHEAP_PREMIUM = 0.50


def parse(value: str) -> FrozenSet[str]:
    names = {part.strip().lower() for part in value.split(",") if part.strip()}
    if names <= {"off"}:
        return frozenset()
    if names == {"all"}:
        return frozenset(RULES)
    unknown = names - set(RULES)
    if unknown:
        raise ValueError(f"SKIP_RULES must be off, all, or a list of {', '.join(RULES)}; got {', '.join(sorted(unknown))}")
    return frozenset(names)


ACTIVE = parse(os.getenv("SKIP_RULES", "off"))


def skip_reason(premium: float, *, rules: Optional[FrozenSet[str]] = None, now: Optional[datetime] = None) -> Optional[str]:
    rules = ACTIVE if rules is None else rules
    local = (now or datetime.now(timezone.utc)).astimezone(NY)
    if "friday" in rules and local.weekday() == 4:
        return "skip_rule_friday: Friday alerts are skipped"
    if "late_day" in rules and local.hour >= LATE_DAY_HOUR:
        return "skip_rule_late_day: alerts after 2 pm New York time are skipped"
    if "cheap" in rules and premium < CHEAP_PREMIUM:
        return f"skip_rule_cheap: {premium:.2f} is under {CHEAP_PREMIUM:.2f}"
    return None
