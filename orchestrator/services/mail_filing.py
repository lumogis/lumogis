# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Mail whose text still has to be filed for document search.

The next check steps over a mail that is already saved, so a failed filing would be
lost. A row in ``external_documents`` is written before the mail is saved and says
that its text still waits. It names the saved mail by its signal id, which stays when
the mail gets a new number in the mailbox (``email_organize.rekey``); the row keeps
the ``external_id`` it was written with.

A waiting mail is filed from its saved text. Only the first 64 KB of that are kept by
default (``signal_processor._MAX_BODY_TEXT_BYTES``), so a long mail filed this way is
searchable in that part only, which is accepted. A mail whose text could not be saved
either is not filed later.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

import config
from services import ingest

_log = logging.getLogger(__name__)

#: Start of ``content_hash`` of a mail that waits, followed by its signal id.
#: Real rows carry a digest or ''.
WAITING = "waiting:"
_PER_CHECK = 20
_DAYS = 7
#: The search stores are probably down: the rest waits for the next check.
_FAILURES_IN_A_ROW = 3

_ONE = "user_id = %s AND source_id = %s::uuid AND external_kind = 'email' AND external_id = %s"

#: The mails of one mailbox that are due. Parameters: ``WAITING``, user, source,
#: ``WAITING``, days.
_DUE = (
    # SCOPE-EXEMPT: the mailbox owner's own mail, never a shared copy.
    "SELECT d.id, d.external_id, s.title, b.text FROM external_documents d "
    "JOIN signals s ON s.user_id = d.user_id AND s.scope = 'personal' "
    "  AND d.content_hash = %s || s.signal_id::text "
    "  AND NOT s.sender_hidden "
    "JOIN email_body_text b ON b.signal_id = s.signal_id "
    "WHERE d.user_id = %s AND d.source_id = %s::uuid AND d.external_kind = 'email' "
    "AND starts_with(d.content_hash, %s) AND d.purged_at IS NULL "
    "AND d.created_at > NOW() - make_interval(days => %s) "
    # Hiding a sender marks only later mail, so the rule is asked too.
    "AND NOT EXISTS (SELECT 1 FROM email_sender_rule r WHERE r.user_id = d.user_id "
    "  AND r.source_id = d.source_id AND r.from_addr = lower(btrim(s.from_addr)) "
    "  AND r.active) "
)


def mark_waiting(user_id: str, source_id: str, external_id: str, signal_id: str) -> None:
    """Call before the mail is saved. Raises, so that an unmarked mail isn't saved.

    Replaces the mark of an earlier try that did not save the mail. A row that does not
    wait stays."""
    config.get_metadata_store().execute(
        "INSERT INTO external_documents (user_id, source_id, external_kind, external_id, "
        "content_hash, chunk_count, logical_path) "
        "VALUES (%s, %s::uuid, 'email', %s, %s, 0, %s) "
        "ON CONFLICT (user_id, source_id, external_kind, external_id) DO UPDATE SET "
        "content_hash = EXCLUDED.content_hash, created_at = NOW(), updated_at = NOW() "
        "WHERE starts_with(external_documents.content_hash, %s)",
        (
            user_id,
            source_id,
            external_id,
            WAITING + signal_id,
            ingest._paperless_path(source_id=source_id, external_document_id=external_id),
            WAITING,
        ),
    )


def forget(user_id: str, source_id: str, external_id: str) -> None:
    """The mail isn't filed. A row that says anything else stays."""
    config.get_metadata_store().execute(
        # SCOPE-EXEMPT: the mailbox owner's own bookkeeping row.
        f"DELETE FROM external_documents WHERE {_ONE} AND starts_with(content_hash, %s)",
        (user_id, source_id, external_id, WAITING),
    )


def settle(user_id: str, source_id: str, external_id: str) -> None:
    """Filing went through. A row that still waits (text partly blocked, or none that
    can be filed) is not tried again."""
    config.get_metadata_store().execute(
        # SCOPE-EXEMPT: the mailbox owner's own bookkeeping row.
        f"UPDATE external_documents SET content_hash = '' WHERE {_ONE} "
        "AND starts_with(content_hash, %s)",
        (user_id, source_id, external_id, WAITING),
    )


def file_waiting(user_id: str, source_id: str, name: Callable[[str], str]) -> None:
    """File the text of mails that wait, from the stored text. Never raises."""
    try:
        _file_waiting(user_id, source_id, name)
    except Exception as exc:  # noqa: BLE001 - asked again at the next check
        _log.warning("email_refile_error source_id=%s type=%s", source_id, type(exc).__name__)


def _file_waiting(user_id: str, source_id: str, name: Callable[[str], str]) -> None:
    ms = config.get_metadata_store()
    due = (WAITING, user_id, source_id, WAITING, _DAYS)
    rows = ms.fetch_all(_DUE + "ORDER BY d.updated_at, d.id LIMIT %s", (*due, _PER_CHECK))
    filed = failed_in_a_row = 0
    for row in rows or []:
        external_id = row["external_id"]
        try:
            # Asked again: the mail or its sender may have been hidden meanwhile.
            if not ms.fetch_one(_DUE + "AND d.id = %s", (*due, row["id"])):
                continue
            ingest.ingest_external_document(
                user_id=user_id,
                source_id=source_id,
                external_kind="email",
                external_document_id=external_id,
                content=row["text"],
                poll_watermark=None,  # the check is past this mail: the cursor stays
                stored_source_poll_cursor=None,
                title=name(row["title"]),
            )
            settle(user_id, source_id, external_id)
            filed += 1
            failed_in_a_row = 0
        except Exception as exc:  # noqa: BLE001 - one mail must not hold up the others
            _log.warning(
                "email_refile_failed source_id=%s id=%s type=%s",
                source_id,
                external_id,
                type(exc).__name__,
            )
            # To the back of the queue.
            ms.execute(
                # SCOPE-EXEMPT: the owner's own row, by the id read above.
                "UPDATE external_documents SET updated_at = NOW() WHERE id = %s",
                (row["id"],),
            )
            failed_in_a_row += 1
            if failed_in_a_row == _FAILURES_IN_A_ROW:
                break
    if rows:
        _log.info("email_refile source_id=%s filed=%d of=%d", source_id, filed, len(rows))
    _give_up(user_id, source_id)


def _give_up(user_id: str, source_id: str) -> None:
    """Mail that waited too long: remove the passages a failed try left, as no Library
    entry leads to them. The mail stays. Raises, and then the row keeps waiting."""
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: the mailbox owner's own bookkeeping rows.
        "SELECT external_id, logical_path FROM external_documents "
        "WHERE user_id = %s AND source_id = %s::uuid AND external_kind = 'email' "
        "AND starts_with(content_hash, %s) AND purged_at IS NULL "
        "AND created_at <= NOW() - make_interval(days => %s) "
        "ORDER BY id LIMIT %s",
        (user_id, source_id, WAITING, _DAYS, _PER_CHECK),
    )
    for row in rows or []:
        ingest._delete_document_vectors_for_path(
            user_id=user_id,
            file_path=row["logical_path"],
            chunk_count_fallback=0,
            point_id_for_chunk=str,  # not called with a count of 0
        )
        # Not `settle`: a mail that was never saved must get a new mark when it is.
        forget(user_id, source_id, row["external_id"])
    if rows:
        _log.info("email_refile_given_up source_id=%s count=%d", source_id, len(rows))
