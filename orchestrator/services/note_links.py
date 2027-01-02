# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Everything about a note's links between the save and recall (LUM-1102).

A note that holds a link (the shared ``url`` field, or a link typed in its text)
gets its page read by a background job about 20 seconds after the last save.
Reading is an online lookup (ADR 358): at Local only nothing is fetched.

* :func:`schedule_link_read` runs after a committed save. It writes the first
  rows itself (a few inserts, no network) and queues or pushes back the job.
* :func:`run_note_links` is the job. **One link per run**, never embeds: the
  household has one background worker, so a run does one bounded piece and
  re-enqueues itself for the next ``waiting`` link. The handler then runs the
  note's own recall sync, which embeds under the capture lock and honours the
  embedder pause.
* :func:`sync_link_points` is the **only writer of page points**.

Jobs for one note can overlap in the queue (two saves race ``enqueue_or_delay``)
but the worker is serial, so they run one after the other; every step is
idempotent (deterministic point ids, rows keyed ``(capture_id, url)``).

Imports run one way: ``routes → capture_recall → note_links → captures``. This
module never imports ``capture_recall``. No log line, job error or audit row
carries a URL, host, title or page text: class names and reason codes only.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from typing import Literal
from urllib.parse import parse_qsl
from urllib.parse import urlsplit
from uuid import UUID

from actions.audit import write_audit
from fastapi import HTTPException
from fastapi import status
from models.actions import AuditEntry
from models.api_v1 import CaptureLinkSummary
from models.privacy_mode import OutboundUse
from ports.metadata_store import MetadataStore
from rate_limit import RequestRateLimiter
from services.audit_taxonomy import NOTE_LINK_READ
from services.captures import DEAD_GRACE_SECONDS  # noqa: F401 - re-exported
from services.captures import RETRYABLE  # noqa: F401 - re-exported
from services.memory import conversation_payload
from services.memory_purge import purge_conversation_point
from services.point_ids import note_link_point_id
from services.privacy_mode import PrivacyLevelUnreadable

import config
from services import batch_queue
from services import captures
from services import link_reader
from services import privacy_mode

_log = logging.getLogger(__name__)

MAX_LINKS_READ = 3
READ_DELAY_SECONDS = 20
EXCERPT_CHARS = 1500
#: The job honours ``member_asked`` only while the press is this young, so a press whose
#: read failed (privacy unreadable, DB error, a dead job) is not consent for a later run.
MEMBER_ASKED_SECONDS = 600
#: The step shown when a turn used saved pages (they are web text, so tools are off).
LABEL_PAGES_USED = "Used pages saved in your notes"

_MAX_FOUND = 20
_MAX_URL_CHARS = 2048
_SOURCE = "lumogis_web_capture_link"

_read_limiter = RequestRateLimiter(max_requests=20, window_seconds=600)


class NoteLinksJobFailed(RuntimeError):
    """A link job failed. The message is a code only: the queue logs the traceback and
    stores ``repr(exc)``, and a database error can echo the failing row (URL, page text)."""


# ── Finding links (the server copy of noteLinks.ts ``findLinks``) ─────

#: JavaScript's ``\s``, spelled out: Python's differs (it lacks U+FEFF and adds
#: ``\x1c-\x1f`` and ``\x85``). Same approach as ``captures._JS_BLANK_LINE``.
_JS_SPACE = "\t\n\v\f\r    -     　﻿"
# Keep in step with noteLinks.ts findLinks; the case table in test_note_links.py mirrors
# noteLinks.test.ts.
_LINK_RE = re.compile(r"https?://[^" + _JS_SPACE + r"<>\"']+", re.IGNORECASE)
_TRAILING = re.compile(r"[.,;:!?)\]}'\"»]+$")


def _is_http_url(candidate: str) -> bool:
    """Stands in for ``new URL``: http(s), a host, and a port that parses."""
    try:
        parts = urlsplit(candidate)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            return False
        parts.port  # noqa: B018 - raises ValueError on an out-of-range port
    except ValueError:
        return False
    return True


def find_links(text: str | None) -> list[str]:
    """The http(s) links in ``text``, in order, de-duplicated, at most 20.

    NOTE (LUM-1102 review): like the editor, this strips a trailing ``)``, so
    ``…/Heat_(pump)`` is read as ``…/Heat_(pump``. Fixing it means changing ``noteLinks.ts``
    and this port together (keep a ``)`` when the link holds an unmatched ``(``).
    """
    out: list[str] = []
    seen: set[str] = set()
    for m in _LINK_RE.finditer(text or ""):
        candidate = _TRAILING.sub("", m.group(0))
        if not _is_http_url(candidate) or candidate in seen:
            continue
        seen.add(candidate)
        out.append(candidate)
        if len(out) >= _MAX_FOUND:
            break
    return out


def replace_links(text: str, by: str) -> str:
    """``text`` with every http(s) link replaced by ``by`` (LUM-1201).

    Unlike :func:`find_links` it takes all of them, whole: no limit of 20, and nothing is
    cut off the end of a link, so no rest of an address stays behind.
    """
    return _LINK_RE.sub(lambda _m: by, text)


def link_targets(url: str | None, text: str | None) -> list[str]:
    """The links to read: the ``url`` field first, then the text's, three at most."""
    ordered: list[str] = []
    if url and _is_http_url(url.strip()):
        ordered.append(url.strip())
    ordered.extend(find_links(text))
    out: list[str] = []
    for link in ordered:
        if len(link) > _MAX_URL_CHARS or link in out:
            continue
        out.append(link)
        if len(out) >= MAX_LINKS_READ:
            break
    return out


# ── Links that are secrets or actions ─────────────────────────────────

#: A GET 20 seconds after saving can consume a one-time or sign-in link, confirm or
#: unsubscribe something, or hand a tokenised address to its site (the CVE-2023-48307
#: class). Such links are not opened on their own, not even as the target of a redirect;
#: the member's own "Read the page" does.
#: Short keys match exactly (a prefix rule skipped ``keywords``, ``author``, ``sidebar``).
_PRIVATE_KEYS = frozenset(
    {
        "token", "access_token", "auth", "key", "apikey", "api_key", "sig", "signature",
        "code", "otp", "session", "sid", "password", "pwd", "secret", "ticket", "nonce",
        "hash", "rlkey",
    }
)  # fmt: skip
_PRIVATE_KEY_SUFFIXES = ("token", "_key")
_PRIVATE_KEY_PREFIXES = ("x-amz-", "x-goog-")
_PRIVATE_SEGMENTS = frozenset(
    {
        "unsubscribe", "confirm", "verify", "activate", "reset", "reset-password", "magic",
        "magic-link", "login", "signin", "sign-in", "auth", "oauth", "approve", "reject",
        "cancel", "download",
    }
)  # fmt: skip


def _private_segment(segment: str) -> bool:
    """A path segment that names an action: the word itself, or a short form led by it
    (``unsubscribe.php``, ``verify-email``, ``reset_password``). Long slugs that only start
    with such a word (``cancel-your-gym-membership-guide``) are articles, not actions."""
    seg = segment.lower()
    if seg in _PRIVATE_SEGMENTS:
        return True
    tokens = [t for t in re.split(r"[._-]+", seg) if t]
    return bool(tokens) and tokens[0] in _PRIVATE_SEGMENTS and len(tokens) <= 3


def looks_private(url: str) -> bool:
    """True when the address is itself a secret or a GET on it may act. A heuristic."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    for key, _value in parse_qsl(parts.query, keep_blank_values=True):
        k = key.lower()
        if (
            k in _PRIVATE_KEYS
            or k.endswith(_PRIVATE_KEY_SUFFIXES)
            or k.startswith(_PRIVATE_KEY_PREFIXES)
        ):
            return True
    if any(_private_segment(seg) for seg in parts.path.split("/") if seg):
        return True
    return parts.fragment.lower().startswith("access_token=")


# ── Privacy ───────────────────────────────────────────────────────────


def lookups_allowed(user_id: str) -> bool:
    """May this member's pages be read now? One level read; raises
    :class:`PrivacyLevelUnreadable` when the level cannot be read, so "the level says
    no" and "the level could not be read" can never disagree between two calls."""
    return privacy_mode.allows_or_raise(user_id, OutboundUse.ONLINE_LOOKUP)


# ── Scheduling (after a committed save) ───────────────────────────────


def _enqueue(ms: MetadataStore, *, user_id: str, capture_id: str, run_after: datetime) -> None:
    import services.batch_handlers  # noqa: F401, PLC0415 - registers the ``note_links`` kind
    from services.batch_handlers.note_links import NoteLinksPayload  # noqa: PLC0415

    batch_queue.enqueue_or_delay(
        user_id=user_id,
        kind="note_links",
        payload=NoteLinksPayload(capture_id=capture_id),
        match_key="capture_id",
        run_after=run_after,
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _create_first_rows(
    ms: MetadataStore, *, user_id: str, capture_id: str, urls: list[str]
) -> None:
    """The first links of a note: rows at save time, no network. Under the capture lock,
    so no position can collide with a job's reconcile (which takes the same lock)."""
    try:
        allowed: bool | None = lookups_allowed(user_id)
    except PrivacyLevelUnreadable:
        allowed = None  # the rows stay ``waiting``; the job decides
    with ms.transaction():
        if captures.lock_capture_row(ms, user_id=user_id, capture_id=capture_id) is None:
            return
        if ms.fetch_one(
            "SELECT 1 AS x FROM capture_links WHERE capture_id = %s::uuid LIMIT 1",
            (capture_id,),
        ):
            return
        for position, url in enumerate(urls):
            if allowed is False:
                state, reason = "not_read", "privacy_level"
            elif looks_private(url):
                state, reason = "not_read", "private_link"
            else:
                state, reason = "waiting", None
            ms.execute(
                "INSERT INTO capture_links (capture_id, user_id, url, position, state, reason) "
                "VALUES (%s::uuid, %s, %s, %s, %s, %s) ON CONFLICT (capture_id, url) DO NOTHING",
                (capture_id, user_id, url, position, state, reason),
            )


def schedule_link_read(ms: MetadataStore, *, user_id: str, capture_id: str) -> None:
    """After a committed save: write first-link rows, queue (or push back) the read.

    Never raises: a failed schedule is logged (capture id and exception class) and the
    next save or "Read the page" schedules again.
    """
    try:
        if not config.get_note_link_reads_enabled():
            return
        detail = captures.get_capture(ms, user_id=user_id, capture_id=capture_id, with_links=False)
        targets = link_targets(detail.url, detail.text)
        rows = captures._link_rows(ms, user_id=user_id, capture_id=capture_id)
        stored = [r["url"] for r in rows]
        if not rows and targets:
            _create_first_rows(ms, user_id=user_id, capture_id=capture_id, urls=targets)
            rows = captures._link_rows(ms, user_id=user_id, capture_id=capture_id)
            stored = [r["url"] for r in rows]
        waiting = any(r["state"] == "waiting" for r in rows)
        if stored == targets and not waiting:
            return
        _enqueue(
            ms,
            user_id=user_id,
            capture_id=capture_id,
            run_after=_now() + timedelta(seconds=READ_DELAY_SECONDS),
        )
    except Exception as exc:  # noqa: BLE001 - scheduling must never fail a save
        _log.warning(
            "note_links: schedule failed capture_id=%s error=%s", capture_id, type(exc).__name__
        )


def _not_found(code: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"error": code})


def request_read(
    ms: MetadataStore, *, user_id: str, capture_id: str, link_id: str
) -> Literal["queued", "nothing_to_read", "privacy_level"]:
    """ "Read the page" for **one** link: the member's own choice, like opening it in a
    browser. Sets ``member_asked`` on that row only, so retrying one site never opens the
    private-looking link beside it. 404 for a missing note or link (or another member's).
    Raises :class:`PrivacyLevelUnreadable` when the level cannot be read."""
    for raw, code in ((capture_id, "capture_not_found"), (link_id, "link_not_found")):
        try:
            UUID(raw)
        except ValueError as exc:
            raise _not_found(code) from exc
    # Canonical form: the queue payload and links_pending compare the id as text.
    capture_id = str(UUID(capture_id))
    if not config.get_note_link_reads_enabled():
        return "nothing_to_read"
    with ms.transaction():
        if captures.lock_capture_row(ms, user_id=user_id, capture_id=capture_id) is None:
            raise _not_found("capture_not_found")
        row = next(
            (
                r
                for r in captures._link_rows(ms, user_id=user_id, capture_id=capture_id)
                if str(r["id"]) == str(UUID(link_id))
            ),
            None,
        )
        if row is None:
            raise _not_found("link_not_found")
        allowed = lookups_allowed(user_id)
        if not allowed:
            return "privacy_level"
        summary = captures._link_summary(
            row,
            lookups_allowed=allowed,
            job_alive=captures.links_pending(ms, user_id=user_id, capture_id=capture_id),
        )
        if not summary.can_retry:
            return "nothing_to_read"
        ms.execute(
            "UPDATE capture_links SET state = 'waiting', reason = NULL, page_title = NULL, "
            "page_site = NULL, page_published = NULL, page_text = NULL, read_at = NULL, "
            "member_asked = true, updated_at = now() "
            "WHERE id = %s::uuid AND capture_id = %s::uuid AND user_id = %s",
            (str(row["id"]), capture_id, user_id),
        )
        _enqueue(ms, user_id=user_id, capture_id=capture_id, run_after=_now())
    return "queued"


def link_summaries(ms: MetadataStore, *, user_id: str, capture_id: str) -> list[CaptureLinkSummary]:
    return captures._link_summaries(ms, user_id=user_id, capture_id=capture_id)


# ── Page points ───────────────────────────────────────────────────────


def _host_of(url: str) -> str:
    # NOTE (LUM-1102 review): this is the saved link's host, not the page's final host after
    # redirects (a short link reads "bit.ly"). The final host is not stored; storing it would
    # need a column. Later: label the page point with ``page_site`` or the final host.
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        host = ""
    return host.removeprefix("www.")[:253]


def _link_summary_text(title: str | None, host: str, text: str) -> str:
    """The recallable summary: title and host (already cleaned) and an excerpt."""
    excerpt = text[:EXCERPT_CHARS]
    if len(text) > EXCERPT_CHARS:
        cut = excerpt.rfind(" ")
        excerpt = excerpt[:cut] if cut > 0 else excerpt
    return f'From the page "{title or host}" ({host}), saved in a note:\n{excerpt.strip()}'


def _write_link_point(
    *, user_id: str, capture_id: str, link_id: str, url: str, title: str | None, text: str
) -> str | None:
    """Embed and upsert one page point. Returns the error code (class name only) on failure."""
    host = _host_of(url)
    summary = _link_summary_text(title, host, text)
    try:
        vector = config.get_embedder().embed(summary)
    except Exception as exc:  # noqa: BLE001
        return f"link_embed_failed:{type(exc).__name__}"
    try:
        config.get_vector_store().upsert(
            collection="conversations",
            id=note_link_point_id(user_id, capture_id, url),
            vector=vector,
            payload=conversation_payload(
                item_id=link_id,
                summary=summary,
                user_id=user_id,
                scope="personal",
                kind="note_link",
                link_id=link_id,
                link_capture=capture_id,
                link_host=host,
                source=_SOURCE,
            ),
        )
    except Exception as exc:  # noqa: BLE001
        return f"link_upsert_failed:{type(exc).__name__}"
    return None


def _delete_point_of(link_id: str) -> bool:
    """Delete a link's point by payload, whoever the point's owner is now: after a
    default-user claim an older point may sit under the old owner's id."""
    try:
        config.get_vector_store().delete_where(
            "conversations",
            {
                "must": [
                    {"key": "link_id", "match": {"value": link_id}},
                    {"key": "scope", "match": {"value": "personal"}},
                ]
            },
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("note_links: point delete failed error=%s", type(exc).__name__)
        return False
    return True


def purge_link_points(
    user_id: str,
    capture_id: str,
    link_ids: list[str] | None = None,
    *,
    ms: MetadataStore | None = None,
) -> bool:
    """Delete page points: by id for each row (or the given rows), then by payload when
    purging the whole note. True only when all are gone."""
    ms = ms or config.get_metadata_store()
    rows = captures._link_rows(ms, user_id=user_id, capture_id=capture_id)
    ok = True
    for row in rows:
        if link_ids is not None and str(row["id"]) not in link_ids:
            continue
        ok &= purge_conversation_point(user_id, note_link_point_id(user_id, capture_id, row["url"]))
        if link_ids is not None:
            ok &= _delete_point_of(str(row["id"]))
    if link_ids is None:
        try:
            config.get_vector_store().delete_where(
                "conversations",
                {
                    "must": [
                        {"key": "link_capture", "match": {"value": capture_id}},
                        {"key": "user_id", "match": {"value": user_id}},
                        {"key": "scope", "match": {"value": "personal"}},
                    ]
                },
            )
        except Exception as exc:  # noqa: BLE001
            _log.warning("note_links: note purge failed error=%s", type(exc).__name__)
            ok = False
    return bool(ok)


def sync_link_points(
    ms: MetadataStore, *, user_id: str, capture_id: str, in_chat: bool
) -> str | None:
    """Make the note's page points match its link rows. **The only writer of page points.**

    Runs under the caller's capture row lock. For each row ``catching_up``: in chat and
    ``read`` → clear first (a point under another owner or id must not sit beside the new
    one), then embed and upsert; otherwise delete. A done row becomes ``current``. Returns
    the first error code (``link_embed_failed:<Class>``, ``link_upsert_failed:<Class>``,
    ``link_point_delete_failed``) or ``None``, and stops there.
    """
    rows = ms.fetch_all(
        "SELECT id, url, state, page_title, page_text FROM capture_links "
        "WHERE capture_id = %s::uuid AND user_id = %s AND recall_state = 'catching_up' "
        "ORDER BY position",
        (capture_id, user_id),
    )
    for row in rows:
        link_id, url = str(row["id"]), row["url"]
        wanted = in_chat and row["state"] == "read"
        gone = _delete_point_of(link_id) and purge_conversation_point(
            user_id, note_link_point_id(user_id, capture_id, url)
        )
        if not gone:
            return "link_point_delete_failed"
        if wanted:
            error = _write_link_point(
                user_id=user_id,
                capture_id=capture_id,
                link_id=link_id,
                url=url,
                title=row.get("page_title"),
                text=row.get("page_text") or "",
            )
            if error is not None:
                return error
        ms.execute(
            "UPDATE capture_links SET recall_state = 'current' "
            "WHERE id = %s::uuid AND user_id = %s",
            (link_id, user_id),
        )
    return None


# ── The job ───────────────────────────────────────────────────────────


def _audit_read(user_id: str, outcome: str) -> None:
    """Outcome only (``read`` or ``not_read:<reason>``): no URL, host or title."""
    try:
        write_audit(
            AuditEntry(
                user_id=user_id,
                action_name=NOTE_LINK_READ,
                connector="note_links",
                mode="read",
                input_summary=None,  # type: ignore[arg-type]
                result_summary=outcome,
                executed_at=_now(),
            )
        )
    except Exception:  # noqa: BLE001
        _log.warning("note_links: audit write failed")


def _asked_recently(row: dict) -> bool:
    if not row.get("member_asked"):
        return False
    return (_now() - captures._aware(row["updated_at"])).total_seconds() < MEMBER_ASKED_SECONDS


def _reconcile(ms: MetadataStore, *, user_id: str, capture_id: str, targets: list[str]) -> bool:
    """Make the rows match the note's links. Returns False when the note is gone."""
    with ms.transaction():
        if captures.lock_capture_row(ms, user_id=user_id, capture_id=capture_id) is None:
            return False
        rows = captures._link_rows(ms, user_id=user_id, capture_id=capture_id)
        for row in rows:
            if row["url"] in targets:
                continue
            if not purge_link_points(user_id, capture_id, [str(row["id"])], ms=ms):
                raise NoteLinksJobFailed("link_point_delete_failed")
            ms.execute(
                "DELETE FROM capture_links WHERE id = %s::uuid AND user_id = %s",
                (str(row["id"]), user_id),
            )
        # Before the re-numbering below: it sets updated_at, which would make an old press
        # look fresh (verification finding, LUM-1102).
        ms.execute(
            "UPDATE capture_links SET member_asked = false "
            "WHERE capture_id = %s::uuid AND user_id = %s AND member_asked "
            "AND updated_at < now() - (%s * interval '1 second')",
            (capture_id, user_id, MEMBER_ASKED_SECONDS),
        )
        by_url = {r["url"]: r for r in rows}
        for position, url in enumerate(targets):
            kept = by_url.get(url)
            if kept is None:
                ms.execute(
                    "INSERT INTO capture_links (capture_id, user_id, url, position) "
                    "VALUES (%s::uuid, %s, %s, %s) ON CONFLICT (capture_id, url) DO NOTHING",
                    (capture_id, user_id, url, position),
                )
            elif int(kept["position"]) != position:
                ms.execute(
                    "UPDATE capture_links SET position = %s, updated_at = now() "
                    "WHERE id = %s::uuid AND user_id = %s",
                    (position, str(kept["id"]), user_id),
                )
    return True


def _decide(user_id: str, row: dict) -> link_reader.LinkReadResult:
    """What becomes of one ``waiting`` row. No lock held: this may fetch."""
    url = row["url"]
    # Holds for the link as written and for every address it redirects to.
    stop_at = None if _asked_recently(row) else looks_private
    if stop_at is not None and stop_at(url):
        return link_reader.LinkReadResult("not_read", "private_link")
    try:
        allowed = lookups_allowed(user_id)
    except PrivacyLevelUnreadable:
        # Not "your privacy level": retry, the row stays waiting.
        raise NoteLinksJobFailed("privacy_unreadable") from None
    if not allowed:
        return link_reader.LinkReadResult("not_read", "privacy_level")  # type: ignore[arg-type]
    if not _read_limiter.check(user_id):
        return link_reader.LinkReadResult("not_read", "busy")  # type: ignore[arg-type]
    result = link_reader.read(url, stop_at=stop_at)
    _audit_read(user_id, "read" if result.state == "read" else f"not_read:{result.reason}")
    return result


def _write_result(
    ms: MetadataStore,
    *,
    user_id: str,
    capture_id: str,
    row: dict,
    result: link_reader.LinkReadResult,
) -> bool | None:
    """Store one row's outcome. Returns whether a ``read`` row is left ``catching_up``,
    or ``None`` when the note is gone."""
    with ms.transaction():
        locked = captures.lock_capture_row(ms, user_id=user_id, capture_id=capture_id)
        if locked is None:
            return None
        current = ms.fetch_one(
            "SELECT id FROM capture_links WHERE id = %s::uuid AND capture_id = %s::uuid "
            "AND user_id = %s AND url = %s",
            (str(row["id"]), capture_id, user_id, row["url"]),
        )
        if current is None:
            _log.debug("note_links: link changed while read capture_id=%s", capture_id)
            return False
        read = result.state == "read"
        point_wanted = read and bool(locked["in_chat"])
        ms.execute(
            "UPDATE capture_links SET state = %s, reason = %s, page_title = %s, page_site = %s, "
            "page_published = %s, page_text = %s, read_at = now(), member_asked = false, "
            "recall_state = %s, updated_at = now() "
            "WHERE id = %s::uuid AND capture_id = %s::uuid AND user_id = %s",
            (
                result.state,
                result.reason,
                result.title if read else None,
                result.site if read else None,
                result.published if read else None,
                result.text if read else None,
                "catching_up" if point_wanted else "current",
                str(row["id"]),
                capture_id,
                user_id,
            ),
        )
        if point_wanted:
            # NOTE (LUM-1102 verification): marking the whole note due makes the handler's
            # sync_note_recall also rewrite the note's own point and refresh its household
            # copies, one extra embed (plus one per shared scope) per page read. Correct but
            # wasteful; a links-only sync would avoid it if the single worker gets busy.
            captures.mark_recall_due(ms, user_id=user_id, capture_id=capture_id)
        return point_wanted


def run_note_links(*, user_id: str, capture_id: str, job_id: int) -> bool:
    """The job body: reconcile the rows with the note, read the first ``waiting`` link,
    re-enqueue for the next. Returns ``True`` when a ``read`` row is left
    ``catching_up`` (the handler then runs the note's recall sync).

    Every failure leaves as a code-only :class:`NoteLinksJobFailed` with its cause
    dropped (``from None``): the queue logs the traceback and stores ``repr(exc)``, and a
    database error can echo the failing row, which holds the URL and the page text.
    """
    try:
        return _run(user_id=user_id, capture_id=capture_id)
    except NoteLinksJobFailed:
        raise
    except Exception as exc:  # noqa: BLE001
        raise NoteLinksJobFailed(f"note_links_failed:{type(exc).__name__}") from None


def _gone(ms: MetadataStore, *, user_id: str, capture_id: str) -> bool:
    if not purge_link_points(user_id, capture_id, ms=ms):
        raise NoteLinksJobFailed("link_point_delete_failed")
    return False


def _run(*, user_id: str, capture_id: str) -> bool:
    if not config.get_note_link_reads_enabled():
        return False
    ms = config.get_metadata_store()
    try:
        detail = captures.get_capture(ms, user_id=user_id, capture_id=capture_id, with_links=False)
    except HTTPException:
        return _gone(ms, user_id=user_id, capture_id=capture_id)
    targets = link_targets(detail.url, detail.text)
    if not _reconcile(ms, user_id=user_id, capture_id=capture_id, targets=targets):
        return _gone(ms, user_id=user_id, capture_id=capture_id)

    rows = captures._link_rows(ms, user_id=user_id, capture_id=capture_id)
    waiting = [r for r in rows if r["state"] == "waiting"]
    if not waiting:
        return False
    row = waiting[0]
    result = _decide(user_id, row)
    left_due = _write_result(ms, user_id=user_id, capture_id=capture_id, row=row, result=result)
    if left_due is None:
        return _gone(ms, user_id=user_id, capture_id=capture_id)

    if _rows_waiting(ms, user_id=user_id, capture_id=capture_id):
        _enqueue(ms, user_id=user_id, capture_id=capture_id, run_after=_now())
    return left_due


def _rows_waiting(ms: MetadataStore, *, user_id: str, capture_id: str) -> bool:
    return any(
        r["state"] == "waiting"
        for r in captures._link_rows(ms, user_id=user_id, capture_id=capture_id)
    )
