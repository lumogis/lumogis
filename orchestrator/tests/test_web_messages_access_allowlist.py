# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Every reader and writer of ``web_messages`` is a known one (LUM-1014).

``web_messages`` holds **every version** of a chat (migration 094): ``seq`` is insert order
and the order a member reads is the path from the chat's shown leaf. A new query that
reads the table "by seq" would mix versions, so a statement against it outside the files
below fails here until its author has read the shown path (``services.conversations.
shown_path``) or added the file to the allowlist with a reason.

Deliberately branch-blind readers (they want every row, whatever version it belongs to):

* ``queue_chat_summary`` / ``sweep_quiet_chats`` (``services/conversations.py``): a live
  ``streaming`` answer on any version means "not yet".
* ``answer_rating_counts`` (``services/conversations.py``): admin counts every rated version.
* ``services/memory_purge.py``: deleting a chat deletes every version, and looks at
  every version to find the copies of the chat (branch from here).
* ``services/user_export.py``: the account export carries every version.
* ``history_label`` (``services/routing.py``, LUM-878): any version that held a piece Auto
  keeps on this computer keeps the chat's later history local.
* ``services/online_activity.py`` (LUM-1038): "What went online" lists every saved answer
  that went online, whatever version it belongs to (a regenerated or edited version asked
  the model again, so each one is a question that went online).
* ``services/chat_search.py`` (LUM-1049): chat search reads every version on purpose (a word
  in an older version is found and offered, never switched); the shown path is chosen first
  via ``shown_path``.
"""

from __future__ import annotations

import re
from pathlib import Path

_ORCH = Path(__file__).resolve().parent.parent

_STATEMENT = re.compile(
    r"\b(?:FROM|INTO|UPDATE|JOIN|DELETE\s+FROM)\s+web_messages\b", re.IGNORECASE
)

# file (relative to orchestrator/) -> why it may touch the table
ALLOWLIST: dict[str, str] = {
    "services/conversations.py": "owns the tree: shown path, begin_turn, fork, summary reads",
    "services/chat_attachments.py": "joins a message's seq/ids for the earlier-files path filter",
    "services/memory_purge.py": (
        "deletes every version of a purged chat; finds the copies of a deleted chat"
    ),
    "services/user_export.py": "exports and imports every version of a member's chats",
    "services/routing.py": "history_label reads every version's route flags (fails closed)",
    "services/online_activity.py": "counts every version's online answers (What went online)",
    "services/chat_search.py": (
        "chat search reads every version on purpose (a word in an older version is found and "
        "offered, never switched); the shown path is chosen first via shown_path"
    ),
    "services/market_searches.py": (
        "takes a search's chat id from the answer row the search belongs to; reads no text"
    ),
}


def _non_test_sources():
    for path in sorted(_ORCH.rglob("*.py")):
        rel = path.relative_to(_ORCH).as_posix()
        if (
            rel.startswith(("tests/", ".venv/", "venv/"))
            or "/tests/" in rel
            or "site-packages" in rel
        ):
            continue
        yield rel, path


def test_no_reader_outside_the_allowlist():
    offenders = []
    for rel, path in _non_test_sources():
        if rel in ALLOWLIST:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if _STATEMENT.search(text):
            offenders.append(rel)
    assert not offenders, (
        "web_messages holds every branch; read the shown path "
        "(services.conversations.shown_path) or add this file to the allowlist with a reason: "
        + ", ".join(offenders)
    )


def test_allowlisted_files_exist_and_still_touch_the_table():
    for rel in ALLOWLIST:
        path = _ORCH / rel
        assert path.is_file(), f"{rel} is allowlisted but gone"
        assert _STATEMENT.search(path.read_text(encoding="utf-8")), (
            f"{rel} no longer touches web_messages: drop it from the allowlist"
        )
