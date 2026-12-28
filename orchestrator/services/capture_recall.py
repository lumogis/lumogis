# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Keeps chat recall in line with a capture row (LUM-977 step 2a).

Every capture is a note. :func:`sync_note_recall` is the one function that makes
chat match the saved row: it writes the personal note row and its
``conversations`` point, removes them when the note is out of chat or has no
words, and keeps household copies in step. When the embedder or the vector store
fails, the save has already committed; the note is marked ``catching_up``, its
old wording is removed from recall, and :func:`sweep_recall_catch_up` finishes
the job later.

Imports run one way: ``routes → capture_recall → note_links / note_learn → captures``.

All SQL uses parameterised placeholders only.
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal
from typing import Optional
from uuid import UUID

import psycopg2
from actions.audit import write_audit
from auth import UserContext
from fastapi import HTTPException
from fastapi import status
from models.actions import AuditEntry
from ports.metadata_store import MetadataStore
from ports.metadata_store import PoolExhaustedError
from services.memory import conversation_payload
from services.memory_purge import purge_conversation_point
from services.point_ids import note_conversation_point_id

import config
from services import captures
from services import graph_items
from services import media_storage
from services import note_learn
from services import note_links
from services import projection
from services import users

_log = logging.getLogger(__name__)

RECALL_SWEEP_INTERVAL_SECONDS = 60
RECALL_SWEEP_BATCH = 50
_BACKOFF_BASE_SECONDS = 30
_BACKOFF_MAX_SECONDS = 3600
_STUCK_ATTEMPTS = 20

#: Embedder circuit breaker (process-local, one float write, no lock). A hung
#: embedder holds a save for its whole timeout; while open, saves skip the embed.
_EMBEDDER_PAUSE_SECONDS = 60.0
_embedder_open_until: float = 0.0
_PAUSED = "embedder_paused"


@dataclass(frozen=True)
class RecallOutcome:
    state: Literal["current", "catching_up", "gone"]
    text_changed: bool = False


class RecallDeleteUnavailable(RuntimeError):
    """A recall point of the note could not be deleted; the note was not deleted."""


class _EmbedFailed(RuntimeError):
    pass


def reset_embedder_pause() -> None:
    global _embedder_open_until
    _embedder_open_until = 0.0


def _embedder_pause_left() -> float:
    return max(0.0, _embedder_open_until - time.monotonic())


# ── Recall points ─────────────────────────────────────────────────────


def upsert_note_recall_point(*, user_id: str, note_id: str, text: str) -> None:
    """Embed ``text`` and write the note's one personal ``conversations`` point.

    The id is deterministic (ADR 255), so writing again replaces the old vector
    and payload. Raises on any embedder or vector-store failure.
    """
    try:
        vector = config.get_embedder().embed(text)
    except Exception as exc:
        raise _EmbedFailed() from exc
    config.get_vector_store().upsert(
        collection="conversations",
        id=note_conversation_point_id(user_id, note_id),
        vector=vector,
        payload=conversation_payload(
            item_id=note_id,
            summary=text,
            user_id=user_id,
            scope="personal",
            note_id=note_id,
            source="lumogis_web_capture",
        ),
    )


def _write_point(*, user_id: str, note_id: str, text: str) -> Optional[str]:
    """Write the personal point. Returns the ``recall_error`` code on failure.

    The code carries the exception class name only, never its message: a message
    can echo the note's words.
    """
    global _embedder_open_until
    if _embedder_pause_left() > 0:
        return _PAUSED
    try:
        upsert_note_recall_point(user_id=user_id, note_id=note_id, text=text)
    except _EmbedFailed as exc:
        _embedder_open_until = time.monotonic() + _EMBEDDER_PAUSE_SECONDS
        return f"embed_failed:{type(exc.__cause__).__name__}"
    except Exception as exc:  # noqa: BLE001
        return f"upsert_failed:{type(exc).__name__}"
    return None


def _purge_personal_point(user_id: str, note_id: str) -> bool:
    """Delete every personal point of the note. True only when all are gone.

    By id, then by payload: claiming the ``default`` user's data and a data
    import change a point's ``user_id`` but not its id, so such a point is not
    at today's id.
    """
    if not purge_conversation_point(user_id, note_conversation_point_id(user_id, note_id)):
        return False
    try:
        config.get_vector_store().delete_where(
            "conversations",
            {
                "must": [
                    {"key": "note_id", "match": {"value": note_id}},
                    {"key": "user_id", "match": {"value": user_id}},
                    {"key": "scope", "match": {"value": "personal"}},
                ]
            },
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning(
            "capture recall: point delete failed note_id=%s error=%s", note_id, type(exc).__name__
        )
        return False
    return True


@contextmanager
def _no_orphan_point(user_id: str):
    """Collects note rows inserted by a sync; if it rolls back, drops their points.

    The row is gone with the rollback, so nothing else would ever find the point.
    """
    inserted: list[str] = []
    try:
        yield inserted
    except Exception:
        for note_id in inserted:
            _purge_personal_point(user_id, note_id)
        raise


def _household_scopes(ms: MetadataStore, *, user_id: str, note_id: str) -> list[str]:
    rows = ms.fetch_all(
        # SCOPE-EXEMPT: caller's own projections of their personal note.
        "SELECT scope FROM notes WHERE published_from = %s::uuid AND user_id = %s "
        "AND scope IN ('shared','system')",
        (note_id, user_id),
    )
    return [r["scope"] for r in rows]


def _purge_copy_points(user_id: str, note_id: str, scopes: list[str]) -> bool:
    """Delete each household copy's point by id. True only when all are gone.

    The Family point always goes: an interrupted share can leave it without a row.
    """
    results = [
        purge_conversation_point(
            user_id, projection.projection_point_id("conversations", note_id, scope)
        )
        for scope in sorted({"shared", *scopes})
    ]
    return all(results)


def refresh_note_household_copies(
    ms: MetadataStore, *, capture_id: str, note_id: str, user_id: str
) -> bool:
    """Refresh the edited note's existing shared/system copies. Never raises.

    Each refresh re-takes the capture row lock the sync holds, so refreshes and
    edits of one note are serialised: recall reads a hit's text straight from the
    point, so an older upsert landing last would show the household old text. A
    note switched out of chat meanwhile is not rewritten.

    A failure returns ``False``; the caller marks the note ``catching_up``. Known
    gaps: if the lock itself cannot be taken the copy keeps the old text until the
    sweep; and a publish of this note takes no lock, so one that read the text
    just before an edit can write the old text back.
    """
    try:
        scopes = _household_scopes(ms, user_id=user_id, note_id=note_id)
    except Exception:  # noqa: BLE001
        _log.exception("capture recall: household refresh failed scope=? note_id=%s", note_id)
        return False

    ok = True
    actor = UserContext(user_id=user_id, is_authenticated=True)
    for scope in scopes:
        failure: Optional[Exception] = None
        try:
            with ms.transaction():
                locked = ms.fetch_one(
                    "SELECT in_chat FROM captures WHERE id = %s::uuid AND user_id = %s FOR UPDATE",
                    (capture_id, user_id),
                )
                if locked is not None and not locked["in_chat"]:
                    continue
                try:
                    projection.refresh_note_projection(
                        {"note_id": note_id}, target_scope=scope, actor=actor
                    )
                except Exception as exc:  # noqa: BLE001
                    # Caught inside the transaction so that after an embedder or
                    # Qdrant failure the copy's new text still commits. (After a
                    # SQL error Postgres rolls the copy back whatever we do.)
                    failure = exc
        except Exception as exc:  # noqa: BLE001
            failure = exc
        if failure is not None:
            ok = False
            _log.error(
                "capture recall: household refresh failed scope=%s note_id=%s",
                scope,
                note_id,
                exc_info=failure,
            )
    return ok


# ── Sync state ────────────────────────────────────────────────────────


_lock_capture = captures.lock_capture_row


def _mark_current(ms: MetadataStore, *, user_id: str, capture_id: str) -> None:
    ms.execute(
        "UPDATE captures SET recall_state = 'current', recall_attempts = 0, "
        "recall_next_at = NULL, recall_error = NULL WHERE id = %s::uuid AND user_id = %s",
        (capture_id, user_id),
    )


def _mark_catching_up(
    ms: MetadataStore, *, user_id: str, capture_id: str, prior_attempts: int, error: str
) -> None:
    if error == _PAUSED:
        # Not an attempt: autosave must not run the backoff up while paused.
        attempts = prior_attempts
        delay = max(_embedder_pause_left(), float(_BACKOFF_BASE_SECONDS))
    else:
        attempts = prior_attempts + 1
        delay = float(min(_BACKOFF_BASE_SECONDS * 2 ** min(attempts - 1, 16), _BACKOFF_MAX_SECONDS))
    ms.execute(
        "UPDATE captures SET recall_state = 'catching_up', recall_attempts = %s, "
        "recall_next_at = now() + (%s * interval '1 second'), recall_error = %s "
        "WHERE id = %s::uuid AND user_id = %s",
        (attempts, delay, error, capture_id, user_id),
    )
    _log.warning("capture recall behind capture_id=%s error=%s", capture_id, error)
    if attempts == _STUCK_ATTEMPTS and error != _PAUSED:
        # Retrying never stops: the note must come back by itself once the cause
        # is fixed. Later work (LUM-977): an admin-visible signal for stuck notes.
        _log.error(
            "capture recall still failing after %d attempts capture_id=%s error=%s",
            attempts,
            capture_id,
            error,
        )


def _push_back(
    ms: MetadataStore, *, user_id: str, capture_id: str, error: str, links_too: bool = False
) -> None:
    """Mark a note behind after its sync or delete raised. Never raises.

    ``links_too``: the failed run had already purged the note's page points, whose rows
    still read ``current``; mark them behind too so the sweep rewrites them.
    """
    try:
        with ms.transaction():
            row = _lock_capture(ms, user_id=user_id, capture_id=capture_id)
            if row is not None:
                if links_too:
                    captures.mark_link_points_due(ms, user_id=user_id, capture_id=capture_id)
                _mark_catching_up(
                    ms,
                    user_id=user_id,
                    capture_id=capture_id,
                    prior_attempts=int(row.get("recall_attempts") or 0),
                    error=error,
                )
    except Exception:  # noqa: BLE001
        _log.exception("capture recall: could not mark capture_id=%s", capture_id)


# ── Sync ──────────────────────────────────────────────────────────────


def _personal_note(ms: MetadataStore, *, user_id: str, note_id: str) -> Optional[dict]:
    return ms.fetch_one(
        # SCOPE-EXEMPT: owner's own personal note.
        "SELECT text FROM notes WHERE note_id = %s::uuid AND user_id = %s "
        "AND scope = 'personal' AND published_from IS NULL",
        (note_id, user_id),
    )


def _set_note_text(ms: MetadataStore, *, user_id: str, note_id: str, text: str) -> None:
    ms.execute(
        "UPDATE notes SET text = %s WHERE note_id = %s::uuid AND user_id = %s "
        "AND scope = 'personal' AND published_from IS NULL",
        (text, note_id, user_id),
    )


def _sync_link_points(
    ms: MetadataStore, row: dict, *, user_id: str, capture_id: str
) -> Optional[str]:
    """The page points of the note's links (LUM-1102), after the note's own point.

    Skipped while the embedder pause is open (a hung embedder must not hold an autosave
    once per link); a failed page embed opens the pause the way ``_write_point`` does.
    """
    global _embedder_open_until
    if _embedder_pause_left() > 0 and ms.fetch_one(
        "SELECT 1 AS x FROM capture_links WHERE capture_id = %s::uuid AND user_id = %s "
        "AND recall_state = 'catching_up' LIMIT 1",
        (capture_id, user_id),
    ):
        return _PAUSED
    error = note_links.sync_link_points(
        ms, user_id=user_id, capture_id=capture_id, in_chat=bool(row["in_chat"])
    )
    if error is not None and error.startswith("link_embed_failed:"):
        _embedder_open_until = time.monotonic() + _EMBEDDER_PAUSE_SECONDS
    return error


def sync_note_recall(ms: MetadataStore, *, user_id: str, capture_id: str) -> RecallOutcome:
    """Make chat match the capture row. Safe to run at any time, any number of times.

    Under the capture row lock:

    * **in chat, with words** — the personal ``notes`` row and point hold the
      recall text. If the point cannot be written, it and any household copy
      points are deleted, so chat recalls nothing rather than old wording.
    * **out of chat** — no personal point and no household copy. Copy rows are
      removed only once every copy point is gone, so a failed delete is retried.
    * **no words** — no points at all; household copy rows stay (the note is
      still shared). An empty ``notes.text`` means a note with no words.

    Household copies are refreshed after commit.
    """
    # The row lock and a pooled connection are held across the embed, so saves of
    # one note land in order. The embedder pause bounds a failing embedder, not a
    # slow one: weigh that before saving on every pause in typing (LUM-977 2b).
    copies_removed = False
    with _no_orphan_point(user_id) as inserted_notes, ms.transaction():
        row = _lock_capture(ms, user_id=user_id, capture_id=capture_id)
        if row is None:
            _log.debug("capture recall: capture gone capture_id=%s", capture_id)
            return RecallOutcome("gone")
        prior_attempts = int(row.get("recall_attempts") or 0)
        was_behind = row["recall_state"] == "catching_up"
        text = captures.capture_recall_text(
            captures.get_capture(ms, user_id=user_id, capture_id=capture_id, with_links=False)
        )
        note_id = str(row["note_id"]) if row.get("note_id") is not None else None
        note = _personal_note(ms, user_id=user_id, note_id=note_id) if note_id else None
        wanted = bool(row["in_chat"]) and bool(text.strip())
        error: Optional[str] = None
        text_changed = False

        if wanted:
            if note is None:
                inserted = ms.fetch_one(
                    "INSERT INTO notes (text, user_id, source, scope) "
                    "VALUES (%s, %s, 'lumogis_web_capture', 'personal') RETURNING note_id",
                    (text, user_id),
                )
                note_id = str(inserted["note_id"])
                inserted_notes.append(note_id)
                ms.execute(
                    "UPDATE captures SET note_id = %s::uuid WHERE id = %s::uuid AND user_id = %s",
                    (note_id, capture_id, user_id),
                )
                text_changed = True
            elif note["text"] != text:
                _set_note_text(ms, user_id=user_id, note_id=note_id, text=text)
                text_changed = True
            if text_changed or was_behind:
                # Clear first: an older point may sit under another id.
                cleared = bool(inserted_notes) or _purge_personal_point(user_id, note_id)
                error = _write_point(user_id=user_id, note_id=note_id, text=text)
                if error is None and not cleared:
                    error = "point_delete_failed"
                elif error is not None:
                    # Copy rows keep their old text until a sync succeeds; chat
                    # reads the points only.
                    _purge_personal_point(user_id, note_id)
                    _purge_copy_points(
                        user_id, note_id, _household_scopes(ms, user_id=user_id, note_id=note_id)
                    )
        elif note_id is not None:
            personal_gone = _purge_personal_point(user_id, note_id)
            scopes = _household_scopes(ms, user_id=user_id, note_id=note_id)
            copies_gone = _purge_copy_points(user_id, note_id, scopes)
            if not row["in_chat"]:
                # The row goes only once the points are gone. The index can also go
                # down between that and ``unproject_note``, which then keeps the row.
                if copies_gone:
                    try:
                        for scope in scopes:
                            projection.unproject_note(note_id, scope)
                            copies_removed = True
                    except projection.UnshareIncomplete:
                        copies_gone = False
                if note is not None and note["text"] != text:
                    _set_note_text(ms, user_id=user_id, note_id=note_id, text=text)
                    text_changed = True
            else:
                # No words: blank every row so no list shows removed wording.
                if note is not None and note["text"] != "":
                    _set_note_text(ms, user_id=user_id, note_id=note_id, text="")
                    text_changed = True
                if scopes:
                    ms.execute(
                        # SCOPE-EXEMPT: caller's own projections of their personal note.
                        "UPDATE notes SET text = '' WHERE published_from = %s::uuid "
                        "AND user_id = %s",
                        (note_id, user_id),
                    )
            if not personal_gone:
                error = "point_delete_failed"
            elif not copies_gone:
                error = "copy_point_delete_failed"

        if error is None:
            error = _sync_link_points(ms, row, user_id=user_id, capture_id=capture_id)

        if error is None:
            _mark_current(ms, user_id=user_id, capture_id=capture_id)
        else:
            _mark_catching_up(
                ms,
                user_id=user_id,
                capture_id=capture_id,
                prior_attempts=prior_attempts,
                error=error,
            )

    if copies_removed:  # after the commit (LUM-969)
        graph_items.fire_item_removed(user_id=user_id, evidence_type="NOTE", evidence_ids=[note_id])

    # A note that was behind may have lost its copy points, so refresh then too.
    if wanted and error is None and (text_changed or was_behind):
        if not refresh_note_household_copies(
            ms, capture_id=capture_id, note_id=note_id, user_id=user_id
        ):
            error = "household_refresh_failed"
            with ms.transaction():
                if _lock_capture(ms, user_id=user_id, capture_id=capture_id) is not None:
                    _mark_catching_up(
                        ms,
                        user_id=user_id,
                        capture_id=capture_id,
                        prior_attempts=prior_attempts,
                        error=error,
                    )

    if wanted and error is None and row.get("share_when_ready"):
        if not _share_as_asked(ms, user_id=user_id, capture_id=capture_id, note_id=note_id):
            error = "household_share_failed"
            with ms.transaction():
                if _lock_capture(ms, user_id=user_id, capture_id=capture_id) is not None:
                    _mark_catching_up(
                        ms,
                        user_id=user_id,
                        capture_id=capture_id,
                        prior_attempts=prior_attempts,
                        error=error,
                    )

    return RecallOutcome("current" if error is None else "catching_up", text_changed)


def _share_as_asked(ms: MetadataStore, *, user_id: str, capture_id: str, note_id: str) -> bool:
    """Share a note that was created for Family, now that it has words (LUM-891).

    The wish is read again under the row lock: the member may have taken the note back
    since. It is cleared together with the share, so it is acted on once.
    """
    actor = UserContext(user_id=user_id, is_authenticated=True)
    try:
        with ms.transaction():
            row = _lock_capture(ms, user_id=user_id, capture_id=capture_id)
            if row is None or not row["share_when_ready"] or not row["in_chat"]:
                return True
            note = ms.fetch_one(
                "SELECT * FROM notes WHERE note_id = %s::uuid AND user_id = %s "
                "AND scope = 'personal' AND published_from IS NULL",
                (note_id, user_id),
            )
            if note is None or not (note["text"] or "").strip():
                return True  # the words went away again; the next sync decides
            member = users.get_user_by_id(user_id)
            if member and member.role != "admin" and not users.get_allows_shared(user_id):
                # An earlier try may have left the point. The wish is the only record of it.
                if not _purge_copy_points(user_id, note_id, []):
                    raise RuntimeError("the household point could not be deleted")
                captures.forget_share_wish(ms, user_id=user_id, note_id=note_id)
                return True  # an admin took Family access away since
            projection.project_note(note, target_scope="shared", actor=actor)
            # An embedder or search index that is down is logged there, not raised.
            if not config.get_vector_store().count_where(
                "conversations",
                {
                    "must": [
                        {"key": "published_from", "match": {"value": note_id}},
                        {"key": "scope", "match": {"value": "shared"}},
                    ]
                },
            ):
                raise RuntimeError("the household copy is not searchable")
            captures.forget_share_wish(ms, user_id=user_id, note_id=note_id)
        return True
    except Exception:  # noqa: BLE001 - the note stays the member's own and is tried again
        _log.exception("capture recall: could not share capture_id=%s", capture_id)
        try:
            if not _household_scopes(ms, user_id=user_id, note_id=note_id):
                _purge_copy_points(user_id, note_id, [])  # it may be there without its row
        except Exception:  # noqa: BLE001 - goes with the next try, take-back or delete
            _log.warning("capture recall: point not checked note_id=%s", note_id, exc_info=True)
        return False


def take_back_share_wish(ms: MetadataStore, *, user_id: str, note_id: str) -> None:
    """The member unshares a note that may still wait for its share.

    Raises :class:`RecallDeleteUnavailable` when the search index cannot confirm that an
    interrupted share left nothing behind; the wish then stays, as the record of it.
    """
    with ms.transaction():
        row = ms.fetch_one(
            # Compared as text: this runs before the route has checked that it is an id.
            "SELECT id FROM captures WHERE note_id::text = %s AND user_id = %s "
            "AND share_when_ready FOR UPDATE",
            (note_id.lower(), user_id),
        )
        if not row:
            return
        if not _purge_copy_points(user_id, note_id.lower(), []):
            raise RecallDeleteUnavailable(str(row["id"]))
        captures.forget_share_wish(ms, user_id=user_id, note_id=note_id)


def sweep_recall_catch_up(
    ms: Optional[MetadataStore] = None,
    *,
    user_id: Optional[str] = None,
    limit: int = RECALL_SWEEP_BATCH,
) -> int:
    """Sync notes that are behind and due. Returns how many became current.

    Stops at the first embedder failure; the rest wait for the next run.
    """
    ms = ms or config.get_metadata_store()
    if user_id is None:
        rows = ms.fetch_all(
            # SCOPE-EXEMPT: system sweep across members; each sync is keyed on the
            # row's own user_id.
            "SELECT id, user_id FROM captures WHERE recall_state = 'catching_up' "
            "AND (recall_next_at IS NULL OR recall_next_at <= now()) "
            "ORDER BY recall_next_at NULLS FIRST LIMIT %s",
            (limit,),
        )
    else:
        rows = ms.fetch_all(
            "SELECT id, user_id FROM captures WHERE recall_state = 'catching_up' "
            "AND (recall_next_at IS NULL OR recall_next_at <= now()) AND user_id = %s "
            "ORDER BY recall_next_at NULLS FIRST LIMIT %s",
            (user_id, limit),
        )
    done = 0
    for row in rows:
        capture_id, owner = str(row["id"]), str(row["user_id"])
        try:
            outcome = sync_note_recall(ms, user_id=owner, capture_id=capture_id)
        except Exception as exc:  # noqa: BLE001
            _log.exception("capture recall sweep failed capture_id=%s", capture_id)
            _push_back(
                ms,
                user_id=owner,
                capture_id=capture_id,
                error=f"sync_failed:{type(exc).__name__}",
            )
            continue
        if outcome.state == "current":
            done += 1
        elif _embedder_pause_left() > 0:
            break
    return done


# ── Older notes (the one-time offer) ──────────────────────────────────


def older_notes_count(ms: MetadataStore, *, user_id: str) -> int:
    row = ms.fetch_one(
        # SCOPE-EXEMPT: captures rows are per-user; the table has no scope column.
        "SELECT COUNT(*) AS c FROM captures WHERE user_id = %s AND older_note_offer",
        (user_id,),
    )
    return int(row["c"]) if row else 0


def answer_older_notes(ms: MetadataStore, *, user_id: str, use_in_chat: bool) -> int:
    """Answer the offer for all of the member's older notes. Returns rows changed."""
    if use_in_chat:
        rows = ms.fetch_all(
            "UPDATE captures SET in_chat = TRUE, older_note_offer = FALSE, "
            "recall_state = 'catching_up', recall_next_at = now() "
            # SCOPE-EXEMPT: captures rows are per-user; the table has no scope column.
            "WHERE user_id = %s AND older_note_offer RETURNING id",
            (user_id,),
        )
    else:
        rows = ms.fetch_all(
            "UPDATE captures SET older_note_offer = FALSE "
            # SCOPE-EXEMPT: captures rows are per-user; the table has no scope column.
            "WHERE user_id = %s AND older_note_offer RETURNING id",
            (user_id,),
        )
    write_audit(
        AuditEntry(
            action_name="capture_older_notes",
            connector="memory",
            mode="sync",
            input_summary=json.dumps({"use_in_chat": use_in_chat}),
            result_summary=json.dumps({"count": len(rows)}),
            user_id=user_id,
        ),
    )
    return len(rows)


# ── Delete and publish guard ──────────────────────────────────────────


def delete_note(ms: MetadataStore, *, user_id: str, capture_id: str) -> None:
    """Delete a note everywhere: recall points, note rows, capture, files, and the
    entries only this note mentioned.

    Recall points go first (the note's page points, then the personal one, then the
    household copies). If any
    cannot be deleted, nothing else is: a deleted note must not stay in chat, and
    once its rows are gone nothing would retry. Points already deleted are
    restored by the sweep.
    Entries go through ``entity_deletions`` (:func:`note_learn.remove_note_entries`).
    A database error, a member-lock timeout included, rolls everything back and
    raises :class:`RecallDeleteUnavailable`.
    The graph removes the note's ``Note`` nodes after the commit (LUM-969).
    NOTE (LUM-977): the graph edges of links an earlier Learn again pruned are left.
    """
    try:
        UUID(capture_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "capture_not_found"}
        ) from exc

    points_touched = False
    links_purged = False
    storage_keys: list[str] = []
    had_note = False
    tombstones: list = []
    try:
        with ms.transaction():
            row = _lock_capture(ms, user_id=user_id, capture_id=capture_id)
            if row is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail={"error": "capture_not_found"}
                )
            note_id = str(row["note_id"]) if row.get("note_id") is not None else None
            had_note = note_id is not None
            # Page points first, outside the ``note_id`` branch: a note out of chat that
            # was never synced has link rows and no ``note_id`` (LUM-1102). Rows cascade
            # with the capture row.
            if ms.fetch_one(
                "SELECT 1 AS x FROM capture_links WHERE capture_id = %s::uuid "
                "AND user_id = %s LIMIT 1",
                (capture_id, user_id),
            ):
                points_touched = True
                links_purged = True
                if not note_links.purge_link_points(user_id, capture_id, ms=ms):
                    raise RecallDeleteUnavailable(capture_id)
            if note_id is not None:
                wanted = bool(row["in_chat"]) and bool(
                    captures.capture_recall_text(
                        captures.get_capture(
                            ms, user_id=user_id, capture_id=capture_id, with_links=False
                        )
                    ).strip()
                )
                # Not wanted and current means there is no point to delete.
                may_have_points = wanted or row["recall_state"] != "current"
                if may_have_points:
                    points_touched = True
                    if not _purge_personal_point(user_id, note_id):
                        raise RecallDeleteUnavailable(capture_id)
                scopes = _household_scopes(ms, user_id=user_id, note_id=note_id)
                if may_have_points or scopes or row.get("share_when_ready"):
                    points_touched = True
                    if not _purge_copy_points(user_id, note_id, scopes):
                        raise RecallDeleteUnavailable(capture_id)
            key_rows = ms.fetch_all(
                "SELECT storage_key FROM capture_attachments "
                "WHERE capture_id = %s::uuid AND user_id = %s",
                (capture_id, user_id),
            )
            storage_keys = [str(k["storage_key"]) for k in key_rows if k.get("storage_key")]
            tombstones = note_learn.remove_note_entries(
                ms,
                user_id=user_id,
                capture_id=capture_id,
                graph_enabled=config.get_graph_mode() != "disabled",
            )
            if note_id is not None:
                # Household copy rows cascade on ``published_from``.
                ms.execute(
                    "DELETE FROM notes WHERE note_id = %s::uuid AND user_id = %s "
                    "AND scope = 'personal' AND published_from IS NULL",
                    (note_id, user_id),
                )
            ms.execute(
                "DELETE FROM captures WHERE id = %s::uuid AND user_id = %s",
                (capture_id, user_id),
            )
    except HTTPException:
        raise
    except Exception as exc:
        if points_touched:
            # Rolled back, maybe with points already gone: let the sweep restore them.
            _push_back(
                ms,
                user_id=user_id,
                capture_id=capture_id,
                error=f"delete_failed:{type(exc).__name__}",
                links_too=links_purged,
            )
        if isinstance(exc, (psycopg2.Error, PoolExhaustedError)):
            _log.warning(
                "capture delete failed capture_id=%s error=%s", capture_id, type(exc).__name__
            )
            raise RecallDeleteUnavailable(capture_id) from exc
        raise

    # A Learn keys the graph's Note node by the capture id, reconcile by the note id.
    graph_items.fire_item_removed(
        user_id=user_id, evidence_type="NOTE", evidence_ids=[capture_id, note_id]
    )
    note_learn.after_note_entries_removed(tombstones, capture_id=capture_id)
    for key in storage_keys:
        try:
            media_storage.unlink_storage_file(key)
        except (OSError, ValueError) as exc:
            _log.warning("capture delete: could not unlink %r: %s", key, exc)
    write_audit(
        AuditEntry(
            action_name="capture_delete",
            connector="memory",
            mode="sync",
            input_summary=json.dumps({"capture_id": capture_id}),
            result_summary=json.dumps({"had_note": had_note}),
            user_id=user_id,
        ),
    )


def note_is_out_of_chat(ms: MetadataStore, *, note_id: str) -> bool:
    row = ms.fetch_one(
        # SCOPE-EXEMPT: the publish route has already checked the note is the caller's.
        "SELECT 1 AS x FROM captures WHERE note_id = %s::uuid AND in_chat = FALSE LIMIT 1",
        (note_id,),
    )
    return row is not None
