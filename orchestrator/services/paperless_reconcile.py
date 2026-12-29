# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Remove documents from Lumogis after they were deleted in paperless (LUM-733).

The poll is strictly ``added__gt``, so it only ever learns about new documents. This
sweep asks paperless about the documents Lumogis already holds, on the back of a poll
tick: a user with no paperless source has no tick, so there is nothing to switch off.

One-way: paperless is only ever read. Rules that keep a live library safe:

* Anything short of a clear answer ends the sweep and removes nothing
  (``PaperlessSweepAborted``).
* A document missing from a list is only a candidate. It is removed when paperless
  answers 404 for that document itself.
* A document in paperless's trash was deleted by someone, so it goes at once. Any other
  404 (an emptied trash, a changed permission, a new empty paperless) is only marked
  ``missing_since`` and goes when all of this holds: it is still missing
  ``_CONFIRM_AFTER_HOURS`` later, paperless still shows other documents of this source,
  and no more than ``_MAX_UNPROVEN`` documents of the WHOLE source are missing without
  trash evidence. Otherwise it is kept and reported in Activity.
* More than that at once, or everything of the source, are all stamped ``held_at`` and
  named in Activity. A held document never goes on absence alone, and no longer counts
  against later removals.

Removal goes through ``purge_document``, the same path as Delete in the Library. The
``external_documents`` row stays, stamped ``removed_upstream_at``: when paperless lists the
document again (restored from its trash), it is taken in again. A document the member
deleted in Lumogis never carries that stamp, so it does not return this way.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from dataclasses import field

from actions.audit import write_audit
from adapters.paperless_source import PaperlessDocument
from adapters.paperless_source import PaperlessExistenceReader
from adapters.paperless_source import PaperlessSweepAborted
from models.actions import AuditEntry
from models.signals import SourceConfig
from services.audit_taxonomy import PAPERLESS_DOCUMENTS_REMOVED
from services.audit_taxonomy import PAPERLESS_DOCUMENTS_RESTORED
from services.audit_taxonomy import PAPERLESS_REMOVAL_HELD
from services.paperless_credentials import PaperlessConnection

import config
from services import document_purge
from services import external_document_index
from services import ingest

_log = logging.getLogger(__name__)

ACTION_REMOVED = PAPERLESS_DOCUMENTS_REMOVED
ACTION_HELD = PAPERLESS_REMOVAL_HELD
ACTION_RESTORED = PAPERLESS_DOCUMENTS_RESTORED

#: Single-document lookups per sweep. The rest stay unchecked and come first next time.
_MAX_LOOKUPS = 200
#: Most documents of one source that may newly be missing without trash evidence before
#: all of them are kept. Counted over the source, never over one sweep: a sweep sees only a part.
_MAX_UNPROVEN = 5
#: How long a document must stay missing before it goes without trash evidence. A day, so
#: that a paperless being restored or reconfigured is not read as a deletion.
_CONFIRM_AFTER_HOURS = 24
#: Names listed in one Activity row.
_MAX_NAMES = 20
#: A standing problem is reported again after this long, not on every sweep.
_HELD_REPEAT_DAYS = 7
#: Restored documents taken in again per sweep. The rest come next time.
_MAX_RESTORES = 50


@dataclass
class SweepResult:
    checked: int = 0
    removed: list[str] = field(default_factory=list)
    restored: list[str] = field(default_factory=list)
    held: int = 0
    aborted: str | None = None


def _env_int(var: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(var, "") or default))
    except ValueError:
        return default


def sweep_source(source: SourceConfig, conn: PaperlessConnection) -> SweepResult:
    """Check this source's due documents and remove the ones deleted in paperless."""
    result = SweepResult()
    max_docs = _env_int("PAPERLESS_RECONCILE_MAX_DOCS", 1000)
    if max_docs == 0:
        return result

    _retry_partial_purges(source)

    rows = _due_rows(source, max_docs)
    gone = _due_removed(source, max_docs)
    if not rows and not gone:
        return result

    if conn.base_url.rstrip("/") != (source.url or "").rstrip("/"):
        # The ids came from the source's address. Asking another server about them
        # would read its unrelated documents as ours.
        _note_held(
            source,
            "address",
            "Lumogis is not checking for documents deleted in Paperless: the address saved "
            "with the Paperless key is different from the address of this source.",
        )
        result.aborted = "address_mismatch"
        return result

    reader = PaperlessExistenceReader(conn)
    missing: list[dict] = []
    try:
        lookups = 0
        any_listed = False
        for start in range(0, len(rows), reader.BATCH):
            batch = rows[start : start + reader.BATCH]
            present = reader.present([int(r["external_id"]) for r in batch])
            listed = [r for r in batch if int(r["external_id"]) in present]
            any_listed = any_listed or bool(listed)
            kept: list[dict] = []
            for row in batch:
                if int(row["external_id"]) in present:
                    continue
                if lookups >= _MAX_LOOKUPS:
                    break
                lookups += 1
                if reader.lookup(int(row["external_id"])) == "missing":
                    missing.append(row)
                else:
                    kept.append(row)
            _stamp_listed(source, listed)
            _stamp(source, kept)
            result.checked += len(listed) + len(kept)
        result.checked += len(missing)
        proven: list[dict] = []
        confirmed: list[dict] = []
        if missing:
            trashed = reader.trashed()
            proven = [r for r in missing if int(r["external_id"]) in trashed]
            unproven = [r for r in missing if int(r["external_id"]) not in trashed]
            confirmed = _confirmed(source, reader, unproven, trashed, any_listed, result)
    except PaperlessSweepAborted as exc:
        result.aborted = exc.code
        _log.warning("paperless_reconcile_aborted source_id=%s code=%s", source.id, exc.code)
        return result

    try:
        for row in proven + confirmed:
            name = _remove(source, row)
            if name is not None:
                result.removed.append(name)
    finally:
        _record_removed(source, result.removed)

    _bring_back(source, reader, gone, result)

    _log.info(
        "paperless_reconcile_done source_id=%s checked=%d removed=%d held=%d restored=%d",
        source.id,
        result.checked,
        len(result.removed),
        result.held,
        len(result.restored),
    )
    return result


def _confirmed(
    source: SourceConfig,
    reader: PaperlessExistenceReader,
    unproven: list[dict],
    trashed: set[int],
    any_listed: bool,
    result: SweepResult,
) -> list[dict]:
    """Mark the unproven documents, and return those that may go without trash evidence.

    Counts over the whole source.
    """
    if not unproven:
        return []
    every = _all_rows(source)
    new = [r for r in every if not r["held"]]
    if not new:
        _mark_missing(source, unproven)
        return []
    ids = {int(r["id"]) for r in unproven}
    marked = [r for r in new if r["marked"] or int(r["id"]) in ids]
    waited = [r for r in unproven if r["waited"] and not r["held"]]
    # A sweep that saw no document at all asks further: when paperless shows nothing, no
    # waiting time may start, or it runs out once a single document is back.
    if len(marked) <= _MAX_UNPROVEN and not waited and any_listed:
        _mark_missing(source, unproven)
        return []

    # The marks cover only what earlier sweeps reached, so ask about every document now.
    shown: set[int] = set()
    for start in range(0, len(every), reader.BATCH):
        batch = every[start : start + reader.BATCH]
        present = reader.present([int(r["external_id"]) for r in batch])
        # Seen again, so a later absence waits from its own start.
        _stamp_listed(
            source, [r for r in batch if r["marked"] and int(r["external_id"]) in present]
        )
        shown |= present
    # Only now: an answer that broke off must not leave a mark behind.
    _mark_missing(source, [r for r in unproven if int(r["external_id"]) not in shown])
    gone = [r for r in new if int(r["external_id"]) not in shown | trashed]
    if not shown:
        _hold(
            source,
            gone,
            result,
            "all",
            "Paperless shows none of the documents Lumogis has from it, so they were kept: "
            f"{_names(source, gone)}. If you did delete them, delete them in the Library too.",
        )
        return []
    if len(gone) > _MAX_UNPROVEN:
        _hold(
            source,
            gone,
            result,
            "many",
            f"Kept {len(gone)} documents that Paperless no longer shows: {_names(source, gone)}. "
            "So many at once can mean the Paperless key lost access, so they were not removed. "
            "If you did delete them, delete them in the Library too.",
        )
        return []
    absent = {int(r["external_id"]) for r in gone}
    return [r for r in waited if int(r["external_id"]) in absent]


def _hold(
    source: SourceConfig, rows: list[dict], result: SweepResult, reason: str, message: str
) -> None:
    """Keep these for good unless paperless trashes or lists them, and name them once."""
    if not rows:
        return
    config.get_metadata_store().execute(
        # SCOPE-EXEMPT: owner-keyed bookkeeping, as in `_due_rows`.
        "UPDATE external_documents SET held_at = NOW(), "
        "missing_since = COALESCE(missing_since, NOW()) WHERE user_id = %s AND id = ANY(%s)",
        (source.user_id, [int(r["id"]) for r in rows]),
    )
    result.held = len(rows)
    _log.warning("paperless_reconcile_held source_id=%s reason=%s", source.id, reason)
    _write_held(source, json.dumps({"source_id": str(source.id), "reason": reason}), message)


def _names(source: SourceConfig, rows: list[dict]) -> str:
    """Library names of these documents, the list capped."""
    names = []
    for row in rows[:_MAX_NAMES]:
        library = _library_row(source.user_id, str(row["logical_path"]))
        fallback = f"Paperless document {row['external_id']}"
        names.append(str((library or {}).get("display_name") or fallback))
    return _listed(names, len(rows))


def _due_rows(source: SourceConfig, limit: int) -> list[dict]:
    """Documents not checked recently, least recently checked first."""
    return config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: external_documents has no `scope` column; the source owner's rows.
        "SELECT id, external_id, logical_path, content_hash, chunk_count, "
        "held_at IS NOT NULL AS held, "
        "COALESCE(missing_since < NOW() - make_interval(hours => %s), FALSE) AS waited "
        "FROM external_documents "
        "WHERE user_id = %s AND source_id = %s::uuid AND external_kind = 'paperless' "
        "AND purged_at IS NULL AND external_id ~ '^[0-9]{1,18}$' "
        "AND (last_reconciled_at IS NULL "
        "     OR last_reconciled_at < NOW() - make_interval(secs => %s)) "
        "ORDER BY last_reconciled_at NULLS FIRST, id LIMIT %s",
        (
            _CONFIRM_AFTER_HOURS,
            source.user_id,
            str(source.id),
            _env_int("PAPERLESS_RECONCILE_INTERVAL_S", 1800),
            limit,
        ),
    )


def _due_removed(source: SourceConfig, limit: int) -> list[dict]:
    """Documents this check removed, not asked about recently."""
    return config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: owner-keyed, as in `_due_rows`.
        "SELECT id, external_id FROM external_documents "
        "WHERE user_id = %s AND source_id = %s::uuid AND external_kind = 'paperless' "
        "AND purged_at IS NOT NULL AND removed_upstream_at IS NOT NULL "
        "AND external_id ~ '^[0-9]{1,18}$' "
        "AND (last_reconciled_at IS NULL "
        "     OR last_reconciled_at < NOW() - make_interval(secs => %s)) "
        "ORDER BY last_reconciled_at NULLS FIRST, id LIMIT %s",
        (
            source.user_id,
            str(source.id),
            _env_int("PAPERLESS_RECONCILE_INTERVAL_S", 1800),
            limit,
        ),
    )


def _bring_back(
    source: SourceConfig,
    reader: PaperlessExistenceReader,
    rows: list[dict],
    result: SweepResult,
) -> None:
    """Take in again the removed documents that paperless lists again."""
    try:
        for start in range(0, len(rows), reader.BATCH):
            batch = rows[start : start + reader.BATCH]
            listed = {d.id: d for d in reader.documents([int(r["external_id"]) for r in batch])}
            asked: list[dict] = []
            for row in batch:
                doc = listed.get(int(row["external_id"]))
                if doc is not None and doc.content.strip():
                    if len(result.restored) >= _MAX_RESTORES:
                        continue  # not stamped, so it comes first next time
                    name = _restore(source, row, doc)
                    if name is not None:
                        result.restored.append(name)
                asked.append(row)
            _stamp_removed(source, asked)
    except PaperlessSweepAborted as exc:
        result.aborted = exc.code
        _log.warning("paperless_reconcile_aborted source_id=%s code=%s", source.id, exc.code)
    finally:
        _record_restored(source, result.restored)


def _restore(source: SourceConfig, row: dict, doc: PaperlessDocument) -> str | None:
    """Ingest one restored document. Returns its name, or ``None`` when it was not."""
    store = config.get_metadata_store()
    try:
        ledger = _ledger_marks(source, row)
        if ledger is None or ledger["removed_upstream_at"] is None:
            return None  # deleted in Lumogis since this sweep read it
        # Without this the unchanged text reads as "already ingested" and is skipped.
        store.execute(
            # SCOPE-EXEMPT: owner-keyed, as in `_due_rows`.
            "UPDATE external_documents SET content_hash = '' WHERE user_id = %s AND id = %s",
            (source.user_id, int(row["id"])),
        )
        ingested = ingest.ingest_external_document(
            user_id=source.user_id,
            source_id=str(source.id),
            external_kind="paperless",
            external_document_id=str(row["external_id"]),
            content=doc.content,
            title=doc.title,
            # The poll has been past this document already; its cursor stays.
            poll_watermark=None,
            stored_source_poll_cursor=None,
        )
        if not ingested.advance_external_poll_cursor:
            return None  # partly blocked; still marked, so it is tried again
        unmarked = store.fetch_one(
            # SCOPE-EXEMPT: owner-keyed, as in `_due_rows`.
            "UPDATE external_documents SET purged_at = NULL, removed_upstream_at = NULL, "
            "missing_since = NULL, held_at = NULL "
            # Not if the member deleted it while it was being read.
            "WHERE user_id = %s AND id = %s AND removed_upstream_at IS NOT NULL RETURNING id",
            (source.user_id, int(row["id"])),
        )
        if unmarked is None:
            return None
    except Exception as exc:  # noqa: BLE001 - one failure must not stop the others
        _log.warning(
            "paperless_reconcile_restore_failed source_id=%s doc_id=%s type=%s",
            source.id,
            row["external_id"],
            type(exc).__name__,
        )
        return None
    return doc.title or f"Paperless document {row['external_id']}"


def _stamp_removed(source: SourceConfig, rows: list[dict]) -> None:
    if not rows:
        return
    config.get_metadata_store().execute(
        # SCOPE-EXEMPT: owner-keyed bookkeeping, as in `_due_rows`.
        "UPDATE external_documents SET last_reconciled_at = NOW() "
        "WHERE user_id = %s AND id = ANY(%s)",
        (source.user_id, [int(r["id"]) for r in rows]),
    )


def _stamp(source: SourceConfig, rows: list[dict]) -> None:
    """Checked and still there, though perhaps not for this key: a hold stays."""
    if not rows:
        return
    config.get_metadata_store().execute(
        # SCOPE-EXEMPT: owner-keyed bookkeeping, as in `_due_rows`.
        "UPDATE external_documents SET last_reconciled_at = NOW(), missing_since = NULL "
        "WHERE user_id = %s AND id = ANY(%s)",
        (source.user_id, [int(r["id"]) for r in rows]),
    )


def _stamp_listed(source: SourceConfig, rows: list[dict]) -> None:
    """Listed by paperless again: nothing is wrong with these."""
    if not rows:
        return
    config.get_metadata_store().execute(
        # SCOPE-EXEMPT: owner-keyed bookkeeping, as in `_due_rows`.
        "UPDATE external_documents SET last_reconciled_at = NOW(), missing_since = NULL, "
        "held_at = NULL WHERE user_id = %s AND id = ANY(%s)",
        (source.user_id, [int(r["id"]) for r in rows]),
    )


def _mark_missing(source: SourceConfig, rows: list[dict]) -> None:
    """Checked and gone, without trash evidence. The first sighting is kept."""
    if not rows:
        return
    config.get_metadata_store().execute(
        # SCOPE-EXEMPT: owner-keyed bookkeeping, as in `_due_rows`.
        "UPDATE external_documents SET last_reconciled_at = NOW(), "
        "missing_since = COALESCE(missing_since, NOW()) "
        "WHERE user_id = %s AND id = ANY(%s)",
        (source.user_id, [int(r["id"]) for r in rows]),
    )


def _all_rows(source: SourceConfig) -> list[dict]:
    return config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: owner-keyed, as in `_due_rows`.
        "SELECT id, external_id, logical_path, held_at IS NOT NULL AS held, "
        "missing_since IS NOT NULL AS marked "
        "FROM external_documents "
        "WHERE user_id = %s AND source_id = %s::uuid AND external_kind = 'paperless' "
        "AND purged_at IS NULL AND external_id ~ '^[0-9]{1,18}$' ORDER BY id",
        (source.user_id, str(source.id)),
    )


def _library_row(user_id: str, logical_path: str) -> dict | None:
    return config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: the owner's personal row; external documents are never shared.
        "SELECT id, display_name FROM file_index "
        "WHERE user_id = %s AND file_path = %s AND scope = 'personal'",
        (user_id, logical_path),
    )


def _ledger_marks(source: SourceConfig, row: dict) -> dict | None:
    """The row's deletion marks as they are now; the member may delete during a sweep."""
    return config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: owner-keyed, as in `_due_rows`.
        "SELECT purged_at, removed_upstream_at FROM external_documents "
        "WHERE user_id = %s AND id = %s",
        (source.user_id, int(row["id"])),
    )


def _remove(source: SourceConfig, row: dict) -> str | None:
    """Purge one document. Returns its name, or ``None`` when it is still there."""
    path = str(row["logical_path"])
    fallback = f"Paperless document {row['external_id']}"
    try:
        ledger = _ledger_marks(source, row)
        if ledger is None or ledger["purged_at"] is not None:
            return None  # deleted in Lumogis since this sweep read it
        library = _library_row(source.user_id, path)
        if library is None:
            # Ingested before LUM-724 and never backfilled, so `purge_document` has no
            # row to start from. Give it one rather than write a second way to delete.
            external_document_index.record(
                user_id=source.user_id,
                logical_path=path,
                file_hash=str(row["content_hash"]),
                file_type="",
                chunk_count=int(row["chunk_count"] or 0),
                display_name=fallback,
                ocr_used=True,
                strict=True,
            )
            library = _library_row(source.user_id, path)
        if library is None:
            raise RuntimeError("no library row to purge")

        purge = document_purge.purge_document(
            user_id=source.user_id, document_id=int(library["id"])
        )
        if not purge.postgres_deleted:
            raise RuntimeError("purge did not complete")
    except Exception as exc:  # noqa: BLE001 - one failure must not stop the others
        # Not stamped, so the next sweep tries it first.
        _log.warning(
            "paperless_reconcile_remove_failed source_id=%s doc_id=%s type=%s",
            source.id,
            row["external_id"],
            type(exc).__name__,
        )
        return None

    try:
        config.get_metadata_store().execute(
            # SCOPE-EXEMPT: owner-keyed, as in `_due_rows`.
            "UPDATE external_documents SET removed_upstream_at = NOW(), "
            "last_reconciled_at = NOW(), missing_since = NULL, held_at = NULL "
            "WHERE user_id = %s AND id = %s",
            (source.user_id, int(row["id"])),
        )
    except Exception:  # noqa: BLE001 - the purge marked it `purged_at`; it stays hidden
        _log.warning("paperless_reconcile: ledger mark failed id=%s", row["id"], exc_info=True)
    return str(library.get("display_name") or fallback)


def _retry_partial_purges(source: SourceConfig) -> None:
    """Finish deletes whose search or graph step failed earlier.

    The scheduled sweep retries every tombstone too; this does this source's own right
    away. Until it succeeds the text is still searchable.
    """
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: purged_documents tombstones are owner-keyed.
        "SELECT document_id FROM purged_documents "
        "WHERE user_id = %s AND resolved_at IS NULL AND starts_with(file_path, %s) "
        "ORDER BY document_id LIMIT 200",
        (source.user_id, f"{external_document_index.PAPERLESS_SCHEME}{source.id}/"),
    )
    for row in rows:
        try:
            document_purge.purge_document(
                user_id=source.user_id, document_id=int(row["document_id"])
            )
        except Exception:  # noqa: BLE001 - retried on the next sweep
            _log.warning(
                "paperless_reconcile: purge retry failed document_id=%s",
                row["document_id"],
                exc_info=True,
            )


def _listed(names: list[str], total: int) -> str:
    """The names for an Activity row, the list capped."""
    more = f" and {total - _MAX_NAMES} more" if total > _MAX_NAMES else ""
    return ", ".join(names[:_MAX_NAMES]) + more


def _record_removed(source: SourceConfig, names: list[str]) -> None:
    if not names:
        return
    listed = _listed(names, len(names))
    write_audit(
        AuditEntry(
            action_name=ACTION_REMOVED,
            connector="paperless",
            mode="DO",
            input_summary=json.dumps({"source_id": str(source.id), "count": len(names)}),
            result_summary=f"Deleted in Paperless, so removed from Lumogis: {listed}",
            user_id=source.user_id,
        )
    )


def _record_restored(source: SourceConfig, names: list[str]) -> None:
    if not names:
        return
    write_audit(
        AuditEntry(
            action_name=ACTION_RESTORED,
            connector="paperless",
            mode="DO",
            input_summary=json.dumps({"source_id": str(source.id), "count": len(names)}),
            result_summary=f"Back in Paperless, so back in Lumogis: {_listed(names, len(names))}",
            user_id=source.user_id,
        )
    )


def _note_held(source: SourceConfig, reason: str, message: str) -> None:
    """Say in Activity that documents were kept, at most once a week per reason."""
    marker = json.dumps({"source_id": str(source.id), "reason": reason})
    recent = config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: audit_log has no `scope` column; the source owner's own rows.
        "SELECT 1 AS seen FROM audit_log WHERE user_id = %s AND action_name = %s "
        "AND input_summary = %s AND executed_at > NOW() - make_interval(days => %s) LIMIT 1",
        (source.user_id, ACTION_HELD, marker, _HELD_REPEAT_DAYS),
    )
    _log.warning("paperless_reconcile_held source_id=%s reason=%s", source.id, reason)
    if recent:
        return
    _write_held(source, marker, message)


def _write_held(source: SourceConfig, marker: str, message: str) -> None:
    write_audit(
        AuditEntry(
            action_name=ACTION_HELD,
            connector="paperless",
            mode="DO",
            input_summary=marker,
            result_summary=message,
            user_id=source.user_id,
        )
    )
