# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What the IMAP adapter writes for a label or a folder, and what its undo takes back."""

from __future__ import annotations

import pytest
from models.signals import SourceConfig


class _Client:
    def __init__(self, *, gmail=True, labels=(), flags=()):
        self.gmail, self.labels, self.flags = gmail, list(labels), list(flags)
        self.added, self.removed, self.prefix = [], [], ""

    def select_folder(self, name, readonly=False):
        return {b"UIDVALIDITY": 100, b"PERMANENTFLAGS": (b"\\*",)}

    def capabilities(self):
        caps = [b"MOVE"]
        if self.gmail:
            caps.append(b"X-GM-EXT-1")
        if self.prefix:
            caps.append(b"NAMESPACE")
        return tuple(caps)

    def namespace(self):
        return (((self.prefix, "."),), None, None)

    def list_folders(self):
        return [((), b"." if self.prefix else b"/", "INBOX")]

    def fetch(self, uids, keys):
        return {uids[0]: {b"BODY[HEADER.FIELDS (MESSAGE-ID)]": b"Message-ID: <m>\r\n"}}

    def search(self, criteria):
        return [1]

    def get_gmail_labels(self, uids):
        return {uids[0]: tuple(self.labels)}

    def get_flags(self, uids):
        return {uids[0]: tuple(f.encode() for f in self.flags)}

    def add_gmail_labels(self, uids, labels):
        self.added += labels

    def add_flags(self, uids, flags):
        self.added += flags

    def remove_gmail_labels(self, uids, labels):
        self.removed += labels

    def remove_flags(self, uids, flags):
        self.removed += flags


@pytest.fixture
def adapter(monkeypatch):
    from adapters.email_imap_source import EmailImapSource

    from services import email_credentials

    monkeypatch.setattr(email_credentials, "load_connection", lambda uid, *, instance: object())
    source = SourceConfig(
        id="s",
        name="m",
        source_type="imap",
        url="imap://h/p",
        category="",
        active=True,
        poll_interval=60,
        extraction_method="imap_metadata",
        css_selector_override=None,
        last_polled_at=None,
        last_signal_at=None,
        user_id="u",
    )
    return EmailImapSource(source)


@pytest.mark.parametrize(
    "gmail, there, target, extra, added",
    [
        (True, ["admin/school"], "Admin/Bills", "Admin/School", ["Admin/Bills"]),
        # A keyword of Lumogis's is never the user's own: undo takes off all of them.
        (
            False,
            ["LUMOGIS_SCHOOL"],
            "Lumogis_bills",
            "Lumogis_school",
            ["Lumogis_bills", "Lumogis_school"],
        ),
    ],
)
def test_a_label_token_lists_only_what_the_mail_did_not_have(
    adapter, gmail, there, target, extra, added
):
    client = _Client(gmail=gmail, labels=there, flags=there)
    token = adapter.apply_organize(
        uidvalidity=100,
        uid=1,
        op="label",
        path="Admin/Bills" if gmail else "",
        slug="bills",
        extra=[("school", "Admin/School" if gmail else "")],
        client=client,
    )
    assert (token["target"], token["targets"], token["added"]) == (target, [target, extra], added)
    assert client.added == added


@pytest.mark.parametrize("added, removed", [(["B"], ["B"]), ([], []), (None, ["A"])])
def test_undo_takes_off_what_was_added_and_an_older_token_its_target(adapter, added, removed):
    client = _Client()
    adapter.reverse_writeback(
        op="label", mailbox="INBOX", message_id="<m>", target="A", added=added, client=client
    )
    assert client.removed == removed


def test_a_folder_name_uses_the_namespace_and_replaces_the_delimiter(adapter):
    client = _Client()
    client.prefix = "INBOX."
    assert adapter.folder_name(client, ["St. Mary / 100%"]) == "INBOX.St- Mary - 100-"
    assert adapter.folder_name(client, ["a*b"], "INBOX.Admin") == "INBOX.Admin.a-b"
