# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Which folder a category or label has in one mailbox (table ``email_mailbox_folder``).

Lumogis uses a folder it made itself or one the user chose. A name that is already on the
server is asked about first (``ask``), a name the server does not take is ``refused``, and
mail for either waits. Renaming a label does not touch the mailbox: the row keeps its
folder. Lumogis never deletes a folder.
"""

from __future__ import annotations

import imaplib
import logging

from actions.errors import PermanentActionError
from adapters.email_imap_source import is_special_name

import config
from services import email_taxonomy

_log = logging.getLogger(__name__)

_PEOPLE = "family_personal"
_WAITING = ("ask", "refused")


def _home(slug: str) -> str:
    """Mail Lumogis isn't sure about lives with People."""
    return _PEOPLE if slug == "other" else slug


def registry(ms, source_id: str) -> dict[str, dict]:
    """``{slug: row}``; ``expired`` marks a row older than the 7 days a clean-up waits."""
    rows = ms.fetch_all(
        "SELECT slug, path, status, updated_at < NOW() - INTERVAL '7 days' AS expired "
        "FROM email_mailbox_folder WHERE source_id = %s ORDER BY slug",
        (str(source_id),),
    )
    return {r["slug"]: r for r in rows or []}


def _store(
    ms,
    source_id: str,
    user_id: str,
    slug: str,
    path: str,
    status: str,
    seen: dict | None = None,
) -> bool:
    """``seen``: the row a mail check read (``{}`` for none). A choice the user saved since
    then stands, and nothing is written. The user's own choice passes None."""
    read = seen or {}
    row = ms.fetch_one(
        "INSERT INTO email_mailbox_folder (source_id, user_id, slug, path, status) "
        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (source_id, slug) DO UPDATE SET "
        "path = EXCLUDED.path, status = EXCLUDED.status, updated_at = NOW(), "
        # Another folder is looked into afresh for mail the user moves there.
        "seen_uid = CASE WHEN email_mailbox_folder.path = EXCLUDED.path "
        "THEN email_mailbox_folder.seen_uid END "
        "WHERE %s OR (email_mailbox_folder.path = %s AND email_mailbox_folder.status = %s) "
        "RETURNING slug",
        (
            str(source_id),
            user_id,
            slug,
            path,
            status,
            seen is None,
            read.get("path"),
            read.get("status"),
        ),
    )
    return row is not None


def folder_for(ms, adapter, client, source_id: str, user_id: str, slug: str) -> str | None:
    """The folder of ``slug``, made if need be; None while it waits for the user."""
    slug = _home(slug)

    def keep(path: str, status: str) -> str | None:
        if _store(ms, source_id, user_id, slug, path, status, row or {}):
            return path if status == "made" else None
        # The user answered meanwhile: go by that.
        return folder_for(ms, adapter, client, source_id, user_id, slug)

    category = email_taxonomy.category_of(user_id, slug)
    rows = registry(ms, source_id)
    row = rows.get(slug)
    parent = ""
    if row is None and category != slug:
        # The category's folder comes first: nothing is made inside one of the user's
        # folders before a yes.
        parent = folder_for(ms, adapter, client, source_id, user_id, category)
        if parent is None:
            return None
        rows = registry(ms, source_id)
    status = row["status"] if row else None
    if status in _WAITING:
        return None
    if row is None:
        name = email_taxonomy.label_map(user_id).get(slug)
        if not name:
            raise PermanentActionError("bad_label", "no such category or label")
        path = adapter.folder_name(client, [name], parent)
    elif status == "wanted":
        path = adapter.in_namespace(client, row["path"])
    else:
        path = row["path"]
    if adapter.is_special_folder(client, path):
        return keep(path, "refused")
    ours = status in ("made", "chosen")
    if not ours:
        taken = any(
            r["path"].casefold() == path.casefold() and r["status"] != "refused"
            for other, r in rows.items()
            if other != slug
        )
        if taken or adapter.folder_exists(client, path):
            return keep(path, "ask")
    try:
        adapter.ensure_folder(client, path)  # makes it again if the user deleted it
    except imaplib.IMAP4.abort:  # a lost connection says nothing about the name
        raise
    except imaplib.IMAP4.error:
        _log.info("email.folders.refused source_id=%s slug=%s", source_id, slug)
        return keep(path, "refused")
    return path if ours else keep(path, "made")


def known_path(ms, source_id: str, slug: str) -> str | None:
    """The folder in use for ``slug``, without asking the server."""
    row = registry(ms, source_id).get(_home(slug))
    return row["path"] if row and row["status"] in ("made", "chosen") else None


def waiting_slugs(ms, user_id: str, source_id: str, *, expired: bool = False) -> set[str]:
    """Every slug whose mail waits for an answer about a folder. ``expired``: only for
    questions that have been open for 7 days."""
    rows = registry(ms, source_id)
    asked = {
        slug
        for slug, r in rows.items()
        if r["status"] in _WAITING and (r["expired"] or not expired)
    }
    if not asked:
        return set()
    return asked | {
        c["slug"]
        for c in email_taxonomy.load_taxonomy(user_id)
        if c["parent"] in asked and c["slug"] not in rows
    }


def open_questions(ms, user_id: str, source_id: str, slugs) -> int:
    """How many open folder questions hold up mail of these slugs."""
    rows = registry(ms, source_id)
    needed = set()
    for slug in map(_home, slugs):
        needed.add(slug)
        if slug not in rows:
            needed.add(email_taxonomy.category_of(user_id, slug))
    return sum(1 for s in needed if s in rows and rows[s]["status"] in _WAITING)


def list_folders(source_id: str) -> list[dict]:
    rows = registry(config.get_metadata_store(), source_id)
    return [{"slug": s, "path": r["path"], "status": r["status"]} for s, r in rows.items()]


def choose(user_id: str, source_id: str, slug: str, path: str, existing: bool) -> dict | None:
    """The user's answer: use this folder, or make a new one with this name. None for an
    unknown slug; ``ValueError`` for a name that can't be a folder."""
    slug = _home(slug)
    if slug not in email_taxonomy.label_map(user_id):
        return None
    path = path.strip()
    if (
        not path
        or len(path) > 255
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path)
        or is_special_name(path)
    ):
        raise ValueError("bad_folder")
    status = "chosen" if existing else "wanted"
    _store(config.get_metadata_store(), source_id, user_id, slug, path, status)
    return {"slug": slug, "path": path, "status": status}
