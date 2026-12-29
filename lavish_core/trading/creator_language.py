from __future__ import annotations

import re
from typing import Optional

COMPANY_TICKERS = {
    "applovin": "APP", "tesla": "TSLA", "nvidia": "NVDA", "google": "GOOGL", "alphabet": "GOOGL",
    "amazon": "AMZN", "microsoft": "MSFT", "netflix": "NFLX", "robinhood": "HOOD", "coreweave": "CRWV",
    "broadcom": "AVGO", "paypal": "PYPL", "walmart": "WMT", "instacart": "CART", "palantir": "PLTR",
    "coinbase": "COIN", "microstrategy": "MSTR", "micron": "MU", "sofi": "SOFI", "disney": "DIS",
    "boeing": "BA", "salesforce": "CRM", "datadog": "DDOG", "unitedhealth": "UNH", "novo nordisk": "NVO",
    "jpmorgan": "JPM", "jp morgan": "JPM", "bank of america": "BAC", "costco": "COST", "starbucks": "SBUX",
    "alibaba": "BABA", "shopify": "SHOP", "crowdstrike": "CRWD", "super micro": "SMCI", "supermicro": "SMCI",
    "jd.com": "JD", "sandisk": "SNDK", "roblox": "RBLX", "airbnb": "ABNB",
    "advanced micro devices": "AMD",
}
CAPITALIZED_ONLY = {
    "Apple": "AAPL", "Intel": "INTC", "Meta": "META", "Uber": "UBER", "Oracle": "ORCL", "Ford": "F",
    "Reddit": "RDDT",
}
EXTRA_TICKERS = frozenset(
    "APP INTC SOFI WMT PYPL JD RIOT CART UBER COIN PLTR SMCI MARA IWM BA BAC DIS COST SBUX BABA SHOP "
    "CRWD SNDK RBLX ABNB ORCL F RDDT TSM GLD SLV DIA NKE TGT".split())
WORD_TICKERS = frozenset({"APP", "COIN", "CART", "RIOT", "SHOP", "COST", "DIS", "DIA", "OPEN", "SNAP", "NOW", "ALL"})

_NAMES = re.compile(r"(?<![\w$])(" + "|".join(re.escape(n) for n in sorted(COMPANY_TICKERS, key=len, reverse=True))
                    + r")(?:'s|’s)?(?![\w])", re.I)
_CAPITALIZED = re.compile(r"(?<![\w$])(" + "|".join(CAPITALIZED_ONLY) + r")(?:'s|’s)?(?!\w|\s+(?:pie|juice|cider))")


def with_tickers(text: str) -> str:
    text = _NAMES.sub(lambda m: COMPANY_TICKERS[m.group(1).lower()], text or "")
    return _CAPITALIZED.sub(lambda m: CAPITALIZED_ONLY[m.group(1)], text)


CONTRACT = re.compile(
    r"(?<![\w.\-])\$?\s?(\d{1,4}(?:\.\d{1,2})?)\s*(?:strike\s+)?(calls?|puts?)(?:\s+strikes?)?\b"
    r"|\b(calls?|puts?)\b[\s.,:\-]{0,10}\$\s?(\d{1,4}(?:\.\d{1,2})?)\b"
    r"|(?<![\w.\-])(\d{1,4}(?:\.\d{1,2})?)([cp])\b", re.I)


def contracts(text: str) -> set:
    found = set()
    for m in CONTRACT.finditer(text or ""):
        strike, side = (m[1], m[2]) if m[1] else (m[4], m[3]) if m[4] else (m[5], m[6])
        found.add((float(strike), "CALL" if side.lower().startswith("c") else "PUT"))
    return found


_MANAGEMENT = (
    re.compile(r"[,;]?\s*\b(?:and\s+)?(?:then|where|when)\s+(?:we|i|you|we'll|i'll)\s+(?:sell|trim|take)\b[^.!?\n]*", re.I),
    re.compile(r"(?:(?<=[.!?,;\n])|^)\s*(?:always\s+)?take\s+(?:your\s+)?profits?\s+(?:when|once|if)\s+(?:you'?re|you\s+are|it'?s|we'?re)\s+(?:green|up)\b[^.!?\n]*", re.I),
    re.compile(r"[,;]?\s*\b(?:do\s+not|don't|don’t|never)\s+(?:risk|bet|invest|put\s+in|spend)\s+(?:more|what|money)\b[^.!?\n]*", re.I),
    re.compile(r"[,;]?\s*\bor\s+when(?:ever)?\s+you'?re\s+green(?:\s+enough)?\b", re.I),
)


def entry_text(text: str) -> str:
    if len(contracts(text)) != 1:
        return text
    for pattern in _MANAGEMENT:
        text = pattern.sub(" ", text)
    return text


_NUMBER = r"\$?\s?(\d{1,5}(?:\.\d{1,2})?|\.\d{1,2})(?![\w%]|\.\d)(?!\s*(?:%|percent|a\s+contract|per\s+contract|each|contracts?|people|members|a\s+share|/))"
_UP = (r"(?:over|above|past|(?:clears?|clearing|reclaims?|reclaiming|takes?\s+out)(?:\s+(?:over|above|the))?"
       r"|through|cross(?:es|ing)?(?:\s+(?:over|above))?)")
_DOWN = r"(?:under|below|beneath|(?:loses?|losing|rejects?|rejecting|fails?|failing)(?:\s+(?:at|the))?)"
_BREAK = r"(?:breaks?|breaking|cracks?)(?:\s+out)?(?:\s+(?:the|of))?"
_TRIGGER = re.compile(rf"\b(?:(?P<up>{_UP})|(?P<down>{_DOWN})|(?P<brk>{_BREAK}))\s+{_NUMBER}", re.I)
_LEVELS = re.compile(r"\b(?:targets?|stop\s*loss|stop|sl)\s*(?:is\s*|at\s*|to\s*)?\$?\s*\d{1,5}(?:\.\d{1,2})?", re.I)


_STATED = re.compile(r"\b(?:targets?|stops?|stop\s*loss|sl|top|high|resistance|support|should\s+(?:hit|reach)|paid|entry|cost|premium)\b[^.!?\n$\d]{0,30}\$?\s*\d{1,5}(?:\.\d{1,2})?", re.I)
_DATES = re.compile(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b|\b\d{4}-\d{2}-\d{2}\b|\b[A-Za-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+(?:19|20)\d{2})?\b(?!\.\d)", re.I)
_MONTH = re.compile(r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", re.I)
_ANY_NUMBER = re.compile(rf"(?<![\w.]){_NUMBER}")


def unexplained_level(text: str) -> bool:
    pairs = contracts(text)
    if len(pairs) != 1:
        return False
    strike = next(iter(pairs))[0]
    remaining = _STATED.sub(" ", CONTRACT.sub(" option ", text))
    remaining = _DATES.sub(lambda m: " " if m.group()[0].isdigit() or _MONTH.match(m.group()) else m.group(), remaining)
    return any(strike * 0.7 <= float(m.group(1)) <= strike * 1.3 for m in _ANY_NUMBER.finditer(remaining))


def entry_trigger(text: str) -> tuple[Optional[dict], Optional[str]]:
    pairs = contracts(text)
    if len(pairs) != 1:
        return None, None
    strike, side = next(iter(pairs))
    remaining = _LEVELS.sub(" ", CONTRACT.sub(" option ", text))
    found = set()
    for m in _TRIGGER.finditer(remaining):
        level = float(m.group(4))
        if level <= strike * 0.2:
            continue
        if not strike * 0.7 <= level <= strike * 1.3:
            return None, "implausible_trigger_level"
        direction = "above" if m["up"] else "below" if m["down"] else "above" if side == "CALL" else "below"
        found.add((direction, level))
    if len(found) > 1:
        return None, "multiple_conditions_require_review"
    if not found:
        return None, None
    direction, level = found.pop()
    if (side == "CALL") != (direction == "above"):
        return None, "trigger_contradicts_contract"
    return {"direction": direction, "level": level}, None


_PAGE_BUTTONS = re.compile(
    r"\bbuy\s+(?:this\s+)?(?:post|membership|access|now\s+for)\b[^.!?\n]{0,12}|\bunlock\s+with\s+membership\b"
    r"|\bbuy\s+sell\s+call\s+put\b|\bbuy\s+(?:it|them|the\s+trade)\s+individually\b", re.I)


def without_page_buttons(text: str) -> str:
    return _PAGE_BUTTONS.sub(" ", text or "")


_PREMIUM = r"\$?\s?(\d{1,4}(?:\.\d{1,2})?|\.\d{1,2})"
_POSTED = (
    re.compile(rf"{_PREMIUM}\s*(?:a|per|each)\s+(contracts?)\b", re.I),
    re.compile(rf"\b(?:cheap\s+at|contract\s+is(?:\s+(?:about|around|only))?|paid|filled\s+at|entry(?:\s+at)?|under|less\s+than|premium(?:\s+is)?)\s*{_PREMIUM}(?![\w%])(?!\.\d)", re.I),
    re.compile(rf"@\s*{_PREMIUM}(?![\w%])", re.I),
)


def posted_premium(text: str) -> Optional[float]:
    pairs = contracts(text)
    if len(pairs) != 1:
        return None
    strike = next(iter(pairs))[0]
    remaining = CONTRACT.sub(" option ", text)
    found = set()
    for pattern in _POSTED:
        for m in pattern.finditer(remaining):
            value = float(m.group(1))
            if m.lastindex and m.lastindex > 1 and value >= 15 and "." not in m.group(1):
                value /= 100
            if 0 < value <= strike * 0.3:
                found.add(round(value, 4))
    return found.pop() if len(found) == 1 else None


_NOT_A_CALL = re.compile(
    r"\bnot\s+(?:touching|taking|trading|playing|chasing|recommending|in\s+(?:this|it|the))\b"
    r"|\b(?:somebody|someone|some\s+whale|a\s+trader|they)\s+(?:just\s+)?(?:bought|loaded|dropped|put|grabbed)\b"
    r"|\$?\d+(?:\.\d+)?\s*(?:million|mill|mil)\b"
    r"|\b(?:paper\s+trade|idea\s+only|for\s+education|example\s+only|hypothetical(?:ly)?)\b"
    r"|\b(?:remember\s+(?:the|when)|if\s+you\s+missed|you\s+missed|already\s+(?:sold|closed|out))\b"
    r"|\b(?:calls?|puts?|contracts?|trade)\s+(?:paid|printed|closed|expired|went|hit|ran|is\s+up|are\s+up|is\s+down|are\s+down|was|were)\b"
    r"|\b(?:from|since|last)\s+(?:yesterday|last\s+week|week|friday|monday|tuesday|wednesday|thursday)\b"
    r"|\b(?:up|down)\s+(?:about\s+|over\s+|almost\s+)?\d+(?:\.\d+)?\s*(?:%|percent)"
    r"|\bon\s+a\s+(?:break(?:out)?|dip|pullback|retest)\b", re.I)


def not_a_call(text: str) -> bool:
    return bool(_NOT_A_CALL.search(text or ""))
