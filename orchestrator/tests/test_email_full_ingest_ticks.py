# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A mailbox on full messages must run the organize and clean-up ticks too.

Clean-up jobs, both undos and "apply to existing mail" are only recorded by
their routes; the poll does the work.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from signals import feed_monitor as fm


def _source(method: str) -> SimpleNamespace:
    return SimpleNamespace(
        id="src-1", name="mail", user_id="u1", url="imap://h/1/1", extraction_method=method
    )


class _QuietAdapter:
    result_cursor = "100:5"

    def __init__(self, source, *, client_factory=None):
        pass

    def poll(self, *, since=None):
        return []

    def fetch_bodies(self, uids):
        return {}


@pytest.fixture
def ran(monkeypatch):
    calls: list[str] = []
    monkeypatch.setenv("EMAIL_FULL_INGEST_ENABLED", "true")
    monkeypatch.setattr("adapters.email_imap_source.EmailImapSource", _QuietAdapter)
    monkeypatch.setattr(fm, "_fetch_poll_cursor", lambda sid: "100:5")
    monkeypatch.setattr(fm, "_persist_poll_cursor", lambda sid, cur: None)
    monkeypatch.setattr(fm, "_fetch_import_row", lambda sid: {})
    monkeypatch.setattr(fm, "_record_connect_outcome", lambda sid, exc: None)
    monkeypatch.setattr(fm, "_run_organize_tick", lambda s: calls.append("organize"))
    monkeypatch.setattr(fm, "_run_cleanup_tick", lambda s, **kw: calls.append("cleanup"))
    monkeypatch.setattr(fm, "_update_poll_timestamp", lambda s: calls.append("timestamp"))
    return calls


@pytest.mark.parametrize("method", ["imap_metadata", "imap_full_ingest"])
def test_every_mailbox_mode_runs_organize_then_cleanup(ran, method):
    fm._poll_email_dispatch(_source(method))
    assert ran == ["organize", "cleanup", "timestamp"]


def test_unreachable_full_messages_mailbox_skips_the_ticks(ran, monkeypatch):
    # The ticks need the same mailbox, so they would only fail to connect again.
    def unreachable(self, *, since=None):
        raise OSError("mailbox unreachable")

    monkeypatch.setattr(_QuietAdapter, "poll", unreachable)
    fm._poll_email_dispatch(_source("imap_full_ingest"))
    assert ran == ["timestamp"]
