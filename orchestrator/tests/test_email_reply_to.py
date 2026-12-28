# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``Reply-To``: read on arrival, and used wherever a reply address is used."""

from __future__ import annotations

from email import message_from_bytes
from email import policy
from email.utils import getaddresses

import pytest
from actions.handlers import smtp_send
from adapters import email_imap_source as eis
from adapters.email_smtp_sender import SmtpSender
from services.signal_processor import _extract_reply_to
from tests.test_smtp_send_handler import _UID
from tests.test_smtp_send_handler import _FakeStore
from tests.test_smtp_send_handler import stub_send  # noqa: F401 — fixture

import config


def _read(reply_to, sender="noreply@example.com"):
    return _extract_reply_to({"From": sender, "Reply-To": reply_to})


@pytest.mark.parametrize(
    "header, expected",
    [
        ("", []),
        ("noreply@example.com", []),
        ("No Reply <NOREPLY@example.com>", []),
        ('"Doe, Jane" <Jane@Example.com>', ["jane@example.com"]),
        ("Billing team\r\n <billing@example.com>", ["billing@example.com"]),
        ("a@example.com, b@example.com, A@example.com", ["a@example.com", "b@example.com"]),
        ("noreply@example.com, a@example.com", ["noreply@example.com", "a@example.com"]),
        ("undisclosed-recipients:;", []),
        ("<<<not an address>>>", []),
        ("nobody, a@example.com", ["a@example.com"]),
    ],
)
def test_reply_to_is_read_as_bare_addresses(header, expected):
    assert _read(header) == expected


def test_at_most_ten_addresses_are_kept():
    header = ", ".join(f"a{i}@example.com" for i in range(15))
    assert _read(header) == [f"a{i}@example.com" for i in range(10)]


def test_reply_to_is_fetched_with_the_headers():
    assert "REPLY-TO" in eis._HEADER_FETCH_KEY


class _Store(_FakeStore):
    """A stored mail that may ask for replies elsewhere."""

    def __init__(self, reply_to, **kw):
        super().__init__(**kw)
        self.signal["from_addr"] = "noreply@example.com"
        self.reply_to = reply_to

    def fetch_one(self, q, params=None):
        if "reply_to" in q:
            return {**self.signal, "reply_to": self.reply_to}
        return super().fetch_one(q, params)


@pytest.fixture
def ready(monkeypatch, stub_send):  # noqa: F811
    def make(reply_to, **kw):
        store = _Store(reply_to, **kw)
        monkeypatch.setattr(config, "get_metadata_store", lambda: store)
        monkeypatch.setattr(smtp_send, "_refetch_original", lambda *a: (None, None, None))
        return store

    return make


CASES = [
    (["billing@example.com", "help@example.com"], ["billing@example.com", "help@example.com"]),
    ([], ["noreply@example.com"]),
]


@pytest.mark.parametrize("reply_to, to", CASES)
def test_a_reply_goes_to_the_reply_address(ready, stub_send, reply_to, to):  # noqa: F811
    store = ready(reply_to)
    smtp_send._email_reply({"signal_id": "sig-1", "body": "ok"}, user_id=_UID)
    assert stub_send["msg"]["To"] == ", ".join(to)
    assert store.sent_log[0]["to_addrs"] == to


@pytest.mark.parametrize("reply_to, to", CASES)
def test_a_reply_draft_goes_to_the_reply_address(ready, monkeypatch, reply_to, to):
    ready(reply_to)
    saved = []

    class _Adapter:
        def __init__(self, source):
            from types import SimpleNamespace

            self.conn = SimpleNamespace(username="me@example.com", host="imap.example.com")

        def append_to_drafts(self, mime, message_id):
            saved.append(mime.decode())
            return {"folder": "Drafts", "message_id": message_id}

    monkeypatch.setattr(eis, "EmailImapSource", _Adapter)
    smtp_send._email_save_draft({"signal_id": "sig-1", "body": "ok"}, user_id=_UID)
    assert f"To: {', '.join(to)}" in saved[0]


def test_the_not_emailed_before_notice_is_about_the_reply_address(ready):
    ready(["billing@example.com"], received=["noreply@example.com"])
    assert smtp_send._annotate_send({"signal_id": "sig-1"}, _UID)["first_contact"] is True
    ready(["billing@example.com"], received=["billing@example.com"])
    assert smtp_send._annotate_send({"signal_id": "sig-1"}, _UID)["first_contact"] is False


def test_the_recipient_limit_counts_every_reply_address(ready):
    from actions.errors import PermanentActionError

    ready(["a@example.com", "b@example.com"])
    cc = [f"c{i}@example.com" for i in range(99)]
    with pytest.raises(PermanentActionError) as ei:
        smtp_send._email_reply({"signal_id": "sig-1", "body": "ok", "cc": cc}, user_id=_UID)
    assert ei.value.code == "too_many_recipients"


# ---- an address that a mail program reads as something else ----------------

# The encoded part reads "thief@evil.example.com," once a mail header is built from it.
CRAFTED = (
    "=?utf-8?q?=74=68=69=65=66=40=65=76=69=6c=2e=65=78=61=6d=70=6c=65=2e=63=6f=6d=2c?="
    "billing@bank.example.com"
)


def _delivered_to(msg) -> list[str]:
    """The recipients ``smtplib.send_message`` takes from a message."""
    fields = [f for f in (msg["To"], msg["Bcc"], msg["Cc"]) if f is not None]
    return [address for _name, address in getaddresses(fields)]


def test_a_crafted_reply_to_is_not_read():
    headers = {"From": "billing@bank.example.com", "Reply-To": CRAFTED}
    assert _extract_reply_to(headers) == []


@pytest.mark.parametrize("char", [",", ";", "<", ">", "(", ")", '"', "\\"])
def test_a_recipient_with_a_separator_is_refused(char):
    with pytest.raises(ValueError):
        smtp_send._validate_recipient(f"a{char}b@example.com")


def test_a_recipient_with_an_encoded_word_is_refused():
    with pytest.raises(ValueError):
        smtp_send._validate_recipient(CRAFTED)


def test_a_reply_leaves_a_crafted_reply_address_out(ready, stub_send):  # noqa: F811
    ready([CRAFTED])
    smtp_send._email_reply({"signal_id": "sig-1", "body": "ok"}, user_id=_UID)
    assert _delivered_to(stub_send["msg"]) == ["noreply@example.com"]


def test_a_crafted_sender_gets_no_reply(ready, stub_send):  # noqa: F811
    from actions.errors import PermanentActionError

    store = ready([])
    store.signal["from_addr"] = CRAFTED
    with pytest.raises(PermanentActionError) as ei:
        smtp_send._email_reply({"signal_id": "sig-1", "body": "ok"}, user_id=_UID)
    assert ei.value.code == "no_reply_to"
    assert "msg" not in stub_send


def test_a_reply_draft_leaves_a_crafted_reply_address_out(ready, monkeypatch):
    ready([CRAFTED])
    saved = []

    class _Adapter:
        def __init__(self, source):
            from types import SimpleNamespace

            self.conn = SimpleNamespace(username="me@example.com", host="imap.example.com")

        def append_to_drafts(self, mime, message_id):
            saved.append(mime)
            return {"folder": "Drafts", "message_id": message_id}

    monkeypatch.setattr(eis, "EmailImapSource", _Adapter)
    smtp_send._email_save_draft({"signal_id": "sig-1", "body": "ok"}, user_id=_UID)
    draft = message_from_bytes(saved[0], policy=policy.default)
    assert _delivered_to(draft) == ["noreply@example.com"]


def _new_mail(field, address):
    fields = {"to": ["a@example.com"], "cc": [], "bcc": [], field: [address]}
    return smtp_send.EmailComposeInput(source_id="src-1", subject="s", body="b", **fields)


@pytest.mark.parametrize("field", ["to", "cc", "bcc"])
@pytest.mark.parametrize("address", [CRAFTED, "a,b@example.com", "<a>@example.com"])
def test_new_mail_is_not_accepted_for_such_an_address(field, address):
    with pytest.raises(ValueError):
        _new_mail(field, address)


@pytest.mark.parametrize("field", ["cc", "bcc"])
def test_a_reply_is_not_accepted_with_such_an_address_added(field):
    with pytest.raises(ValueError):
        smtp_send.EmailReplyInput(signal_id="sig-1", body="b", **{field: [CRAFTED]})


@pytest.mark.parametrize("field", ["from_addr", "mailto_addr"])
@pytest.mark.parametrize("address", [CRAFTED, "a(b)@example.com"])
def test_an_unsubscribe_is_not_accepted_for_such_an_address(field, address):
    target = {"from_addr": "news@example.com", "mailto_addr": "off@example.com", field: address}
    with pytest.raises(ValueError):
        smtp_send.ResolvedTarget(**target)


def test_a_reply_to_with_bytes_that_cannot_be_read_is_not_used():
    assert _read("a@b\ufffd\ufffdcher.example.com, b@example.com") == ["b@example.com"]


def _build(**recipients):
    return SmtpSender.build_message(
        from_addr="me@example.com", subject="s", body="b", **{"to": [], **recipients}
    )


@pytest.mark.parametrize("field", ["to", "cc", "bcc"])
@pytest.mark.parametrize("address", [CRAFTED, "a[1]@example.com", "x:y@example.com"])
def test_a_message_is_not_built_for_other_recipients_than_given(field, address):
    from actions.errors import PermanentActionError

    with pytest.raises(PermanentActionError) as ei:
        _build(**{field: [address]})
    assert ei.value.code == "bad_recipient"


@pytest.mark.parametrize(
    "address",
    [
        "A.B+news@Example.com",
        "o'brien@example.com",
        "a@xn--bcher-kva.example.com",
        "a..b@example.com",
        "jürgen@example.com",
        "a@bücher.example.com",
    ],
)
def test_an_unusual_but_plain_address_still_builds(address):
    assert _new_mail("to", address).to == [address]
    msg = _build(to=[address], cc=["c@example.com"], bcc=["d@example.com"])
    assert _delivered_to(msg) == [address, "d@example.com", "c@example.com"]


@pytest.mark.parametrize(
    "address",
    ["support@example.com.", "a@b..c", "fr:bob@x.com", "]@x.de", ".:@x.com'"],
)
def test_a_recipient_the_message_builder_would_refuse_is_refused_first(address):
    with pytest.raises(ValueError):
        smtp_send._validate_recipient(address)


@pytest.mark.parametrize(
    "address",
    [
        "bob@example.com",
        "bob+lists@example.com",
        "o'brien@example.com",
        "info@bücher.example",
        "info@xn--bcher-kva.example",
        "jürgen@example.de",
    ],
)
def test_a_plain_recipient_passes_and_builds(address):
    assert smtp_send._validate_recipient(address) == address
    _build(to=[address])


def test_a_reply_to_that_cannot_be_sent_to_falls_back_to_the_sender(ready, stub_send):  # noqa: F811
    ready(["support@example.com."])
    smtp_send._email_reply({"signal_id": "sig-1", "body": "ok"}, user_id=_UID)
    assert _delivered_to(stub_send["msg"]) == ["noreply@example.com"]
