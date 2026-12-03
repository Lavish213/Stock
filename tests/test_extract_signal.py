# Covers the alert-parsing bugs found and fixed by testing real screenshots
# this project: side-before-price phrasing, bare "200c"/"200p" shorthand,
# and the "Call me at 10am" false-positive risk from that shorthand fallback.
from __future__ import annotations

from lavish_core.vision.extract_signal import parse_text


def test_price_first_call():
    r = parse_text("AAPL $190 calls target 200 stop 180 exp 10/9")
    assert r["ticker"] == "AAPL"
    assert r["side"] == "CALL"
    assert r["strike"] == 190.0


def test_side_before_price():
    r = parse_text("Spy Calls . $530 10/9")
    assert r["ticker"] == "SPY"
    assert r["side"] == "CALL"
    assert r["strike"] == 530.0


def test_put_with_stop_loss_phrasing():
    r = parse_text("SPY $528 Put 10/9 stop loss $528.20")
    assert r["side"] == "PUT"
    assert r["strike"] == 528.0
    assert r["stop_hint"] == 528.2


def test_bare_shorthand_strike_and_side():
    r = parse_text("TSLA grabbing 200c here, breaking out")
    assert r["ticker"] == "TSLA"
    assert r["side"] == "CALL"
    assert r["strike"] == 200.0


def test_bare_shorthand_put():
    r = parse_text("TSLA 200p here, losing the level")
    assert r["side"] == "PUT"
    assert r["strike"] == 200.0


def test_time_phrase_does_not_leak_into_options_side_without_ticker():
    # "10 a.m." must never read as a strike/side match. Isolated from a real
    # ticker, this should not resolve to a tradeable options signal at all.
    r = parse_text("Call me at 10 a.m. tomorrow, no rush")
    assert r["ticker"] is None


def _month_day_year(d):
    return d.strftime("%b ") + str(d.day) + d.strftime(" %Y")


def test_expiry_too_far_out_is_dropped():
    # Multi-tab date-picker OCR noise (or a genuine LEAPS mention) beyond the
    # ~45-day weekly-alert pattern should not resolve to a confident expiry.
    # Relative to today: the original fixed "Dec 19 2026" became a valid
    # near-term date once the calendar caught up with it.
    from datetime import date, timedelta
    far = date.today() + timedelta(days=120)
    r = parse_text(f"AAPL $190 calls exp {_month_day_year(far)}")
    assert r["expiry"] is None or r["ticker"] != "AAPL"


def test_explicit_year_is_not_replaced_by_this_years_weekly():
    # Regression: the month-name parser dropped the year, so a LEAPS alert
    # a year out ("Dec 17 2027" read on 2026-12-03) resolved to this year's
    # Dec 18 weekly - a confident, wrong contract inside the 45-day window.
    from datetime import date, timedelta
    near = date.today() + timedelta(days=14)
    year_out = near.replace(year=near.year + 1) if not (near.month == 2 and near.day == 29) else near + timedelta(days=365)
    for text in (f"AAPL $190 calls exp {_month_day_year(year_out)}",
                 f"AAPL $190 calls exp {year_out.strftime('%b')} {year_out.day}, {year_out.year}"):
        assert parse_text(text)["expiry"] is None, text


def test_explicit_current_year_near_term_expiry_is_kept():
    from datetime import date, timedelta
    near = date.today() + timedelta(days=14)
    r = parse_text(f"AAPL $190 calls exp {_month_day_year(near)}")
    assert r["expiry"] is not None
    assert 0 <= (date.fromisoformat(r["expiry"]) - near).days <= 6  # nudged to that week's Friday


def test_hedge_language_lowers_options_confidence():
    clear = parse_text("AAPL $190 calls target 200 stop 180 exp 10/16")
    hedged = parse_text("maybe AAPL $190 calls target 200 stop 180 exp 10/16")
    assert hedged["confidence"] < clear["confidence"]
    assert hedged["confidence"] == round(clear["confidence"] - 0.20, 2)


def test_exact_ticker_match_gets_full_credit_weak_match_gets_less():
    # ticker_score was computed but never actually used in the confidence
    # formula before this - an exact match and a borderline (MIN_TICKER_
    # SCORE=75) fuzzy match got identical credit either way. "APPL" (a
    # plausible OCR/typo of AAPL) fuzzy-matches at exactly the
    # MIN_TICKER_SCORE=75 floor - still accepted, but less certain.
    exact = parse_text("AAPL $190 calls target 200 stop 180 exp 10/16")
    fuzzy = parse_text("APPL $190 calls target 200 stop 180 exp 10/16")
    assert exact["ticker_score"] == 100
    assert fuzzy["ticker"] == "AAPL"
    assert fuzzy["ticker_score"] == 75
    assert fuzzy["confidence"] < exact["confidence"]


def test_a_recently_past_numeric_expiry_is_kept_not_rolled_a_full_year_out():
    # Real bug: a numeric "MM/DD" expiry a few days in the past (a
    # backlogged alert processed late, or just posted close to its own
    # expiry) used to always roll forward to next year to make it "future"
    # again - but next year is ~365 days out, which the 45-day weekly-alert
    # plausibility cap then correctly rejects, silently losing a real,
    # valid near-term expiry and misclassifying the whole alert as equity
    # instead of options. A date only a few days stale is far more likely
    # than one a year out and should just be used as parsed.
    from datetime import date, timedelta
    import lavish_core.vision.extract_signal as es

    a_few_days_ago = date.today() - timedelta(days=2)
    text = f"AAPL $190 calls target 200 stop 180 exp {a_few_days_ago.month}/{a_few_days_ago.day}"
    r = parse_text(text)
    assert r["expiry"] == a_few_days_ago.isoformat()
    assert r["side"] == "CALL"
    assert r["strike"] == 190.0


def test_a_long_past_numeric_expiry_still_rolls_forward_near_a_year_boundary():
    # The rollover itself is correct and still needed for the genuine case
    # it exists for: a date like "1/2" parsed in late December really does
    # mean next January, which is near-term (within the 45-day cap), not a
    # stale date.
    import lavish_core.vision.extract_signal as es
    from datetime import date

    class FakeDate(date):
        @classmethod
        def today(cls):
            return date(2026, 12, 28)

    real_date = es.date
    es.date = FakeDate
    try:
        candidates = es._find_all_dates("exp 1/2", year=2026)
    finally:
        es.date = real_date
    assert candidates == [(date(2027, 1, 2), 4)]
