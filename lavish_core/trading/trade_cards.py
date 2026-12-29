"""Read the creator's own trade format: a ticker, "strike $N" and an expiry.

Built from her real posts, which look like a small form ("Stock: LRCX STRIKE
$190 Exp 1-16-2026") and often start with a whale's purchase. A card needs a
ticker, a strike and an expiry. Anything that waits for a price, looks back at
an old trade or tells people to stay out is left to the normal reader.
"""
from __future__ import annotations

import os
import re
from datetime import date
from typing import Any, Dict, List, Optional

from lavish_core.trading.creator_language import with_tickers

MAX_BUY_DAYS = 45
BUY_WHALE_TRADES = os.getenv("CREATOR_WHALE_TRADES", "track").strip().lower()
if BUY_WHALE_TRADES not in ("track", "buy"):
    raise ValueError("CREATOR_WHALE_TRADES must be track or buy")

_STRIKE = re.compile(r"\bstrike\s*(?:is\s*|price\s*|:\s*)?\$?\s?(\d{1,4}(?:\.\d{1,2})?)(?![\d%])"
                     r"|\$?(?<![\d.])(\d{1,4}(?:\.\d{1,2})?)\s*(?:calls?\s+|puts?\s+)?strike\b", re.I)
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_WORD_DATE = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*/?\s*(\d{1,2})(?:st|nd|rd|th)?\b(?:\s*[,/]?\s*(20\d{2})\b)?", re.I)
_NUMBER_DATE = re.compile(r"(?<![\d/$.\-])(\d{1,2})[/\-](\d{1,2})(?:[/\-](20\d{2}|\d{2}))?(?![\d/\-])")
_LABEL = re.compile(r"\b(?:stock|ticker|symbol|trade)\s*[:|]\s*\(?\$?([A-Z]{1,5})\b")
_CALLED = re.compile(r"\b(?:stock\s+called|on|targeting|buys?|into)\s+(?:\$[\d.]+[kKmM]?\s+(?:on|of)\s+)?\$?([A-Z]{2,5})\b")
_CAPS = re.compile(r"(?<![\w$])[$(]?([A-Z]{2,5})\b(?![\w'’])")
_NOT_TICKERS = frozenset("TRADE TRADES STRIKE CALL CALLS PUT PUTS BUY SELL EXP STOCK STOP LOSS TARGET WHALE SPREAD THE AND FOR NOW NEW SET UP ALL "
                         "AM PM ET EST PST CEO FED CPI GDP ODTE DTE ITM OTM ATM IV PT SL TP BTO STC STO BTC USA US OK LOL IF IT IS IN ON AT TO OR "
                         "SWING RISKY DIP BIG GO SAI JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC MON TUE WED THU FRI".split())
_WHALE = re.compile(r"\bwhales?\b|\b(?:someone|somebody|they)\s+(?:just\s+)?(?:put|dropped|loaded|bought|grabbed)\b|\bcall\s+buyer\b|\bput\s+buyer\b", re.I)
_STAY_OUT = re.compile(
    r"\b(?:not|never|don['’]?t|do\s+not|avoid|stop)\s+(?:be\s+)?(?:touch|tak|trad|play|chas|recommend|buy|enter|copy|follow|in\s+(?:this|it))\w*"
    r"|\b(?:skip|ignore|disregard|cancel\w*|invalidat\w*|wrong|mistake|watch\s+only|paper\s+trade|example|hypothetical\w*|no\s+(?:entry|trade)|sit\s+(?:it\s+)?out)\b"
    r"|\b(?:sold|sell(?:ing)?|closed|closing|exit\w*|trim\w*|expired|printed|paid|missed|already|yesterday|congrat\w*|recap|remember)\b"
    r"|\b(?:trade|calls?|puts?|contracts?)\s+(?:hit|ran|went|is\s+up|are\s+up|is\s+down|are\s+down|was|were)\b"
    r"|\bhits?\b|\d\s*(?:%|percent\b)"
    r"|\b(?:over|above|below|under|breaks?|breaking|holds?\s+(?:above|over|below)|reclaims?|rejects?|once|unless|until|wait\w*)\b"
    r"|\bif\s+(?!you\s+(?:want|search|like)\b|netflix\b|it\s+tanks\b|[A-Z]{2,5}\s+(?:loses|wins)\b)|\b(?:tomorrow|next\s+week|monday)\s+(?:only|at)\b"
    r"|\b(?:might|maybe|considering|thinking\s+about|not\s+yet|spread|iron\s+condor|sto|sell\s+to\s+open|covered)\b", re.I)
_SIDE = re.compile(r"\b(calls?|puts?)\b", re.I)
_PUT_VERB = re.compile(r"\bputs?\s+(?:up|in|into|on|down|out|a|an|his|her|their|my|money|over|about|almost|\$?\d[\d.,]*\s*(?:k|m|mil|mill|million|thousand)\b)(?!\w)"
                       r"|\b(?:just|whales?|someone|somebody|they|who|i|he|she)\s+put\b", re.I)
_LEVEL = r"\s*(?:is|of|at|:)?\s*\$?\s?(\d{1,5}(?:\.\d{1,2})?)"
_STOP = re.compile(r"\bstop(?:\s*loss)?" + _LEVEL, re.I)
_TARGET = re.compile(r"\btarget" + _LEVEL, re.I)
_BIG_MONEY = re.compile(r"\$?\d+(?:\.\d+)?\s*(?:k|m|mil|mill|million|thousand)\b", re.I)


def _dates(text: str, today: date) -> List[tuple]:
    found = []
    for m in _WORD_DATE.finditer(text):
        found.append((m.start(), _MONTHS.index(m[1].lower()) + 1, int(m[2]), m[3]))
    for m in _NUMBER_DATE.finditer(text):
        found.append((m.start(), int(m[1]), int(m[2]), m[3]))
    out = []
    for pos, month, day, year in sorted(found):
        try:
            if year:
                value = date(int(year) + (2000 if len(year) == 2 else 0), month, day)
            else:
                value = date(today.year, month, day)
                if value < today:
                    value = date(today.year + 1, month, day)
        except ValueError:
            value = None
        out.append((pos, value))
    return out


def _tickers(text: str) -> List[tuple]:
    for pattern in (_LABEL, _CALLED, _CAPS):
        found, seen = [], set()
        for m in pattern.finditer(text):
            if m[1] not in _NOT_TICKERS and m[1] not in seen:
                seen.add(m[1])
                found.append((m.start(1), m[1]))
        if found:
            return found
    return []


def trade_cards(text: str, *, today: Optional[date] = None) -> List[Dict[str, Any]]:
    """Every complete trade in the post, or [] when it isn't clearly a trade."""
    today = today or date.today()
    text = with_tickers(text or "")
    lines = [re.sub(r"\bspy\b", "SPY", re.sub(r"\bqqq\b", "QQQ", line, flags=re.I), flags=re.I) for line in text.splitlines()]
    text = " \n ".join(line for line in lines if line.strip())
    if _STAY_OUT.search(text):
        return []
    whale = bool(_WHALE.search(text))
    clean = _BIG_MONEY.sub(" ", text)
    strikes = [(m.start(), float(m[1] or m[2])) for m in _STRIKE.finditer(clean)]
    tickers, dates = _tickers(clean), _dates(clean, today)
    if not strikes or not len(strikes) == len(tickers) == len(dates) or len(strikes) > 3:
        return []
    sides = {w.lower()[0] for w in _SIDE.findall(_PUT_VERB.sub(" ", text))}
    if len(sides) > 1:
        return []
    side = "PUT" if sides == {"p"} else "CALL"
    single = len(strikes) == 1
    stop, target = _STOP.search(clean), _TARGET.search(clean)
    out = []
    for (_, strike), (_, ticker), (_, expiry) in zip(strikes, tickers, dates):
        if expiry is None or not 0 <= (expiry - today).days <= 800 or strike <= 0:
            continue
        out.append({
            "ticker": ticker, "side": side, "strike": strike, "expiry": expiry.isoformat(),
            "stop_hint": float(stop[1]) if single and stop else None,
            "target_hint": float(target[1]) if single and target else None,
            "side_stated": bool(sides), "whale": whale,
            "buy": (expiry - today).days <= MAX_BUY_DAYS and (not whale or BUY_WHALE_TRADES == "buy"),
        })
    return out
