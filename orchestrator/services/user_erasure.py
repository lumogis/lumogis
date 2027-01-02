# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Delete a member and everything Lumogis holds for them (LUM-188).

:func:`erase_member` is the one door for removing an account. It works in two halves:

1. **Postgres, in one transaction.** Every row of every per-user table goes together with
   the ``users`` row, and a ``member_erasures`` row records that the rest is owed. Either
   the member is gone from the database or nothing changed.
2. **The other stores, after the commit.** Qdrant, the knowledge graph and the files are
   deleted by the member's id. Each step can be repeated safely, so a store that is down
   is retried by :func:`sweep_erasures` until it succeeds.

Which tables are erased is derived from the export's own lists
(``_USER_EXPORT_TABLES`` and ``_OMITTED_USER_TABLES``), whose completeness a test checks
against the SQL schema. A new per-user table therefore cannot be forgotten here.

**Work that was already running.** A background job that started before the deletion can
still write a row, a vector or a graph node for the member afterwards. The sweep keeps
running full passes for the first hour (``_SETTLE_MINUTES``) before it closes an erasure.

**What the member shared with the household stays, without their name.** A shared item is
a copy of a private one (``published_from``) that the database deletes with its source. So
each copy is first made its own source (``published_from`` = its own id, see
:func:`_keep_shared`); that is also how a kept item is recognised (``_KEPT``). It keeps the
erased member's opaque id, which no longer resolves to a name. An admin deletes kept items
under Shared items (``services/admin_unshare.py``).

**What else stays.** Opaque ids in records that belong to the household or to someone else
(invites, the acting admin's own Activity rows, ``created_by`` on household credentials),
files in the household's own watched folders, and backups made before the deletion.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import timezone
from pathlib import Path

import httpx
from actions.audit import write_audit
from models.actions import AuditEntry
from models.user_erasure import ErasureReceipt
from models.user_erasure import ErasureSection
from services.audit_taxonomy import USER_ERASURE_COMPLETED
from services.audit_taxonomy import USER_ERASURE_PARTIAL
from services.media_storage import _reject_unsafe_path_component
from services.sharing_registry import SHAREABLE_RESOURCES

import config
from services import banks
from services import embedding_readiness
from services import entity_merge
from services import user_export

_log = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 300
_SETTLE_MINUTES = 60
_MAX_BACKOFF_MINUTES = 360
_GRAPH_SERVICE_TIMEOUT_S = 60.0
_GRAPH_DELETE_BATCH = 5000

# Per-user tables that the export's two lists do not name.
_EXTRA_USER_TABLES: tuple[str, ...] = ("mcp_tokens", "integrity_findings")


INBOX_OWNER_DETAIL = (
    "This account owns the household's watched folders (INBOX_OWNER_USER_ID or "
    "INGEST_PATHS_OWNER_USER_ID in .env). "
    "Set another member's user ID there and restart Lumogis, then delete the account. "
    "The value default means the first admin."
)


# The shared items that stay, as SQL per table. NULL (an ordinary private row) means "no".
_KEPT: dict[str, str] = {
    cfg["table"]: f"scope = 'shared' AND published_from = {cfg['pk_col']}"
    for cfg in SHAREABLE_RESOURCES.values()
}
_KEPT["projects"] = "scope = 'shared'"
# Files of a kept project: links to any document that keeps a household copy, the member's own
# kept ones included. Then links from a kept document to the kept entries it names.
_KEPT["chat_attachments"] = (
    "project_id IN (SELECT p.project_id FROM projects p WHERE p.scope = 'shared') "
    "AND document_id IN (SELECT published_from FROM file_index WHERE scope = 'shared')"
)
_KEPT["entity_relations"] = (
    f"source_id IN (SELECT entity_id FROM entities WHERE {_KEPT['entities']}) "
    # a kept entry given to another member takes its links along
    "OR EXISTS (SELECT 1 FROM entities e WHERE e.entity_id = entity_relations.source_id "
    "AND e.user_id <> entity_relations.user_id)"
)


class InboxOwnerError(Exception):
    """``.env`` names this member as the one the watched folders file documents under."""


@dataclass
class _StoreResult:
    """The outcome of one full pass over the stores."""

    sections: list[ErasureSection] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    graph_running: bool = False
    graph_ok: bool = True
    vectors_ok: bool = True
    staged_ok: bool = True

    @property
    def complete(self) -> bool:
        return not self.warnings


def erased_tables() -> tuple[str, ...]:
    """Every per-user table, children before their parents.

    The export lists parents first, so its reverse deletes children first. Foreign keys
    would cascade either way; this order keeps the receipt's counts true.
    """
    return (
        *_EXTRA_USER_TABLES,
        *user_export._OMITTED_USER_TABLES,
        *reversed(user_export._USER_EXPORT_TABLES),
    )


# ── Postgres ─────────────────────────────────────────────────────────────────


def _keep_shared(ms, user_id: str) -> tuple[dict[str, int], list[list]]:
    """Detach the member's shared copies from the private sources that are about to go.

    Returns the count per table and ``[collection, old source id, new source id]`` for each
    item, for the vectors. Rows of other tables that name the old id follow it.
    """
    counts: dict[str, int] = {}
    moved: list[list] = []
    for cfg in SHAREABLE_RESOURCES.values():
        table, pk = cfg["table"], cfg["pk_col"]
        rows = ms.fetch_all(
            # SCOPE-EXEMPT: the erased member's own shared copies.
            f"SELECT {pk} AS new, published_from AS old FROM {table} "  # noqa: S608
            "WHERE user_id = %s AND scope = 'shared' AND published_from IS NOT NULL",
            (user_id,),
        )
        if not rows:
            continue
        counts[table] = len(rows)
        as_id = int if cfg["pk_type"] == "int" else str
        moved += [[cfg["collection"], as_id(r["old"]), as_id(r["new"])] for r in rows]

    entity_merge.move_document_mentions_to_shared_copies(ms, user_id)
    ms.execute(
        # SCOPE-EXEMPT: another member's "hide this entry" must survive the change of id.
        "UPDATE entity_hidden h SET entity_key = e.entity_id FROM entities e "
        "WHERE e.published_from = h.entity_key AND e.scope = 'shared' AND e.user_id = %s",
        (user_id,),
    )
    ms.execute(
        # SCOPE-EXEMPT: project files name a document by its source id, whoever added them.
        "UPDATE chat_attachments a SET document_id = f.id FROM file_index f "
        "WHERE f.published_from = a.document_id AND f.scope = 'shared' AND f.user_id = %s",
        (user_id,),
    )
    for table in counts:
        pk = next(c["pk_col"] for c in SHAREABLE_RESOURCES.values() if c["table"] == table)
        ms.execute(
            # SCOPE-EXEMPT: the erased member's own shared copies.
            f"UPDATE {table} SET published_from = {pk} "  # noqa: S608
            "WHERE user_id = %s AND scope = 'shared' AND published_from IS NOT NULL",
            (user_id,),
        )
    projects = ms.fetch_one(
        # SCOPE-EXEMPT: the erased member's own shared projects.
        "SELECT COUNT(*) AS n FROM projects WHERE user_id = %s AND scope = 'shared'",
        (user_id,),
    )
    if projects and projects["n"]:
        counts["projects"] = int(projects["n"])
    return counts, moved


def _delete_rows(ms, user_id: str) -> dict[str, int]:
    """Delete the member's rows from every per-user table; return the non-zero counts.

    Kept shared items stay (``_KEPT``).
    """
    counts: dict[str, int] = {}
    for table in erased_tables():
        unless_kept = f"AND ({_KEPT[table]}) IS NOT TRUE " if table in _KEPT else ""
        row = ms.fetch_one(
            # SCOPE-EXEMPT: erasure removes every row the member owns, in any scope. The
            # table name comes from the module constants above, never from a request.
            f"WITH gone AS (DELETE FROM {table} WHERE user_id = %s {unless_kept}"  # noqa: S608
            "RETURNING 1) "
            "SELECT COUNT(*) AS n FROM gone",
            (user_id,),
        )
        n = int((row or {}).get("n") or 0)
        if n:
            counts[table] = n
    return counts


# ── Qdrant ───────────────────────────────────────────────────────────────────


def _kept_ids(ms, user_id: str, collection: str) -> list:
    """Source ids of the kept shared items whose vectors live in ``collection``."""
    ids: list = []
    for cfg in SHAREABLE_RESOURCES.values():
        if cfg["collection"] != collection:
            continue
        rows = ms.fetch_all(
            # SCOPE-EXEMPT: the erased member's own shared copies that stay.
            f"SELECT {cfg['pk_col']} AS id FROM {cfg['table']} "  # noqa: S608
            f"WHERE user_id = %s AND {_KEPT[cfg['table']]}",
            (user_id,),
        )
        ids += [int(r["id"]) if cfg["pk_type"] == "int" else str(r["id"]) for r in rows or []]
    return ids


def _erase_vectors(user_id: str, kept_items: list[list], result: _StoreResult) -> None:
    """Point the kept shared items' vectors at their new source id; delete all others."""
    vs = config.get_vector_store()
    ms = config.get_metadata_store()
    is_member = {"key": "user_id", "match": {"value": user_id}}
    for coll in embedding_readiness._EMBED_COLLECTIONS:
        try:
            for item_coll, old, new in kept_items:
                if item_coll == coll:
                    source_is_old = {"key": "published_from", "match": {"value": old}}
                    is_shared = {"key": "scope", "match": {"value": "shared"}}
                    vs.set_payload(
                        coll,
                        {"published_from": new},
                        {"must": [is_member, is_shared, source_is_old]},
                    )
            mine: dict = {"must": [is_member]}
            kept = _kept_ids(ms, user_id, coll)
            if kept:
                mine["must_not"] = [{"key": "published_from", "match": {"any": kept}}]
        except Exception as exc:  # noqa: BLE001 - recorded, and retried by the sweep
            # Nothing is deleted here: an item that still names its old source would go too.
            _log.warning("user_erasure: qdrant %s failed (%s)", coll, type(exc).__name__)
            result.vectors_ok = False
            result.warnings.append(f"qdrant:{coll}:{type(exc).__name__}")
            continue
        try:
            n = int(vs.count_where(coll, mine))
        except Exception:  # noqa: BLE001 - the count is only for the receipt
            n = 0
        try:
            vs.delete_where(collection=coll, filter=mine)
        except Exception as exc:  # noqa: BLE001 - recorded, and retried by the sweep
            _log.warning("user_erasure: qdrant %s failed (%s)", coll, type(exc).__name__)
            result.vectors_ok = False
            result.warnings.append(f"qdrant:{coll}:{type(exc).__name__}")
            continue
        result.sections.append(
            ErasureSection(name=f"qdrant/{coll}", kind="qdrant", removed_count=n)
        )


# ── Knowledge graph ──────────────────────────────────────────────────────────


def _erase_graph_store(gs, user_id: str) -> int:
    """Delete the member's private nodes, and their edges except between shared nodes."""
    removed = 0
    while True:
        rows = gs.query(
            "MATCH (n) WHERE n.user_id = $uid AND coalesce(n.scope, 'personal') <> 'shared' "
            "WITH n LIMIT $batch "
            "WITH n, 1 AS one DETACH DELETE n RETURN count(one) AS deleted",
            {"uid": user_id, "batch": _GRAPH_DELETE_BATCH},
        )
        n = int(rows[0]["deleted"]) if rows else 0
        removed += n
        if n < _GRAPH_DELETE_BATCH:
            break
    gs.query(
        "MATCH (a)-[r]->(b) WHERE r.user_id = $uid AND NOT (coalesce(a.scope, '') = 'shared' "
        "AND coalesce(b.scope, '') = 'shared') DELETE r",
        {"uid": user_id},
    )
    return removed


def _erase_graph_service(user_id: str) -> int:
    """Ask the graph service to do the same. Synchronous: a webhook cannot confirm it."""
    secret = config.get_kg_webhook_secret()
    resp = httpx.post(
        f"{config.get_kg_service_url()}/erase-member",
        json={"user_id": user_id},
        headers={"Authorization": f"Bearer {secret}"} if secret else {},
        timeout=_GRAPH_SERVICE_TIMEOUT_S,
    )
    resp.raise_for_status()
    return int(resp.json()["nodes_deleted"])


def _erase_graph(user_id: str, result: _StoreResult) -> None:
    removed = 0
    try:
        for bank in sorted(banks.KNOWN_BANKS):
            gs = config.get_graph_store(bank)
            if gs is not None:
                result.graph_running = True
                removed += _erase_graph_store(gs, user_id)
        if config.get_graph_mode() == "service":
            result.graph_running = True
            removed += _erase_graph_service(user_id)
    except Exception as exc:  # noqa: BLE001 - recorded, and retried by the sweep
        _log.warning("user_erasure: graph failed (%s)", type(exc).__name__)
        result.graph_ok = False
        result.warnings.append(f"falkordb:{type(exc).__name__}")
        return
    if result.graph_running:
        result.sections.append(
            ErasureSection(name="falkordb/nodes", kind="falkordb", removed_count=removed)
        )


# ── Files ────────────────────────────────────────────────────────────────────


def member_folders(user_id: str) -> list[tuple[str, Path]]:
    """``(label, folder)`` for each folder that holds only this member's files."""
    from services import media_storage
    from services import routines

    _reject_unsafe_path_component(user_id, field="user_id")
    uploads = config.resolve_uploads_path()
    captures = Path(media_storage.capture_media_root())
    folders = [
        ("uploads", uploads / user_id),
        ("captures", captures / user_id),
        ("outbox", routines._OUTBOX / user_id),
        ("exports", user_export._USER_EXPORT_DIR / user_id),
    ]
    # Files the Data check moved aside keep their path under a dated folder.
    aside = config.get_workspace_path() / "integrity-removed"
    if aside.is_dir():
        for day in sorted(aside.iterdir()):
            folders.append(("moved_aside", day / uploads.name / user_id))
            folders.append(("moved_aside", day / captures.name / user_id))
    return folders


def _remove_folder(folder: Path, keep: frozenset[Path] = frozenset()) -> int:
    """Delete ``folder`` except the files in ``keep``; return how many files went.

    Never follows a symlink.
    """
    if folder.is_symlink():
        folder.unlink()
        return 0
    if not folder.exists():
        return 0
    if not any(path.is_relative_to(folder.resolve()) for path in keep):
        n = sum(len(files) for _root, _dirs, files in os.walk(folder))
        shutil.rmtree(folder)
        return n
    n = 0
    for root, _dirs, files in os.walk(folder.resolve(), topdown=False):
        for name in files:
            path = Path(root) / name
            if path not in keep:
                path.unlink()
                n += 1
        if not os.listdir(root):
            os.rmdir(root)
    return n


def _kept_files(ms, user_id: str) -> frozenset[Path]:
    """The originals of documents the member shared; a new owner would need them."""
    rows = ms.fetch_all(
        # SCOPE-EXEMPT: the erased member's own shared documents that stay.
        f"SELECT file_path FROM file_index WHERE user_id = %s AND {_KEPT['file_index']}",  # noqa: S608
        (user_id,),
    )
    return frozenset(Path(str(r["file_path"])).resolve() for r in rows or [] if r["file_path"])


def _files_before_sign_in(ms, user_id: str) -> list[str]:
    """Files in the ``default`` folders that the member's rows name (LUM-31).

    Read before the rows go. They are kept with the staged files of the erasure record,
    where an absolute path tells them apart from a staging key.
    """
    from services.upload_storage import BEFORE_SIGN_IN_FOLDER as folder

    from services import media_storage

    rows = ms.fetch_all(
        # SCOPE-EXEMPT: the erased member's own rows; these tables' files, not their content.
        "SELECT file_path AS path, NULL AS key FROM file_index WHERE user_id = %s "
        "UNION SELECT stored_path, NULL FROM chat_attachments WHERE user_id = %s "
        "UNION SELECT file_path, NULL FROM unread_files WHERE user_id = %s "
        "UNION SELECT NULL, storage_key FROM capture_attachments WHERE user_id = %s",
        (user_id, user_id, user_id, user_id),
    )
    uploads = (config.resolve_uploads_path() / folder).resolve()
    captures = Path(media_storage.capture_media_root())
    found = []
    for r in rows or []:
        if r["key"]:
            path, root = captures / r["key"], (captures / folder).resolve()
        elif r["path"]:
            path, root = Path(r["path"]), uploads
        else:
            continue
        if path.resolve().is_relative_to(root):
            found.append(str(path))
    return found


def _remove_files_before_sign_in(
    user_id: str, paths: list[str], keep: frozenset[Path], result: _StoreResult
) -> int:
    """Delete those files, checking again that each is the member's; return how many went."""
    from services import media_storage
    from services import upload_storage

    captures = Path(media_storage.capture_media_root())
    legacy_captures = (captures / upload_storage.BEFORE_SIGN_IN_FOLDER).resolve()
    removed = 0
    for path in map(Path, paths):
        resolved = path.resolve()
        if resolved in keep or not path.is_file():
            continue
        if resolved.is_relative_to(legacy_captures):
            mine = not config.get_metadata_store().fetch_one(
                # SCOPE-EXEMPT: existence only; the member's own rows are already gone.
                "SELECT 1 AS x FROM capture_attachments WHERE storage_key = %s LIMIT 1",
                (resolved.relative_to(captures.resolve()).as_posix(),),
            )
        else:
            mine = upload_storage.is_under_member_uploads(path, user_id)
        if not mine:
            continue
        try:
            path.unlink()
            removed += 1
        except OSError as exc:
            _log.warning("user_erasure: files before sign-in failed (%s)", type(exc).__name__)
            result.staged_ok = False
            result.warnings.append(f"files:before_sign_in:{type(exc).__name__}")
    return removed


def _erase_files(user_id: str, staged_files: list[str], result: _StoreResult) -> None:
    from services import email_attachment_staging

    counts: dict[str, int] = {}
    keep = _kept_files(config.get_metadata_store(), user_id)
    before_sign_in = [p for p in staged_files if os.path.isabs(p)]
    staged_files = [p for p in staged_files if not os.path.isabs(p)]
    if before_sign_in:
        counts["before_sign_in"] = _remove_files_before_sign_in(
            user_id, before_sign_in, keep, result
        )
    for label, folder in member_folders(user_id):
        try:
            counts[label] = counts.get(label, 0) + _remove_folder(folder, keep)
        except OSError as exc:
            _log.warning("user_erasure: files %s failed (%s)", label, type(exc).__name__)
            result.warnings.append(f"files:{label}:{type(exc).__name__}")
    failed = email_attachment_staging.unlink_staged_files(staged_files)
    counts["email_staging"] = len(staged_files) - failed
    if failed:
        result.staged_ok = False
        result.warnings.append(f"files:email_staging:{failed}")
    result.sections.extend(
        ErasureSection(name=f"files/{label}", kind="files", removed_count=n)
        for label, n in counts.items()
    )


def _erase_stores(user_id: str, staged_files: list[str], kept_items: list[list]) -> _StoreResult:
    result = _StoreResult()
    _erase_vectors(user_id, kept_items, result)
    _erase_graph(user_id, result)
    _erase_files(user_id, staged_files, result)
    return result


# ── The erasure record ───────────────────────────────────────────────────────


def _apply_pass(receipt: ErasureReceipt, result: _StoreResult) -> None:
    """Fold a pass into the receipt; counts of repeated passes add up."""
    receipt.status = "complete" if result.complete else "partial"
    receipt.warnings = result.warnings
    known = {s.name: s for s in receipt.sections}
    for section in result.sections:
        if section.name in known:
            known[section.name].removed_count += section.removed_count
        else:
            receipt.sections.append(section)


def _record_pass(ms, user_id: str, receipt: ErasureReceipt, result: _StoreResult) -> bool:
    """Store the outcome of a pass and plan the next one. True when the erasure is closed.

    It closes only on a clean pass made after the settling time, which is the pass that
    catches what a job already running at the deletion wrote afterwards.
    """
    row = ms.fetch_one(
        "UPDATE member_erasures SET receipt = %s::jsonb, "
        "staged_files = CASE WHEN %s THEN '[]'::jsonb ELSE staged_files END, "
        "kept_items = CASE WHEN %s THEN '[]'::jsonb ELSE kept_items END, "
        "graph_erased_at = CASE WHEN %s THEN NOW() ELSE graph_erased_at END, "
        "completed_at = CASE WHEN %s AND created_at <= NOW() - INTERVAL '1 minute' * %s "
        "THEN NOW() ELSE completed_at END, "
        "next_attempt_at = NOW() + INTERVAL '1 minute' "
        "* LEAST(5 * POWER(2, LEAST(attempts, 10)), %s), "
        "attempts = attempts + 1 "
        "WHERE erased_user_id = %s RETURNING completed_at",
        (
            receipt.model_dump_json(),
            result.staged_ok,
            result.vectors_ok,
            result.graph_running and result.graph_ok,
            result.complete,
            _SETTLE_MINUTES,
            _MAX_BACKOFF_MINUTES,
            user_id,
        ),
    )
    return bool(row and row.get("completed_at"))


def _audit(action: str, receipt: ErasureReceipt, *, admin_ids: list[str]) -> None:
    """Record the erasure in the Activity of ``admin_ids``, never under the erased id."""
    for admin_id in admin_ids:
        write_audit(
            AuditEntry(
                action_name=action,
                connector="user_erasure",
                mode="system",
                input_summary=json.dumps(
                    {
                        "erased_user_id": receipt.erased_user_id,
                        "self_requested": receipt.self_requested,
                    }
                ),
                result_summary=json.dumps(
                    {
                        "status": receipt.status,
                        "removed": {s.name: s.removed_count for s in receipt.sections},
                        "kept_shared": receipt.kept_shared,
                        "warnings": receipt.warnings,
                    }
                ),
                executed_at=datetime.now(timezone.utc),
                user_id=admin_id,
            )
        )


# ── Live state in this process ───────────────────────────────────────────────


def _stop_sources(source_ids: list[str], user_id: str) -> None:
    """Stop polling the member's mailboxes, feeds and Paperless.

    ``begin_delete`` makes each source read as paused until :func:`_release_sources`.
    """
    from signals import feed_monitor

    for source_id in source_ids:
        feed_monitor.begin_delete(source_id)
        try:
            feed_monitor.reconcile_source_schedule(source_id, user_id, stop_on_error=True)
        except Exception:
            # The poll re-reads its row, which is about to go, so this is not a reason to stop.
            _log.exception("user_erasure: stopping a source failed")


def _release_sources(source_ids: list[str], user_id: str) -> None:
    """Undo :func:`_stop_sources`. A source whose row survived (rollback) polls again."""
    from signals import feed_monitor

    from services import email_organize

    for source_id in source_ids:
        feed_monitor.end_delete(source_id)
        try:
            email_organize.invalidate_opt_in_cache(source_id)
            feed_monitor.reconcile_source_schedule(source_id, user_id)
        except Exception:
            _log.exception("user_erasure: source reconcile failed")


def _forget_cached(user_id: str, attachment_ids: list[str]) -> None:
    """Drop what this process remembers about the member."""
    from services import chat_attachments
    from services import cleaned_question
    from services import email_attachment_rules
    from services import email_sender_rules

    cleaned_question.forget_member(user_id)
    config.invalidate_llm_cache_for_user(user_id)
    config.invalidate_email_taxonomy_cache(user_id)
    email_sender_rules.invalidate_cache(user_id)
    email_attachment_rules.invalidate_cache(user_id)
    chat_attachments._evict_model_copies(attachment_ids)


# ── Public API ───────────────────────────────────────────────────────────────


def erase_member(user_id: str, *, by_admin_user_id: str | None = None) -> ErasureReceipt | None:
    """Delete the account and all of the member's data. ``None`` when there is no such member.

    ``by_admin_user_id`` is the acting admin, or ``None`` when members delete themselves.

    Raises :class:`services.users.LastAdminError` or :class:`InboxOwnerError` before
    anything changes, and lets a database error through after its rollback. Once the account
    is gone nothing raises: after a failure in any store, the database included, the receipt
    says ``partial`` and :func:`sweep_erasures` finishes the work.
    """
    from auth import invalidate_sid_cache
    from permissions import clear_cache_for_user
    from services.speaker import settings as speaker_settings

    from services import family_folder
    from services import users as users_service

    if user_id == config.get_inbox_owner_user_id() or (
        user_id == config.get_ingest_paths_owner_user_id()
        # Once an admin has decided about the family folder, its own setting names the owner.
        and family_folder.get_settings() is None
    ):
        raise InboxOwnerError(user_id)
    _reject_unsafe_path_component(user_id, field="user_id")

    ms = config.get_metadata_store()
    user = users_service.get_user_by_id(user_id)
    if user is None:
        return None

    # Before the DELETE, so a rollback leaves a cold cache rather than a stale one.
    clear_cache_for_user(user_id)

    # SCOPE-EXEMPT: sources has no scope column; these are the erased member's own.
    rows = ms.fetch_all("SELECT id::text AS id FROM sources WHERE user_id = %s", (user_id,))
    source_ids = [str(r["id"]) for r in rows or []]
    try:
        _stop_sources(source_ids, user_id)
        with ms.transaction():
            # Admin rows first and in id order, so two admins deleting each other queue up
            # instead of deadlocking.
            users_service.refuse_last_admin_in_transaction(ms, user_id)
            if ms.fetch_one("SELECT id FROM users WHERE id = %s FOR UPDATE", (user_id,)) is None:
                return None  # a concurrent delete won
            revoked = users_service.revoke_credentials_in_transaction(
                ms,
                user_id,
                revoke_invites=True,
                revoke_speakers=True,
                by_admin_user_id=by_admin_user_id,
            )
            # SCOPE-EXEMPT: owner-keyed reads of what the in-process caches and the staging
            # folder know this member by; none of these tables has a scope column.
            sessions = ms.fetch_all("SELECT id FROM auth_sessions WHERE user_id = %s", (user_id,))
            staged = ms.fetch_all(
                # SCOPE-EXEMPT: as above, the member's own rows.
                "SELECT storage_key FROM email_attachment_staged WHERE user_id = %s",
                (user_id,),
            )
            attachments = ms.fetch_all(
                # SCOPE-EXEMPT: as above, the member's own rows.
                "SELECT id::text AS id FROM chat_attachments WHERE user_id = %s",
                (user_id,),
            )
            staged_files = [str(r["storage_key"]) for r in staged or []]
            kept_shared, kept_items = _keep_shared(ms, user_id)
            staged_files += _files_before_sign_in(ms, user_id)
            counts = _delete_rows(ms, user_id)
            # After the counted delete, so the receipt names the speaker tables too. This clears
            # what has no user_id: voiceprints nobody is linked to, and requests naming an admin.
            speaker_settings.forget_member(ms, user_id)
            ms.execute("DELETE FROM users WHERE id = %s", (user_id,))
            receipt = ErasureReceipt(
                erased_user_id=user_id,
                erased_at=datetime.now(timezone.utc),
                self_requested=by_admin_user_id is None,
                status="partial",  # until the other stores have answered
                sections=[
                    ErasureSection(name=f"postgres/{table}", kind="postgres", removed_count=n)
                    for table, n in sorted(counts.items())
                ],
                kept_shared=kept_shared,
            )
            # The sweep takes over from here if this process stops before the stores are done.
            ms.execute(
                "INSERT INTO member_erasures "
                "(erased_user_id, self_requested, receipt, staged_files, kept_items, "
                "next_attempt_at) "
                "VALUES (%s, %s, %s::jsonb, %s::jsonb, %s::jsonb, NOW() + INTERVAL '5 minutes')",
                (
                    user_id,
                    receipt.self_requested,
                    receipt.model_dump_json(),
                    json.dumps(staged_files),
                    json.dumps(kept_items),
                ),
            )
    finally:
        _release_sources(source_ids, user_id)

    try:
        users_service.finish_credential_revocation(revoked, clear_permission_cache=True)
        for row in sessions or []:
            invalidate_sid_cache(row["id"])
        _forget_cached(user_id, [str(r["id"]) for r in attachments or []])

        # When members delete themselves, the revocation above is audited under their own id.
        _delete_rows(ms, user_id)

        result = _erase_stores(user_id, staged_files, kept_items)
        _apply_pass(receipt, result)
        _record_pass(ms, user_id, receipt, result)
        _audit(
            USER_ERASURE_COMPLETED if result.complete else USER_ERASURE_PARTIAL,
            receipt,
            admin_ids=[by_admin_user_id] if by_admin_user_id else users_service.list_admin_ids(),
        )
    except Exception as exc:  # noqa: BLE001 - the account is gone; an error would deny that
        _log.exception("user_erasure: stopped after the account was deleted; the sweep goes on")
        receipt.status = "partial"
        receipt.warnings = [*receipt.warnings, f"stopped:{type(exc).__name__}"]
    _log.info(
        "member_erased",
        extra={"event": "member_erased", "user_id": user_id, "status": receipt.status},
    )
    return receipt


def forget_kept_document(owner_id: str, document_id: int, file_path: str) -> None:
    """After an admin deleted a kept document: its original file and what still names it."""
    from services import chat_attachments

    ms = config.get_metadata_store()
    ms.execute(
        # SCOPE-EXEMPT: rows an erased member left with a shared document that is now gone.
        "DELETE FROM chat_attachments WHERE user_id = %s AND document_id = %s",
        (owner_id, document_id),
    )
    ms.execute(
        # SCOPE-EXEMPT: as above.
        "DELETE FROM entity_relations "
        "WHERE user_id = %s AND evidence_type = 'DOCUMENT' AND evidence_id = %s",
        (owner_id, file_path),
    )
    chat_attachments.unlink_member_files(owner_id, [file_path])


def sweep_erasures() -> int:
    """Run another pass for every erasure that is due; return how many closed.

    An erasure made while the knowledge graph was off stays owed to the graph: when the
    graph runs again, its old nodes are deleted then.
    """
    from services import users as users_service

    ms = config.get_metadata_store()
    rows = ms.fetch_all(
        "SELECT erased_user_id, receipt, staged_files, kept_items FROM member_erasures "
        "WHERE next_attempt_at <= NOW() "
        "AND (completed_at IS NULL OR (graph_erased_at IS NULL AND %s)) "
        "ORDER BY next_attempt_at LIMIT 50",
        (config.get_graph_mode() != "disabled",),
    )
    closed = 0
    for row in rows or []:
        user_id = str(row["erased_user_id"])
        try:
            if users_service.get_user_by_id(user_id) is not None:
                # A database restored from an old backup can hold the account again.
                _log.warning("user_erasure: sweep skipped, the account exists again")
                continue
            _delete_rows(ms, user_id)
            result = _erase_stores(
                user_id, list(row["staged_files"] or []), list(row["kept_items"] or [])
            )
            receipt = ErasureReceipt.model_validate(row["receipt"])
            finished_late = receipt.status == "partial" and result.complete
            _apply_pass(receipt, result)
            if _record_pass(ms, user_id, receipt, result):
                closed += 1
            if finished_late:
                _audit(USER_ERASURE_COMPLETED, receipt, admin_ids=users_service.list_admin_ids())
        except Exception:
            _log.exception("user_erasure: sweep failed for one erasure")
    return closed
