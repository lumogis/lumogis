# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A new read of ``signals`` must leave hidden mail out, or be listed here (LUM-824)."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# May see hidden mail: search, backfills, duplicate checks, system signals, a message the caller
# picked by id, a yes/no about one mail that shows nothing, a text that only renews the vector
# of a point that already exists, or (the lanes, the needs-you count and its list) a filter that
# is added by another function, or calendar events, which are never mail.
# Add a name only for such a reason.
_EXEMPT = """
actions/handlers/imap_writeback.py:_signal_url actions/handlers/smtp_send.py:_signal_row
actions/handlers/smtp_send.py:_recipients_for_annotation
routes/signals.py:_signal_visible_to
services/calendar_events.py:_remove services/email_attachment_ingest.py:_signal_url_for
services/calendar_events.py:_put services/calendar_events.py:_store
services/calendar_events.py:forget_source services/calendar_events.py:hand_over
services/calendar_events.py:_owner
services/email_attachment_ingest.py:_source_for_signal
services/email_attachment_ingest.py:filed_rows services/email_body_backfill.py:_candidates
services/email_cleanup.py:_is_duplicate services/email_message_locate.py:_lookup_ids
services/email_message_locate.py:message_id_for
services/email_message_locate.py:organize_folder_for
services/email_quote.py:_load_signal_row
services/email_organize.py:_DONE_JOIN
services/email_organize.py:came_back services/email_organize.py:rekey
services/email_reply_draft.py:_load_title_and_body services/email_search.py:_counts
services/email_search.py:_searched_from
services/email_sender_backfill.py:backfill_email_senders services/email_taxonomy.py:reclassify
services/mail_text_repair.py:_SELECT_SIGNALS
services/email_unsubscribe_backfill.py:backfill_unsubscribe_targets
services/projection.py:_REFRESH_SIGNAL_PROJECTION_SQL
services/projection.py:_SIGNAL_PROJECTION_PRESENT_SQL
services/relevance_learning.py:_load_signal_row services/search_refresh.py:_texts
services/signal_triage.py:build_signals_query
services/signal_triage.py:clear_triage_bulk services/signal_triage.py:set_triage_bulk
services/triage_surfacing.py:count_needs_you_email
services/triage_surfacing.py:list_needs_you_email signals/feed_monitor.py:_is_duplicate
signals/system_monitor.py:_raised_recently signals/triage_reminders.py:FLIP_DUE_SNOOZES_SQL
"""


def _unfiltered_reads() -> set[str]:
    """``file:name`` of each top-level function or constant that reads signals unfiltered."""
    found = set()
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(("tests/", "ports/")):
            continue
        for top in ast.parse(path.read_text(encoding="utf-8")).body:
            for node in top.body if isinstance(top, ast.ClassDef) else [top]:
                defs = (ast.FunctionDef, ast.AsyncFunctionDef)
                doc = ast.get_docstring(node) if isinstance(node, defs) else None
                sql = " ".join(
                    n.value
                    for n in ast.walk(node)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str)
                    if doc is None or n.value.strip() != doc.strip()
                )
                if re.search(r"\b(FROM|JOIN) signals\b", sql) and "sender_hidden" not in sql:
                    target = getattr(node, "targets", [None])[0]
                    found.add(f"{rel}:{getattr(node, 'name', getattr(target, 'id', '?'))}")
    return found


def test_every_read_of_signals_leaves_hidden_mail_out_or_says_why_not():
    assert _unfiltered_reads() - set(_EXEMPT.split()) == set(), (
        "add `AND NOT sender_hidden`, or list the function in _EXEMPT with its reason"
    )
