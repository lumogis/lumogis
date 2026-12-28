# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Make the subjects and sender names of stored mail readable (LUM-1206).

They were stored in their encoded form (``=?utf-8?b?...?=``), which SQL can't decode. Runs
once after each start and picks only rows that still look encoded, so later runs find next
to nothing; it also covers a backup from an older version. Nothing is sorted, moved or
announced, and no subject, name or address is logged.
"""

from __future__ import annotations

import json
import logging

from services.text_safety import WORD_TEXT
from services.text_safety import header_text
from services.text_safety import storable

import config

_log = logging.getLogger(__name__)

_BLOCK = 200
_MAIL_URL = "imap://%"
_ENCODED = "%=?%?=%"
# A short ordinary word can stand in base64 by chance.
_MIN_CODE_NAME = 8

# Every member's mail, hidden mail too: it shows nothing to anyone.
_SELECT_SIGNALS = (
    "SELECT signal_id::text AS signal_id, user_id, url, title, from_display, "
    "content_summary, entities, topics, sender_hidden, published_from "
    "FROM signals WHERE url LIKE %s AND (title LIKE %s OR from_display LIKE %s) "
    "AND signal_id > %s::uuid ORDER BY signal_id LIMIT %s"
)


def repair_stored_mail_text() -> dict:
    """Repair what is stored; return the counts. Never raises."""
    counts = {"mails": 0, "library_names": 0, "subscriptions": 0, "failed": 0}
    try:
        ms = config.get_metadata_store()
        _repair_signals(ms, counts)
        _repair_subscriptions(ms, counts)
    except Exception as exc:  # noqa: BLE001 - the next start tries again
        _log.warning("mail_text_repair stopped: %s", type(exc).__name__)
    _log.info(
        "mail_text_repair mails=%d library_names=%d subscriptions=%d failed=%d",
        counts["mails"],
        counts["library_names"],
        counts["subscriptions"],
        counts["failed"],
    )
    return counts


def _repair_signals(ms, counts: dict) -> None:
    after = "00000000-0000-0000-0000-000000000000"
    while True:
        rows = ms.fetch_all(_SELECT_SIGNALS, (_MAIL_URL, _ENCODED, _ENCODED, after, _BLOCK))
        for row in rows:
            try:
                _repair_signal(ms, row, counts)
            except Exception as exc:  # noqa: BLE001 - one bad row must not hold up the rest
                counts["failed"] += 1
                _log.warning("mail_text_repair row passed over: %s", type(exc).__name__)
        if len(rows) < _BLOCK:
            return
        after = rows[-1]["signal_id"]


def _repair_signal(ms, row: dict, counts: dict) -> None:
    old_title, old_from = row["title"], row["from_display"]
    title = header_text(old_title) or "(no subject)"
    sender = header_text(old_from)
    summary = row["content_summary"]
    if summary == old_title[:500]:  # the subject stood in for a summary
        summary = title[:500]
    elif "=?" in summary:
        summary = header_text(summary)

    # Words that were never readable: what the model made from them goes.
    coded = [text.casefold() for old in (old_title, old_from) for text in WORD_TEXT.findall(old)]
    readable = "\n".join((title, sender, summary)).casefold()

    def made_from_code(name: str) -> bool:
        name = name.removesuffix("…").removesuffix("...").strip().casefold()
        return (
            len(name) >= _MIN_CODE_NAME
            and name not in readable
            and any(name in text for text in coded)
        )

    entities, topics = row["entities"], row["topics"]
    if isinstance(entities, list) and all(isinstance(e, dict) for e in entities):
        entities = [e for e in entities if not made_from_code(str(e.get("name") or ""))]
    if isinstance(topics, list) and all(isinstance(t, str) for t in topics):
        topics = [t for t in topics if not made_from_code(t)]

    new = (title, sender, summary, entities, topics)
    old = (old_title, old_from, row["content_summary"], row["entities"], row["topics"])
    if new == old:
        return

    named = None
    with ms.transaction():
        updated = ms.fetch_one(
            # SCOPE-EXEMPT: one row by its id, each member's own mail repaired in place.
            "UPDATE signals SET title = %s, from_display = %s, content_summary = %s, "
            "entities = %s::jsonb, topics = %s::jsonb "
            "WHERE signal_id = %s::uuid AND title = %s AND from_display = %s "
            "RETURNING signal_id",
            (
                title,
                sender,
                summary,
                json.dumps(storable(entities)),
                json.dumps(storable(topics)),
                row["signal_id"],
                old_title,
                old_from,
            ),
        )
        # The Library name belongs to the owner's own copy, and hidden mail gets none.
        if updated and row["published_from"] is None and not row["sender_hidden"]:
            named = _name_in_library(ms, row, title)
    # Counted after the commit, so a row that failed isn't counted twice.
    counts["mails"] += bool(updated)
    counts["library_names"] += bool(named)


def _name_in_library(ms, row: dict, title: str) -> dict | None:
    """Give the mail its subject where the Library still shows numbers (as migration 128)."""
    source_id, _, external_id = row["url"].removeprefix("imap://").partition("/")
    return ms.fetch_one(
        # SCOPE-EXEMPT: the mail owner's own Library row, keyed on the row's user_id.
        "UPDATE file_index f SET display_name = %s FROM external_documents d "
        "WHERE d.external_kind = 'email' AND d.user_id = %s AND d.source_id::text = %s "
        "AND d.external_id = %s AND f.user_id = d.user_id AND f.file_path = d.logical_path "
        "AND f.published_from IS NULL "
        "AND f.display_name = 'Paperless document ' || d.external_id "
        "RETURNING f.id",
        (title, row["user_id"], source_id, external_id.replace("/", ":")),
    )


def _repair_subscriptions(ms, counts: dict) -> None:
    """The sender names on the unsubscribe list."""
    rows = ms.fetch_all(
        "SELECT id::text AS id, from_display FROM email_unsubscribe_target "
        "WHERE from_display LIKE %s",
        (_ENCODED,),
    )
    for row in rows:
        try:
            sender = header_text(row["from_display"])
            if sender == row["from_display"]:
                continue
            updated = ms.fetch_one(
                "UPDATE email_unsubscribe_target SET from_display = %s "
                "WHERE id = %s::uuid AND from_display = %s RETURNING id",
                (sender, row["id"], row["from_display"]),
            )
            counts["subscriptions"] += bool(updated)
        except Exception as exc:  # noqa: BLE001
            counts["failed"] += 1
            _log.warning("mail_text_repair row passed over: %s", type(exc).__name__)
