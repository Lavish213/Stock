"""Patreon email relay: creator posts arrive by email, the bot reads them over IMAP.

Patreon emails patrons each new post. A mail filter puts the creator's post
emails in one folder/label; this relay polls that folder read-only and hands
each new post to the same alert pipeline as every other source.

Safety rules (docs/EMAIL_RELAY.md):

* **Authenticated sender only.** The topmost Authentication-Results header
  must come from the configured receiving server (Gmail: mx.google.com) and
  show DKIM or DMARC passing for the sender domain (patreon.com), and the
  From address must be at that domain. Forged or forwarded mail is ignored.
* **The configured creator only.** The creator name must appear in the From
  display name or the subject.
* **Fresh only.** Posts older than EMAIL_RELAY_MAX_ALERT_AGE_SECONDS (900)
  are recorded and never traded. The first run seeds a cursor and trades
  nothing from the backlog.
* **Complete only.** An email that looks truncated ("read more", "view
  post") is not traded: a cut-off post can hide a "don't" or an "if".
* **At most once.** Every Message-ID is journaled before dispatch; a crash
  mid-dispatch halts new entries for review, like the Patreon poller.
* **Review mode first.** With EMAIL_RELAY_EXECUTE=false (the default) the
  relay only reports what it received. Set it to true once `--check` shows
  real emails being read correctly.

The relay never logs or stores the mailbox password, and opens the folder
read-only (it never marks mail as read, moves or deletes it).
"""
from __future__ import annotations

import argparse
import email
import email.policy
import hashlib
import html
import imaplib
import os
import re
import select
import ssl
import sys
import time
from datetime import datetime, timezone
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from lavish_core.logger_setup import get_logger

log = get_logger("email_relay", log_dir="logs")

SOURCE = "patreon_email"
MAX_MESSAGE_BYTES = 5 * 1024 * 1024
PUSH_WAIT_SECONDS = 60.0
_TRUE = ("1", "true", "yes", "on")

_FOOTER_MARKERS = re.compile(
    r"^(?:view (?:the )?(?:full )?post|open in (?:the )?app|read more|continue reading|keep reading|see more|"
    r"unsubscribe|you(?:'|’)re receiving|you are receiving|manage (?:your )?(?:email|notification)|"
    r"patreon,? inc|©|copyright|download the patreon app|get the app)\b", re.I)
_TRUNCATION = re.compile(r"\b(?:read more|continue reading|keep reading|view (?:the )?full post|see more)\b|…\s*$|\.\.\.\s*$", re.I)


def enabled() -> bool:
    return os.getenv("EMAIL_RELAY_ENABLED", "false").strip().lower() in _TRUE


def settings() -> Dict[str, Any]:
    s = {
        "host": os.getenv("EMAIL_RELAY_IMAP_HOST", "imap.gmail.com").strip(),
        "user": os.getenv("EMAIL_RELAY_USER", "").strip(),
        "password": os.getenv("EMAIL_RELAY_APP_PASSWORD", ""),
        "folder": os.getenv("EMAIL_RELAY_FOLDER", "lavish-alerts").strip(),
        "creator": os.getenv("EMAIL_RELAY_CREATOR", "").strip(),
        "sender_domain": os.getenv("EMAIL_RELAY_SENDER_DOMAIN", "patreon.com").strip().lower(),
        "authserv": os.getenv("EMAIL_RELAY_AUTHSERV", "mx.google.com").strip().lower(),
        "max_age": float(os.getenv("EMAIL_RELAY_MAX_ALERT_AGE_SECONDS", "900")),
        "poll_seconds": float(os.getenv("EMAIL_RELAY_POLL_SECONDS", "20")),
        "push": os.getenv("EMAIL_RELAY_PUSH", "true").strip().lower() in _TRUE,
        "execute": os.getenv("EMAIL_RELAY_EXECUTE", "false").strip().lower() in _TRUE,
    }
    if not s["host"] or not s["user"] or not s["password"] or not s["folder"]:
        raise ValueError("Email relay needs EMAIL_RELAY_USER, EMAIL_RELAY_APP_PASSWORD and EMAIL_RELAY_FOLDER")
    if len(s["creator"]) < 3:
        raise ValueError("Email relay needs EMAIL_RELAY_CREATOR (the creator's name as it appears in the emails)")
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", s["sender_domain"]) or not s["authserv"]:
        raise ValueError("Invalid sender domain or authentication server")
    if not 60 <= s["max_age"] <= 3600 or not 5 <= s["poll_seconds"] <= 300:
        raise ValueError("Email relay age must be 60-3600 s and poll interval 5-300 s")
    return s


def identity_digest(s: Dict[str, Any]) -> Dict[str, str]:
    """Non-secret source identity for approval binding (no address in clear)."""
    return {"kind": "patreon_email", "mailbox": hashlib.sha256(s["user"].lower().encode()).hexdigest(),
            "folder": s["folder"], "creator": s["creator"].lower(), "sender_domain": s["sender_domain"]}


# ── message checks ────────────────────────────────────────────────────────

def _domain_ok(domain: str, sender_domain: str) -> bool:
    domain = domain.lower().strip(".")
    return domain == sender_domain or domain.endswith("." + sender_domain)


def authenticate(msg, s) -> Tuple[bool, str]:
    results = msg.get_all("Authentication-Results") or []
    if not results:
        return False, "no_authentication_results"
    top = " ".join(str(results[0]).split())
    if top.split(";", 1)[0].strip().lower() != s["authserv"]:
        return False, "untrusted_authentication_server"
    from_addr = parseaddr(str(msg.get("From", "")))[1].lower()
    if "@" not in from_addr or not _domain_ok(from_addr.rsplit("@", 1)[1], s["sender_domain"]):
        return False, "sender_not_" + s["sender_domain"]
    for clause in top.split(";")[1:]:
        clause = clause.strip()
        m = re.match(r"dmarc=pass\b.*?\bheader\.from=([A-Za-z0-9.-]+)", clause, re.I)
        if m and _domain_ok(m.group(1), s["sender_domain"]):
            return True, "dmarc_pass"
        m = re.match(r"dkim=pass\b.*?\bheader\.(?:i=[^@\s]*@|d=)([A-Za-z0-9.-]+)", clause, re.I)
        if m and _domain_ok(m.group(1), s["sender_domain"]):
            return True, "dkim_pass"
    return False, "dkim_dmarc_not_passing"


class _EmailHTML(HTMLParser):
    """Lenient: email HTML is rarely well formed. Text plus <img> sources."""
    _SKIP = {"style", "script", "head", "title", "noscript"}
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "table", "td"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.images: List[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self.skip += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")
        if tag == "img" and not self.skip:
            src = dict(attrs).get("src")
            if src:
                self.images.append(src)

    def handle_endtag(self, tag):
        if tag in self._SKIP and self.skip:
            self.skip -= 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def _post_image(url: str) -> bool:
    """Post media only - not avatars, logos or tracking pixels."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return (parts.scheme == "https" and (host == "patreonusercontent.com" or host.endswith(".patreonusercontent.com"))
            and "/p/post/" in parts.path)


def extract_body(msg) -> Tuple[str, List[str], bool]:
    """Return (text, post_image_urls, truncated)."""
    html_part = msg.get_body(preferencelist=("html",))
    plain_part = msg.get_body(preferencelist=("plain",))
    images: List[str] = []
    if html_part is not None:
        parser = _EmailHTML()
        parser.feed(html_part.get_content())
        parser.close()
        raw = "".join(parser.parts)
        images = [u for u in dict.fromkeys(parser.images) if _post_image(u)]
    elif plain_part is not None:
        raw = plain_part.get_content()
    else:
        raw = ""
    lines = [" ".join(line.split()) for line in html.unescape(raw).splitlines()]
    lines = [line for line in lines if line]
    body: List[str] = []
    truncated = False
    for line in lines:
        if _FOOTER_MARKERS.match(line):
            truncated = truncated or bool(re.match(r"(?:read more|continue reading|keep reading|see more|view (?:the )?full post)", line, re.I))
            break
        body.append(line)
    text = "\n".join(body)
    if body and _TRUNCATION.search(body[-1]):
        truncated = True
    return text[:12000], images[:5], truncated


def parse_message(raw: bytes, s: Dict[str, Any], *, now: Optional[datetime] = None,
                  check_age: bool = True) -> Dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    out: Dict[str, Any] = {"ok": False, "reason": "", "message_id": None}
    if len(raw) > MAX_MESSAGE_BYTES:
        out["reason"] = "oversized"
        return out
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    out["message_id"] = str(msg.get("Message-ID", "")).strip() or None
    out["subject"] = " ".join(str(msg.get("Subject", "")).split())[:300]
    if not out["message_id"]:
        out["reason"] = "no_message_id"
        return out
    ok, why = authenticate(msg, s)
    if not ok:
        out["reason"] = why
        return out
    display = parseaddr(str(msg.get("From", "")))[0]
    if s["creator"].lower() not in f"{display} {out['subject']}".lower():
        out["reason"] = "not_the_configured_creator"
        return out
    try:
        published = parsedate_to_datetime(str(msg.get("Date", "")))
        if published.tzinfo is None:
            raise ValueError
    except (TypeError, ValueError):
        out["reason"] = "bad_date"
        return out
    out["published_at"] = published.astimezone(timezone.utc).isoformat()
    age = (now - published).total_seconds()
    out["age_seconds"] = age
    if check_age and not -120 <= age <= s["max_age"]:
        out["reason"] = "stale_or_future"
        return out
    text, images, truncated = extract_body(msg)
    out.update(text=text, images=images, truncated=truncated)
    if truncated:
        out["reason"] = "truncated_email"
        return out
    if not text and not images:
        out["reason"] = "empty"
        return out
    out["ok"], out["reason"] = True, "ok"
    return out


# ── journal ───────────────────────────────────────────────────────────────

class RelayJournal:
    def __init__(self, store):
        from lavish_core.db.hybrid_store import _positions_lock
        self.store, self.lock = store, _positions_lock
        with self.lock:
            store.execute("CREATE TABLE IF NOT EXISTS email_receipts(message_id VARCHAR PRIMARY KEY, digest VARCHAR, "
                          "status VARCHAR NOT NULL, reason VARCHAR, seen_at VARCHAR)")
            store.execute("CREATE TABLE IF NOT EXISTS email_relay_state(name VARCHAR PRIMARY KEY, value VARCHAR NOT NULL)")
            if store.fetchall("SELECT 1 FROM email_receipts WHERE status='processing'"):
                store.set_kill_switch(True, "Email alert dispatch interrupted; review broker outcome")
                store.execute("UPDATE email_receipts SET status='review_required', reason='interrupted_dispatch' "
                              "WHERE status='processing'")

    def state(self, name):
        rows = self.store.fetchall("SELECT value FROM email_relay_state WHERE name=?", (name,))
        return rows[0][0] if rows else None

    def set_state(self, name, value):
        with self.lock:
            self.store.execute("INSERT INTO email_relay_state VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                               (name, str(value)))

    def claim(self, message_id, digest, status, reason=None) -> bool:
        with self.lock:
            if self.store.fetchall("SELECT 1 FROM email_receipts WHERE message_id=?", (message_id,)):
                return False
            self.store.execute("INSERT INTO email_receipts VALUES (?,?,?,?,?)",
                               (message_id, digest, status, reason, datetime.now(timezone.utc).isoformat()))
            return True

    def complete(self, message_id, *, failed=False, status="dispatched", reason=None):
        with self.lock:
            if failed:
                self.store.set_kill_switch(True, "Email alert dispatch failed; review broker outcome before retry")
            self.store.execute("UPDATE email_receipts SET status=?, reason=? WHERE message_id=?",
                               ("review_required" if failed else status, "dispatch_error" if failed else reason, message_id))


# ── IMAP ──────────────────────────────────────────────────────────────────

class ImapMailbox:
    """Read-only view of one folder. Never sets flags, moves or deletes."""

    def __init__(self, s):
        self.s, self.conn, self.uidvalidity = s, None, None

    def connect(self):
        self.close()
        conn = imaplib.IMAP4_SSL(self.s["host"], 993, ssl_context=ssl.create_default_context(), timeout=30)
        try:
            conn.login(self.s["user"], self.s["password"])
        except imaplib.IMAP4.error:
            raise RuntimeError("IMAP login refused; check EMAIL_RELAY_USER / EMAIL_RELAY_APP_PASSWORD") from None
        status, _ = conn.select(_quote(self.s["folder"]), readonly=True)
        if status != "OK":
            raise RuntimeError(f"IMAP folder {self.s['folder']!r} not found; create the label/filter first")
        value = (conn.response("UIDVALIDITY")[1] or [None])[0]
        self.uidvalidity = value.decode() if isinstance(value, bytes) else str(value)
        self.conn = conn

    def close(self):
        if self.conn is not None:
            try:
                self.conn.logout()
            except Exception:
                pass
        self.conn = None

    def uids(self) -> List[int]:
        self.conn.noop()  # refresh the read-only view
        status, data = self.conn.uid("search", None, "ALL")
        if status != "OK":
            raise RuntimeError("IMAP search failed")
        return sorted(int(x) for x in (data[0] or b"").split())

    def fetch(self, uid: int) -> bytes:
        status, data = self.conn.uid("fetch", str(uid), "(RFC822.SIZE)")
        if status != "OK" or not data or data[0] is None:
            raise RuntimeError("IMAP size fetch failed")
        m = re.search(rb"RFC822\.SIZE (\d+)", data[0] if isinstance(data[0], bytes) else data[0][0])
        if not m or int(m.group(1)) > MAX_MESSAGE_BYTES:
            return b"X" * (MAX_MESSAGE_BYTES + 1)
        status, data = self.conn.uid("fetch", str(uid), "(BODY.PEEK[])")
        if status != "OK":
            raise RuntimeError("IMAP fetch failed")
        for item in data:
            if isinstance(item, tuple):
                return item[1]
        raise RuntimeError("IMAP fetch returned no body")


    def supports_push(self) -> bool:
        return self.conn is not None and "IDLE" in self.conn.capabilities

    def wait_for_mail(self, seconds: float) -> bool:
        """Hold the line open (IMAP IDLE) and return True as soon as mail arrives."""
        conn = self.conn
        tag = conn._new_tag()
        conn.send(tag + b" IDLE\r\n")
        new = False
        while True:
            line = conn.readline()
            if not line:
                raise imaplib.IMAP4.abort("connection closed")
            if line.startswith(b"+"):
                break
            if line.startswith(tag):
                raise RuntimeError("IMAP server refused IDLE")
            new = new or _announces_mail(line)
        deadline = time.monotonic() + seconds
        while not new:
            if not _buffered(conn):
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([conn.sock], [], [], left)[0]:
                    break
                if _buffered(conn) is None:
                    continue
            line = conn.readline()
            if not line or line.upper().startswith(b"* BYE"):
                raise imaplib.IMAP4.abort("connection closed")
            new = _announces_mail(line)
        conn.send(b"DONE\r\n")
        while True:
            line = conn.readline()
            if not line:
                raise imaplib.IMAP4.abort("connection closed")
            if line.startswith(tag):
                return new
            new = new or _announces_mail(line)


def _announces_mail(line: bytes) -> bool:
    return bool(re.match(rb"\* \d+ (?:EXISTS|RECENT)\b", line, re.I))


def _buffered(conn) -> Optional[bool]:
    """True: a line can be read. False: nothing buffered. None: only part of a TLS record."""
    old = conn.sock.gettimeout()
    conn.sock.settimeout(0)
    try:
        return bool(conn.file.peek(1))
    except ssl.SSLWantReadError:
        return None
    except BlockingIOError:
        return False
    finally:
        conn.sock.settimeout(old)


def _quote(folder: str) -> str:
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


# ── dispatch ──────────────────────────────────────────────────────────────

def _download_images(message_id: str, urls: List[str]):
    from lavish_core.patreon.patreon_trigger import _download_images_from_post
    content = "".join(f'<img src="{html.escape(u, quote=True)}">' for u in urls)
    safe = re.sub(r"[^A-Za-z0-9]", "", message_id)[:40] or "mail"
    return _download_images_from_post({"id": f"email{safe}", "attributes": {"content": content}})


def dispatch(parsed: Dict[str, Any], *, notify: Callable[[str], None], handle: Callable[..., Any],
             download: Callable = _download_images) -> str:
    """Run one authenticated, fresh email through the normal alert pipeline."""
    from lavish_core.vision.extract_signal import ticker_words
    text, images = parsed["text"], parsed["images"]
    excerpt = " ".join(text.split())[:200]
    symbols = ticker_words(text)
    if len(images) > 1:
        notify(f"⚠️ Email alert has {len(images)} trade images; not guessing which one. Review: {excerpt}")
        return "multiple_images"
    if len(symbols) > 1 and not images:
        log.info("Email alert names several tickers %s; passing to the router, which refuses ambiguous trades", sorted(symbols))
    image_path = None
    if images:
        saved = download(parsed["message_id"], images)
        if len(saved) != len(images):
            notify(f"⚠️ Email alert image could not be downloaded; not inferring the contract. Review: {excerpt}")
            return "image_unavailable"
        image_path = str(saved[0])
    patron_dollars = os.getenv("PATRON_DOLLARS")
    handle(text=f"{parsed.get('subject', '')}\n{text}".strip(), image_path=image_path,
           note=f"email:{parsed['message_id'][:80]}", source=SOURCE,
           amount_usd=float(patron_dollars) if patron_dollars else None,
           post_id=parsed["message_id"], published_at=parsed["published_at"])
    return "dispatched"


def poll_once(mailbox, journal: RelayJournal, s: Dict[str, Any], *, notify: Callable[[str], None],
              handle: Callable[..., Any], now: Optional[datetime] = None, download: Callable = _download_images) -> List[str]:
    """Process new mail. Returns one outcome string per new message."""
    outcomes: List[str] = []
    uids = mailbox.uids()
    cursor_validity, cursor = journal.state("uidvalidity"), journal.state("last_uid")
    if cursor is None or cursor_validity != mailbox.uidvalidity:
        # First run, or the folder was rebuilt: never trade the backlog.
        journal.set_state("uidvalidity", mailbox.uidvalidity)
        journal.set_state("last_uid", max(uids) if uids else 0)
        if cursor is not None:
            notify("ℹ️ Email alert folder was rebuilt (UIDVALIDITY changed); skipped its backlog.")
        log.info("Email relay seeded at UID %s (%d existing messages not traded)", max(uids) if uids else 0, len(uids))
        return ["seeded"]
    last = int(cursor)
    for uid in [u for u in uids if u > last]:
        raw = mailbox.fetch(uid)
        parsed = parse_message(raw, s, now=now)
        # Only an authenticated message's Message-ID is trusted as a key; a
        # forged email must not be able to pre-claim a genuine one's id.
        mid = parsed["message_id"] if parsed["ok"] else f"uid:{mailbox.uidvalidity}:{uid}"
        digest = hashlib.sha256(raw[:MAX_MESSAGE_BYTES]).hexdigest()
        if parsed["ok"]:
            log.info("Creator email read %.0f s after it was sent", parsed["age_seconds"])
        if not parsed["ok"]:
            status, reason = "ignored", parsed["reason"]
        elif s["execute"]:
            status, reason = "processing", None
        else:
            status, reason = "review", "execute_disabled"
        if not journal.claim(mid, digest, status, reason):
            outcomes.append("duplicate")
        elif not parsed["ok"]:
            if parsed["reason"] == "truncated_email":
                notify(f"⚠️ Creator email looks cut off ('read more'); not trading a partial post: {parsed.get('subject', '')}")
            log.info("Email UID %s ignored: %s", uid, parsed["reason"])
            outcomes.append(parsed["reason"])
        elif not s["execute"]:
            notify(f"📧 [review mode] Creator email received ({len(parsed['images'])} image(s)): "
                   f"{' '.join(parsed['text'].split())[:300]}")
            from lavish_core.reporting import alert_tracker
            if alert_tracker.active():
                try:
                    dispatch(parsed, notify=notify, handle=lambda **kw: handle(**kw, track_only=True), download=download)
                except Exception as exc:
                    log.warning("Could not track reviewed email (%s)", type(exc).__name__)
            outcomes.append("review")
        else:
            try:
                result = dispatch(parsed, notify=notify, handle=handle, download=download)
            except Exception as exc:
                journal.complete(mid, failed=True)
                log.error("Email alert dispatch failed (%s); entries halted for review", type(exc).__name__)
                outcomes.append("dispatch_error")
            else:
                journal.complete(mid, status="dispatched" if result == "dispatched" else "skipped", reason=result)
                outcomes.append(result)
        journal.set_state("last_uid", uid)
    return outcomes


def run_loop() -> None:
    """Blocking worker started by run_ingest.py."""
    from lavish_core.db.hybrid_store import HybridStore, DEFAULT_DB
    from lavish_core.trading.alert_handler import handle_alert_text
    from lavish_core.utils.alerts import post_discord
    from lavish_core.utils.worker_health import WORKER_HEALTH
    s = settings()
    mailbox = ImapMailbox(s)
    failures = 0
    store = HybridStore(duckdb_path=str(DEFAULT_DB))
    journal = RelayJournal(store)
    while True:
        pushed = False
        try:
            if mailbox.conn is None:
                mailbox.connect()
                log.info("Email relay connected (%s)", "instant push" if s["push"] and mailbox.supports_push()
                         else f"checking every {s['poll_seconds']:g}s")
            poll_once(mailbox, journal, s, notify=post_discord, handle=handle_alert_text)
            if s["push"] and mailbox.supports_push():
                WORKER_HEALTH.beat("email-relay")
                mailbox.wait_for_mail(PUSH_WAIT_SECONDS)
                pushed = True
            failures = 0
        except Exception as exc:
            failures += 1
            mailbox.close()
            log.warning("Email relay poll failed (%s, attempt %d)", type(exc).__name__, failures)
            if failures in (3, 30) or failures % 180 == 0:
                post_discord(f"🚨 Email alert relay failing ({type(exc).__name__}: {str(exc)[:120]}); "
                             "creator alerts may be missed until it recovers.")
        WORKER_HEALTH.beat("email-relay")
        if not pushed:
            time.sleep(s["poll_seconds"])


# ── CLI ───────────────────────────────────────────────────────────────────

def check(limit: int = 5) -> int:
    """Read the newest emails in the folder and show what the relay sees. Never trades."""
    s = settings()
    mailbox = ImapMailbox(s)
    mailbox.connect()
    try:
        uids = mailbox.uids()
        print(f"Folder {s['folder']!r}: {len(uids)} message(s). Showing the newest {min(limit, len(uids))}.\n")
        for uid in uids[-limit:]:
            p = parse_message(mailbox.fetch(uid), s, check_age=False)
            age = p.get("age_seconds")
            print(f"--- UID {uid} | {p.get('subject', '')!r}")
            print(f"    verdict: {'readable' if p['ok'] else 'NOT USED - ' + p['reason']}"
                  + (f" | age {age/3600:.1f} h" if age is not None else ""))
            if "text" in p:
                print(f"    images: {len(p['images'])} | truncated: {p['truncated']}")
                for line in p["text"].splitlines()[:25]:
                    print(f"    | {line}")
            print()
    finally:
        mailbox.close()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Patreon email relay")
    ap.add_argument("--check", type=int, nargs="?", const=5, metavar="N",
                    help="show how the newest N emails in the folder are read (no trading)")
    ap.add_argument("--env-file", help="load settings from this .env file first")
    args = ap.parse_args(argv)
    if args.env_file:
        from dotenv import load_dotenv
        load_dotenv(args.env_file)
    if args.check is not None:
        return check(args.check)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
