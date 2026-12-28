# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A mail server that gives no answer is not a failed send (LUM-1177).

The server is a real one on 127.0.0.1, without TLS: ``starttls`` is stood in for,
``smtplib`` and the socket are not.
"""

from __future__ import annotations

import datetime as dt
import logging
import smtplib
import socket
import threading

import pytest
from actions.executor import execute
from actions.handlers import smtp_send
from adapters import email_smtp_sender
from tests.test_smtp_send_handler import _SID
from tests.test_smtp_send_handler import _UID
from tests.test_smtp_send_handler import _FakeConn
from tests.test_smtp_send_handler import _FakeStore

import config
from services import send_outcome


class _Server:
    """Answers one connection at a time; ``mode`` says where it misbehaves."""

    def __init__(self):
        self.mode = "accept"
        self.mails = 0
        self.release = threading.Event()
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn, conn.makefile("rb") as lines:
                try:
                    self._talk(conn, lines)
                except OSError:
                    pass

    def _talk(self, conn, lines):
        def say(text):
            conn.sendall(text.encode() + b"\r\n")

        say("220 test")
        while line := lines.readline():
            verb = line.split()[0].upper()
            if verb == b"EHLO":
                say("250-test\r\n250 AUTH PLAIN")
            elif verb == b"AUTH":
                if self.mode == "drop_at_login":
                    return
                say("535 no" if self.mode == "login_fails" else "235 ok")
            elif verb == b"RCPT":
                refuse = self.mode == "refuse_all" or (
                    self.mode == "refuse_one" and b"bad@" in line
                )
                say("550 no such user" if refuse else "250 ok")
            elif verb == b"DATA":
                say("354 go on")
                while lines.readline() not in (b".\r\n", b""):
                    pass
                self.mails += 1
                if self.mode == "drop":
                    return
                if self.mode == "stall":
                    self.release.wait(10)
                    return
                if self.mode == "reply_cut_short":
                    conn.sendall(b"25")
                    return
                if self.mode == "reply_without_code":
                    say("OK queued")
                    continue
                say("554 not this one" if self.mode == "data_refused" else "250 taken")
            elif verb == b"QUIT":
                if self.mode != "drop_at_quit":
                    say("221 bye")
                return
            else:
                say("250 ok")

    def close(self):
        self.release.set()
        self.sock.close()


@pytest.fixture
def server(monkeypatch):
    s = _Server()
    conn = _FakeConn()
    conn.host, conn.port = "127.0.0.1", s.port
    monkeypatch.setattr(smtplib.SMTP, "starttls", lambda self, context=None: (220, b""))
    monkeypatch.setattr(email_smtp_sender, "_SEND_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(smtp_send, "_resolve_smtp", lambda sid, uid: conn)
    monkeypatch.setattr(smtp_send, "_load_owned_source", lambda sid, uid: object())
    s.store = _FakeStore()
    monkeypatch.setattr(config, "get_metadata_store", lambda: s.store)
    smtp_send.register_all()
    yield s
    s.close()


def _payload(*to):
    return {"source_id": _SID, "to": list(to or ["ok@y.com"]), "subject": "s", "body": "b"}


def _run(payload):
    res = execute("email_compose", payload, user_id=_UID, approved=True, proposal_id=7)
    outcome = send_outcome.resolve_send_outcome(
        {
            "proposal_id": 7,
            "payload": payload,
            "error": res.error,
            "finished_at": dt.datetime.now(dt.timezone.utc),
        },
        user_id=_UID,
    )
    return res, outcome


@pytest.mark.parametrize("mode", ["drop", "stall", "reply_without_code", "reply_cut_short"])
def test_a_server_that_takes_the_mail_and_says_nothing_is_no_answer(server, mode):
    server.mode = mode
    res, outcome = _run(_payload())
    assert (res.success, res.code, server.mails) == (False, "no_answer", 1)
    assert res.error == send_outcome.NO_ANSWER_ERROR
    assert outcome.state == send_outcome.UNKNOWN


@pytest.mark.parametrize(
    "mode, code, mails",
    [
        ("login_fails", "smtp_auth", 0),
        ("drop_at_login", "smtp_connect", 0),
        ("refuse_all", "recipients_refused", 0),
        ("data_refused", "smtp_connect", 1),
    ],
)
def test_an_answer_with_a_code_or_a_failed_login_stays_as_it_was(server, mode, code, mails):
    server.mode = mode
    res, outcome = _run(_payload())
    assert (res.success, res.code, server.mails) == (False, code, mails)
    assert outcome.state == send_outcome.NOT_SENT


def test_a_refused_connection_is_still_a_failed_connection(server):
    with socket.socket() as closed:  # bound, not listening: the connection is refused
        closed.bind(("127.0.0.1", 0))
        smtp_send._resolve_smtp(_SID, _UID).port = closed.getsockname()[1]
        res, outcome = _run(_payload())
    assert (res.success, res.code, server.mails) == (False, "smtp_connect", 0)
    assert outcome.state == send_outcome.NOT_SENT


@pytest.mark.parametrize("mode", ["accept", "drop_at_quit"])
def test_a_taken_mail_is_a_success_whatever_quit_does(server, mode):
    server.mode = mode
    res, _ = _run(_payload())
    assert (res.success, res.code, server.mails) == (True, None, 1)


@pytest.mark.parametrize(
    "mode, code", [("refuse_one", "partly_refused"), ("refuse_all", "recipients_refused")]
)
def test_a_refused_address_is_not_written_to_the_log(server, caplog, mode, code):
    caplog.set_level(logging.DEBUG)
    server.mode = mode
    to = ["ok@y.com", "bad@y.com"]
    res, _ = _run(_payload(*to))
    assert res.code == code
    assert "bad@y.com" in res.error  # the person is told; the server's log is not
    lines = [f"{r.name}: {r.getMessage()} {r.exc_text or ''}" for r in caplog.records]
    assert [line for line in lines if "bad@y.com" in line or "ok@y.com" in line] == []
    assert any(code in line for line in lines)
