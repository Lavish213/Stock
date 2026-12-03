"""Patreon email relay: authentication, freshness, journaling and dispatch."""
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime

import pytest

from lavish_core.db.hybrid_store import HybridStore
from lavish_core.feeds import email_relay as er

NOW = datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc)
GOOD_AUTH = ("mx.google.com; dkim=pass header.i=@patreon.com header.s=s1 header.b=abc; "
             "spf=pass smtp.mailfrom=bounce@mail.patreon.com; dmarc=pass (p=REJECT) header.from=patreon.com")
IMG = "https://c10.patreonusercontent.com/4/patreon-media/p/post/123/abc/1.png?token=x"


def settings(**over):
    s = {"host": "imap.example", "user": "me@example.com", "password": "pw", "folder": "lavish-alerts",
         "creator": "The Stock Alley", "sender_domain": "patreon.com", "authserv": "mx.google.com",
         "max_age": 900, "poll_seconds": 20, "execute": True}
    s.update(over)
    return s


def make_email(body_html="<p>AMD 1/16 $250 calls entry 3.20</p>", *, auth=GOOD_AUTH, sender="bingo@patreon.com",
               display="The Stock Alley", subject="The Stock Alley just shared a post", date=None,
               msgid="<m1@patreon.com>", extra_auth=None):
    m = EmailMessage()
    if extra_auth:
        m["Authentication-Results"] = extra_auth
    if auth:
        m["Authentication-Results"] = auth
    m["From"] = f"{display} <{sender}>"
    m["To"] = "me@example.com"
    m["Subject"] = subject
    m["Date"] = format_datetime(date or NOW - timedelta(seconds=30))
    if msgid:
        m["Message-ID"] = msgid
    m.set_content("plain fallback")
    m.add_alternative(f"<html><head><style>p{{}}</style></head><body>{body_html}"
                      "<a>View post</a><p>Unsubscribe</p><img src='https://c10.patreonusercontent.com/x/avatar.png'>"
                      "</body></html>", subtype="html")
    return m.as_bytes()


def test_good_email_parses():
    p = er.parse_message(make_email(), settings(), now=NOW)
    assert p["ok"], p
    assert p["text"] == "AMD 1/16 $250 calls entry 3.20"  # footer and avatar dropped
    assert p["images"] == []


@pytest.mark.parametrize("kw,reason", [
    ({"auth": None}, "no_authentication_results"),
    ({"auth": GOOD_AUTH.replace("mx.google.com", "evil.example")}, "untrusted_authentication_server"),
    ({"sender": "bingo@patreon.com.evil.example"}, "sender_not_patreon.com"),
    ({"auth": "mx.google.com; dkim=fail header.i=@patreon.com; dmarc=fail header.from=patreon.com"},
     "dkim_dmarc_not_passing"),
    ({"auth": "mx.google.com; dkim=pass header.i=@evil.example; dmarc=pass header.from=evil.example"},
     "dkim_dmarc_not_passing"),
    ({"display": "Someone Else", "subject": "Someone Else posted"}, "not_the_configured_creator"),
    ({"date": NOW - timedelta(hours=2)}, "stale_or_future"),
    ({"date": NOW + timedelta(hours=1)}, "stale_or_future"),
    ({"msgid": None}, "no_message_id"),
])
def test_rejections(kw, reason):
    p = er.parse_message(make_email(**kw), settings(), now=NOW)
    assert not p["ok"] and p["reason"] == reason


def test_forged_lower_auth_header_is_not_trusted():
    # A sender can add its own Authentication-Results lower down; only the
    # topmost one (added by the receiving server) counts.
    fake_top = "mx.google.com; dkim=fail header.i=@patreon.com; dmarc=fail header.from=patreon.com"
    raw = make_email(auth=fake_top, extra_auth=GOOD_AUTH)
    # make_email puts extra_auth first; swap so the failing one is on top
    p = er.parse_message(raw, settings(), now=NOW)
    assert p["ok"]  # extra_auth (passing) is topmost here
    raw = make_email(auth=GOOD_AUTH, extra_auth=fake_top)
    assert er.parse_message(raw, settings(), now=NOW)["reason"] == "dkim_dmarc_not_passing"


def test_truncated_email_not_traded():
    p = er.parse_message(make_email("<p>AMD calls if it holds above 250, don't</p><p>Read more</p>"), settings(), now=NOW)
    assert not p["ok"] and p["reason"] == "truncated_email"


def test_post_images_only():
    p = er.parse_message(make_email(f"<p>AMD</p><img src='{IMG}'><img src='https://evil.example/p/post/1.png'>"),
                         settings(), now=NOW)
    assert p["ok"] and p["images"] == [IMG]


def test_settings_validation(monkeypatch):
    for k in ("EMAIL_RELAY_USER", "EMAIL_RELAY_APP_PASSWORD", "EMAIL_RELAY_CREATOR"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(ValueError):
        er.settings()
    monkeypatch.setenv("EMAIL_RELAY_USER", "me@example.com")
    monkeypatch.setenv("EMAIL_RELAY_APP_PASSWORD", "app-pass")
    with pytest.raises(ValueError, match="CREATOR"):
        er.settings()
    monkeypatch.setenv("EMAIL_RELAY_CREATOR", "The Stock Alley")
    s = er.settings()
    assert s["execute"] is False  # review mode by default
    d = er.identity_digest(s)
    assert "app-pass" not in str(d) and "me@example.com" not in str(d)


class FakeMailbox:
    def __init__(self, msgs, validity="7"):
        self.msgs, self.uidvalidity = dict(msgs), validity

    def uids(self):
        return sorted(self.msgs)

    def fetch(self, uid):
        return self.msgs[uid]


@pytest.fixture
def store(tmp_path):
    s = HybridStore(tmp_path / "relay.duckdb")
    yield s
    s.con.close()


def run(mailbox, journal, s, calls, notes, **kw):
    return er.poll_once(mailbox, journal, s, notify=notes.append, handle=lambda **k: calls.append(k), now=NOW, **kw)


def test_first_run_seeds_without_trading(store):
    j, calls, notes = er.RelayJournal(store), [], []
    box = FakeMailbox({1: make_email(), 2: make_email(msgid="<m2@patreon.com>")})
    assert run(box, j, settings(), calls, notes) == ["seeded"]
    assert calls == []
    box.msgs[3] = make_email(msgid="<m3@patreon.com>")
    assert run(box, j, settings(), calls, notes) == ["dispatched"]
    assert len(calls) == 1 and calls[0]["source"] == "patreon_email" and calls[0]["post_id"] == "<m3@patreon.com>"
    assert "AMD 1/16 $250 calls" in calls[0]["text"]
    assert run(box, j, settings(), calls, notes) == []  # cursor advanced


def test_duplicate_message_id_dispatched_once(store):
    j, calls, notes = er.RelayJournal(store), [], []
    box = FakeMailbox({})
    run(box, j, settings(), calls, notes)
    box.msgs[1] = make_email()
    box.msgs[2] = make_email()  # same Message-ID (e.g. label re-applied)
    assert run(box, j, settings(), calls, notes) == ["dispatched", "duplicate"]
    assert len(calls) == 1


def test_forged_email_cannot_preclaim_genuine_id(store):
    j, calls, notes = er.RelayJournal(store), [], []
    box = FakeMailbox({})
    run(box, j, settings(), calls, notes)
    box.msgs[1] = make_email(auth=None)  # forged, same Message-ID
    box.msgs[2] = make_email()
    assert run(box, j, settings(), calls, notes) == ["no_authentication_results", "dispatched"]


def test_review_mode_notifies_only(store):
    j, calls, notes = er.RelayJournal(store), [], []
    box = FakeMailbox({})
    run(box, j, settings(execute=False), calls, notes)
    box.msgs[1] = make_email()
    assert run(box, j, settings(execute=False), calls, notes) == ["review"]
    assert calls == [] and "review mode" in notes[0]


def test_uidvalidity_change_reseeds(store):
    j, calls, notes = er.RelayJournal(store), [], []
    box = FakeMailbox({1: make_email()})
    run(box, j, settings(), calls, notes)
    box = FakeMailbox({1: make_email(msgid="<new@patreon.com>")}, validity="8")
    assert run(box, j, settings(), calls, notes) == ["seeded"]
    assert calls == [] and "rebuilt" in notes[0]


def test_dispatch_error_sets_kill_switch(store):
    j, notes = er.RelayJournal(store), []
    box = FakeMailbox({})
    er.poll_once(box, j, settings(), notify=notes.append, handle=lambda **k: None, now=NOW)
    box.msgs[1] = make_email()

    def boom(**k):
        raise RuntimeError("broker")
    assert er.poll_once(box, j, settings(), notify=notes.append, handle=boom, now=NOW) == ["dispatch_error"]
    assert store.get_kill_switch()[0] is True


def test_interrupted_dispatch_halts_on_restart(store):
    j = er.RelayJournal(store)
    j.claim("<m1@patreon.com>", "d", "processing")
    er.RelayJournal(store)
    assert store.get_kill_switch()[0] is True
    assert store.fetchall("SELECT status FROM email_receipts")[0][0] == "review_required"


def test_multiple_images_not_guessed(store):
    j, calls, notes = er.RelayJournal(store), [], []
    box = FakeMailbox({})
    run(box, j, settings(), calls, notes)
    img2 = IMG.replace("1.png", "2.png")
    box.msgs[1] = make_email(f"<p>AMD</p><img src='{IMG}'><img src='{img2}'>")
    assert run(box, j, settings(), calls, notes) == ["multiple_images"]
    assert calls == [] and store.get_kill_switch()[0] is False


def test_image_downloaded_and_passed(store, tmp_path):
    j, calls, notes = er.RelayJournal(store), [], []
    box = FakeMailbox({})
    run(box, j, settings(), calls, notes)
    box.msgs[1] = make_email(f"<p>AMD</p><img src='{IMG}'>")
    saved = tmp_path / "card.png"
    assert run(box, j, settings(), calls, notes, download=lambda mid, urls: [saved]) == ["dispatched"]
    assert calls[0]["image_path"] == str(saved)
    box.msgs[2] = make_email(f"<p>AMD</p><img src='{IMG}'>", msgid="<m2@patreon.com>")
    assert run(box, j, settings(), calls, notes, download=lambda mid, urls: []) == ["image_unavailable"]


def test_source_digest_includes_relay(monkeypatch):
    from lavish_core.trade.live_readiness import source_config_digest
    for k in ("PATREON_ACCESS_TOKEN", "PATREON_CLIENT_ID", "DISCORD_USER_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("EMAIL_RELAY_ENABLED", "true")
    monkeypatch.setenv("EMAIL_RELAY_USER", "me@example.com")
    monkeypatch.setenv("EMAIL_RELAY_APP_PASSWORD", "app-pass")
    monkeypatch.setenv("EMAIL_RELAY_CREATOR", "The Stock Alley")
    a = source_config_digest()
    assert a
    monkeypatch.setenv("EMAIL_RELAY_APP_PASSWORD", "rotated")
    assert source_config_digest() == a  # password rotation does not invalidate approval
    monkeypatch.setenv("EMAIL_RELAY_CREATOR", "Someone Else")
    assert source_config_digest() != a
