"""Conservative context tagging and append-only, point-in-time research storage.

Tags organize research; they never authorize an order or resolve an expiry.
Unknown publication times remain unknown, including relative screenshot times.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from lavish_core.trading.creator_language import entry_trigger, not_a_call


def timestamp(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('An exact timestamp with timezone is required')
    return result.astimezone(timezone.utc)


def research_source(source: str) -> bool:
    return bool(re.search(r'reddit|wallstreetbets|(?:^|\W)wsb(?:$|\W)', source, re.I))


def requires_confirmation(text: str) -> bool:
    """Literal source constraints; contract details cannot override them."""
    text = ' '.join(text.split())
    # These describe prerequisites, not evidence that a candle/retest actually
    # happened. Never promote them from prose alone. In particular, "confirmed
    # five-minute hold" on a setup card is not authenticated market data.
    interval = (r'(?:\d{1,3}|one|two|three|four|five|six|ten|fifteen|thirty|sixty)'
                r'(?:[- ](?:minutes?|hours?)|\s*(?:m(?:in(?:ute)?s?)?|h(?:ours?)?))')
    # Duration may follow the hold/level instead of preceding it. Require
    # explicit prerequisite language so an ordinary planned holding period
    # is not mistaken for an entry confirmation rule.
    if re.search(
            r'\b(?:wait\s+for|only\s+enter\s+after|(?:entry|trade|setup)\s+(?:requires?|needs?))'
            r'\b[^.!?]{0,40}\bhold(?:s|ing)?\s+'
            rf'(?:(?:above|below|over|under)\s+\$?\d+(?:\.\d+)?\s+)?for\s+{interval}\b',
            text, re.I):
        return True
    if re.search(
            rf'\b{interval}\s+(?:(?:candle|bar)\s+)?(?:close[sd]?|hold)\b'
            r'|\b(?:wait\s+for|only\s+enter\s+after|(?:entry|trade|setup)\s+(?:requires?|needs?))'
            r'[^.!?]{0,80}\bretest\b', text, re.I):
        return True
    return bool(re.search(
        r'\bwait(?:ing)?\s+for\s+(?:market\s+)?confirmation\b'
        r'|\bnot\s+(?:an?\s+)?automatic\s+entr(?:y|ies)\b'
        r'|\b(?:entry|trade|setup)s?\s+(?:requires?|needs?)\s+(?:market\s+)?confirmation\b'
        r'|\bonly\s+enter\s+(?:trades?\s+)?(?:based\s+on|with)\s+(?:market\s+)?confirmation\b', text, re.I))


def condition_metadata(text: str) -> tuple[dict | None, str | None]:
    """Retain literal trigger levels for review; never choose a hold policy.

    A quoted zone and a measurable confirmation policy are different facts.
    Unknown duration/volume rules stay unknown, and contradictory conditions
    cannot silently collapse into the first level mentioned.
    """
    number = r'[-+]?(?:\d+(?:\.\d+)?|\.\d+)'
    candidates = []
    for match in re.finditer(
            rf'\bbreak\s+and\s+hold\s+(above|below)\s*\$?({number})(?!\w|\.\d)', text, re.I):
        value = float(match[2])
        if not math.isfinite(value) or value <= 0:
            return None, 'invalid_condition_level'
        candidates.append({'direction': match[1].lower(), 'level': value})
    pattern = (
        rf'\breclaim\s+(?:the\s+)?\$?(?P<low>{number})\s*(?:[-–—]|to)\s*'
        rf'\$?(?P<high>{number})(?!\w|\.\d)\s*(?:(?:range|zone|area)\s*)?'
        rf'(?:(?:and|then)\s+)?hold\s+above\b(?:\s+\$?(?P<hold>{number})(?!\w|\.\d))?'
    )
    for match in re.finditer(pattern, text, re.I):
        low, high = float(match['low']), float(match['high'])
        if not all(math.isfinite(x) for x in (low, high)) or not 0 < low < high:
            return None, 'invalid_reclaim_zone'
        if match['hold'] is not None and float(match['hold']) != high:
            return None, 'ambiguous_reclaim_threshold'
        if match['hold'] is None:
            tail = text[match.end():].lstrip()
            if tail and not re.match(
                    r'^(?:[.;,]|(?:this|the)\s+(?:area|range|zone)\b|(?:with|and|for)\b)', tail, re.I):
                return None, 'unresolved_reclaim_threshold'
        candidates.append(dict(direction='above', level=high, zone_low=low,
            zone_high=high, trigger_type='reclaim_and_hold', hold_duration=None,
            buyers_confirmation_requested=bool(re.search(r'\bbuyers?\s+stepping\s+in\b', text, re.I)),
            volume_policy=None, review_required=True))
    unique = {json.dumps(candidate, sort_keys=True): candidate for candidate in candidates}
    if len(unique) > 1:
        return None, 'multiple_conditions_require_review'
    if unique:
        return next(iter(unique.values())), None
    if requires_confirmation(text) or re.search(r'\breclaim\s+(?:the\s+)?\$?\d+(?:\.\d+)?\s*(?:[-–—]|to)\s*\$?\d', text, re.I):
        return None, None
    return entry_trigger(text)


def classify(text: str) -> dict:
    """Return a review tag, never an execution decision."""
    normalized = ' '.join(text.lower().split())
    trigger, trigger_error = entry_trigger(normalized)
    runner_update = bool(re.search(
        r'\btake\s+profits\s+and\s+leave\s+(?:a|the)\s+runner\b', normalized))
    reported_weekly_hits = bool(re.search(
        r'\b(?:received|gave|shared|posted)\s+(?:[a-z]{1,6}\s+)?trades?\s+'
        r'this\s+week\s+(?:which|that)\s+hit\b', normalized))
    if runner_update or re.search(r'\b(?:take|sell|trim)\s+(?:\d+(?:\.\d+)?\s*%|half|a quarter)(?!\w)|\btake\s+\d+(?:\.\d+)?\s*%\s+(?:of\s+)?profits|\bride the rest\b', normalized):
        kind = 'position_management'
    elif re.search(r'\b(?:setup|trade)\s+(?:(?:is|has\s+been)\s+)?(?:retired|invalidated|cancelled|canceled)\b'
                   r'|\bnot\s+(?:a\s+)?new\s+entry\b', normalized):
        kind = 'progress_update'
    elif requires_confirmation(normalized):
        kind = 'conditional_setup'
    elif re.search(r'\bwent\s+from\s+\$?\d+(?:\.\d+)?\s*(?:a\s+contract\s+)?to\s+\$?\d+(?:\.\d+)?\b|\bno\s+valid\s+(?:call|put|entry|trade)\b', normalized):
        # Retrospective performance and failed-trigger reports remain context
        # even when an adjacent screenshot supplies a complete contract.
        kind = 'progress_update'
    elif reported_weekly_hits or re.search(r'\b(?:at (?:the )?(?:first|second|third|\d+(?:st|nd|rd|th)) target|target (?:hit|reached)|(?:hit|reached) (?:the )?(?:target|second target)|was up|contracts were|current positions|i (?:bought|sold)|realized gain|realized loss|gain screenshot|loss report)\b', normalized):
        kind = 'progress_update'
    elif (trigger or trigger_error) and not not_a_call(normalized) and not re.search(r'\bwhales?\b', normalized):
        kind = 'conditional_setup'
    elif re.search(r'\b(?:buy|sell|exit|close)\s+\$?[a-z]{1,6}\s+(?:now|here)\b|\bbto\b', normalized) and not re.search(r'\b(?:if|when|once|tomorrow|break and hold|reclaim.*hold|only above|only below)\b', normalized):
        kind = 'instruction_candidate'
    elif re.search(r'\b(?:cpi|inflation|jobs report|employment situation|payrolls|ppi|fomc|fed|beige book|gdp|jobless claims)\b', normalized):
        kind = 'macro_context'
    elif re.search(r'\b(?:break and hold|reclaim.*hold|break.*above|buy.*(?:when|if|above|below)|watch(?:ing|list)?|set ?up)\b', normalized):
        kind = 'conditional_setup'
    elif re.search(r'\bwhales?\b|\b(?:unusual|institutional) (?:options? )?flow\b', normalized):
        kind = 'flow_context'
    elif re.search(r'\b(?:buy|buying|bto|sell|selling|stc|entry|exit|close|closing)\b', normalized):
        kind = 'instruction_candidate'
    else:
        kind = 'research_note'
    condition, error = condition_metadata(normalized)
    result = {'kind': kind, 'condition': condition, 'execution_authorized': False}
    if error:
        result['condition_error'] = error
    return result


class ResearchJournal:
    def __init__(self, path: str | Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with sqlite3.connect(path) as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS research (version_id TEXT PRIMARY KEY, source TEXT NOT NULL, post_id TEXT, published_at TEXT, observed_at TEXT NOT NULL, source_url TEXT, text TEXT NOT NULL, tags TEXT NOT NULL)')

    def record(self, *, text: str, source: str, post_id: str | None = None,
               published_at: str | None = None, observed_at: str | None = None,
               source_url: str | None = None) -> str:
        observed = timestamp(observed_at or datetime.now(timezone.utc).isoformat())
        published = timestamp(published_at) if published_at else None
        if published and published > observed:
            raise ValueError('Post publication is after observation')
        # Edits append a version. Same-text retransmission does not duplicate it.
        identity = json.dumps([source, post_id, published_at, text], ensure_ascii=False)
        version = hashlib.sha256(identity.encode()).hexdigest()
        with sqlite3.connect(self.path) as conn:
            conn.execute('INSERT OR IGNORE INTO research VALUES (?,?,?,?,?,?,?,?)',
                         (version, source, post_id, published.isoformat() if published else None,
                          observed.isoformat(), source_url, text, json.dumps(classify(text))))
        return version

    def as_of(self, now: str) -> list[dict]:
        cutoff = timestamp(now)
        with sqlite3.connect(self.path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute('SELECT * FROM research ORDER BY observed_at, version_id').fetchall()
        # Observed-at guards against later edits leaking into past decisions.
        return [dict(row) for row in rows if timestamp(row['observed_at']) <= cutoff
                and (not row['published_at'] or timestamp(row['published_at']) <= cutoff)]
