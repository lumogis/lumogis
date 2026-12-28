# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Moving mail: a folded Message-ID and changing the labels of a mail wherever it is."""

from __future__ import annotations

import pytest
from adapters.email_imap_source import EmailImapSource
from tests.test_email_imap_organize import _Client
from tests.test_email_imap_organize import adapter  # noqa: F401 — fixture

from services import signal_processor

_FOLDED = "\r\n <a@example>"


class _Folded(_Client):
    def fetch(self, uids, keys):
        header = f"Message-ID:{_FOLDED}\r\n\r\n".encode()
        return {uids[0]: {b"BODY[HEADER.FIELDS (MESSAGE-ID)]": header}}

    def search(self, criteria):
        return [1] if criteria[2] == "<a@example>" else []


def test_a_message_id_folded_over_two_lines_is_read_and_found(adapter):  # noqa: F811
    client = _Folded()
    assert adapter._fetch_message_id(client, 1) == "<a@example>"
    assert adapter._resolve_unique_uid(client, _FOLDED) == 1
    assert EmailImapSource._search_message_ids(client, _FOLDED) == [1]
    assert signal_processor._extract_message_id({"Message-ID": _FOLDED}) == "<a@example>"


class _Here(_Client):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.selected = None

    def select_folder(self, name, readonly=False):
        self.selected = name
        return super().select_folder(name, readonly)


@pytest.mark.parametrize("folder", ["INBOX", "Admin/School"])
def test_labels_change_where_the_mail_is_and_never_the_folders_own(adapter, folder):  # noqa: F811
    client = _Here(labels=["Family"])
    put = adapter.set_labels(
        client,
        folder=folder,
        message_id="<a>",
        remove=["Old", "Admin/School"],
        add=[("school", "Admin/School"), ("x", "Family")],
    )
    assert client.selected == folder
    assert put["targets"] == ["Admin/School", "Family"]
    # "Family" was the user's own; in its folder Gmail does not show the folder's label.
    assert put["added"] == client.added == (["Admin/School"] if folder == "INBOX" else [])
    assert client.removed == ["Old"]


def test_the_folders_own_label_is_never_taken_off(adapter):  # noqa: F811
    client = _Here()
    adapter.set_labels(
        client, folder="Offers", message_id="<a>", remove=["offers", "Other"], add=[]
    )
    assert client.removed == ["Other"]


def test_keywords_change_in_a_folder_too(adapter):  # noqa: F811
    client = _Here(gmail=False)
    put = adapter.set_labels(
        client, folder="Updates", message_id="<a>", remove=["Lumogis_school"], add=[("updates", "")]
    )
    assert (put["label_kind"], put["added"]) == ("keyword", ["Lumogis_updates"])
    assert (client.added, client.removed) == (["Lumogis_updates"], ["Lumogis_school"])
