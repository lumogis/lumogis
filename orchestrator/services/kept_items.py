# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What an admin can do with items a deleted member shared: transfer or delete (LUM-188).

Deleting a member keeps what they shared with the household (``services.user_erasure``).
Such a kept item is its own source and belongs to an id that no longer names anyone.

:func:`transfer` gives one to a member. They get what they would have if they had made and
shared it themselves: a private original plus the household copy, both under their id. The
new copy exists before the old one is deleted, and every step can be repeated, so a
transfer that failed half way is finished by asking again.

Shared projects have no private original; they only change owner. Voice memos, chat
summaries and mail or feed items cannot be transferred (:data:`TRANSFERABLE`): their
originals are recordings, chats and accounts that went with the member.

Unsharing (which deletes a kept item) is in ``services.admin_unshare``; this module adds
only the deletion of a kept project.
"""

from __future__ import annotations

import json
import logging
import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path

from actions.audit import write_audit
from auth import UserContext
from models.actions import AuditEntry
from models.api_v1 import CaptureCreateRequest
from models.entities import ExtractedEntity
from services.point_ids import document_chunk_point_id
from services.share_lock import share_document_lock
from services.sharing_registry import SHAREABLE_RESOURCES

import config
from services import capture_recall
from services import captures
from services import document_entity_cascade
from services import entities
from services import entity_merge
from services import entity_name_rules
from services import projection
from services import upload_storage
from services import user_erasure
from services import users as users_service

_log = logging.getLogger(__name__)

TRANSFERABLE = frozenset({"files", "notes", "entities", "projects"})


class KeptItemNotFound(Exception):
    """No such item, or its owner still has an account."""


class NotTransferable(Exception):
    """This kind of item can only stay or be deleted."""


class InLibraryFolder(NotTransferable):
    """The document follows a file in a library folder, not a member."""


class NewOwnerNotFound(Exception):
    """The chosen member does not exist or is disabled."""


class StillErasing(Exception):
    """The old owner's deletion has not finished with the shared items' search points."""


class TransferIncomplete(Exception):
    """A store failed half way. The household copy is still there; asking again finishes it."""


class AuditWriteFailed(Exception):
    """The action could not be recorded, so it was not done."""


def _is_erased(column: str) -> str:
    return f"EXISTS (SELECT 1 FROM member_erasures m WHERE m.erased_user_id = {column})"


# Next to ``share_lock.SHARE_DOCUMENT_ADVISORY_KEY1``; key 2 is a hash of the item.
_ITEM_ADVISORY_KEY1 = 8421571


@contextmanager
def item_lock(resource: str, pk: str):
    """Let one admin at a time transfer or delete a kept item.

    Look the item up inside the lock: whoever waited then finds it gone. A session lock on
    its own connection, because a transfer is many transactions and calls to other stores.
    Closing the connection releases it. Without the lock nothing is done.
    """
    conn = config.get_metadata_store().new_lock_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_advisory_lock(%s::integer, hashtext(%s))",
                (_ITEM_ADVISORY_KEY1, f"{resource}/{pk}".lower()),
            )
        yield
    finally:
        conn.close()


# ── Projects ─────────────────────────────────────────────────────────────────


def list_kept_projects(*, limit: int = 200) -> list[dict]:
    """Shared projects of deleted members, as rows of the admin's shared-items list."""
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: admin-only list of household-visible projects without an owner.
        "SELECT p.project_id::text AS id, p.user_id, p.name FROM projects p "
        f"WHERE p.scope = 'shared' AND {_is_erased('p.user_id')} "
        "ORDER BY p.name, p.project_id LIMIT %s",
        (limit,),
    )
    return [
        {
            "resource_type": "projects",
            "resource_id": str(r["id"]),
            "source_owner_id": r["user_id"],
            "label": r["name"],
            "owner_deleted": True,
        }
        for r in rows or []
    ]


def delete_kept_project(*, actor: UserContext, project_id: str) -> dict:
    """Delete a deleted member's shared project. Members' chats in it stay, without it."""
    with item_lock("projects", project_id):
        row = _kept_row("projects", project_id)
        _audit("admin_delete_kept_project", actor, "projects", project_id, row["user_id"])
        config.get_metadata_store().execute(
            # SCOPE-EXEMPT: a project whose owner is gone (checked by _kept_row).
            "DELETE FROM projects WHERE project_id = %s AND user_id = %s",
            (row["project_id"], row["user_id"]),
        )
    return {
        "resource_type": "projects",
        "resource_id": project_id,
        "source_owner_id": row["user_id"],
        "unshared": True,
    }


def _transfer_project(row: dict, new_owner: str) -> None:
    ms = config.get_metadata_store()
    with ms.transaction():
        ms.execute(
            # SCOPE-EXEMPT: a project whose owner is gone (checked by _kept_row).
            "UPDATE projects SET user_id = %s, updated_at = NOW() "
            "WHERE project_id = %s AND user_id = %s",
            (new_owner, row["project_id"], row["user_id"]),
        )
        ms.execute(
            # SCOPE-EXEMPT: the file links of that project follow it.
            "UPDATE chat_attachments SET user_id = %s WHERE project_id = %s AND user_id = %s",
            (new_owner, row["project_id"], row["user_id"]),
        )


# ── Shared lookups ───────────────────────────────────────────────────────────


def _kept_row(resource: str, pk: str) -> dict:
    """The kept item, or :class:`KeptItemNotFound`, also for an item that has an owner."""
    if resource == "projects":
        table, pk_col, self_sourced = "projects", "project_id", ""
    else:
        cfg = SHAREABLE_RESOURCES[resource]
        table, pk_col = cfg["table"], cfg["pk_col"]
        self_sourced = f"AND t.published_from = t.{pk_col} "
    try:
        key = int(pk) if resource == "files" else str(uuid.UUID(pk))
    except ValueError:
        raise KeptItemNotFound(resource, pk) from None
    row = config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: admin-only; a household-visible item whose owner is gone. Table and
        # column names come from the registry, never from the request.
        f"SELECT t.*, t.{pk_col}::text AS kept_id FROM {table} t "  # noqa: S608
        f"WHERE t.{pk_col} = %s AND t.scope = 'shared' {self_sourced}"
        f"AND {_is_erased('t.user_id')}",
        (key,),
    )
    if row is None:
        raise KeptItemNotFound(resource, pk)
    return dict(row)


def is_kept(resource: str, pk: str) -> bool:
    """Whether this is a shared item whose member was deleted."""
    try:
        _kept_row(resource, pk)
    except KeptItemNotFound:
        return False
    return True


def _audit(action: str, actor: UserContext, resource: str, pk: str, old: str, **more) -> None:
    """Record the action before it happens; an unrecorded one is refused."""
    audit_id = write_audit(
        AuditEntry(
            action_name=action,
            connector="admin",
            mode="DO",
            input_summary=f"{action} {resource}/{pk}",
            result_summary=json.dumps(
                {
                    "resource_type": resource,
                    "resource_id": pk,
                    "source_owner_id": old,
                    **more,
                }
            ),
            user_id=actor.user_id,
        )
    )
    if audit_id is None:
        raise AuditWriteFailed(resource, pk)


def _in_library_folder(file_path: str, owner: str) -> bool:
    """Whether the file lies in a folder that Lumogis reads for the household.

    Such a document belongs to whoever ``.env`` or the family folder setting names. Given
    to someone else, the next folder scan would read the file again for that account.
    """
    if upload_storage.is_under_member_uploads(file_path, owner):
        return False  # also when the data folder itself lies in a library folder
    path = Path(file_path).resolve(strict=False)
    roots = [Path(p).expanduser().resolve(strict=False) for p in _library_folders()]
    return any(path.is_relative_to(root) for root in roots)


def _library_folders() -> list[str]:
    return [*config.get_configured_ingest_paths(), str(config.get_inbox_path())]


def library_document_ids() -> set[str]:
    """Kept documents that cannot be transferred because they follow a library folder."""
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: admin-only; household-visible documents whose owner is gone.
        "SELECT id, file_path, user_id FROM file_index "
        "WHERE scope = 'shared' AND published_from = id"
    )
    return {str(r["id"]) for r in rows or [] if _in_library_folder(r["file_path"], r["user_id"])}


# ── Transfer ─────────────────────────────────────────────────────────────────


def transfer(*, actor: UserContext, resource: str, pk: str, to_user_id: str) -> None:
    """Give a kept item to ``to_user_id``. The household keeps seeing it."""
    if resource not in TRANSFERABLE:
        raise NotTransferable(resource)
    with item_lock(resource, pk):
        _transfer(actor, resource, pk, to_user_id)


def _transfer(actor: UserContext, resource: str, pk: str, to_user_id: str) -> None:
    row = _kept_row(resource, pk)
    if resource == "files" and _in_library_folder(row["file_path"], row["user_id"]):
        raise InLibraryFolder(resource, pk)
    member = users_service.get_user_by_id(to_user_id)
    if member is None or member.disabled:
        raise NewOwnerNotFound(to_user_id)
    pending = config.get_metadata_store().fetch_one(
        "SELECT 1 AS x FROM member_erasures "
        "WHERE erased_user_id = %s AND kept_items <> '[]'::jsonb",
        (row["user_id"],),
    )
    if pending:
        raise StillErasing(row["user_id"])

    _audit("admin_transfer_kept_item", actor, resource, pk, row["user_id"], new_owner_id=to_user_id)
    steps = {
        "projects": _transfer_project,
        "files": _transfer_document,
        "notes": _transfer_note,
        "entities": _transfer_entry,
    }
    try:
        steps[resource](row, to_user_id)
    except Exception as exc:
        _log.exception("kept_items: transfer failed resource=%s", resource)
        raise TransferIncomplete(resource, pk) from exc


def _as(user_id: str) -> UserContext:
    return UserContext(user_id=user_id, is_authenticated=True)


def _transfer_note(row: dict, new_owner: str) -> None:
    """A note is an ordinary note of the new owner, then shared like any other."""
    ms = config.get_metadata_store()
    # The client id makes a repeated transfer find the note it already made, edited or not.
    client_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"kept-note::{row['kept_id']}"))
    made = ms.fetch_one(
        # SCOPE-EXEMPT: captures has no scope column; the new owner's own note.
        "SELECT id::text AS id FROM captures WHERE user_id = %s AND local_client_id = %s",
        (new_owner, client_id),
    )
    if made is None:
        created, _status = captures.create_capture(
            ms,
            user_id=new_owner,
            # model_construct: a long recording's text may be over the typing limit.
            body=CaptureCreateRequest.model_construct(text=row["text"], client_id=client_id),
        )
        made = {"id": created.capture_id}
    outcome = capture_recall.sync_note_recall(ms, user_id=new_owner, capture_id=made["id"])
    if outcome.state != "current":
        raise RuntimeError("the note could not be made searchable")
    note = ms.fetch_one(
        # SCOPE-EXEMPT: the new owner's own private note.
        "SELECT n.* FROM notes n JOIN captures c ON c.note_id = n.note_id "
        "WHERE c.id = %s AND n.user_id = %s",
        (made["id"], new_owner),
    )
    projection.project_note(note, target_scope="shared", actor=_as(new_owner))
    projection.unproject_note(row["kept_id"])


def _follow_hidden(ms, old_id: str, new_id: str) -> None:
    """Members who hid the old entry have the new one hidden too."""
    ms.execute(
        # SCOPE-EXEMPT: each member's own "hide this entry" choice, carried over.
        "INSERT INTO entity_hidden (user_id, entity_key) "
        "SELECT user_id, %s FROM entity_hidden WHERE entity_key = %s ON CONFLICT DO NOTHING",
        (new_id, old_id),
    )


def _transfer_entry(row: dict, new_owner: str) -> None:
    ms = config.get_metadata_store()
    kept_id = row["kept_id"]
    entry_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"kept-entry::{kept_id}::{new_owner}"))
    with ms.transaction():
        ms.execute(
            # SCOPE-EXEMPT: the new owner's private entry, copied from the kept one.
            "INSERT INTO entities (entity_id, name, entity_type, aliases, context_tags, "
            "mention_count, user_id, extraction_quality, is_staged, scope) "
            "SELECT %s, name, entity_type, aliases, context_tags, mention_count, %s, "
            "extraction_quality, FALSE, 'personal' FROM entities WHERE entity_id = %s "
            "ON CONFLICT (entity_id) DO NOTHING",
            (entry_id, new_owner, kept_id),
        )
        _follow_hidden(ms, kept_id, entry_id)
        entity_merge.move_kept_entry_links(ms, kept_id=kept_id, entry_id=entry_id)
    # SCOPE-EXEMPT: the entry inserted above.
    entry = ms.fetch_one("SELECT * FROM entities WHERE entity_id = %s", (entry_id,))
    point_id, text, payload = entities.personal_entity_point(
        entity_id=entry_id,
        point_name=entry["name"],
        name=entry["name"],
        entity_type=entry["entity_type"],
        aliases=list(entry["aliases"] or []),
        context_tags=list(entry["context_tags"] or []),
        user_id=new_owner,
    )
    config.get_vector_store().upsert(
        collection="entities",
        id=point_id,
        vector=config.get_embedder().embed(text),
        payload=payload,
    )
    projection.project_entity(entry, target_scope="shared", actor=_as(new_owner))
    projection.unproject_entity(kept_id)


def _transfer_document(row: dict, new_owner: str) -> None:
    kept_id, old_owner, old_path = int(row["id"]), row["user_id"], row["file_path"]
    with share_document_lock(kept_id, required=True):
        new_path = _copy_original(old_path, old_owner, new_owner)
        source = _private_document(row, new_owner, new_path)
        # A share or re-read of the new document must not run while it is being made.
        with share_document_lock(int(source["id"]), required=True):
            _copy_chunks(row, new_owner, new_path)
            _copy_entries(old_owner, old_path, new_owner, new_path)
            copy, _, failed = projection.project_file_with_status(
                source, target_scope="shared", actor=_as(new_owner)
            )
            _, failed_entries = document_entity_cascade.cascade_share_document_entities(
                src_file=source, actor=_as(new_owner)
            )
            if failed or failed_entries:
                raise RuntimeError(f"{failed} chunks and {failed_entries} entries not shared")
            _move_chat_links(kept_id, int(source["id"]), int(copy["id"]), new_owner)
            projection.unproject_file(kept_id)
            user_erasure.forget_kept_document(old_owner, kept_id, old_path)


def _copy_original(old_path: str, old_owner: str, new_owner: str) -> str:
    """Copy an uploaded original to the new owner's folder; return the path to record.

    A document that is not an upload (from a mail or an app) keeps its path. An upload
    whose file is gone moves without one: its text is in the search index.
    """
    if not upload_storage.is_under_member_uploads(old_path, old_owner):
        return old_path
    file_id, _, basename = Path(old_path).name.partition("_")
    target = upload_storage.stored_upload_path(
        user_id=new_owner, file_id=file_id, basename=basename or "document"
    )
    if Path(old_path).is_file():
        partial = target.with_name(target.name + ".part")
        shutil.copyfile(old_path, partial)
        partial.replace(target)
    return str(target)


def _private_document(row: dict, new_owner: str, path: str) -> dict:
    """The new owner's private row; the one they already have for this path, if any."""
    ms = config.get_metadata_store()
    with ms.transaction():
        ms.execute(
            # SCOPE-EXEMPT: the new owner's private row, copied from the kept one.
            "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, ocr_used, "
            "user_id, scope, display_name, ingest_version, ingested_at) "
            "SELECT %s, file_hash, file_type, chunk_count, ocr_used, %s, 'personal', "
            "display_name, ingest_version, ingested_at FROM file_index WHERE id = %s "
            "ON CONFLICT (user_id, file_path) WHERE published_from IS NULL DO NOTHING",
            (path, new_owner, int(row["id"])),
        )
        source = ms.fetch_one(
            # SCOPE-EXEMPT: the new owner's own private row.
            "SELECT * FROM file_index WHERE user_id = %s AND file_path = %s "
            "AND published_from IS NULL",
            (new_owner, path),
        )
    return dict(source)


def _move_chat_links(kept_id: int, source_id: int, copy_id: int, new_owner: str) -> None:
    """Point the links to the kept document at the new one, once the household can see it.

    Not sooner: a transfer that stops half way leaves them on a document that still has a
    household copy, which is what the erasure sweep asks of a project link.
    """
    ms = config.get_metadata_store()
    with ms.transaction():
        ms.execute(
            # SCOPE-EXEMPT: projects name a document by its source id. A project that
            # already has the new one keeps it.
            "UPDATE chat_attachments a SET document_id = %s WHERE a.document_id = %s "
            "AND a.project_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM chat_attachments b "
            "WHERE b.project_id = a.project_id AND b.document_id = %s)",
            (source_id, kept_id, source_id),
        )
        ms.execute(
            # SCOPE-EXEMPT: a chat names the row its member sees: the new owner their
            # private one, others the household copy. Only document_id changes, to a
            # document they could already open.
            "UPDATE chat_attachments SET document_id = CASE WHEN user_id = %s THEN %s ELSE %s END "
            "WHERE document_id = %s AND project_id IS NULL",
            (new_owner, source_id, copy_id, kept_id),
        )


def _copy_chunks(row: dict, new_owner: str, path: str) -> None:
    """Copy the household chunks to the new owner's private ones, vectors included."""
    vs = config.get_vector_store()
    chunks = vs.scroll_collection(
        "documents",
        user_id=row["user_id"],
        file_path=row["file_path"],
        scope="shared",
        with_vectors=True,
    )
    for chunk in chunks:
        payload = {k: v for k, v in chunk["payload"].items() if k != "published_from"}
        payload.update(user_id=new_owner, file_path=path, scope="personal")
        payload.setdefault("embed_space", "")  # an unmarked vector stays unmarked
        vs.upsert(
            collection="documents",
            id=document_chunk_point_id(new_owner, path, payload["chunk_index"]),
            vector=chunk["vector"],
            payload=payload,
        )


def _copy_entries(old_owner: str, old_path: str, new_owner: str, new_path: str) -> None:
    """Give the new owner the entries the document names, as if they had uploaded it.

    An entry they already have under the same name takes the mention. Names they deleted
    stay deleted. An entry given to someone else since passes on only what the household
    sees: the name and kind of its household copy, and nothing when it has none.
    """
    ms = config.get_metadata_store()
    rows = ms.fetch_all(
        # SCOPE-EXEMPT: entries a kept document names; one may have been transferred since.
        "SELECT DISTINCT e.entity_id::text AS id, "
        "CASE WHEN e.user_id = r.user_id THEN e.name ELSE sh.name END AS name, "
        "CASE WHEN e.user_id = r.user_id THEN e.entity_type ELSE sh.entity_type END "
        "AS entity_type, "
        "CASE WHEN e.user_id = r.user_id THEN e.aliases END AS aliases, "
        "CASE WHEN e.user_id = r.user_id THEN e.context_tags END AS context_tags, "
        "CASE WHEN e.user_id = r.user_id THEN e.extraction_quality END AS extraction_quality "
        "FROM entity_relations r "
        "JOIN entities e ON e.entity_id = r.source_id "
        "LEFT JOIN entities sh ON sh.published_from = e.entity_id AND sh.scope = 'shared' "
        "WHERE r.evidence_type = 'DOCUMENT' AND r.evidence_id = %s AND r.user_id = %s "
        "AND (e.user_id = r.user_id OR sh.entity_id IS NOT NULL)",
        (old_path, old_owner),
    )
    for r in rows or []:
        entry = ExtractedEntity(
            name=r["name"],
            entity_type=r["entity_type"],
            aliases=list(r["aliases"] or []),
            context_tags=list(r["context_tags"] or []),
            extraction_quality=r["extraction_quality"],
        )
        allowed = entity_name_rules.apply_name_rules([entry], new_owner)
        ids = entities.store_entities(
            allowed,
            new_path,
            "DOCUMENT",
            user_id=new_owner,
            skip_quality_gate=True,
            raise_on_error=True,
        )
        if ids:
            _follow_hidden(ms, r["id"], str(ids[0]))
