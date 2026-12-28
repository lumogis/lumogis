# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Integration-style tests for inbox watcher handler (LUM-330).

Lives in ``orchestrator/tests/``, not ``tests/integration/`` (LUM-753): the
watcher is driven with stubs and touches **no real backend**. Do not move it
back — ``make check-integration-hermeticity`` fails on anything in that
directory that passes without one.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

import config
from services import ingest as ingest_mod


@pytest.fixture
def inbox_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    workspace = tmp_path / "ws"
    inbox = workspace / "inbox"
    inbox.mkdir(parents=True)
    monkeypatch.setenv("WORKSPACE_PATH", str(workspace))
    monkeypatch.setenv("LUMOGIS_INBOX_PATH", str(inbox))
    monkeypatch.setenv("INBOX_OWNER_USER_ID", "u1")
    return inbox


def test_handler_stable_txt_drop_calls_enqueue(inbox_env: Path, monkeypatch) -> None:
    captured: list[tuple[str, str]] = []

    def _capture(path, *, user_id, source):
        captured.append((str(path), source))

    monkeypatch.setattr(ingest_mod, "enqueue_inbox_file", _capture)
    monkeypatch.setattr(ingest_mod, "wait_for_stable_file", lambda *_a, **_k: True)
    f = inbox_env / "note.txt"
    f.write_text("hello inbox", encoding="utf-8")
    handler = ingest_mod._InboxHandler(owner_user_id="u1")
    event = MagicMock(is_directory=False, src_path=str(f))
    handler.on_created(event)
    assert captured and captured[0][1] == "watcher"


def test_poll_job_reads_a_new_file(inbox_env: Path, monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    def _capture(path, *, user_id, containment_root, source, known_id=None):
        calls.append((str(path), source))

    monkeypatch.setattr(ingest_mod, "_ingest_file_safe", _capture)
    monkeypatch.setattr(config, "get_extractors", lambda: {".txt": lambda _p: ""})
    f = inbox_env / "pollme.txt"
    f.write_text("poll", encoding="utf-8")
    ingest_mod._run_inbox_poll()
    assert calls == [(str(f), "poll")]
