# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Subjects and sender names with umlauts or emoji are read as words (LUM-1206)."""

from __future__ import annotations

import base64
import email
import time
import unicodedata
from email import policy
from types import SimpleNamespace

import psycopg2
import pytest
from actions.handlers import smtp_send
from adapters import email_imap_source as eis
from adapters.email_smtp_sender import SmtpSender
from fastapi.testclient import TestClient
from services.email_taxonomy import match_rule
from services.text_safety import header_text

import config
from services import email_sorter
from services import mail_text_repair
from services import signal_processor as sp


def _b(text: str, charset: str = "utf-8", raw: bytes | None = None) -> str:
    """``text`` as a base64 encoded word."""
    data = raw if raw is not None else text.encode(charset)
    return f"=?{charset}?b?{base64.b64encode(data).decode()}?="


SUBJECT = "Grüße vom Ruderclub 🚣"
SENDER = "Jürgen Müller"
_SPLIT = "Grüße".encode()  # cut inside the "ü"


@pytest.mark.parametrize(
    "raw, expected",
    [
        (_b(SUBJECT), SUBJECT),
        ("=?utf-8?Q?Gr=C3=BC=C3=9Fe?=", "Grüße"),
        (_b("Grüße", "iso-8859-1"), "Grüße"),
        (_b("5 € „so“", "windows-1252"), "5 € „so“"),
        (f"{_b('', raw=_SPLIT[:3])} {_b('', raw=_SPLIT[3:])}", "Grüße"),
        ("=?utf-8?Q?two?=\r\n =?utf-8?Q?_words?=", "two words"),
        ("=?utf-8?Q?a_very\r\n long_word?=", "a very long word"),
        (f"Re: {_b('Grüße')} an alle", "Re: Grüße an alle"),
        (f"Büro: {_b('Grüße')} – Öl", "Büro: Grüße – Öl"),
        (_b("🚣"), "🚣"),
        ("=?utf-8?Q?a=0D=0Ab?=", "a b"),
        ("=?utf-8?Q?a=07b=1B?=c", "a b c"),
        ("=?utf-8?Q?a=00b?= c\x00", "ab c"),
        ("=?utf-7?Q?x+2AA-?=", "x\ufffd"),  # a lone surrogate
        (unicodedata.normalize("NFD", "Grüße"), "Grüße"),
        (_b(unicodedata.normalize("NFD", "Grüße")), "Grüße"),
        ("=?utf-8*en?Q?hi?=", "hi"),
        ("=?no-such-charset?Q?hi?=", "hi"),
        ("=?no-such-charset?Q?=FF?=", "=?no-such-charset?Q?=FF?="),
        ("=?utf-8?b?a?=", "=?utf-8?b?a?="),  # broken base64
        ("=?utf-8?B?!!!!?=", "=?utf-8?B?!!!!?="),  # junk that decodes to nothing
        ("=?utf-8?Q??=", ""),
        ("abc\u202egpj.exe\u2066", "abcgpj.exe"),
        ("School trip on Friday", "School trip on Friday"),
        ("2 + 2 = 4 ?=", "2 + 2 = 4 ?="),
    ],
)
def test_header_text(raw, expected):
    assert header_text(raw) == expected


@pytest.mark.parametrize("encoding", ["utf-8", "latin-1"])
def test_header_text_reads_raw_bytes(encoding):
    header = email.message_from_bytes("Subject: Grüße\r\n\r\n".encode(encoding))["Subject"]
    assert header_text(header) == "Grüße"


@pytest.mark.parametrize("piece", ["=?a?q?", "=?a?q??= ", "=?a?q?x"])
def test_header_text_ends_quickly_on_a_hostile_header(piece):
    start = time.monotonic()
    header_text(piece * (200_000 // len(piece)))
    assert time.monotonic() - start < 1


@pytest.mark.parametrize("piece", ["=?a?q??= ", "=?utf-8?b?a?="])
def test_header_text_ends_on_a_megabyte_of_encoded_words(piece):
    start = time.monotonic()
    header_text(piece * (1_048_576 // len(piece)))
    assert time.monotonic() - start < 20


def test_a_very_long_run_of_encoded_words_stays_as_written():
    run = "=?utf-8?q?a?=" * 1000
    assert header_text(run) == run
    assert header_text("=?utf-8?q?a?=" * 700) == "a" * 700


def _nested(text: str, times: int) -> str:
    for _ in range(times):
        text = _b(text)
    return text


@pytest.mark.parametrize(
    "times, expected", [(2, "Grüße"), (3, "Grüße"), (4, _b("Grüße"))], ids=["2", "3", "4"]
)
def test_header_text_reads_a_word_inside_a_word(times, expected):
    assert header_text(_nested("Grüße", times)) == expected


def _adapter() -> eis.EmailImapSource:
    adapter = eis.EmailImapSource.__new__(eis.EmailImapSource)
    adapter.source = SimpleNamespace(id="src-1", user_id="u1")
    return adapter


def _headers(raw: bytes) -> dict[str, str]:
    return _adapter()._parse_headers({eis._HEADER_RESP_KEY: raw})


@pytest.mark.parametrize(
    "line, subject",
    [
        (f"Subject: {_b(SUBJECT)}".encode(), SUBJECT),
        ("Subject: Grüße".encode(), "Grüße"),
        ("Subject: Grüße".encode("latin-1"), "Grüße"),
    ],
)
def test_the_subject_is_read_as_words(line, subject):
    assert _headers(line + b"\r\n\r\n")["Subject"] == subject


def test_address_headers_stay_as_sent():
    name = _b(SENDER)
    fields = {
        "From": f"{name} <j@example.com>",
        "Reply-To": f"{name} <r@example.com>",
        "List-Unsubscribe": f"{name} <https://example.com/u>",
    }
    raw = "".join(f"{k}: {v}\r\n" for k, v in fields.items()).encode() + b"\r\n"
    assert _headers(raw) == fields


@pytest.mark.parametrize("encoding", ["utf-8", "latin-1"])
def test_a_raw_name_in_from_is_read(encoding):
    headers = _headers(f"From: {SENDER} <j@example.com>\r\n\r\n".encode(encoding))
    assert headers["From"] == f"{SENDER} <j@example.com>"
    assert sp._extract_sender_name(headers) == SENDER
    assert sp._extract_sender(headers) == "j@example.com"


@pytest.mark.parametrize(
    "raw",
    ["From: Jürgen <jürgen@example.com>".encode(), b"From: \x85evil@x.org,"],
    ids=["non-ascii address", "seen by parseaddr only"],
)
def test_a_raw_byte_in_the_address_leaves_from_as_before(raw):
    raw += b"\r\n\r\n"
    before = str(email.message_from_bytes(raw)["From"])
    assert _headers(raw)["From"] == before
    assert sp._extract_sender(_headers(raw)) == sp._extract_sender({"From": before})


@pytest.mark.parametrize("name", ["Müller, Jürgen", "evil@example.com", "x <evil@example.com>"])
def test_an_encoded_name_does_not_change_the_sender(name):
    headers = {"From": f"{_b(name)} <j@example.com>"}
    assert sp._extract_sender_name(headers) == name
    assert sp._extract_sender(headers) == "j@example.com"


# ---- a mail through the pipeline ------------------------------------------


@pytest.fixture
def processed(monkeypatch):
    """One mail from its header bytes through ``process_signal``; no model, no database."""
    from services import email_classifier
    from services import email_sender_rules
    from services import email_unsubscribe

    seen: dict = {}
    monkeypatch.setattr(email_classifier, "require_local_model", lambda uid, *, task: "llama")
    monkeypatch.setattr(email_unsubscribe, "record_from_headers", lambda **k: None)
    monkeypatch.setattr(email_sender_rules, "should_suppress", lambda *a: False)
    monkeypatch.setattr(email_sorter, "known_person", lambda *a: False)
    monkeypatch.setattr(email_sorter, "_ask_model", lambda *a: None)
    monkeypatch.setattr(sp, "_call_llm", lambda title, *a, **k: seen.update(prompt=title) or {})
    monkeypatch.setattr(sp, "_load_profile", lambda user_id: None)
    monkeypatch.setattr(sp, "_persist", lambda signal: None)
    real_sort = email_sorter.sort_mail
    monkeypatch.setattr(email_sorter, "sort_mail", lambda **k: seen.update(k) or real_sort(**k))

    raw = f"From: {_b(SENDER)} <j@example.com>\r\nSubject: {_b(SUBJECT)}\r\n\r\n".encode()
    signal = _adapter()._build_signal(1, 100, _headers(raw))
    seen["signal"] = sp.process_signal(signal, user_id="u1")
    return seen


def test_a_stored_mail_is_readable(processed):
    signal = processed["signal"]
    assert processed["prompt"] == SUBJECT
    assert signal.title == signal.content_summary == SUBJECT
    assert signal.from_display == SENDER
    assert signal.from_addr == "j@example.com"


@pytest.mark.parametrize(
    "word, caught",
    [
        ("Grüße", True),
        (_b(SUBJECT), True),
        (_b("Regatta"), False),
        ("Regatta", False),
        ("=?utf-8?q??=", False),  # nothing left: must not match every mail
        ("=?utf-8?q?_?=", False),
        ("vom ", True),
        (" Grüße", False),
    ],
)
def test_a_rule_on_the_subject(processed, word, caught):
    title = processed["signal"].title
    assert match_rule({"subject_contains": [word]}, title=title, headers={}, sender="") is caught


@pytest.mark.parametrize(
    "word",
    [
        _b("Ruder  Club"),
        _b("Ruder Club "),
        "=?utf-8?Q?Ruder=0D=0AClub?=",
        _b("Ruder \u202aClub"),
        _b(_b("Ruder Club")),
    ],
    ids=["double space", "trailing space", "line break", "direction mark", "twice encoded"],
)
def test_a_copied_encoded_subject_matches_its_own_mail(word):
    title = header_text(word)
    assert match_rule({"subject_contains": [word]}, title=title, headers={}, sender="")


# ---- reply and forward ------------------------------------------------------


@pytest.mark.parametrize(
    "subject, reply, forward",
    [
        ("Grüße", "Re: Grüße", "Fwd: Grüße"),
        ("Re: Grüße", "Re: Grüße", "Fwd: Re: Grüße"),
    ],
)
def test_reply_and_forward_of_an_encoded_subject(subject, reply, forward):
    raw = f"Subject: {_b(subject)}\r\n\r\n".encode()
    original = _adapter()._parse_header_fields(
        {eis._THREAD_RESP_KEY: raw}, eis._THREAD_HEADER_FIELDS, resp_key=eis._THREAD_RESP_KEY
    )["Subject"]
    for built, expected in (
        (smtp_send._re_subject(original), reply),
        (smtp_send._fwd_subject(original), forward),
    ):
        assert built == expected
        msg = SmtpSender.build_message(
            from_addr="me@example.com", to=["j@example.com"], subject=built, body="ok"
        )
        assert email.message_from_bytes(msg.as_bytes(), policy=policy.default)["Subject"] == built


# ---- the repair job ---------------------------------------------------------


class _DownStore:
    """As the Postgres adapter when the database is away: every call raises."""

    def fetch_all(self, *a, **k):
        raise psycopg2.OperationalError("connection refused")


def test_a_failing_repair_ends_without_raising(monkeypatch):
    monkeypatch.setattr(config, "get_metadata_store", _DownStore)
    assert mail_text_repair.repair_stored_mail_text()["mails"] == 0


def test_the_repair_is_scheduled_once(monkeypatch):
    import main

    jobs: list[tuple] = []
    scheduler = config.get_scheduler()
    monkeypatch.setattr(scheduler, "add_job", lambda func, *a, **k: jobs.append((func, k)))
    with TestClient(main.app):
        pass

    mine = [(func, k) for func, k in jobs if k.get("id") == "mail_text_repair"]
    assert len(mine) == 1
    func, kwargs = mine[0]
    assert func is mail_text_repair.repair_stored_mail_text
    assert kwargs["trigger"] == "date" and kwargs["misfire_grace_time"] is None
