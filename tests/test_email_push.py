"""The email relay hears about new mail right away instead of on a timer."""
import imaplib
import socket
import threading
import time

import pytest

from lavish_core.feeds.email_relay import ImapMailbox


class _PairedIMAP(imaplib.IMAP4):
    """A real IMAP client on an in-memory socket pair: no network involved."""

    def __init__(self, sock):
        self._pair = sock
        super().__init__("test")

    def _create_socket(self, timeout):
        self._pair.settimeout(5)
        return self._pair


def _server(script):
    client, sock = socket.socketpair()

    def run():
        with sock, sock.makefile("rb") as lines:
            sock.sendall(b"* OK ready\r\n")
            while True:
                line = lines.readline()
                if not line:
                    return
                tag, command = line.split()[:2]
                if command == b"CAPABILITY":
                    sock.sendall(b"* CAPABILITY IMAP4rev1 IDLE\r\n" + tag + b" OK done\r\n")
                elif command == b"IDLE":
                    if script(sock, tag) == "closed":
                        return
                    assert lines.readline() == b"DONE\r\n"
                    sock.sendall(tag + b" OK done\r\n")
                else:
                    sock.sendall(tag + b" OK done\r\n")

    threading.Thread(target=run, daemon=True).start()
    box = ImapMailbox({})
    box.conn = _PairedIMAP(client)
    return box


def test_new_mail_ends_the_wait_right_away():
    def script(sock, tag):
        sock.sendall(b"+ idling\r\n")
        time.sleep(0.3)
        sock.sendall(b"* 8 EXISTS\r\n")

    box = _server(script)
    assert box.supports_push()
    started = time.monotonic()
    assert box.wait_for_mail(10) is True
    assert time.monotonic() - started < 2
    assert box.conn.noop()[0] == "OK"


def test_mail_announced_with_the_go_ahead_is_not_missed():
    box = _server(lambda sock, tag: sock.sendall(b"+ idling\r\n* OK still here\r\n* 8 EXISTS\r\n"))
    started = time.monotonic()
    assert box.wait_for_mail(10) is True
    assert time.monotonic() - started < 2


def test_quiet_mailbox_returns_after_the_wait_and_stays_usable():
    box = _server(lambda sock, tag: sock.sendall(b"+ idling\r\n* OK still here\r\n"))
    assert box.wait_for_mail(0.4) is False
    assert box.wait_for_mail(0.4) is False
    assert box.conn.noop()[0] == "OK"


def test_dropped_line_and_refusal_raise_so_the_relay_reconnects():
    def drop(sock, tag):
        sock.sendall(b"+ idling\r\n* BYE bye\r\n")
        return "closed"

    with pytest.raises(imaplib.IMAP4.abort):
        _server(drop).wait_for_mail(5)

    def refuse(sock, tag):
        sock.sendall(tag + b" BAD no\r\n")
        return "closed"

    with pytest.raises(RuntimeError):
        _server(refuse).wait_for_mail(5)
