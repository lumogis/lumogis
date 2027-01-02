# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Phase-5 capture persistence — CRUD (**5B**), attachments (**5C**),
transcripts (**5D**). Every capture is a note (LUM-977).

Chat recall of a note lives in ``services.capture_recall``, which imports this
module; this module never imports it. Writes here only mark the row
``catching_up`` (:func:`mark_recall_due`); the route then runs the sync.

All SQL uses parameterised placeholders only.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
from pathlib import Path
from typing import Any
from typing import Literal
from typing import Optional
from typing import Sequence
from uuid import UUID
from uuid import uuid4

from fastapi import HTTPException
from fastapi import status
from models.api_v1 import CaptureAttachmentSummary
from models.api_v1 import CaptureCreated
from models.api_v1 import CaptureCreateRequest
from models.api_v1 import CaptureDetail
from models.api_v1 import CaptureLinkSummary
from models.api_v1 import CaptureListItem
from models.api_v1 import CapturePatchRequest
from models.api_v1 import CaptureTranscriptSummary
from models.api_v1 import LearnStatus
from models.api_v1 import TranscriptionResult
from ports.metadata_store import MetadataStore
from services.speech_to_text import SttProcessingError
from services.speech_to_text import transcribe_blob
from services.sql_like import escape_like

from services import media_storage

_log = logging.getLogger(__name__)

_ALLOWED_URL_SCHEMES = frozenset(("http", "https"))


def _normalize_tag_list(tags: Optional[list[str]]) -> Optional[tuple[str, ...]]:
    if tags is None:
        return None
    return tuple(sorted(tags))


def _normalize_text(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def _payload_identity(
    *,
    text: Optional[str],
    title: Optional[str],
    url: Optional[str],
    tags: Optional[list[str]],
    capture_type: str,
) -> str:
    """Stable string for idempotent replay comparison."""
    payload = {
        "text": text,
        "title": title,
        "url": url,
        "tags": list(_normalize_tag_list(tags)) if tags else None,
        "capture_type": capture_type,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def _validate_url(url: str) -> None:
    if not url:
        return
    m = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):", url)
    if not m:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_url_scheme"},
        )
    scheme = m.group(1).lower()
    if scheme not in _ALLOWED_URL_SCHEMES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_url_scheme"},
        )


def derive_capture_type(
    *, text: Optional[str], url: Optional[str]
) -> Literal["text", "url", "mixed"]:
    has_text = bool(text)
    has_url = bool(url)
    if has_text and has_url:
        return "mixed"
    if has_url:
        return "url"
    return "text"


def create_capture(
    ms: MetadataStore,
    *,
    user_id: str,
    body: CaptureCreateRequest,
) -> tuple[CaptureCreated, int]:
    """Insert capture or return idempotent match. Returns (body, http_status).

    An empty note is valid. A new row is in chat and ``catching_up``: the row
    commits first, and the caller then syncs recall.

    Replay rules for a repeated ``client_id``: a body with no title, text, url
    or tags always replays (200, the existing ``capture_id``, whatever the note
    holds now); a body with content keeps the identity check (409 on a
    mismatch). A concurrent duplicate create is answered as a replay too.
    """
    text = _normalize_text(body.text)
    url = _normalize_text(body.url)
    title = _normalize_text(body.title)
    if url:
        _validate_url(url)

    capture_type = derive_capture_type(text=text, url=url)
    tags = body.tags
    client_id = body.client_id

    if client_id is not None:
        try:
            UUID(client_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"error": "invalid_client_id"},
            ) from exc

    # A body with only ``client_id`` is a replay probe (LUM-977 step 2b): it
    # answers 200 with the existing id whatever the note holds now. A body with
    # content keeps the identity check below.
    empty_body = not (title or text or url or tags)

    def _replay() -> tuple[CaptureCreated, int] | None:
        row = ms.fetch_one(
            # SCOPE-EXEMPT: captures rows are per-user staging; table has no scope column (Phase-5).
            "SELECT id, text, title, url, tags, capture_type, status "
            "FROM captures WHERE user_id = %s AND local_client_id = %s",
            (user_id, client_id),
        )
        if row is None:
            return None
        if not empty_body:
            new_type = derive_capture_type(text=text, url=url)
            new_pid = _payload_identity(
                text=text, title=title, url=url, tags=tags, capture_type=new_type
            )
            old_pid = _payload_identity(
                text=row["text"],
                title=row["title"],
                url=row["url"],
                tags=list(row["tags"]) if row["tags"] is not None else None,
                capture_type=row["capture_type"],
            )
            if new_pid != old_pid:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={"error": "idempotency_key_conflict"},
                )
        return (
            # ``failed`` only exists if an older image wrote it.
            CaptureCreated(
                capture_id=str(row["id"]),
                status="indexed" if row["status"] == "indexed" else "pending",
            ),
            status.HTTP_200_OK,
        )

    if client_id:
        replayed = _replay()
        if replayed is not None:
            return replayed

    row = ms.fetch_one(
        "INSERT INTO captures (user_id, status, capture_type, title, text, url, "
        "local_client_id, source_channel, tags, last_error, indexed_at, in_chat, "
        "recall_state, recall_next_at, share_when_ready) "
        "VALUES (%s, 'indexed', %s, %s, %s, %s, %s, 'lumogis_web', %s, NULL, now(), TRUE, "
        "'catching_up', now(), %s) "
        "ON CONFLICT (user_id, local_client_id) WHERE local_client_id IS NOT NULL "
        "DO NOTHING "
        "RETURNING id, status",
        (user_id, capture_type, title, text, url, client_id, tags, body.destination == "family"),
    )
    if row is None and client_id:
        # A concurrent create with the same client_id won the unique index:
        # answer it as a replay (200), never 500.
        replayed = _replay()
        if replayed is not None:
            return replayed
    if row is None:
        _log.error("capture insert returned no row user_id=%s", user_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail={"error": "insert_failed"}
        )
    return (
        CaptureCreated(capture_id=str(row["id"]), status=row["status"]),
        status.HTTP_201_CREATED,
    )


def get_capture(
    ms: MetadataStore,
    *,
    user_id: str,
    capture_id: str,
    with_links: bool = True,
) -> CaptureDetail:
    """The note as the API shows it.

    ``with_links=False`` skips the link rows, ``links_pending`` and the privacy read
    (LUM-1102): internal callers that need only the recall text or a merge pass it,
    so none of those reads runs under the capture row lock.
    """
    try:
        UUID(capture_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "capture_not_found"}
        ) from exc

    row = ms.fetch_one(
        # The job join is bounded by kind, member and note: a restored export carries
        # ``learn_job_id`` but not the jobs, and must not pick up another job's status.
        "SELECT c.*, j.status AS learn_job_status FROM captures c "
        "LEFT JOIN user_batch_jobs j ON j.id = c.learn_job_id "
        "AND j.kind = 'note_learn' AND j.user_id = c.user_id "
        "AND j.payload->>'capture_id' = c.id::text "
        "WHERE c.id = %s::uuid AND c.user_id = %s",
        (capture_id, user_id),
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "capture_not_found"}
        )

    att_rows = ms.fetch_all(
        "SELECT id, attachment_type, mime_type, size_bytes, original_filename, "
        "processing_status, created_at FROM capture_attachments "
        "WHERE capture_id = %s::uuid AND user_id = %s ORDER BY created_at",
        (capture_id, user_id),
    )
    tr_rows = ms.fetch_all(
        "SELECT id, attachment_id, transcript_status, transcript_text, "
        "transcript_provenance, language, confidence, created_at, updated_at "
        "FROM capture_transcripts WHERE capture_id = %s::uuid AND user_id = %s "
        "ORDER BY created_at",
        (capture_id, user_id),
    )
    attachments = [
        CaptureAttachmentSummary(
            id=str(r["id"]),
            attachment_type=r["attachment_type"],
            mime_type=r["mime_type"],
            size_bytes=int(r["size_bytes"]),
            original_filename=r.get("original_filename"),
            processing_status=r["processing_status"],
            created_at=r["created_at"],
        )
        for r in att_rows
    ]
    transcripts = [_transcript_row_to_summary(r) for r in tr_rows]
    detail = CaptureDetail(
        id=str(row["id"]),
        status=row["status"],
        capture_type=row["capture_type"],
        title=row.get("title"),
        text=row.get("text"),
        url=row.get("url"),
        tags=sorted(row["tags"]) if row.get("tags") is not None else None,
        note_id=str(row["note_id"]) if row.get("note_id") is not None else None,
        source_channel=row["source_channel"],
        last_error=row.get("last_error"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        captured_at=row.get("captured_at"),
        indexed_at=row.get("indexed_at"),
        in_chat=row["in_chat"],
        recall_state=row["recall_state"],
        pinned=row.get("pinned_at") is not None,
        learned_at=row.get("learned_at"),
        attachments=attachments,
        transcripts=transcripts,
    )
    detail.learn_status = learn_status(row, current_text=capture_recall_text(detail))
    if with_links:
        detail.links = _link_summaries(ms, user_id=user_id, capture_id=capture_id)
        detail.links_pending = links_pending(ms, user_id=user_id, capture_id=capture_id)
    return detail


# ── Links saved in a note (LUM-1102) ──────────────────────────────────

#: A ``waiting`` row with no pending or running job and no write for this long is a dead
#: job (Lumogis failed, never the site): the detail reads it ``not_read/failed``.
DEAD_GRACE_SECONDS = 120

#: Reasons "Read the page" may try again. ``privacy_level`` only while the level allows
#: online lookups now; ``private_link`` reads once on the member's own press.
RETRYABLE = frozenset(
    {
        "unreachable",
        "error_page",
        "bot_challenge",
        "busy",
        "privacy_level",
        "failed",
        "private_link",
    }
)

_LINK_COLUMNS = (
    "id, url, position, state, reason, page_title, page_site, page_published, "
    "member_asked, recall_state, updated_at"
)


def _link_rows(ms: MetadataStore, *, user_id: str, capture_id: str) -> list[dict]:
    """The note's link rows in ``position`` order (never the page text)."""
    return ms.fetch_all(
        f"SELECT {_LINK_COLUMNS} FROM capture_links "
        "WHERE capture_id = %s::uuid AND user_id = %s ORDER BY position",
        (capture_id, user_id),
    )


def links_pending(ms: MetadataStore, *, user_id: str, capture_id: str) -> bool:
    """A ``note_links`` job for this note is pending or running (clients poll on it)."""
    row = ms.fetch_one(
        # SCOPE-EXEMPT: user_batch_jobs is queue state, bound by member and note id.
        "SELECT EXISTS (SELECT 1 FROM user_batch_jobs "
        "WHERE user_id = %s AND kind = 'note_links' AND payload->>'capture_id' = %s "
        "AND status IN ('pending', 'running')) AS p",
        (user_id, capture_id),
    )
    return bool(row and row.get("p"))


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _link_summary(
    row: dict, *, lookups_allowed: bool, job_alive: bool, now: Optional[datetime] = None
) -> CaptureLinkSummary:
    """One link row as the member sees it. The one place the retry rule lives.

    A ``waiting`` row reads ``not_read/failed`` when no job for the note is pending or
    running and the row is older than :data:`DEAD_GRACE_SECONDS`. Clients never work out
    ``can_retry`` themselves.
    """
    state, reason = row["state"], row.get("reason")
    if state == "waiting" and not job_alive:
        age = (now or datetime.now(timezone.utc)) - _aware(row["updated_at"])
        if age.total_seconds() > DEAD_GRACE_SECONDS:
            state, reason = "not_read", "failed"
    can_retry = state == "not_read" and reason in RETRYABLE
    if can_retry and reason == "privacy_level":
        can_retry = lookups_allowed
    return CaptureLinkSummary(
        id=str(row["id"]),
        url=row["url"],
        state=state,
        reason=reason if state == "not_read" else None,
        page_title=row.get("page_title") if state == "read" else None,
        page_site=row.get("page_site") if state == "read" else None,
        page_published=row.get("page_published") if state == "read" else None,
        can_retry=can_retry,
    )


def _link_summaries(
    ms: MetadataStore, *, user_id: str, capture_id: str
) -> list[CaptureLinkSummary]:
    rows = _link_rows(ms, user_id=user_id, capture_id=capture_id)
    if not rows:
        return []
    job_alive = links_pending(ms, user_id=user_id, capture_id=capture_id)
    lookups_allowed = True
    if any(r["state"] == "not_read" and r.get("reason") == "privacy_level" for r in rows):
        from models.privacy_mode import OutboundUse  # noqa: PLC0415 - rare path

        from services import privacy_mode

        lookups_allowed = privacy_mode.allows(user_id, OutboundUse.ONLINE_LOOKUP)
    return [_link_summary(r, lookups_allowed=lookups_allowed, job_alive=job_alive) for r in rows]


def mark_link_points_due(ms: MetadataStore, *, user_id: str, capture_id: str) -> None:
    """Page points no longer match the note's chat switch; the next sync fixes them."""
    ms.execute(
        "UPDATE capture_links SET recall_state = 'catching_up' "
        "WHERE capture_id = %s::uuid AND user_id = %s",
        (capture_id, user_id),
    )


#: The notes search arms. A constant: the search words only ever travel as parameters.
#: The last arm (LUM-1102) matches the title and words of pages read from the note's links.
#: It sits **inside** the outer parenthesis: appended after it, ``AND (…) OR EXISTS`` would
#: return other members' notes. Its first ``%s`` is a boolean, true only for a term of at
#: least 3 characters (a shorter one has no trigram, so the arm would scan every page).
_SEARCH_FILTER = (
    " AND (c.title ILIKE %s ESCAPE '\\' OR c.text ILIKE %s ESCAPE '\\'"
    " OR c.url ILIKE %s ESCAPE '\\'"
    " OR EXISTS (SELECT 1 FROM capture_transcripts t"
    " WHERE t.capture_id = c.id AND t.user_id = c.user_id"
    " AND t.transcript_status = 'complete' AND t.transcript_text ILIKE %s ESCAPE '\\')"
    " OR (%s AND c.id IN (SELECT l.capture_id FROM capture_links l"
    " WHERE l.state = 'read' AND l.user_id = %s"
    " AND (l.page_title ILIKE %s ESCAPE '\\' OR l.page_text ILIKE %s ESCAPE '\\'))))"
)

#: A search term needs this many characters before the page arm runs (trigram index).
_PAGE_SEARCH_MIN_CHARS = 3


def list_captures(
    ms: MetadataStore,
    *,
    user_id: str,
    scope: Optional[Literal["personal", "shared", "system"]],
    limit: int,
    offset: int,
    status_filter: Optional[list[str]] = None,
    q: Optional[str] = None,
    edited_since: Optional[datetime] = None,
    exclude_tag: Optional[str] = None,
    in_chat_only: bool = False,
    any_text: Optional[Sequence[str]] = None,
) -> tuple[list[CaptureListItem], int]:
    """List captures for user. MVP: no ``scope`` column — only *personal* rows exist.

    ``status_filter`` (LUM-606) restricts to the given statuses; ``None`` returns all
    (the inbox passes ``["pending", "failed"]``). Values are parameterised via
    ``status = ANY(%s)`` — never interpolated.

    ``q`` keeps notes whose title, text, url, a complete transcript or (for a term of
    3+ characters) the title or words of a page read from one of its links contains it
    (part of a word, any case). LIKE wildcards in ``q`` match literally. Order
    with and without ``q``: pinned first, then newest edit.

    For an agent run (LUM-1201): ``edited_since`` keeps notes edited at or after it and
    orders by the edit alone (no pinned ones on top), ``exclude_tag`` leaves out notes with
    that tag, ``in_chat_only`` keeps the notes the member lets the AI use, ``any_text``
    keeps notes whose title, text or a complete transcript holds any one of the strings.
    """
    if scope is None:
        scope = "personal"
    if scope == "personal":
        where = "c.user_id = %s"
        params: tuple[Any, ...] = (user_id,)
    elif scope in ("shared", "system"):
        # No shared/system capture rows in MVP (no scope column) — empty list.
        return [], 0
    else:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_scope"},
        )

    if status_filter:
        where += " AND c.status = ANY(%s)"
        params = (*params, list(status_filter))

    if q:
        where += _SEARCH_FILTER
        pattern = f"%{escape_like(q)}%"
        params = (
            *params,
            pattern,
            pattern,
            pattern,
            pattern,
            len(q.strip()) >= _PAGE_SEARCH_MIN_CHARS,
            user_id,
            pattern,
            pattern,
        )

    if any_text:
        patterns = [f"%{escape_like(t)}%" for t in any_text]
        where += (
            " AND (c.title ILIKE ANY(%s) OR c.text ILIKE ANY(%s)"
            " OR EXISTS (SELECT 1 FROM capture_transcripts t"
            " WHERE t.capture_id = c.id AND t.user_id = c.user_id"
            " AND t.transcript_status = 'complete' AND t.transcript_text ILIKE ANY(%s)))"
        )
        params = (*params, patterns, patterns, patterns)

    if edited_since is not None:
        where += " AND c.updated_at >= %s"
        params = (*params, edited_since)
    if exclude_tag:
        # ``tags`` can be NULL, and ``NOT (x = ANY(NULL))`` is not true.
        where += " AND NOT (%s = ANY(COALESCE(c.tags, ARRAY[]::text[])))"
        params = (*params, exclude_tag)
    if in_chat_only:
        where += " AND c.in_chat"
    order = "c.updated_at DESC, c.id DESC"
    if edited_since is None:
        order = f"(c.pinned_at IS NULL), {order}"

    total_row = ms.fetch_one(
        f"SELECT COUNT(*) AS c FROM captures c WHERE {where}",
        params,
    )
    total = int(total_row["c"]) if total_row else 0

    rows = ms.fetch_all(
        "SELECT c.*, "
        "(SELECT COUNT(*) FROM capture_attachments a "
        " WHERE a.capture_id = c.id) AS attachment_count, "
        "(SELECT COUNT(*) FROM capture_transcripts t "
        " WHERE t.capture_id = c.id) AS transcript_count, "
        # The card's page title is the first *read* link, so it agrees with the editor.
        "(SELECT l.page_title FROM capture_links l WHERE l.capture_id = c.id "
        " AND l.user_id = c.user_id AND l.state = 'read' "
        " ORDER BY l.position LIMIT 1) AS link_page_title, "
        # A mark only when no link was read and one failed for a reason other than the
        # privacy level: at Local only no card carries a mark.
        "(NOT EXISTS (SELECT 1 FROM capture_links l WHERE l.capture_id = c.id "
        " AND l.user_id = c.user_id AND l.state = 'read') "
        " AND EXISTS (SELECT 1 FROM capture_links l WHERE l.capture_id = c.id "
        " AND l.user_id = c.user_id AND l.state = 'not_read' "
        " AND l.reason <> 'privacy_level')) AS link_not_read "
        f"FROM captures c WHERE {where} "
        f"ORDER BY {order} LIMIT %s OFFSET %s",
        (*params, limit, offset),
    )
    items = [
        CaptureListItem(
            id=str(r["id"]),
            status=r["status"],
            capture_type=r["capture_type"],
            title=r.get("title"),
            text=r.get("text"),
            url=r.get("url"),
            last_error=r.get("last_error"),
            in_chat=r["in_chat"],
            recall_state=r["recall_state"],
            pinned=r.get("pinned_at") is not None,
            learned=r.get("learned_at") is not None,
            attachment_count=int(r["attachment_count"]),
            transcript_count=int(r["transcript_count"]),
            link_page_title=r.get("link_page_title"),
            link_not_read=bool(r.get("link_not_read")),
            created_at=r["created_at"],
            updated_at=r["updated_at"],
        )
        for r in rows
    ]
    return items, total


def _merge_patch_fields(
    row: dict,
    body: CapturePatchRequest,
) -> tuple[Optional[str], Optional[str], Optional[str], Optional[list[str]], str]:
    """Apply a PATCH body to ``row`` and validate the result.

    Fields absent from the body keep ``row``'s value. Returns
    ``(text, title, url, tags, capture_type)``.
    """
    fields_set = body.model_fields_set
    if "text" in fields_set:
        text = _normalize_text(body.text)
    else:
        text = row.get("text")
    if "url" in fields_set:
        url = _normalize_text(body.url)
    else:
        url = row.get("url")
    if "title" in fields_set:
        title = _normalize_text(body.title)
    else:
        title = row.get("title")
    if "tags" in fields_set:
        tags = list(body.tags) if body.tags is not None else row.get("tags")
    else:
        tags = row.get("tags")
    if tags is not None:
        tags = list(tags)

    if url:
        _validate_url(str(url))

    t_norm = _normalize_text(text) if isinstance(text, str) else text
    u_norm = _normalize_text(url) if isinstance(url, str) else url

    # ``derive_capture_type`` only knows text/url/mixed; a photo or voice capture
    # stays one when its words change. The type is re-derived only when words or a
    # link appear or disappear: otherwise a pin, a tick or the chat switch on a
    # ``mixed`` note with a photo would change the type, which moves its edit time.
    same_shape = (bool(t_norm), bool(u_norm)) == (bool(row.get("text")), bool(row.get("url")))
    if row.get("capture_type") in ("photo", "voice") or same_shape:
        capture_type = row["capture_type"]
    else:
        capture_type = derive_capture_type(text=t_norm, url=u_norm)
    return t_norm, title, u_norm, tags, capture_type


def _update_capture_fields(
    ms: MetadataStore,
    *,
    user_id: str,
    capture_id: str,
    row: dict,
    body: CapturePatchRequest,
) -> None:
    t_norm, title, u_norm, tags, capture_type = _merge_patch_fields(row, body)
    ms.execute(
        "UPDATE captures SET text = %s, title = %s, url = %s, tags = %s, capture_type = %s "
        "WHERE id = %s::uuid AND user_id = %s",
        (t_norm, title, u_norm, tags, capture_type, capture_id, user_id),
    )


def _set_pinned(
    ms: MetadataStore, *, user_id: str, capture_id: str, row: dict, pinned: bool
) -> None:
    """Pin or unpin. Pinning a pinned note keeps its ``pinned_at``."""
    if (row.get("pinned_at") is not None) == pinned:
        return
    ms.execute(
        "UPDATE captures SET pinned_at = CASE WHEN %s THEN now() ELSE NULL END "
        "WHERE id = %s::uuid AND user_id = %s",
        (pinned, capture_id, user_id),
    )


def _touch_capture(ms: MetadataStore, *, user_id: str, capture_id: str) -> None:
    """An added or removed attachment is an edit of the note."""
    ms.execute(
        "UPDATE captures SET updated_at = now() WHERE id = %s::uuid AND user_id = %s",
        (capture_id, user_id),
    )


def mark_recall_due(ms: MetadataStore, *, user_id: str, capture_id: str) -> None:
    """Chat no longer matches this note; the next sync (or sweep) fixes it."""
    ms.execute(
        "UPDATE captures SET recall_state = 'catching_up', recall_next_at = now() "
        "WHERE id = %s::uuid AND user_id = %s",
        (capture_id, user_id),
    )


def lock_capture_row(ms: MetadataStore, *, user_id: str, capture_id: str) -> Optional[dict]:
    """``SELECT … FOR UPDATE`` the caller's capture, or ``None``. Needs a transaction."""
    return ms.fetch_one(
        "SELECT * FROM captures WHERE id = %s::uuid AND user_id = %s FOR UPDATE",
        (capture_id, user_id),
    )


def _lock_capture(ms: MetadataStore, *, user_id: str, capture_id: str) -> dict:
    """:func:`lock_capture_row`, or 404."""
    row = lock_capture_row(ms, user_id=user_id, capture_id=capture_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "capture_not_found"}
        )
    return row


def forget_share_wish(ms: MetadataStore, *, user_id: str, note_id: str) -> None:
    """The member shared or unshared the note, so "share it when it has words" is over."""
    ms.execute(
        "UPDATE captures SET share_when_ready = FALSE "
        # Compared as text: this runs before the route has checked that it is an id.
        "WHERE note_id::text = %s AND user_id = %s AND share_when_ready",
        (note_id.lower(), user_id),
    )


def patch_capture(
    ms: MetadataStore,
    *,
    user_id: str,
    capture_id: str,
    body: CapturePatchRequest,
) -> bool:
    """Save an edit of any note. Returns ``True`` when ``in_chat`` changed.

    Merge and validation run against the locked row, never an earlier read. No
    embedding here: the caller syncs recall after this commits.
    """
    try:
        UUID(capture_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "capture_not_found"}
        ) from exc

    switched = False
    with ms.transaction():
        locked = _lock_capture(ms, user_id=user_id, capture_id=capture_id)
        before = capture_recall_text(
            get_capture(ms, user_id=user_id, capture_id=capture_id, with_links=False)
        )
        _update_capture_fields(ms, user_id=user_id, capture_id=capture_id, row=locked, body=body)
        if "in_chat" in body.model_fields_set:
            switched = bool(locked["in_chat"]) != body.in_chat
            ms.execute(
                "UPDATE captures SET in_chat = %s, older_note_offer = FALSE "
                "WHERE id = %s::uuid AND user_id = %s",
                (body.in_chat, capture_id, user_id),
            )
            if not body.in_chat:
                ms.execute(
                    # Taken out of chat means not shared, also not later by itself (LUM-891).
                    "UPDATE captures SET share_when_ready = FALSE "
                    "WHERE id = %s::uuid AND user_id = %s",
                    (capture_id, user_id),
                )
        if "pinned" in body.model_fields_set:
            _set_pinned(
                ms, user_id=user_id, capture_id=capture_id, row=locked, pinned=bool(body.pinned)
            )
        after = capture_recall_text(
            get_capture(ms, user_id=user_id, capture_id=capture_id, with_links=False)
        )
        if switched or before != after:
            mark_recall_due(ms, user_id=user_id, capture_id=capture_id)
        if switched:
            # Page points follow the note's chat switch (out of chat: deleted; back in:
            # rewritten by the same sync).
            mark_link_points_due(ms, user_id=user_id, capture_id=capture_id)
    return switched


def _attachment_row_to_summary(row: dict) -> CaptureAttachmentSummary:
    return CaptureAttachmentSummary(
        id=str(row["id"]),
        attachment_type=row["attachment_type"],
        mime_type=row["mime_type"],
        size_bytes=int(row["size_bytes"]),
        original_filename=row.get("original_filename"),
        processing_status=row["processing_status"],
        created_at=row["created_at"],
    )


def _transcript_row_to_summary(row: dict) -> CaptureTranscriptSummary:
    return CaptureTranscriptSummary(
        id=str(row["id"]),
        attachment_id=str(row["attachment_id"]),
        transcript_status=row["transcript_status"],
        transcript_text=row.get("transcript_text"),
        transcript_provenance=row["transcript_provenance"],
        language=row.get("language"),
        confidence=float(row["confidence"]) if row.get("confidence") is not None else None,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _next_capture_type_for_new_attachment(
    current: str,
    *,
    has_text: bool,
    has_url: bool,
    attachment_kind: Literal["image", "audio"],
) -> str:
    has_ur = has_text or has_url
    if current == "text" and not has_ur:
        current = ""  # an empty note has no kind yet (ADR 324 §8)
    if attachment_kind == "image":
        if current in ("voice", "mixed"):
            return "mixed"
        if current == "photo":
            return "photo"
        if has_ur or current in ("text", "url"):
            return "mixed"
        return "photo"
    if current in ("photo", "mixed"):
        return "mixed"
    if current == "voice":
        return "voice"
    if has_ur or current in ("text", "url"):
        return "mixed"
    return "voice"


def add_capture_attachment(
    ms: MetadataStore,
    *,
    user_id: str,
    capture_id: str,
    content: bytes,
    mime_type: str | None,
    original_filename: str | None,
    client_attachment_id: str | None,
) -> tuple[CaptureAttachmentSummary, int]:
    """Persist attachment metadata + bytes. Returns (summary, http status).

    Idempotent replay (same ``client_attachment_id`` for this capture and
    user) returns **200** with the existing row (plan §12.4).
    """
    try:
        UUID(capture_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "capture_not_found"},
        ) from exc

    cap = ms.fetch_one(
        "SELECT * FROM captures WHERE id = %s::uuid AND user_id = %s",
        (capture_id, user_id),
    )
    if cap is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "capture_not_found"}
        )

    lc = client_attachment_id.strip() if client_attachment_id else None
    if lc:
        try:
            UUID(lc)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"error": "invalid_client_attachment_id"},
            ) from exc
        existing = ms.fetch_one(
            # SCOPE-EXEMPT: capture_attachments rows are per-user; table has no scope column.
            "SELECT id, attachment_type, mime_type, size_bytes, original_filename, "
            "processing_status, created_at FROM capture_attachments "
            "WHERE user_id = %s AND capture_id = %s::uuid AND client_attachment_id = %s",
            (user_id, capture_id, lc),
        )
        if existing is not None:
            return _attachment_row_to_summary(existing), status.HTTP_200_OK

    if not mime_type or not str(mime_type).strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "missing_content_type"},
        )

    try:
        kind, mime_norm = media_storage.classify_inbound_mime(mime_type)
        media_storage.validate_attachment(mime_norm, len(content), kind)
        leaf = media_storage.leaf_filename_for_mime(mime_norm)
    except media_storage.MimeNotAllowedError as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail={"error": "mime_type_not_allowed", "mime_type": exc.mime_type},
        ) from exc
    except media_storage.FileTooLargeError as exc:
        raise HTTPException(
            status_code=getattr(status, "HTTP_413_CONTENT_TOO_LARGE", 413),
            detail={"error": "file_too_large", "limit_bytes": exc.limit_bytes},
        ) from exc

    attachment_id = str(uuid4())
    storage_key = f"{user_id}/{capture_id}/{attachment_id}/{leaf}"
    disk_path = media_storage.safe_attachment_path(user_id, capture_id, attachment_id, leaf)

    disk_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        disk_path.write_bytes(content)
    except OSError as exc:
        _log.exception("attachment write failed capture_id=%s", capture_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"error": "attachment_write_failed"},
        ) from exc

    sha256_hex = hashlib.sha256(content).hexdigest()

    try:
        ins = ms.fetch_one(
            "INSERT INTO capture_attachments (id, capture_id, user_id, attachment_type, "
            "storage_key, original_filename, mime_type, size_bytes, sha256, processing_status, "
            "client_attachment_id) "
            "VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s, %s, 'stored', %s) "
            "ON CONFLICT (user_id, capture_id, client_attachment_id) "
            "WHERE client_attachment_id IS NOT NULL DO NOTHING "
            "RETURNING id, attachment_type, mime_type, size_bytes, original_filename, "
            "processing_status, created_at",
            (
                attachment_id,
                capture_id,
                user_id,
                kind,
                storage_key,
                original_filename,
                mime_norm,
                len(content),
                sha256_hex,
                lc,
            ),
        )
    except Exception:
        try:
            disk_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    if ins is None and lc:
        # A concurrent upload with the same client_attachment_id won the unique
        # index: drop the file this request wrote and answer as a replay.
        try:
            disk_path.unlink(missing_ok=True)
        except OSError:
            pass
        existing = ms.fetch_one(
            # SCOPE-EXEMPT: capture_attachments rows are per-user; table has no scope column.
            "SELECT id, attachment_type, mime_type, size_bytes, original_filename, "
            "processing_status, created_at FROM capture_attachments "
            "WHERE user_id = %s AND capture_id = %s::uuid AND client_attachment_id = %s",
            (user_id, capture_id, lc),
        )
        if existing is not None:
            return _attachment_row_to_summary(existing), status.HTTP_200_OK
    if ins is None:
        try:
            disk_path.unlink(missing_ok=True)
        except OSError:
            pass
        _log.error("attachment insert returned no row capture_id=%s", capture_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"error": "attachment_insert_failed"},
        )

    has_text = bool(_normalize_text(cap.get("text")))
    has_url = bool(_normalize_text(cap.get("url")))
    next_type = _next_capture_type_for_new_attachment(
        cap["capture_type"],
        has_text=has_text,
        has_url=has_url,
        attachment_kind=kind,
    )
    if next_type != cap["capture_type"]:
        ms.execute(
            "UPDATE captures SET capture_type = %s WHERE id = %s::uuid AND user_id = %s",
            (next_type, capture_id, user_id),
        )

    # No transaction around the upload: a failure here only leaves the note in
    # its old place on the notes page, so the stored attachment is still a success.
    try:
        _touch_capture(ms, user_id=user_id, capture_id=capture_id)
    except Exception:
        _log.warning("attachment added; edit time not moved capture_id=%s", capture_id)

    return _attachment_row_to_summary(ins), status.HTTP_201_CREATED


def get_attachment_download(
    ms: MetadataStore,
    *,
    user_id: str,
    capture_id: str,
    attachment_id: str,
) -> tuple[Path, str, str]:
    """Resolve attachment on disk. Raises ``HTTPException`` for 404 paths."""
    try:
        UUID(capture_id)
        UUID(attachment_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "attachment_not_found"},
        ) from exc

    row = ms.fetch_one(
        "SELECT storage_key, mime_type, original_filename FROM capture_attachments "
        "WHERE id = %s::uuid AND capture_id = %s::uuid AND user_id = %s",
        (attachment_id, capture_id, user_id),
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "attachment_not_found"}
        )

    try:
        path = media_storage.resolve_storage_key_file(str(row["storage_key"]))
    except ValueError as exc:
        _log.warning("attachment download: bad storage_key %r: %s", row["storage_key"], exc)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "attachment_not_found"},
        ) from exc

    dl_name = row.get("original_filename") or path.name
    return path, str(row["mime_type"]), dl_name


def delete_capture_attachment(
    ms: MetadataStore,
    *,
    user_id: str,
    capture_id: str,
    attachment_id: str,
) -> None:
    try:
        UUID(capture_id)
        UUID(attachment_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "attachment_not_found"},
        ) from exc

    cap = ms.fetch_one(
        "SELECT status FROM captures WHERE id = %s::uuid AND user_id = %s",
        (capture_id, user_id),
    )
    if cap is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "capture_not_found"}
        )

    row = ms.fetch_one(
        "SELECT storage_key, attachment_type FROM capture_attachments "
        "WHERE id = %s::uuid AND capture_id = %s::uuid AND user_id = %s",
        (attachment_id, capture_id, user_id),
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "attachment_not_found"}
        )

    try:
        media_storage.unlink_storage_file(str(row["storage_key"]))
    except (OSError, ValueError) as exc:
        _log.warning("attachment delete: unlink failed: %s", exc)

    with ms.transaction():
        _lock_capture(ms, user_id=user_id, capture_id=capture_id)
        ms.execute(
            "DELETE FROM capture_attachments "
            "WHERE id = %s::uuid AND capture_id = %s::uuid AND user_id = %s",
            (attachment_id, capture_id, user_id),
        )
        _touch_capture(ms, user_id=user_id, capture_id=capture_id)
        if row["attachment_type"] == "audio":
            # Its transcript leaves the recall text. The route syncs at once; the
            # admin data check does not, so there the sweep follows.
            mark_recall_due(ms, user_id=user_id, capture_id=capture_id)


def _is_transcribable_audio_attachment(row: dict) -> bool:
    if row.get("attachment_type") != "audio":
        return False
    mime = str(row.get("mime_type") or "").split(";", maxsplit=1)[0].strip().lower()
    try:
        kind, _ = media_storage.classify_inbound_mime(mime)
    except media_storage.MimeNotAllowedError:
        return False
    return kind == "audio"


def _latest_transcript_for_attachment(
    ms: MetadataStore,
    *,
    user_id: str,
    capture_id: str,
    attachment_id: str,
) -> dict | None:
    return ms.fetch_one(
        "SELECT id, attachment_id, transcript_status, transcript_text, transcript_provenance, "
        "language, confidence, error, provider, model, created_at, updated_at, capture_id, user_id "
        "FROM capture_transcripts WHERE attachment_id = %s::uuid AND capture_id = %s::uuid "
        "AND user_id = %s ORDER BY created_at DESC LIMIT 1",
        (attachment_id, capture_id, user_id),
    )


def _transcript_complete_nonempty(row: dict | None) -> bool:
    if row is None:
        return False
    if row.get("transcript_status") != "complete":
        return False
    return bool(_normalize_text(row.get("transcript_text")))


@dataclass(frozen=True)
class TranscribeTarget:
    attachment: dict
    transcript_row_id_to_update: str | None
    idempotent_summary: CaptureTranscriptSummary | None


def prepare_capture_transcribe(
    ms: MetadataStore,
    *,
    user_id: str,
    capture_id: str,
    attachment_id: str | None,
) -> TranscribeTarget:
    try:
        UUID(capture_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "capture_not_found"},
        ) from exc

    cap = ms.fetch_one(
        "SELECT status FROM captures WHERE id = %s::uuid AND user_id = %s",
        (capture_id, user_id),
    )
    if cap is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "capture_not_found"}
        )

    if attachment_id:
        att_id_s = attachment_id.strip()
        try:
            UUID(att_id_s)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"error": "attachment_not_found"},
            ) from exc
        att = ms.fetch_one(
            "SELECT id, attachment_type, mime_type, storage_key, original_filename, "
            "processing_status, size_bytes, created_at FROM capture_attachments "
            "WHERE id = %s::uuid AND capture_id = %s::uuid AND user_id = %s",
            (att_id_s, capture_id, user_id),
        )
        if att is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"error": "attachment_not_found"},
            )
        if not _is_transcribable_audio_attachment(att):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"error": "attachment_not_audio"},
            )
        latest = _latest_transcript_for_attachment(
            ms, user_id=user_id, capture_id=capture_id, attachment_id=att_id_s
        )
        if _transcript_complete_nonempty(latest):
            assert latest is not None
            return TranscribeTarget(att, None, _transcript_row_to_summary(latest))
        up_id = str(latest["id"]) if latest is not None else None
        return TranscribeTarget(att, up_id, None)

    audios = ms.fetch_all(
        "SELECT id, attachment_type, mime_type, storage_key, original_filename, "
        "processing_status, size_bytes, created_at FROM capture_attachments "
        "WHERE capture_id = %s::uuid AND user_id = %s AND attachment_type = 'audio' "
        "ORDER BY created_at ASC",
        (capture_id, user_id),
    )
    audios = [a for a in audios if _is_transcribable_audio_attachment(a)]
    if not audios:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "capture_no_pending_audio"},
        )
    for att in audios:
        aid = str(att["id"])
        latest = _latest_transcript_for_attachment(
            ms, user_id=user_id, capture_id=capture_id, attachment_id=aid
        )
        if _transcript_complete_nonempty(latest):
            continue
        up_id = str(latest["id"]) if latest is not None else None
        return TranscribeTarget(att, up_id, None)

    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail={"error": "capture_no_pending_audio"},
    )


def finish_capture_transcribe(
    ms: MetadataStore,
    *,
    user_id: str,
    capture_id: str,
    attachment_id: str,
    transcript_row_id_to_update: str | None,
    result: TranscriptionResult | None,
    failed: bool,
    error_message: str | None = None,
) -> CaptureTranscriptSummary:
    if failed or result is None:
        status_t: Literal["failed", "complete"] = "failed"
        text: str | None = None
        provider = result.provider if result else None
        model = result.model if result else None
        language = result.language if result else None
        conf = None
        err = error_message or "transcription_failed"
    else:
        body_text = _normalize_text(result.text)
        if not body_text:
            status_t = "failed"
            text = None
            provider = result.provider
            model = result.model
            language = result.language
            conf = None
            err = "stt_empty_transcript"
        else:
            status_t = "complete"
            text = body_text
            provider = result.provider
            model = result.model
            language = result.language
            conf = None
            err = None

    if transcript_row_id_to_update:
        ms.execute(
            "UPDATE capture_transcripts SET provider = %s, model = %s, transcript_text = %s, "
            "transcript_status = %s, language = %s, confidence = %s, error = %s "
            "WHERE id = %s::uuid AND user_id = %s",
            (
                provider,
                model,
                text,
                status_t,
                language,
                conf,
                err,
                transcript_row_id_to_update,
                user_id,
            ),
        )
        row = ms.fetch_one(
            "SELECT id, attachment_id, transcript_status, transcript_text, transcript_provenance, "
            "language, confidence, created_at, updated_at FROM capture_transcripts "
            "WHERE id = %s::uuid AND user_id = %s",
            (transcript_row_id_to_update, user_id),
        )
    else:
        row = ms.fetch_one(
            "INSERT INTO capture_transcripts "
            "(capture_id, attachment_id, user_id, provider, model, "
            "transcript_text, transcript_status, transcript_provenance, "
            "language, confidence, error) "
            "VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s, %s, 'server_stt', %s, %s, %s) "
            "RETURNING id, attachment_id, transcript_status, transcript_text, "
            "transcript_provenance, "
            "language, confidence, created_at, updated_at",
            (
                capture_id,
                attachment_id,
                user_id,
                provider,
                model,
                text,
                status_t,
                language,
                conf,
                err,
            ),
        )
    if row is None:
        _log.error("transcript persist returned no row attachment_id=%s", attachment_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"error": "transcript_persist_failed"},
        )
    if status_t == "complete":
        mark_recall_due(ms, user_id=user_id, capture_id=capture_id)
    return _transcript_row_to_summary(row)


def read_transcribe_audio_bytes(attachment_row: dict) -> tuple[bytes, str]:
    """Load bytes and MIME from disk using ``storage_key``. Raises ``HTTPException``."""
    try:
        path = media_storage.resolve_storage_key_file(str(attachment_row["storage_key"]))
    except ValueError as exc:
        _log.warning("transcribe: bad storage_key %r: %s", attachment_row.get("storage_key"), exc)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "attachment_not_found"},
        ) from exc
    if not path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "attachment_blob_missing"},
        )
    return path.read_bytes(), str(attachment_row["mime_type"])


def _persist_transcript_once(
    ms: MetadataStore,
    *,
    user_id: str,
    capture_id: str,
    attachment_id: str,
    result: TranscriptionResult | None,
    error_message: str | None = None,
) -> CaptureTranscriptSummary:
    """Store one attachment's transcript under the capture lock.

    The automatic run and a manual retry can both reach speech-to-text for one
    recording; a completed transcript wins, so recall never holds it twice.
    """
    with ms.transaction():
        _lock_capture(ms, user_id=user_id, capture_id=capture_id)
        attachment = ms.fetch_one(
            "SELECT 1 AS x FROM capture_attachments "
            "WHERE id = %s::uuid AND capture_id = %s::uuid AND user_id = %s",
            (attachment_id, capture_id, user_id),
        )
        if attachment is None:  # removed while speech-to-text ran
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail={"error": "attachment_not_found"}
            )
        latest = _latest_transcript_for_attachment(
            ms, user_id=user_id, capture_id=capture_id, attachment_id=attachment_id
        )
        if _transcript_complete_nonempty(latest):
            return _transcript_row_to_summary(latest)
        return finish_capture_transcribe(
            ms,
            user_id=user_id,
            capture_id=capture_id,
            attachment_id=attachment_id,
            transcript_row_id_to_update=str(latest["id"]) if latest is not None else None,
            result=result,
            failed=result is None,
            error_message=error_message,
        )


def transcribe_attachment(
    ms: MetadataStore,
    *,
    user_id: str,
    capture_id: str,
    attachment_id: str | None,
) -> CaptureTranscriptSummary:
    """Transcribe one audio attachment and store the result. Blocking.

    Raises ``SttDisabled`` / ``SttValidationError`` / ``SttProcessingError``. A
    processing error first leaves a ``failed`` row, which a retry updates.
    """
    target = prepare_capture_transcribe(
        ms, user_id=user_id, capture_id=capture_id, attachment_id=attachment_id
    )
    if target.idempotent_summary is not None:
        return target.idempotent_summary

    att_id = str(target.attachment["id"])
    audio_bytes, mime = read_transcribe_audio_bytes(target.attachment)
    try:
        result = transcribe_blob(audio_bytes, mime_type=mime, language=None, user_id=user_id)
    except SttProcessingError as exc:
        try:
            _persist_transcript_once(
                ms,
                user_id=user_id,
                capture_id=capture_id,
                attachment_id=att_id,
                result=None,
                error_message=exc.code,
            )
        except Exception:  # noqa: BLE001 - the speech error is the one to report
            _log.warning("transcribe: could not record failure attachment_id=%s", att_id)
        raise
    return _persist_transcript_once(
        ms, user_id=user_id, capture_id=capture_id, attachment_id=att_id, result=result
    )


def capture_recall_text(detail: CaptureDetail) -> str:
    """Deterministic bundle for ``notes.text`` + Qdrant ``summary``."""
    parts: list[str] = []
    if detail.title:
        t = _normalize_text(detail.title)
        if t:
            parts.append(t)
    if detail.text:
        t = _normalize_text(detail.text)
        if t:
            parts.append(t)
    if detail.url:
        u = _normalize_text(detail.url)
        if u:
            parts.append(f"URL: {u}")
    for tr in sorted(detail.transcripts, key=lambda x: x.created_at):
        if tr.transcript_status != "complete":
            continue
        tx = _normalize_text(tr.transcript_text)
        if tx:
            parts.append(tx)
    return "\n\n".join(parts)


# ── "Learn from this note": what it reads and how its state is told ───


#: The same cases as ``noteChecklist.ts`` (``parseChecklist``), with JavaScript's
#: meaning: lines end at ``\n`` only, ``.`` stops at ``\r``, U+2028 and U+2029, and
#: "blank" is what JavaScript ``trim()`` empties.
_CHECKLIST_ITEM_LINE = re.compile(r"- \[( |x|X)\] ?[^\r\u2028\u2029]*")
_JS_BLANK_LINE = re.compile(
    r"[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]*"
)


def is_checklist_text(text: Optional[str]) -> bool:
    """At least one non-blank line, and every non-blank line is a checklist item."""
    lines = [ln for ln in (text or "").split("\n") if not _JS_BLANK_LINE.fullmatch(ln)]
    return bool(lines) and all(
        _CHECKLIST_ITEM_LINE.fullmatch(ln.removesuffix("\r")) for ln in lines
    )


def has_learnable_words(detail: CaptureDetail) -> bool:
    """A title, a text or a complete transcript with words. A URL alone is not enough."""
    return any(
        _normalize_text(value)
        for value in (
            detail.title,
            detail.text,
            *(t.transcript_text for t in detail.transcripts if t.transcript_status == "complete"),
        )
    )


def learn_text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def learn_status(row: dict, *, current_text: str) -> LearnStatus:
    """One value from the row (with ``learn_job_status`` joined in) and the text now.

    A ``queued`` row whose job is not waiting or running (dead, missing, or done
    without moving the state on) reads ``failed``, never "learning" for ever.
    """
    state = row.get("learn_state")
    if state == "queued":
        return "learning" if row.get("learn_job_status") in ("pending", "running") else "failed"
    if state == "failed":
        return "failed"
    if row.get("learned_hash") is None:
        return "never"
    return "learned" if row["learned_hash"] == learn_text_hash(current_text) else "changed"


def learn_text(ms: MetadataStore, *, user_id: str, capture_id: str) -> Optional[str]:
    """The words Learn reads from the member's note, or ``None``.

    The text chat recall uses. ``None`` for a bad id (no SQL), a missing or another
    member's note, and a blank one.
    """
    try:
        UUID(capture_id)
    except (ValueError, TypeError, AttributeError):
        return None
    try:
        detail = get_capture(ms, user_id=user_id, capture_id=capture_id, with_links=False)
    except HTTPException:
        return None
    text = capture_recall_text(detail)
    return text if text.strip() else None


def learn_reference_time(ms: MetadataStore, *, user_id: str, capture_id: str) -> Optional[datetime]:
    """When the note was written, for "last Tuesday" in the date check. ``None`` if unknown."""
    try:
        UUID(capture_id)
    except (ValueError, TypeError, AttributeError):
        return None
    row = ms.fetch_one(
        "SELECT coalesce(captured_at, created_at) AS reference_time FROM captures "
        "WHERE id = %s::uuid AND user_id = %s",
        (capture_id, user_id),
    )
    return row.get("reference_time") if row else None


def index_capture(ms: MetadataStore, *, user_id: str, capture_id: str) -> None:
    """Retired "Add to memory": every capture is in chat on save.

    Answers 409 ``capture_indexed``. Only a ``pending``/``failed`` row that an
    older Core image wrote after a rollback is switched into chat here; the
    caller then syncs recall.

    Lumogis Web stopped calling this in LUM-977 step 2b; remove the route with the
    legacy ``status`` column (LUM-977 Later).
    """
    try:
        UUID(capture_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "capture_not_found"}
        ) from exc
    with ms.transaction():
        locked = _lock_capture(ms, user_id=user_id, capture_id=capture_id)
        if locked["status"] == "indexed":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"error": "capture_indexed"},
            )
        ms.execute(
            "UPDATE captures SET status = 'indexed', in_chat = TRUE, older_note_offer = FALSE, "
            "indexed_at = now(), last_error = NULL WHERE id = %s::uuid AND user_id = %s",
            (capture_id, user_id),
        )
        mark_recall_due(ms, user_id=user_id, capture_id=capture_id)
