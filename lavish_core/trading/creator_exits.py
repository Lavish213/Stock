"""Follow the creator's own exit posts ("sell 90% and ride the rest", "closed").

Rules (see docs/TRADING_RULES.md):

* Only an immediate instruction counts. "Our target is 729 then we sell 85%"
  describes a plan the exit monitor already follows (scale out at her
  target); acting on it now would sell early. Sentences with if/when/once/
  then before the sell phrase, or a price trigger after it, are ignored.
* The fraction is hers: "sell 90%" sells 90%, "half" 50%, "close/exit/sold
  all/stopped out/call it a day" everything. A bare "take profits" uses her
  stated house rule, 85% with a runner.
* The post must name the ticker of a position the bot holds. With no match,
  or with several tickers named, nothing is sold and the operator is told.
* This module never talks to the broker. It queues a request bound to the
  position's lifecycle; the exit monitor that owns the position executes
  it with all its normal order-safety machinery.
"""
from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional

from lavish_core.trading.creator_language import with_tickers

TAKE_PROFITS_DEFAULT_FRACTION = 0.85

_PCT = r"\$?(\d{1,3}(?:\.\d+)?)\s*%"
_SELL = r"(?:sell|take|trim|close|cash\s+out)"
_PARTIAL_RE = re.compile(rf"\b{_SELL}\s+(?:out\s+)?(?:of\s+)?{_PCT}", re.I)
_PROFIT_PCT_RE = re.compile(rf"\btake\s+{_PCT}\s+(?:of\s+)?(?:your\s+)?profits?", re.I)
_HALF_RE = re.compile(rf"\b{_SELL}\s+(half|a\s+quarter|a\s+third)\b", re.I)
_FULL_RE = re.compile(
    r"\b(?:stc|sell\s+to\s+close|sell\s+(?:it\s+)?(?:all|everything)|close\s+(?:it|out|(?:the|your|my|our)\s+(?:\$?[A-Z]{1,5}\s+)?(?:trade|position|calls?|puts?|contracts?))|"
    r"exit\s+(?:the\s+)?(?:trade|position|now)|stopped\s+out|stop(?:\s+loss)?\s+(?:was\s+|got\s+|is\s+|just\s+)?(?:hit|triggered)|hit\s+(?:our|my|the|your)\s+stop(?:\s+loss)?|cut\s+(?:it|the\s+trade)|"
    r"(?:trade|position)\s+(?:is\s+)?closed(?!\s+(?:green|red|up|down|higher|lower|flat|at\b))|"
    r"sell\s+(?:(?:the|your|my|our)\s+)?\$?[a-z]{2,5}\s+(?:trade|position)\s+(?:now|for\s+(?:a\s+)?(?:profit|gain|loss))|"
    r"call\s+it\s+a\s+(?:day|week))\b", re.I)
_OUT_OF_RE = re.compile(r"\b(?i:i['’]?m|i\s+am|we['’]?re|we\s+are)\s+(?i:all\s+)?(?i:out\s+of)\s+\$?[A-Z]{2,5}\b")
_SELL_NAME_RE = re.compile(r"^\W*(?:[Gg]o\s+ahead\s+and\s+)?(?:SELL|[Ss]ell)\s+\$?[A-Z]{2,5}\b(?!\s+(?:\$?\d|[Cc]all|[Pp]ut|CALL|PUT|[Ss]trike|to\s+open|if|when|once))")
_LATE_SELL_RE = re.compile(r"\bif\s+you\s+(?:didn['’]?t|haven['’]?t|did\s+not)\s+(?:sell|sold)\b[^.!?]*\byou\s+can\s+sell\s+(?:now|today|at\s+(?:the\s+)?open)\b", re.I)
_WE_SOLD_RE = re.compile(r"\bwe\s+(?:just\s+)?sold\b(?!\s+(?:yesterday|last|too|at\s+the\s+top|on\s))", re.I)
_GENERAL_RULE = re.compile(r"\b(?:always|usually|typically|as\s+a\s+rule|normally|in\s+general)\b", re.I)
_NO_STOP = re.compile(r"\bno\s*$", re.I)
_NOT_EXITED = re.compile(r"\b(?:not|never|almost|nearly|haven't|hasn't|didn't|wasn't|unless|until|yesterday|last\s+week)\b", re.I)
_TAKE_PROFITS_RE = re.compile(r"\btake\s+(?:your\s+)?profits?\b", re.I)
_CONDITIONAL_BEFORE = re.compile(r"\b(?:if|when|once|then|after\s+it|should\s+it)\b", re.I)
_TRIGGER_AFTER = re.compile(r"^\W*(?:at|near|above|below|over|under)\s+\$?\d|^[^.!?]{0,30}\b(?:when|if|once)\b", re.I)
_SENTENCE = re.compile(r"[^.!?\n]+")

# Lower-case words that are also tickers; only matched when written as a
# ticker (upper case or $-prefixed).
_COMMON_WORDS = {"ALL", "NOW", "ARE", "FOR", "ONE", "OUT", "BIG", "TWO", "GO", "IT", "ON", "SO", "AT",
                 "BE", "OR", "AN", "BY", "UP", "DAY", "WEEK", "OPEN", "LOW", "HIGH", "CASH", "REAL", "NEXT", "SEE", "RUN"}

_FRACTION_WORDS = {"half": 0.5, "a quarter": 0.25, "a third": 1 / 3}


def _immediate(sentence: str, match: re.Match) -> bool:
    before, after = sentence[:match.start()], sentence[match.end():]
    return not _GENERAL_RULE.search(before) and not _CONDITIONAL_BEFORE.search(before) and not _TRIGGER_AFTER.search(after)


def exit_fraction(text: str) -> Optional[float]:
    """Fraction (0,1] of the position her post says to sell now, else None."""
    found: Optional[float] = None
    for sentence in _SENTENCE.findall(" ".join(with_tickers(text).split()).replace(" . ", ". ")):
        if _LATE_SELL_RE.search(sentence):
            return 1.0
        for m in (*_SELL_NAME_RE.finditer(sentence), *_WE_SOLD_RE.finditer(sentence)):
            if _immediate(sentence, m) and not re.search(rf"{_PCT}|\b(?:half|quarter|third|some|most)\b", sentence, re.I):
                return 1.0
        for regex in (_PARTIAL_RE, _PROFIT_PCT_RE):
            for m in regex.finditer(sentence):
                pct = float(m.group(1))
                if 0 < pct <= 100 and _immediate(sentence, m):
                    found = max(found or 0, pct / 100)
        for m in _HALF_RE.finditer(sentence):
            if _immediate(sentence, m):
                found = max(found or 0, _FRACTION_WORDS[" ".join(m.group(1).lower().split())])
        for m in (*_FULL_RE.finditer(sentence), *_OUT_OF_RE.finditer(sentence)):
            if _immediate(sentence, m) and not (re.match(r"(?:stop|hit|i|we)", m.group(), re.I)
                                                and _NOT_EXITED.search(sentence[max(0, m.start() - 25):m.start()] + " " + sentence[m.end():])) \
                    and not _NO_STOP.search(sentence[:m.start()]):
                return 1.0
        if found is None:
            for m in _TAKE_PROFITS_RE.finditer(sentence):
                if _immediate(sentence, m):
                    found = TAKE_PROFITS_DEFAULT_FRACTION
    return found


def named_tickers(text: str, held: List[str]) -> List[str]:
    out = []
    text = with_tickers(text)
    for ticker in held:
        t = re.escape(ticker)
        if re.search(rf"(?<![A-Za-z$])\${t}\b|(?<![A-Za-z]){t}(?![A-Za-z])", text or ""):
            out.append(ticker)
        elif ticker not in _COMMON_WORDS and len(ticker) >= 3 and re.search(rf"(?<![A-Za-z]){t}(?![A-Za-z])", text or "", re.I):
            out.append(ticker)
    return out


def route_exit_post(text: str, source: str, *, store_factory: Callable, notify: Callable[[str], None]) -> Dict:
    """Queue her exit for the matching held option position(s).

    Returns {"handled": bool, "requests": [...], "reason": str}. handled is
    True only when an exit was queued for a held option position; anything
    else (equity sells, posts naming nothing the bot holds) continues down
    the normal alert path exactly as before, which never turns a sell or
    close instruction into a buy.
    """
    from lavish_core.trade.reconcile import parse_occ_symbol
    fraction = exit_fraction(text)
    if fraction is None:
        return {"handled": False, "requests": [], "reason": "no_exit_instruction"}
    store = store_factory()
    try:
        positions = [r[0] for r in store.fetchall("SELECT symbol FROM positions WHERE qty > 0")]
        contracts: Dict[str, List[str]] = {}
        equities = []
        for symbol in positions:
            parsed = parse_occ_symbol(symbol)
            if parsed:
                contracts.setdefault(parsed["ticker"], []).append(symbol)
            else:
                equities.append(symbol)
        named = named_tickers(text, sorted(set(contracts) | set(equities)))
        excerpt = " ".join((text or "").split())[:160]
        if not named:
            if contracts:
                notify(f"ℹ️ {source} exit post ({fraction:.0%}) names no option position the bot holds; nothing sold: {excerpt}")
            return {"handled": False, "requests": [], "reason": "no_matching_position"}
        if len(named) > 1:
            notify(f"⚠️ {source} exit post names several held tickers {named}; not guessing, review manually: {excerpt}")
            return {"handled": False, "requests": [], "reason": "ambiguous_ticker"}
        ticker = named[0]
        if ticker not in contracts:
            # Equity position: the existing equity SELL path handles it.
            return {"handled": False, "requests": [], "reason": "equity_path"}
        requests = []
        for symbol in contracts[ticker]:
            if store.request_exit(symbol, fraction, f"{source}: {excerpt}"):
                requests.append(symbol)
        if requests:
            notify(f"📤 Following {source}: {'closing' if fraction >= 1 else f'selling {fraction:.0%} of'} "
                   f"{', '.join(requests)}.")
        return {"handled": bool(requests), "requests": requests, "reason": "queued" if requests else "no_confirmed_position"}
    finally:
        store.con.close()
