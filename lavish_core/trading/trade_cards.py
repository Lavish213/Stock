"""Read the creator's own trade format: a ticker, "strike $N" and an expiry.

Built from her real posts, which look like a small form ("Stock: LRCX STRIKE
$190 Exp 1-16-2026") and often start with a whale's purchase. A card needs a
ticker, a strike and an expiry. A card that waits for a price carries that one
price as its condition and is never bought right away. Anything that looks back
at an old trade, tells people to stay out, or has a price the reader can't
explain is left to the normal reader.
"""
from __future__ import annotations

import os
import re
from datetime import date
from typing import Any, Dict, List, Optional

from lavish_core.trading.creator_language import _MANAGEMENT, with_tickers

MAX_BUY_DAYS = 45
BUY_WHALE_TRADES = os.getenv("CREATOR_WHALE_TRADES", "track").strip().lower()
if BUY_WHALE_TRADES not in ("track", "buy"):
    raise ValueError("CREATOR_WHALE_TRADES must be track or buy")

_STRIKE = re.compile(r"\bstrike\s*(?:is\s*|price\s*|:\s*)?\$?\s?(\d{1,4}(?:\.\d{1,2})?)(?![\d%])"
                     r"|\$?(?<![\d.])(\d{1,4}(?:\.\d{1,2})?)\s*(?:calls?\s+|puts?\s+)?strike\b", re.I)
_CONTRACT = re.compile(r"(?<![\w.\-])\$?(\d{1,4}(?:\.\d{1,2})?)\s*(?:calls?|puts?|[cp])\b", re.I)
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_WORD_DATE = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*/?\s*(\d{1,2})(?:st|nd|rd|th)?\b(?:\s*[,/]?\s*(20\d{2})\b)?", re.I)
_NUMBER_DATE = re.compile(r"(?<![\d/$.\-])(\d{1,2})[/\-](\d{1,2})(?:[/\-](20\d{2}|\d{2}))?(?![\d/\-])")
_LABEL = re.compile(r"\b(?:stock|ticker|symbol|trade)\s*[:|]\s*\(?\$?([A-Z]{1,5})\b")
_CALLED = re.compile(r"\b(?:stock\s+called|on|targeting|buys?|into)\s+(?:\$[\d.]+[kKmM]?\s+(?:on|of)\s+)?\$?([A-Z]{2,5})\b")
_CAPS = re.compile(r"(?<![\w$])[$(]?([A-Z]{2,5})\b(?![\w'’])")
_NOT_TICKERS = frozenset("ALLEY TOOL ENTRY PRICE ENTER WAIT BREAK HOLD ABOVE BELOW OVER UNDER DAILY NEWS NOTE FREE TRADE TRADES STRIKE CALL CALLS PUT PUTS BUY SELL EXP STOCK STOP LOSS TARGET WHALE SPREAD THE AND FOR NOW NEW SET UP ALL "
                         "AM PM ET EST PST CEO FED CPI GDP ODTE DTE ITM OTM ATM IV PT SL TP BTO STC STO BTC USA US OK LOL IF IT IS IN ON AT TO OR "
                         "SWING RISKY DIP BIG GO SAI JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC MON TUE WED THU FRI".split())
_WHALE = re.compile(r"\bwhales?\b|\b(?:someone|somebody|they)\s+(?:just\s+)?(?:put|dropped|loaded|bought|grabbed)\b|\bcall\s+buyer\b|\bput\s+buyer\b", re.I)
_STAY_OUT = re.compile(
    r"\b(?:not|never|don['’]?t|do\s+not|avoid|stop)\s+(?:be\s+)?(?:touch|tak|trad|play|chas|recommend|buy|enter|copy|follow|in\s+(?:this|it))\w*"
    r"|\b(?:skip|ignore|disregard|cancel\w*|invalidat\w*|wrong|mistake|watch\s+only|paper\s+trade|example|hypothetical\w*|no\s+(?:entry|trade)|no\s+longer|sit\s+(?:it\s+)?out)\b"
    r"|\b(?:sold|sell(?:ing)?|closed|closing|exit\w*|trim\w*|expired|printed|paid|missed|already|yesterday|congrat\w*|recap|remember)\b"
    r"|\b(?:trade|calls?|puts?|contracts?)\s+(?:hit|ran|went|is\s+up|are\s+up|is\s+down|are\s+down|was|were)\b"
    r"|\bhits?\b|\d\s*(?:%|percent\b)"
    r"|\b(?:unless|until|rejects?|failed|dropped)\b"
    r"|\b(?:tomorrow|next\s+week|monday)\s+(?:only|at)\b"
    r"|\b(?:might|maybe|considering|thinking\s+about|not\s+yet|spread|iron\s+condor|sto|sell\s+to\s+open|covered)\b", re.I)
_SIDE = re.compile(r"\b(calls?|puts?)\b", re.I)
_PUT_VERB = re.compile(r"\bputs?\s+(?:up|in|into|on|down|out|a|an|his|her|their|my|money|over|about|almost|\$?\d[\d.,]*\s*(?:k|m|mil|mill|million|thousand)\b)(?!\w)"
                       r"|\b(?:just|whales?|someone|somebody|they|who|i|he|she)\s+put\b", re.I)
_CARD_WORDS = re.compile(r"\bcandles?\b|\bexp(?:iration|iry|ires)?\b|\bwhales?\b", re.I)
_TOMORROW = re.compile(r"\btomorrow\b", re.I)
_QUESTION = re.compile(r"(?:\d|\b(?:thoughts|should|anyone|what|strike|calls?|puts?)\b)[^?.!\n]*\?|\?\s*(?:thoughts|anyone)\b", re.I)
_WAITS = re.compile(r"\b(?:over|above|below|under|past|breaks?|breaking|holds?|holding|reclaims?|reclaiming|triggers?|once|when(?!\s+green)|wait\w*|confirm\w*|closes?)\b|\bon\s+an?\s+(?:break(?:out)?|dip|pullback|retest)\b"
                    r"|\bif\s+(?!you\s+(?:want|search|like)\b|netflix\b|it\s+tanks\b|[A-Z]{2,5}\s+(?:loses|wins)\b)", re.I)
_N = r"\$?\s?(\d{1,5}(?:\.\d{1,2})?)(?![\d%])"
_UP, _DOWN = r"above|over|past", r"below|under"
_WAIT_LEVELS = (
    re.compile(rf"\b(?P<way>{_UP}|{_DOWN})\s+(?:the\s+)?{_N}", re.I),
    re.compile(rf"\b(?P<way>breaks?(?:\s+and\s+holds?)?|reclaims?(?:\s+and\s+holds?)?)\s+(?:the\s+)?{_N}", re.I),
    re.compile(rf"\b(?P<way>trigger)(?:\s+(?:is|at|price))?\s*:?\s*{_N}", re.I),
)
_ZONE = re.compile(rf"\breclaim\w*\s+(?:the\s+)?{_N}\s*(?:-|–|—|to)\s*{_N}", re.I)
_LEVEL = r"(?:\s*#?[1-3]\s*[:\-=]\s*)?\s*(?:is|of|at|:)?\s*\$?\s?(\d{1,5}(?:\.\d{1,2})?)"
_STATED = re.compile(r"\b(?:stop(?:\s*loss)?|targets?|sl|pt)" + _LEVEL + r"(?:\s*(?:,|and|then|/)\s*\$?\d{1,5}(?:\.\d{1,2})?)*", re.I)
_ANY_LEVEL = re.compile(r"(?<![\w.])\$?(\d{1,5}(?:\.\d{1,2})?)(?![\w%]|\.\d)")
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


def _blank(m) -> str:
    return " " * len(m.group())


def _without_plans(text: str) -> str:
    for pattern in _MANAGEMENT:
        text = pattern.sub(" ", text)
    return text


def is_dead(text: str) -> bool:
    """A post about a finished, skipped or called off trade."""
    return bool(_STAY_OUT.search(_without_plans(with_tickers(text or ""))))


def has_contract(text: str) -> bool:
    """A strike and an expiry are both written, whether or not the rest is clear."""
    clean = _BIG_MONEY.sub(" ", with_tickers(text or ""))
    undated = _NUMBER_DATE.sub(_blank, _WORD_DATE.sub(_blank, clean))
    return undated != clean and bool(_STRIKE.search(undated))


def _condition(text: str, strike: float, side: str) -> tuple:
    """(clear, condition): the one price she is waiting for, None if there is none."""
    rest = _NUMBER_DATE.sub(" ", _WORD_DATE.sub(" ", text))
    rest = _STATED.sub(" ", _CONTRACT.sub(" ", _STRIKE.sub(" ", rest)))
    found = set()

    def zone(m):
        low, high = sorted((float(m[1]), float(m[2])))
        found.add((None, high if side == "CALL" else low))
        return " "
    rest = _ZONE.sub(zone, rest)
    for pattern in _WAIT_LEVELS:
        def take(m):
            way = m["way"].lower()
            found.add(("above" if re.fullmatch(_UP, way) else "below" if re.fullmatch(_DOWN, way) else None, float(m[2])))
            return " "
        rest = pattern.sub(take, rest)
    if any(strike * .5 <= float(m[1]) <= strike * 1.5 for m in _ANY_LEVEL.finditer(rest)):
        return False, None
    if not found:
        return not _WAITS.search(rest), None
    levels, ways = {level for _, level in found}, {way for way, _ in found} - {None}
    want = "above" if side == "CALL" else "below"
    level = next(iter(levels))
    if len(levels) != 1 or ways - {want} or not strike * .5 <= level <= strike * 1.5:
        return False, None
    return True, {"direction": want, "level": level}


_INVALID = re.compile(r"\b(?:set\s*up|trade|entry|idea)s?\s+(?:(?:is|was|has\s+been|got|now)\s+)*(?:invalidated|invalid|cancell?ed|void|off|dead|no\s+longer\s+valid)\b"
                      r"|\binvalidated\b", re.I)
_NEW_SETUP = re.compile(r"\bnew\s+(?:set\s*up|trade|entry)\b(?:\s+(?:now|below|here|is))?", re.I)


def invalidation(text: str) -> tuple:
    """(tickers whose waiting setup she called off, the text left to read)."""
    text = with_tickers(text or "")
    m = _INVALID.search(text)
    if not m or re.search(r"\b(?:if|when|once|until|unless|not|isn['’]?t|below|under|above|over)\b[^.!?\n]*$", text[:m.start()].split("\n")[-1], re.I) \
            or re.match(r"\s*(?:if|when|once|below|under|above|over|at)\b", text[m.end():], re.I):
        return [], text
    line_start = text.rfind("\n", 0, m.start()) + 1
    tickers = [t for _, t in _tickers(text[line_start:m.start()])] or [t for _, t in _tickers(text)]
    new = _NEW_SETUP.search(text, m.end())
    return (tickers if len(tickers) == 1 else []), (text[new.end():] if new else "")


def trade_cards(text: str, *, today: Optional[date] = None) -> List[Dict[str, Any]]:
    """Every complete trade in the post, or [] when it isn't clearly a trade."""
    today = today or date.today()
    text = _without_plans(with_tickers(text or ""))
    lines = [re.sub(r"\bspy\b", "SPY", re.sub(r"\bqqq\b", "QQQ", line, flags=re.I), flags=re.I) for line in text.splitlines()]
    text = " \n ".join(line for line in lines if line.strip())
    if _STAY_OUT.search(text):
        return []
    whale = bool(_WHALE.search(text))
    clean = _BIG_MONEY.sub(" ", text)
    undated = _NUMBER_DATE.sub(_blank, _WORD_DATE.sub(_blank, clean))
    strikes = [(m.start(), float(m[1] or m[2])) for m in _STRIKE.finditer(undated)] or \
              [(m.start(), float(m[1])) for m in _CONTRACT.finditer(undated) if m.group()[-1] in "cCpP" or _CARD_WORDS.search(text)]
    tickers, dates = _tickers(clean), _dates(clean, today)
    if not strikes or not len(strikes) == len(tickers) == len(dates) or len(strikes) > 3:
        return []
    sides = {w.lower()[0] for w in _SIDE.findall(_PUT_VERB.sub(" ", text))}
    sides |= {w.lower() for w in re.findall(r"(?<![\w.])\$?\d{1,4}(?:\.\d{1,2})?([cp])\b", clean, re.I)}
    if len(sides) > 1:
        return []
    side = "PUT" if sides == {"p"} else "CALL"
    single = len(strikes) == 1
    clear, condition = _condition(clean, strikes[0][1], side) if single else (not _WAITS.search(clean), None)
    tomorrow = bool(_TOMORROW.search(text))
    if not clear or _QUESTION.search(text) or (condition and tomorrow):
        return []
    stop, target = _STOP.search(clean), _TARGET.search(clean)
    out = []
    for (_, strike), (_, ticker), (_, expiry) in zip(strikes, tickers, dates):
        if expiry is None or not 0 <= (expiry - today).days <= 800 or strike <= 0:
            continue
        out.append({
            "ticker": ticker, "side": side, "strike": strike, "expiry": expiry.isoformat(),
            "stop_hint": float(stop[1]) if single and stop else None,
            "target_hint": float(target[1]) if single and target else None,
            "condition": condition, "side_stated": bool(sides), "whale": whale,
            "buy": not tomorrow and (expiry - today).days <= MAX_BUY_DAYS and (not whale or BUY_WHALE_TRADES == "buy"),
        })
    return out
