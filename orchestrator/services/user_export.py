# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Per-user backup export and import service.

Owns the entire per-user export / import / dry-run / pruning lifecycle.
Route handlers in :mod:`routes.me` and :mod:`routes.admin_users` stay
thin — they delegate immediately to functions in this module.

See ``docs/guides/per-user-export-format.md`` for the archive format. The
decision numbers (D1–D16) cited below come from the design of this feature.
Single source of truth for:

* the per-user Postgres table allowlist (``_USER_EXPORT_TABLES``),
* the credential redaction deny-list (``_REDACTED_FIELD_SUFFIXES``),
* the parent vs leaf PK collision policy (D4 + arbitration F4),
* the hybrid retention pruning policy (D8),
* the manifest schema (``_MANIFEST_FORMAT_VERSION``).

Public API (callable from routes / tests):

* :func:`export_user`
* :func:`enumerate_user_data_sections`
* :func:`dry_run_import`
* :func:`import_user`
* :func:`list_archives`
* :func:`prune_user_archives`
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import stat
import uuid
import zipfile
from datetime import datetime
from datetime import timezone
from pathlib import Path
from pathlib import PurePosixPath
from typing import Any

from actions.audit import write_audit
from models.actions import AuditEntry
from models.auth import Role
from models.user_export import ArchiveEntry
from models.user_export import ArchiveInventoryEntry
from models.user_export import ArchiveMeta
from models.user_export import DanglingReference
from models.user_export import ImportPlan
from models.user_export import ImportPreconditions
from models.user_export import ImportReceipt
from models.user_export import ImportRefused
from models.user_export import Manifest
from models.user_export import PruneDecision
from models.user_export import PruneReceipt
from models.user_export import SectionSummary
from visibility import authored_by_filter

import config
from services import document_purge
from services import media_storage
from services import memories
from services import users as users_service

_log = logging.getLogger(__name__)


# ─── Constants ──────────────────────────────────────────────────────────────

_BACKUP_DIR = Path("/workspace/backups")
_USER_EXPORT_DIR = Path(os.environ.get("USER_EXPORT_DIR", str(_BACKUP_DIR / "users")))
_USER_EXPORT_KEEP_MIN = int(os.environ.get("USER_EXPORT_KEEP_MIN", "3"))
_USER_EXPORT_MAX_AGE_DAYS = int(os.environ.get("USER_EXPORT_MAX_AGE_DAYS", "30"))

_MANIFEST_FORMAT_VERSION = 1
_SUPPORTED_FORMAT_VERSIONS = frozenset({1})

_MAX_ARCHIVE_BYTES = int(os.environ.get("USER_EXPORT_MAX_ARCHIVE_BYTES", str(500 * 1024 * 1024)))
_MAX_PER_ENTRY_BYTES = int(
    os.environ.get("USER_EXPORT_MAX_PER_ENTRY_BYTES", str(100 * 1024 * 1024))
)

# Left free for the manifest, the README and the ZIP's own directory.
_ZIP_RESERVE_BYTES = 4 * 1024 * 1024

_QDRANT_COLLECTIONS: tuple[str, ...] = (
    "documents",
    "conversations",
    "entities",
    "signals",
)

# The hard-coded allowlist of per-user Postgres tables to export.
# Every entry is verified against postgres/init.sql + migrations during
# self-review (plan §"Postgres tables — _USER_EXPORT_TABLES").
# A table is in this list ⇔ it has a user_id column AND its rows belong
# to a single user. Global tables (app_settings, kg_settings) are
# excluded; the regression test `test_user_export_tables_exhaustive`
# (Pass 4) trips when a future migration adds a user-scoped table
# not declared here.
_USER_EXPORT_TABLES: tuple[str, ...] = (
    # Tables with a `scope` column → use `authored_by_filter` (D4).
    "file_index",
    "entities",
    "sessions",
    # LUM-1040: before web_conversations, which point at it (project_id FK).
    "projects",
    "web_conversations",
    "web_messages",
    # LUM-1222: the facts the member confirmed or was offered, after the chats they name,
    # and the marks that keep deleted ones from coming back (hashed words only).
    "facts",
    "fact_marks",
    # LUM-1047: no scope column (user_id-only filter); listed here so it imports after
    # web_messages (FK).
    "web_message_ratings",
    "notes",
    "audio_memos",
    "signals",
    "review_queue",
    "action_log",
    "audit_log",
    # Tables WITHOUT a `scope` column → user_id-only filter.
    "entity_relations",
    # MCP memory write surface (LUM-291) — per-user, no scope column.
    "memories",
    "entity_edges",
    "sources",
    "external_documents",
    "relevance_profiles",
    "review_decisions",
    "known_distinct_entity_pairs",
    "connector_permissions",
    "routine_do_tracking",
    "deduplication_runs",
    "dedup_candidates",
    "routines",
    "feedback_log",
    "edge_scores",
    "constraint_violations",
    # LUM-967 per-member name rules (keyed by name, not entity id).
    "entity_name_rules",
    # Phase-5 capture tables — user_id-only filter (no scope column).
    "captures",
    "capture_attachments",
    "capture_transcripts",
    "capture_links",  # LUM-1102: pages read from links saved in notes
    # Notification prefs (migration 031) — per-user routing settings, no scope column.
    "notification_preferences",
    "notification_user_settings",
    # Privacy mode per-user restriction (LUM-194); no scope column.
    "privacy_user_settings",
    # Personal instructions (LUM-1018); user_id PK, no scope column.
    "member_instructions",
    # Reminders (LUM-1143); no scope column, and no row points at them.
    "reminders",
    # Email taxonomy + rules (LUM-629) — user-editable classification config,
    # composite PK (user_id, slug/rule_id), no scope column → user_id-only.
    "email_category_taxonomy",
    "email_classification_rule",
    # Label suggestions turned down (migration 123); a per-user setting.
    "email_label_turned_down",
    # Which folder each category has in a mailbox (migration 121); after ``sources``.
    "email_mailbox_folder",
    # Organize (label/move) history (migration 060) and outbound-send audit
    # (migration 062) — portable per-user content, no scope column.
    "email_organize_log",
    "email_sent_log",
    # LUM-819 — the extracted message text behind email search. Exported, not
    # omitted: this is the user's own mail, and it is the one table in the
    # email family that holds message CONTENT rather than metadata about it.
    # `email_body_text_dead` is deliberately NOT here — it records which
    # messages could not be re-fetched, which is operational state about the
    # backfill, not user content.
    "email_body_text",
    # LUM-820 — bounces. Exported because "this message you sent did not
    # arrive" is a fact about the user's own correspondence, not operational
    # telemetry: an export missing it would hand back a sent-log that overstates
    # what was actually delivered.
    "email_bounce",
    # LUM-697 — a subscription list and suppression rules are genuinely the
    # user's own data and should leave with them.
    "email_unsubscribe_target",
    "email_sender_rule",
    # LUM-695 — attachment METADATA (filename/mime/size/part_index) is portable
    # user content and travels with the signals it annotates. The attachment
    # BYTES are never stored, so there is nothing else to carry; the staging
    # index exports its rows too, but the on-disk blobs are deliberately not in
    # the archive (they are transient pre-send scratch, swept by proposal state).
    "email_attachment",
    "email_attachment_staged",
    # LUM-1132: end, place and description of the member's calendar signals.
    "calendar_events",
    # LUM-727 — the user's own filing rules are user-owned configuration and
    # travel with the ledger they act on. Before the ledger, which names them.
    "email_attachment_rule",
    # LUM-702 — which email each auto-filed document came from, and how to take
    # it back. Provenance is user-owned content: without it an exported library
    # carries documents whose origin is unexplainable.
    "email_attachment_ingest_log",
    # Per-(user, signal) triage state (LUM-643) — durable, portable user-owned
    # decisions (needs-you / good-to-know / snoozed / done); composite PK
    # (user_id, signal_id), no scope column → user_id-only. FK targets (signals)
    # are exported alongside.
    "signal_triage",
    # LUM-1111: who a speaker takes this member for, their choices, and their own log of
    # decisions (signals only). In the archive, never imported (``_EXPORT_ONLY_TABLES``).
    "speaker_member_identity",
    "speaker_identity_log",
)

# Exported so the member has a copy, but skipped on import. Another install has another Home
# Assistant, voiceprints and trial, so the speaker rows could only identify the wrong person
# there. Staged mail files are not in the archive, so their rows are dead there and
# ``storage_key`` names this install's folder.
_EXPORT_ONLY_TABLES: frozenset[str] = frozenset(
    {"speaker_member_identity", "speaker_identity_log", "email_attachment_staged"}
)

# Tables with a `user_id` column that are deliberately omitted from
# the standard per-user zip export. Source of truth for both:
#
# * the exhaustiveness regression test
#   (``_INTENTIONAL_EXCLUSIONS`` in
#   ``tests/test_user_export_tables_exhaustive.py`` reads this set so
#   newly-omitted tables propagate automatically), AND
# * the manifest emission below — the ``omissions`` key turns each
#   entry into a structured ``{table, reason}`` row so downstream
#   tooling and tests can assert per-table without parsing free text.
#
# Each entry's value is the human-readable reason that lands in the
# archive manifest. Reasons MUST be distinct
# (``test_omitted_user_tables_have_unique_reason_strings`` pins this),
# preventing accidental copy/paste when a future chunk omits another
# table.
_OMITTED_USER_TABLES: dict[str, str] = {
    # Per-user connector credentials (per ADR
    # ``per_user_connector_credentials``) — the table holds Fernet
    # ciphertext sealed with the household ``LUMOGIS_CREDENTIAL_KEY``,
    # which is NOT included in the export bundle. Re-encrypting under
    # the recipient's key would require the operator's secret to
    # transit a portable archive; out of scope for v1. Raw pg_dump
    # backups still carry the ciphertext (and need the matching
    # household key to decrypt).
    "user_connector_credentials": "excluded (sensitive, non-portable in standard export)",
    "user_batch_jobs": "excluded (operational queue state, non-portable)",
    # LUM-1211: a wish the member's browser takes within minutes; the found offers are in the
    # chat answer, which is exported.
    "browser_searches": (
        "excluded (search requests that end within minutes; the answer is in the chat)"
    ),
    # LUM-965 merge undo records name this instance's serial ``entity_relations.id``
    # values, which import drops and re-issues, so every id array in a record would
    # name the wrong rows at the destination. ``make backup`` (pg_dump) keeps ids
    # consistent and carries the table.
    "entity_merges": (
        "excluded (merge undo records name this instance's serial relation ids; not portable)"
    ),
    # LUM-966: a hide points at ANOTHER member's entry id, which means nothing at a
    # destination install; the tombstones are ids-only retry state for Qdrant and
    # the graph. ``entity_name_rules`` stays exported: it now carries the won't-learn
    # list and the document paths for the re-read offer, which are the member's own data.
    "entity_hidden": "excluded (hides point at other members' entries; not portable)",
    "entity_deletions": "excluded (delete retry tombstones, ids only; operational)",
    "entity_map_places": (
        "excluded (derived: where entries stand on the map; it arranges itself again)"
    ),
    # LUM-1111: the ten-minute copy of a voice conversation; its conversation row belongs to the
    # household and is not exported.
    "speaker_messages": "excluded (ten-minute copy of a household voice conversation)",
    "action_proposals": "excluded (Ask/Do proposal queue; operational, non-portable)",
    # LUM-1017: a chat attachment row names a stored file under this instance's uploads
    # folder. Once sent, the file is a Library document (``file_index``, exported); a file
    # that was never sent is a draft the 24 h sweep removes.
    "chat_attachments": (
        "excluded (names files in this instance's uploads folder; sent ones are Library "
        "documents; project files are Library links, so a project is exported without them)"
    ),
    # Bulk-cleanup job state (migration 061) — pending/backfilling/executing
    # state machine tied to this instance's live IMAP walk cursors, not
    # meaningful portable content. The organize log (undo-able outcomes it
    # produces) is exported; the job bookkeeping that drove it is not.
    "email_cleanup_job": "excluded (operational cleanup job state, non-portable)",
    # Migration 122: kept 30 days, and a step names this install's mailbox and signal ids.
    # ``email_organize_log.step_id`` is dropped on import (``_IMPORT_DROPPED_COLUMNS``).
    "email_sort_step": "excluded (30-day list of sorting steps; holds ids of this install)",
    # Web Push subscription rows are per-user *device handles* —
    # endpoint URLs minted by the recipient's browser/push service
    # against this Lumogis origin. Replaying them at a destination
    # install would either 404 (different origin) or — worse — push
    # the user's notifications to a stale device they have since
    # forgotten. Subscriptions are re-registered at the destination
    # by the SPA service worker.
    "webpush_subscriptions": "excluded (per-device push endpoint; re-registered at destination)",
    # Refresh-token revocations are per-instance auth state. The JTIs
    # are minted under the source instance's ``LUMOGIS_JWT_REFRESH_SECRET``
    # and are meaningless at the destination (different secret → tokens
    # would never validate, so revocations are inert). Forward-compat
    # scaffolding only in v1 (table is INERT — see migration 019).
    "auth_refresh_revocations": (
        "excluded (per-instance auth state; tokens unrecoverable at destination)"
    ),
    # Dual-token browser sessions (LUM-29): refresh hashes bind to this instance's
    # JWT secrets; destination installs mint fresh cookies after login.
    "auth_sessions": (
        "excluded (per-instance refresh session hashes; JWT secret-bound; non-portable)"
    ),
    # Hard-delete tombstones (LUM-162) coordinate in-flight purge vs session_end
    # jobs on the source instance; they are not meaningful portable user content.
    "purged_conversations": (
        "excluded (purge tombstone bookkeeping; source-instance coordination)"
    ),
    # Document hard-delete tombstones (LUM-500) — same contract as conversations.
    "purged_documents": (
        "excluded (document purge tombstone bookkeeping; source-instance coordination)"
    ),
    # Migration 131: why a file became no document. Reading the files again makes it anew.
    "unread_files": "excluded (notes on files without a document; made again by reading)",
    # Forgot-password tokens (LUM-65) — same contract as ``mcp_tokens``: rows
    # hold the SHA-256 of a live bearer credential. Exporting the hashes would
    # move redeemable-adjacent material into a portable archive, and exporting
    # the metadata without them would be dead state at the destination, since
    # the plaintext only ever existed in one email. Rows are 30-minute-lived
    # and single-use; a user who needs one at the destination asks for a new one.
    "password_reset_tokens": (
        "excluded (short-lived single-use credential hashes; not portable content)"
    ),
}


# ---------------------------------------------------------------------------
# Tables WITHOUT a `user_id` column that are nonetheless OUT OF SCOPE
# for the per-user export (per ADR ``credential_scopes_shared_system``).
#
# These tables hold household-shared / operator-owned secrets and are
# never user-owned. The schema-walk in
# ``tests/test_user_export_tables_exhaustive.py:_user_scoped_tables_from_sql``
# already skips tables without a ``user_id`` column, so these never
# appear in ``_USER_EXPORT_TABLES`` in the first place — but the
# omission is recorded explicitly here as the **declarative omission
# registry** that the dedicated regression test
# ``tests/test_non_user_export_omissions.py`` reads. This guarantees a
# future schema-touching change to either tier table doesn't silently
# add it to a user export bundle.
#
# Reasons MUST be distinct (mirrors the
# ``test_omitted_user_tables_have_unique_reason_strings`` invariant
# above; the new test for ``_OMITTED_NON_USER_TABLES`` enforces the
# same uniqueness contract).
# ---------------------------------------------------------------------------
_OMITTED_NON_USER_TABLES: dict[str, str] = {
    # Migration 122: the mails of a step, reached only through ``email_sort_step``.
    "email_sort_step_item": "excluded (mails of a sorting step; goes with email_sort_step)",
    # Household-shared connector credentials (per ADR
    # ``credential_scopes_shared_system``) — Fernet ciphertext sealed
    # with the household ``LUMOGIS_CREDENTIAL_KEY``. Per-user export
    # bundles never carry tier-table material; operator backup =
    # pg_dump of the table (recipient needs the household key).
    "household_connector_credentials": (
        "excluded (household-tier; sensitive, non-portable in standard export)"
    ),
    # Instance/system connector credentials (per ADR
    # ``credential_scopes_shared_system``) — same crypto as household
    # tier; operator-owned, never user-owned. Same omission rationale.
    "instance_system_connector_credentials": (
        "excluded (instance/system tier; sensitive, non-portable in standard export)"
    ),
}


# Tables that have a `scope` column. The export filter is
# (scope IN ('personal','shared') AND user_id = $me); other tables get
# user_id-only filtering.
_TABLES_WITH_SCOPE: frozenset[str] = frozenset(
    {
        "file_index",
        "entities",
        "sessions",
        "projects",
        "web_conversations",
        "facts",
        "notes",
        "audio_memos",
        "signals",
        "review_queue",
        "action_log",
        "audit_log",
    }
)

# Parent tables — PKs other tables FK into. Per the F4 arbitration, a
# UUID collision on any of these refuses the import (409); a leaf
# collision is recorded as a warning.
# Each entry is (table_name, pk_column_name).
_PARENT_TABLES: tuple[tuple[str, str], ...] = (
    ("entities", "entity_id"),
    ("sessions", "session_id"),
    ("projects", "project_id"),  # LUM-1040: web_conversations / chat_attachments point at it
    ("notes", "note_id"),
    ("audio_memos", "audio_id"),
    ("signals", "signal_id"),
    ("sources", "id"),
    ("deduplication_runs", "run_id"),
    ("web_conversations", "conversation_id"),  # web_messages points at it
    ("captures", "id"),  # attachments, transcripts and links point at it
)

# Leaf tables with SERIAL/BIGSERIAL primary keys. On import we drop the
# `id` column so Postgres allocates a fresh sequence value — re-using
# the originating instance's serial id would either collide (unsafe in
# the source-instance round-trip case) or skip a row that operators
# expect to land. On an empty install a kept id would land, but the
# sequence would later hand it out again and that insert would fail.
_SERIAL_PK_TABLES: frozenset[str] = frozenset(
    {
        "file_index",
        "entity_relations",
        "review_queue",
        "connector_permissions",
        "routine_do_tracking",
        "action_log",
        "audit_log",
        "feedback_log",
        "edge_scores",
        "dedup_candidates",
        "speaker_identity_log",
        "email_organize_log",
        "external_documents",
        "email_attachment_ingest_log",
    }
)

_REDACTED_FIELD_SUFFIXES: tuple[str, ...] = (
    "_secret",
    "_hash",
    "_token",
    "_credential",
    "_jti",
)

# Safe column-name regex; used as defence-in-depth before splicing
# column names back into INSERT statements on the import path.
_COL_RE = re.compile(r"[a-z_][a-z0-9_]*")

# Graph labels and property names are spliced into Cypher too; labels have capitals.
_GRAPH_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


# ─── Pure helpers (no I/O — individually unit-testable) ─────────────────────


def _redact_credentials(user_row: dict) -> dict:
    """Apply D5: blank every credential-shaped column.

    Returns a NEW dict (does not mutate input). Any column name ending
    in one of ``_REDACTED_FIELD_SUFFIXES`` is set to ``None``. The
    archive carries enough information to recreate the user account but
    never the credentials needed to forge a session against either the
    source or destination instance.
    """
    out: dict = {}
    for key, value in user_row.items():
        if any(key.endswith(suffix) for suffix in _REDACTED_FIELD_SUFFIXES):
            out[key] = None
        else:
            out[key] = value
    return out


def _safe_graph_names(labels, properties) -> bool:
    """True when every label and property name of an archive's graph node is a plain name."""
    return all(
        isinstance(name, str) and _GRAPH_NAME_RE.fullmatch(name) for name in (*labels, *properties)
    )


def _validate_zip_entry_names(names: list[str]) -> list[str]:
    """Return the list of entry names that fail the zip-slip check.

    Returned list is empty when every entry is safe. Rejects:

    * absolute paths (``/foo/bar``)
    * leading or embedded ``..`` segments (``../etc/passwd``,
      ``foo/../bar``)
    * Windows drive prefixes (``C:/foo``)
    * NUL bytes anywhere
    * blank entry names
    """
    bad: list[str] = []
    for name in names:
        if not name or "\x00" in name:
            bad.append(name)
            continue
        if name.startswith("/") or (len(name) >= 2 and name[1] == ":"):
            bad.append(name)
            continue
        # Resolve the path notionally; any segment of `..` is a slip.
        parts = PurePosixPath(name).parts
        if any(p == ".." for p in parts):
            bad.append(name)
            continue
    return bad


def _resolve_archive_path(archive_path: str) -> Path:
    """Validate ``archive_path`` is under the ``_USER_EXPORT_DIR`` allowlist.

    Resolves both the input and the allowed root, then asserts the input
    is a sub-path. Raises :class:`ImportRefused` with
    ``refusal_reason='forbidden_path'`` on mismatch.
    """
    candidate = Path(archive_path)
    if not candidate.is_absolute():
        candidate = (_USER_EXPORT_DIR / candidate).resolve()
    else:
        candidate = candidate.resolve()
    allowed = _USER_EXPORT_DIR.resolve()
    try:
        candidate.relative_to(allowed)
    except ValueError as exc:
        raise ImportRefused(
            "forbidden_path",
            {
                "archive_path": archive_path,
                "allowed_root": str(allowed),
            },
        ) from exc
    return candidate


def _parse_manifest(zf: zipfile.ZipFile) -> Manifest:
    """Extract + parse ``manifest.json`` from an open archive.

    Raises :class:`ImportRefused` (``manifest_invalid``) when the file
    is absent, unreadable, or has the wrong shape.
    """
    if "manifest.json" not in zf.namelist():
        raise ImportRefused("manifest_invalid", {"missing": "manifest.json"})
    try:
        raw = json.loads(zf.read("manifest.json"))
    except (json.JSONDecodeError, KeyError) as exc:
        raise ImportRefused("manifest_invalid", {"parse_error": str(exc)}) from exc
    try:
        return Manifest(
            format_version=int(raw["format_version"]),
            exported_at=datetime.fromisoformat(raw["exported_at"]),
            exporting_user_id=str(raw["exporting_user_id"]),
            exported_user_email=str(raw["exported_user_email"]),
            exported_user_role=str(raw["exported_user_role"]),
            scope_filter=str(raw.get("scope_filter", "authored_by_me")),
            falkordb_edge_policy=str(
                raw.get("falkordb_edge_policy", "personal_intra_user_authored")
            ),
            sections=list(raw.get("sections") or []),
            falkordb_external_edge_count=int(raw.get("falkordb_external_edge_count", 0)),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ImportRefused("manifest_invalid", {"shape_error": str(exc)}) from exc


def _validate_manifest(manifest: Manifest) -> list[str]:
    """Return human-readable errors describing manifest content problems.

    Empty list means the manifest is valid. Pure: no I/O.
    """
    errors: list[str] = []
    if manifest.format_version not in _SUPPORTED_FORMAT_VERSIONS:
        errors.append(
            f"format_version {manifest.format_version} not supported "
            f"(this build supports: {sorted(_SUPPORTED_FORMAT_VERSIONS)})"
        )
    if manifest.scope_filter != "authored_by_me":
        errors.append(
            f"scope_filter {manifest.scope_filter!r} not supported (v1 ships only 'authored_by_me')"
        )
    for section in manifest.sections:
        kind = section.get("kind")
        if kind not in {
            "postgres",
            "qdrant",
            "falkordb",
            "user_record",
            "capture_media",
            "document_files",
        }:
            errors.append(f"unknown section kind: {kind!r}")
    return errors


def _enumerate_archive(zf: zipfile.ZipFile) -> list[ArchiveEntry]:
    """List every entry in the archive (filename + uncompressed size)."""
    return [ArchiveEntry(name=info.filename, size_bytes=info.file_size) for info in zf.infolist()]


def _decide_pruning(
    archives: list[ArchiveMeta],
    *,
    keep_min: int,
    max_age_days: int,
    now: datetime,
) -> PruneDecision:
    """D8 hybrid policy: keep newest ``keep_min``; prune anything older
    than ``max_age_days`` once the floor is satisfied.

    Pure function — no I/O, no clock side-effects (caller passes ``now``).
    """
    if not archives:
        return PruneDecision()
    cutoff = now.timestamp() - max_age_days * 86400
    by_newest = sorted(archives, key=lambda a: a.mtime.timestamp(), reverse=True)
    decision = PruneDecision()
    # The newest `keep_min` are always kept.
    keep_set = set(a.path for a in by_newest[:keep_min])
    for arch in by_newest:
        if arch.path in keep_set:
            decision.keep.append(arch.path)
            decision.reason_per_path[arch.path] = "within_keep_min"
            continue
        if arch.mtime.timestamp() < cutoff:
            decision.prune.append(arch.path)
            decision.reason_per_path[arch.path] = "over_max_age"
        else:
            decision.keep.append(arch.path)
            decision.reason_per_path[arch.path] = "under_max_age"
    return decision


# ─── Audit lifecycle ────────────────────────────────────────────────────────


def _audit_event(
    action: str,
    *,
    user_id: str,
    input_summary: dict | None = None,
    result_summary: dict | None = None,
) -> None:
    """Write a single audit row using the D10 schema.

    ``action`` already includes the ``__user_export__.`` /
    ``__user_import__.`` prefix; the connector is derived from the
    prefix so the audit table can be filtered by either.

    Fail-soft: an audit write error is logged and swallowed; a route
    handler that called this never sees an exception. This matches the
    semantics of the wider ``actions/audit.py:write_audit`` helper.
    """
    if action.startswith("__user_export__."):
        connector = "user_export"
    elif action.startswith("__user_import__."):
        connector = "user_import"
    else:
        connector = "user_export"  # defensive default
    try:
        write_audit(
            AuditEntry(
                action_name=action,
                connector=connector,
                mode="system",
                input_summary=json.dumps(input_summary or {}, default=str),
                result_summary=json.dumps(result_summary or {}, default=str),
                executed_at=datetime.now(timezone.utc),
                user_id=user_id,
            )
        )
    except Exception:
        _log.exception("audit write for %s failed", action)


def _audit_refusal(
    exc: ImportRefused,
    *,
    user_id: str,
    archive_name: str,
    new_user_email: str,
    stage: str,
) -> None:
    """Emit a ``__user_import__.refused`` audit row.

    Used by the top-level ``try/except ImportRefused`` wrappers in
    :func:`dry_run_import` and :func:`import_user` so every precondition
    refusal — whether it fired before or after ``__user_import__.started``
    — leaves a distinct ``.refused`` trail. Failures (uncaught exceptions
    after writes begin) keep their separate ``.failed`` lifecycle event;
    operators can therefore tell ``refused`` (clean rollback, no writes)
    apart from ``failed`` (partial state possible) at a glance.
    """
    _audit_event(
        "__user_import__.refused",
        user_id=user_id,
        input_summary={
            "archive": archive_name,
            "new_user_email": new_user_email,
        },
        result_summary={
            "refusal_reason": exc.refusal_reason,
            "payload": exc.payload,
            "stage": stage,
        },
    )


# ─── Per-table SQL filter helper ────────────────────────────────────────────


def _table_filter(table: str, user_id: str) -> tuple[str, tuple]:
    """Return the ``(WHERE clause, params)`` tuple for ``table``.

    Tables with a ``scope`` column use the `(scope IN
    ('personal','shared') AND user_id = %s)` filter (delegates to
    :func:`visibility.authored_by_filter`); tables without get the
    user_id-only filter.
    """
    if table in _TABLES_WITH_SCOPE:
        return authored_by_filter(user_id)
    return ("user_id = %s", (user_id,))


def _plan_capture_media_export(
    user_id: str,
    attachment_rows: list[dict],
    *,
    media_root: Path | None = None,
) -> tuple[list[dict], list[dict]]:
    """Plan capture attachment blobs for the ZIP under ``captures/media/``.

    Returns ``(planned, omissions)``; :func:`_write_capture_media` copies the planned files.
    Each *planned* row is a dict with ``zip_entry``, ``path`` (absolute :class:`Path`),
    ``storage_key``, ``attachment_id``, ``capture_id``, ``size_bytes``.
    ``path`` must not be serialised to JSON.
    """
    included: list[dict] = []
    omissions: list[dict] = []

    for row in attachment_rows:
        att_id = str(row.get("id", ""))
        cap_id = str(row.get("capture_id", ""))
        sk_raw = row.get("storage_key")
        if not isinstance(sk_raw, str) or not sk_raw.strip():
            omissions.append(
                {
                    "attachment_id": att_id,
                    "capture_id": cap_id,
                    "storage_key": sk_raw,
                    "reason": "bad_storage_key",
                }
            )
            continue
        sk = sk_raw.strip().replace("\\", "/")
        if row.get("user_id") != user_id:
            omissions.append(
                {
                    "attachment_id": att_id,
                    "capture_id": cap_id,
                    "storage_key": sk,
                    "reason": "user_mismatch",
                }
            )
            continue
        try:
            path = media_storage.resolve_storage_key_file(sk, root=media_root)
        except (ValueError, RuntimeError) as exc:  # RuntimeError: a link that points at itself
            omissions.append(
                {
                    "attachment_id": att_id,
                    "capture_id": cap_id,
                    "storage_key": sk,
                    "reason": "bad_storage_key",
                    "detail": str(exc)[:500],
                }
            )
            continue
        try:
            st = path.stat()
            reason = None if stat.S_ISREG(st.st_mode) else "missing_on_disk"
        except (FileNotFoundError, NotADirectoryError):
            reason = "missing_on_disk"
        except OSError:
            reason = "stat_failed"
        if reason:
            omissions.append(
                {
                    "attachment_id": att_id,
                    "capture_id": cap_id,
                    "storage_key": sk,
                    "reason": reason,
                }
            )
            continue
        sz = st.st_size
        if sz > _MAX_PER_ENTRY_BYTES:
            omissions.append(
                {
                    "attachment_id": att_id,
                    "capture_id": cap_id,
                    "storage_key": sk,
                    "reason": "too_large",
                    "size_bytes": sz,
                }
            )
            continue
        arcname = f"captures/media/{sk}"
        included.append(
            {
                "zip_entry": arcname,
                "path": path,
                "storage_key": sk,
                "attachment_id": att_id,
                "capture_id": cap_id,
                "size_bytes": sz,
            }
        )

    return included, omissions


def _original_file_rows(
    user_id: str, file_rows: list[dict], capture_keys: list[str], warnings: list[str]
) -> list[dict]:
    """``{"id", "path", "name"}`` for each file the member gave Lumogis, one per stored file.

    Library documents come first, so a chat attachment that was filed there is one file.
    Then every file in the folders the erasure deletes that no row brought, with the
    ``folder`` it was found in: an upload can have no row. ``capture_keys`` are the files
    that ``captures/media/`` already holds or names.
    """
    from services.documents import display_name_for
    from services.documents import upload_leaf_name

    from services import user_erasure  # it imports this module

    rows = [
        {"id": f"document-{r['id']}", "path": r.get("file_path"), "name": display_name_for(r)}
        for r in file_rows
        if r.get("published_from") is None  # the shared copy points at the same file
    ]
    try:
        attached = config.get_metadata_store().fetch_all(
            # SCOPE-EXEMPT: chat_attachments has no scope column; the exported member's own.
            "SELECT id::text AS id, stored_path, original_filename FROM chat_attachments "
            "WHERE user_id = %s AND stored_path IS NOT NULL ORDER BY created_at, id",
            (user_id,),
        )
    except Exception as exc:
        _log.exception("export: SELECT failed for chat attachments")
        warnings.append(f"documents:files:{type(exc).__name__}")
        attached = []
    rows += [
        {"id": f"chat-{r['id']}", "path": r["stored_path"], "name": r["original_filename"]}
        for r in attached or []
    ]
    media_root = media_storage.capture_media_root()
    seen = {os.path.realpath(os.path.join(media_root, key)) for key in capture_keys}
    found = []
    for r in rows:
        if r["path"] and (real := os.path.realpath(r["path"])) not in seen:
            seen.add(real)
            found.append(r)

    def unlisted(exc: OSError) -> None:
        if isinstance(exc, (FileNotFoundError, NotADirectoryError)):
            return  # nothing uploaded yet, or a stray file where a folder would be
        _log.warning("export: a folder could not be listed (%s)", type(exc).__name__)
        warnings.append(f"documents:files:{type(exc).__name__}")

    uploads = config.resolve_uploads_path()
    try:
        folders = user_erasure.member_folders(user_id)
    except OSError as exc:  # the Data check's folder
        unlisted(exc)
        folders = [("uploads", uploads / user_id), ("captures", Path(media_root) / user_id)]
    n = 0
    for label, folder in folders:
        if label not in ("uploads", "captures", "moved_aside"):
            continue  # the others hold what Lumogis made itself
        for root, dirs, files in os.walk(folder, onerror=unlisted):
            dirs.sort()
            for file_name in sorted(files):
                path = os.path.join(root, file_name)
                real = os.path.realpath(path)
                if real in seen:
                    continue
                seen.add(real)
                n += 1
                name = upload_leaf_name(str(uploads / user_id / file_name))
                name = name.encode("utf-8", "replace").decode()  # a name that is not UTF-8
                found.append({"id": f"upload-{n}", "path": path, "name": name, "folder": folder})
    return found


def _add_file(zf: zipfile.ZipFile, path: Path, zip_entry: str) -> tuple[int, str | None]:
    """Put the file at ``path`` into the ZIP; return ``(size, None)``, or ``(size, reason)``.

    It is read whole first: a read that breaks off must leave no cut-off entry, which the
    import would restore as the file.
    """
    size = 0
    try:
        size = path.stat().st_size
        if size > _MAX_PER_ENTRY_BYTES:
            return size, "too_large"
        if zf.fp.tell() + size + _ZIP_RESERVE_BYTES > _MAX_ARCHIVE_BYTES:
            return size, "archive_full"
        data = path.read_bytes()
        if len(data) != size:  # still being written: the checks above don't hold for it
            return size, "read_failed"
        info = zipfile.ZipInfo.from_file(path, zip_entry, strict_timestamps=False)
    except (FileNotFoundError, NotADirectoryError):
        return size, "missing_on_disk"
    except OSError:
        return size, "read_failed"
    zf.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    return size, None


def _write_capture_media(zf: zipfile.ZipFile, planned: list[dict]) -> tuple[list[dict], list[dict]]:
    """Copy the planned note media into the ZIP; return (included, left out)."""
    included: list[dict] = []
    omissions: list[dict] = []
    for ent in planned:
        size, reason = _add_file(zf, ent["path"], ent["zip_entry"])
        if reason is None:
            included.append({**ent, "size_bytes": size})
        else:
            omissions.append(
                {k: ent[k] for k in ("attachment_id", "capture_id", "storage_key")}
                | {"reason": reason}
            )
    return included, omissions


def _write_original_files(
    zf: zipfile.ZipFile, user_id: str, rows: list[dict]
) -> tuple[list[dict], list[dict]]:
    """Copy the member's uploaded files into ``documents/files/``; return (included, left out).

    A file that is missing or too big never fails the export: it is listed with the reason.
    Call it after every other section, because it fills what is left of the size cap.
    """
    from services import external_document_index
    from services import upload_storage

    included: list[dict] = []
    left_out: list[dict] = []
    for row in rows:
        path = Path(str(row["path"]))
        entry = {"id": row["id"], "name": row["name"]}
        if "folder" in row:  # found on disk, so it has to lie where it was found
            owned = upload_storage.is_inside(Path(os.path.realpath(path)), row["folder"])
        else:
            owned = upload_storage.is_under_member_uploads(path, user_id)
        if not owned:
            if str(row["path"]).startswith(external_document_index.IMPORTED_SCHEME):
                reason = "original_not_imported"
            else:  # a watched folder, a mailbox or Paperless has it
                reason = "not_stored_by_lumogis"
        else:
            safe = re.sub(r"[^\w.() -]+", "_", str(row["name"]))
            safe = re.sub(r"\.{2,}", ".", safe).strip(". ")[-120:] or "file"
            zip_entry = f"documents/files/{row['id']}-{safe}"
            size, reason = _add_file(zf, path, zip_entry)
            entry.update(zip_entry=zip_entry, size_bytes=size)
        if reason is None:
            included.append(entry)
        else:
            left_out.append({"id": row["id"], "name": row["name"], "reason": reason})
    return included, left_out


_README = """\
Your Lumogis data
=================

This ZIP holds a copy of what Lumogis kept for you on {date}.

documents/files/   The files you uploaded or attached in a chat, as you gave them,
                   also those Lumogis found no text in. Files attached to a mail you
                   haven't sent yet are not included.
captures/media/    Photos and recordings from your notes, if you have any.
postgres/          Everything else, one file per kind of data: notes.json, sessions.json
                   (chat summaries), web_messages.json (chats), signals.json (mail and
                   feeds), entities.json (people, places and things) and so on.
qdrant/            The text Lumogis used for search.
falkordb/          The knowledge graph's own copy, if Lumogis could read it here. Its
                   entries, and the notes and documents its links come from, are in
                   postgres/ (entities.json, entity_relations.json, entity_edges.json).
users/             Your account. Passwords and secret keys are blanked.
manifest.json      The list of all of this, with counts.

The .json files open in any text editor. An admin can load this ZIP into another Lumogis
as a new member; the files in documents/files/ then have to be uploaded again.
{left_out}"""


def _readme(left_out: list[dict], warnings: list[str]) -> str:
    reasons = {
        "not_stored_by_lumogis": "Lumogis only read this one; the original is where you keep it",
        "original_not_imported": (
            "the original did not come along when this data was imported; "
            "if the ZIP imported then had it, it is there"
        ),
        "missing_on_disk": "the file was no longer there",
        "too_large": "too big for this ZIP",
        "archive_full": "the ZIP was full",
        "read_failed": "it could not be read",
    }
    listing = ""
    if left_out:
        lines = [
            f"  {o['name']}: {reasons.get(o['reason'], reasons['read_failed'])}" for o in left_out
        ]
        listing = "\nOriginal files that are not in this ZIP:\n" + "\n".join(lines) + "\n"
    if warnings:
        # "<store>:<name>:<error>"; the error class is for the manifest only.
        parts = dict.fromkeys(w.rsplit(":", 1)[0].replace(":", "/") for w in warnings)
        listing += (
            "\nParts that could not be read while this ZIP was made. "
            "Download it again to get them:\n" + "".join(f"  {p}\n" for p in parts)
        )
    today = datetime.now(timezone.utc).date().isoformat()
    return _README.format(date=today, left_out=listing)


def _restore_capture_media_from_zip(
    zf: zipfile.ZipFile,
    *,
    exporting_user_id: str,
    new_user_id: str,
    receipt_warnings: list[str],
) -> int:
    """Extract ``captures/media/{storage_key}`` blobs into ``CAPTURE_MEDIA_ROOT``.

    Zip paths use the exporter's ``storage_key`` (``exporting_user_id`` prefix).
    Import rewrites ``capture_attachments.storage_key`` to ``new_user_id`` — we
    mirror that mapping when writing files so rows and blobs stay aligned. A file from
    before sign-in is under ``default/``; any other folder is refused.
    """
    from_uid = str(exporting_user_id).strip()
    prefixes = (f"{from_uid}/", "default/")
    new_uid = str(new_user_id).strip()
    n_written = 0
    for name in zf.namelist():
        if not name.startswith("captures/media/"):
            continue
        rel = name[len("captures/media/") :]
        if not rel or rel == "index.json":
            continue
        if rel.startswith(prefixes):
            new_sk = f"{new_uid}/{rel.split('/', 1)[1]}"
        elif "/" not in rel:
            new_sk = f"{new_uid}/{rel}"
        else:
            receipt_warnings.append(f"capture_media_unexpected_zip_path:{name}")
            continue
        try:
            blob = zf.read(name)
        except Exception as exc:
            _log.debug("import: read zip entry %s failed: %s", name, exc)
            receipt_warnings.append(f"capture_media_read_failed:{name}")
            continue
        if len(blob) > _MAX_PER_ENTRY_BYTES:
            receipt_warnings.append(f"capture_media_oversized:{name}")
            continue
        try:
            dest = media_storage.resolve_storage_key_file(new_sk)
        except ValueError as exc:
            _log.debug("import: bad storage key %s: %s", new_sk, exc)
            receipt_warnings.append(f"capture_media_bad_key:{new_sk}")
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(blob)
        except OSError as exc:
            _log.warning("import: write capture media %s failed: %s", dest, exc)
            receipt_warnings.append(f"capture_media_write_failed:{name}")
            continue
        n_written += 1
    return n_written


# ─── Export ─────────────────────────────────────────────────────────────────


def _export_falkordb_user_subgraph(gs, user_id: str) -> tuple[list[dict], list[dict], int]:
    """Return (nodes, edges, external_edge_count) for one bank graph."""
    falkor_nodes: list[dict] = []
    falkor_edges: list[dict] = []
    falkor_external_count = 0
    try:
        node_rows = gs.query(
            "MATCH (n {user_id: $me}) "
            "RETURN labels(n) AS labels, n.lumogis_id AS lumogis_id, "
            "properties(n) AS properties",
            {"me": user_id},
        )
        for row in node_rows or []:
            falkor_nodes.append(
                {
                    "labels": row.get("labels") or [],
                    "lumogis_id": row.get("lumogis_id"),
                    "properties": row.get("properties") or {},
                }
            )
    except Exception:
        _log.exception("export: FalkorDB node read failed")
        raise
    try:
        edge_rows = gs.query(
            "MATCH (a)-[r {user_id: $me}]->(b) "
            "RETURN a.lumogis_id AS from_lumogis_id, "
            "       a.user_id AS from_user_id, "
            "       b.lumogis_id AS to_lumogis_id, "
            "       b.user_id AS to_user_id, "
            "       type(r) AS rel_type, "
            "       properties(r) AS properties",
            {"me": user_id},
        )
        for row in edge_rows or []:
            if row.get("from_user_id") != user_id or row.get("to_user_id") != user_id:
                falkor_external_count += 1
                continue
            falkor_edges.append(
                {
                    "from_lumogis_id": row.get("from_lumogis_id"),
                    "to_lumogis_id": row.get("to_lumogis_id"),
                    "rel_type": row.get("rel_type"),
                    "properties": row.get("properties") or {},
                }
            )
    except Exception:
        _log.exception("export: FalkorDB edge read failed")
        raise
    return falkor_nodes, falkor_edges, falkor_external_count


def _export_falkordb_all_banks(user_id: str) -> tuple[dict[str, dict], list[str], int]:
    """Export FalkorDB subgraphs for every configured bank (LUM-544).

    Returns ``({bank: {"nodes": [...], "edges": [...]}}, warnings, external_edge_count)``.
    """
    from services import banks

    by_bank: dict[str, dict] = {}
    warnings: list[str] = []
    external_total = 0
    for bank in sorted(banks.KNOWN_BANKS):
        try:
            gs = config.get_graph_store(bank)
        except Exception:
            gs = None
        if gs is None:
            continue
        try:
            nodes, edges, ext = _export_falkordb_user_subgraph(gs, user_id)
            external_total += ext
            by_bank[bank] = {"nodes": nodes, "edges": edges}
        except Exception as exc:
            _log.exception("export: FalkorDB read failed for bank %s", bank)
            warnings.append(f"falkordb:{bank}:{type(exc).__name__}")
            by_bank[bank] = {"nodes": [], "edges": []}
    return by_bank, warnings, external_total


def enumerate_user_data_sections(user_id: str) -> list[SectionSummary]:
    """Read-only inventory of what would be exported for ``user_id``.

    Used by an admin "preview-before-export" dashboard hint. Performs
    one ``SELECT COUNT(*)`` per per-user table; no Qdrant or FalkorDB
    round-trip. Synchronous.
    """
    meta = config.get_metadata_store()
    summaries: list[SectionSummary] = []
    for table in _USER_EXPORT_TABLES:
        clause, params = _table_filter(table, user_id)
        try:
            row = meta.fetch_one(
                f"SELECT COUNT(*) AS n FROM {table} WHERE {clause}",  # noqa: S608
                params,
            )
            n = int((row or {}).get("n") or 0)
        except Exception:
            _log.exception("enumerate: count failed for %s", table)
            n = 0
        summaries.append(
            SectionSummary(name=f"postgres/{table}.json", kind="postgres", row_count=n)
        )
    return summaries


def export_user(user_id: str) -> tuple[bytes, str]:
    """Build a portable per-user archive and return ``(zip_bytes, filename)``.

    Side effects: writes a copy of the archive under
    ``${USER_EXPORT_DIR}/<user_id>/``, runs hybrid pruning, emits the
    ``__user_export__.started`` / ``.completed`` audit lifecycle.

    The returned bytes are also the body of ``POST /api/v1/me/export`` —
    routes don't re-read the file from disk.

    Raises ``RuntimeError`` only when the archive is over the size limit. A part that
    cannot be read is recorded as a warning in the manifest and the README, not raised.
    """
    meta = config.get_metadata_store()
    vs = config.get_vector_store()

    _audit_event(
        "__user_export__.started",
        user_id=user_id,
        input_summary={"target_user_id": user_id},
    )

    other_warnings: list[str] = []  # besides the Qdrant and FalkorDB ones

    # User record (redacted credentials).
    user_row_dict: dict | None = None
    try:
        user_row_dict = meta.fetch_one("SELECT * FROM users WHERE id = %s", (user_id,))
    except Exception as exc:
        _log.exception("export: failed to read user record")
        other_warnings.append(f"users:record:{type(exc).__name__}")
    redacted_user = _redact_credentials(user_row_dict or {"id": user_id})

    # Postgres tables.
    sections: list[dict] = []
    pg_payload: dict[str, list[dict]] = {}
    for table in _USER_EXPORT_TABLES:
        clause, params = _table_filter(table, user_id)
        try:
            rows = meta.fetch_all(
                f"SELECT * FROM {table} WHERE {clause}",  # noqa: S608
                params,
            )
        except Exception as exc:
            _log.exception("export: SELECT failed for %s", table)
            other_warnings.append(f"postgres:{table}:{type(exc).__name__}")
            rows = []
        pg_payload[table] = rows
        sections.append(
            {"name": f"postgres/{table}.json", "kind": "postgres", "row_count": len(rows)}
        )

    # Qdrant collections (D12 — graceful degradation per collection).
    qdrant_payload: dict[str, list[dict]] = {}
    qdrant_warnings: list[str] = []
    for coll in _QDRANT_COLLECTIONS:
        try:
            points = vs.scroll_collection(coll, user_id=user_id, with_vectors=False)
            # Client-side scope filter (qdrant_store.scroll_collection
            # only supports user_id exact match — see plan §Qdrant).
            # Missing-scope payloads default to 'personal'.
            filtered = [
                p
                for p in points
                if (p.get("payload", {}).get("scope") or "personal") in ("personal", "shared")
            ]
            qdrant_payload[coll] = filtered
            sections.append(
                {"name": f"qdrant/{coll}.json", "kind": "qdrant", "row_count": len(filtered)}
            )
        except Exception as exc:
            _log.exception("export: scroll failed for collection %s", coll)
            qdrant_warnings.append(f"qdrant:{coll}:{type(exc).__name__}")
            qdrant_payload[coll] = []

    # FalkorDB nodes + edges per bank (D15 / LUM-544) — best-effort.
    falkor_by_bank, falkor_bank_warnings, falkor_external_count = _export_falkordb_all_banks(
        user_id
    )
    falkor_warnings: list[str] = list(falkor_bank_warnings)
    falkor_nodes: list[dict] = []
    falkor_edges: list[dict] = []
    for bank, payload in falkor_by_bank.items():
        nodes = payload["nodes"]
        edges = payload["edges"]
        falkor_nodes.extend(nodes)
        falkor_edges.extend(edges)
        sections.append(
            {
                "name": f"falkordb/{bank}/nodes.json",
                "kind": "falkordb",
                "row_count": len(nodes),
            }
        )
        sections.append(
            {
                "name": f"falkordb/{bank}/edges.json",
                "kind": "falkordb",
                "row_count": len(edges),
            }
        )
    # Legacy combined paths (union of all banks) for import backward compatibility.
    sections.append(
        {"name": "falkordb/nodes.json", "kind": "falkordb", "row_count": len(falkor_nodes)}
    )
    sections.append(
        {"name": "falkordb/edges.json", "kind": "falkordb", "row_count": len(falkor_edges)}
    )
    sections.append({"name": f"users/{user_id}.json", "kind": "user_record", "row_count": 1})

    att_rows = pg_payload.get("capture_attachments") or []
    capture_planned: list[dict] = []
    capture_omissions: list[dict] = []
    if att_rows:
        capture_planned, capture_omissions = _plan_capture_media_export(
            user_id,
            att_rows,
        )

    manifest = {
        "format_version": _MANIFEST_FORMAT_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "exporting_user_id": user_id,
        "exported_user_email": (user_row_dict or {}).get("email", ""),
        "exported_user_role": (user_row_dict or {}).get("role", "user"),
        "scope_filter": "authored_by_me",
        "falkordb_edge_policy": "personal_intra_user_authored",
        "falkordb_banks": sorted(falkor_by_bank.keys()),
        "sections": sections,
        "falkordb_external_edge_count": falkor_external_count,
        # Structured record of user-scoped Postgres tables that the
        # export deliberately omits — sourced from
        # ``_OMITTED_USER_TABLES`` so the manifest stays in lock-step
        # with the allowlist on every future change.
        "omissions": [
            {"table": table, "reason": reason}
            for table, reason in sorted(_OMITTED_USER_TABLES.items())
        ],
    }

    # Build the zip in memory. The manifest goes in last: it lists the original files,
    # and which of those fit is known only once everything else is in.
    buf = io.BytesIO()
    # Not strict: a file dated before 1980 is stored as 1980 instead of failing the export.
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as zf:
        zf.writestr(f"users/{user_id}.json", json.dumps(redacted_user, default=str, indent=2))
        for table, rows in pg_payload.items():
            zf.writestr(f"postgres/{table}.json", json.dumps(rows, default=str))
        for coll, points in qdrant_payload.items():
            zf.writestr(f"qdrant/{coll}.json", json.dumps(points, default=str))
        for bank, payload in falkor_by_bank.items():
            zf.writestr(
                f"falkordb/{bank}/nodes.json",
                json.dumps(payload["nodes"], default=str),
            )
            zf.writestr(
                f"falkordb/{bank}/edges.json",
                json.dumps(payload["edges"], default=str),
            )
        zf.writestr("falkordb/nodes.json", json.dumps(falkor_nodes, default=str))
        zf.writestr("falkordb/edges.json", json.dumps(falkor_edges, default=str))
        if att_rows:
            capture_included, not_written = _write_capture_media(zf, capture_planned)
            capture_omissions += not_written
            index_payload = [{k: v for k, v in e.items() if k != "path"} for e in capture_included]
            zf.writestr(
                "captures/media/index.json",
                json.dumps(index_payload, default=str),
            )
            sections.append(
                {
                    "name": "captures/media/index.json",
                    "kind": "capture_media",
                    "row_count": len(capture_included),
                }
            )
            manifest["capture_media"] = {
                "format": 1,
                "attachment_row_count": len(att_rows),
                "included_files": len(capture_included),
                "omissions": capture_omissions,
            }
        file_rows = _original_file_rows(
            user_id,
            pg_payload.get("file_index") or [],
            [str(r["storage_key"]).strip() for r in att_rows if r.get("storage_key")],
            other_warnings,
        )
        files_included, files_left_out = _write_original_files(zf, user_id, file_rows)
        zf.writestr("documents/files/index.json", json.dumps(files_included, indent=2))
        warnings = other_warnings + qdrant_warnings + falkor_warnings
        manifest["warnings"] = warnings
        media_left_out = [
            {"name": f"captures/media/{o['storage_key']}", "reason": o["reason"]}
            for o in capture_omissions
        ]
        zf.writestr("README.txt", _readme(files_left_out + media_left_out, warnings))
        sections.append(
            {
                "name": "documents/files/index.json",
                "kind": "document_files",
                "row_count": len(files_included),
            }
        )
        manifest["document_files"] = {
            "included_files": len(files_included),
            "omissions": files_left_out,
        }
        zf.writestr("manifest.json", json.dumps(manifest, default=str, indent=2))

    archive_bytes = buf.getvalue()
    if len(archive_bytes) > _MAX_ARCHIVE_BYTES:
        _audit_event(
            "__user_export__.failed",
            user_id=user_id,
            input_summary={"target_user_id": user_id},
            result_summary={"error_class": "ExportTooLarge", "size_bytes": len(archive_bytes)},
        )
        raise RuntimeError(
            f"export exceeds {_MAX_ARCHIVE_BYTES} bytes; "
            "the streaming follow-up is not yet implemented"
        )

    # Persist the archive under ${USER_EXPORT_DIR}/<user_id>/.
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filename = f"export_{timestamp}.zip"
    user_dir = _USER_EXPORT_DIR / user_id
    try:
        user_dir.mkdir(parents=True, exist_ok=True)
        (user_dir / filename).write_bytes(archive_bytes)
    except OSError:
        _log.exception("export: failed to persist archive to disk")
        # Returning the bytes still works — the caller (route handler)
        # streams them to the client. Disk persistence is best-effort.

    # Hybrid pruning — never fails the export.
    try:
        prune_user_archives(user_id)
    except Exception:
        _log.exception("export: pruning failed")
        _audit_event(
            "__user_export__.prune_failed",
            user_id=user_id,
            input_summary={"target_user_id": user_id},
            result_summary={"warning": "prune_failed"},
        )

    _audit_event(
        "__user_export__.completed",
        user_id=user_id,
        input_summary={"target_user_id": user_id},
        result_summary={
            "archive_filename": filename,
            "size_bytes": len(archive_bytes),
            "qdrant_warnings": qdrant_warnings,
            "falkordb_warnings": falkor_warnings,
            "other_warnings": other_warnings,
            "section_count": len(sections),
            "original_files": len(files_included),
            "original_files_left_out": len(files_left_out),
            "capture_media_left_out": len(capture_omissions),
        },
    )
    return archive_bytes, filename


# ─── Pruning ────────────────────────────────────────────────────────────────


def prune_user_archives(user_id: str) -> PruneReceipt:
    """Apply D8 hybrid policy to ``${USER_EXPORT_DIR}/<user_id>/``."""
    user_dir = _USER_EXPORT_DIR / user_id
    if not user_dir.is_dir():
        return PruneReceipt(
            user_id=user_id,
            archives_kept=0,
            archives_pruned=0,
            pruned_filenames=[],
            policy={"keep_min": _USER_EXPORT_KEEP_MIN, "max_age_days": _USER_EXPORT_MAX_AGE_DAYS},
        )
    archives = []
    for path in user_dir.glob("export_*.zip"):
        try:
            mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
            archives.append(ArchiveMeta(path=path, mtime=mtime))
        except OSError:
            _log.exception("prune: stat failed for %s", path)
    decision = _decide_pruning(
        archives,
        keep_min=_USER_EXPORT_KEEP_MIN,
        max_age_days=_USER_EXPORT_MAX_AGE_DAYS,
        now=datetime.now(timezone.utc),
    )
    pruned_names: list[str] = []
    for path in decision.prune:
        try:
            path.unlink()
            pruned_names.append(path.name)
        except OSError:
            _log.exception("prune: unlink failed for %s", path)
    return PruneReceipt(
        user_id=user_id,
        archives_kept=len(decision.keep),
        archives_pruned=len(pruned_names),
        pruned_filenames=pruned_names,
        policy={"keep_min": _USER_EXPORT_KEEP_MIN, "max_age_days": _USER_EXPORT_MAX_AGE_DAYS},
    )


# ─── Listing ────────────────────────────────────────────────────────────────


def list_archives() -> list[ArchiveInventoryEntry]:
    """List every archive under ``${USER_EXPORT_DIR}/*/`` with manifest_status."""
    out: list[ArchiveInventoryEntry] = []
    if not _USER_EXPORT_DIR.is_dir():
        return out
    for user_dir in sorted(_USER_EXPORT_DIR.iterdir()):
        if not user_dir.is_dir():
            continue
        user_id = user_dir.name
        for path in sorted(user_dir.glob("export_*.zip")):
            try:
                stat = path.stat()
            except OSError:
                continue
            entry = ArchiveInventoryEntry(
                user_id=user_id,
                archive_filename=path.name,
                bytes=stat.st_size,
                mtime=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
                manifest_status="missing_manifest",
                manifest_version=None,
                exported_user_email=None,
            )
            try:
                with zipfile.ZipFile(path) as zf:
                    manifest = _parse_manifest(zf)
                if manifest.format_version not in _SUPPORTED_FORMAT_VERSIONS:
                    entry.manifest_status = "unsupported_version"
                else:
                    entry.manifest_status = "valid"
                entry.manifest_version = manifest.format_version
                entry.exported_user_email = manifest.exported_user_email
            except ImportRefused as exc:
                if exc.refusal_reason == "manifest_invalid":
                    payload = exc.payload or {}
                    if payload.get("missing") == "manifest.json":
                        entry.manifest_status = "missing_manifest"
                    else:
                        entry.manifest_status = "unparseable"
                else:
                    entry.manifest_status = "unparseable"
            except Exception:
                entry.manifest_status = "unparseable"
            out.append(entry)
    return out


# ─── Import: dry-run ────────────────────────────────────────────────────────


def _detect_dangling_references(
    zf: zipfile.ZipFile,
    manifest: Manifest,
) -> list[DanglingReference]:
    """Detect cross-section FK dangling references inside the archive.

    Pure (reads from the zip only). Reports dangling for the five FK
    pairs called out in the plan; safe to silently return empty when a
    section is missing — that's reported separately by ``missing_sections``.
    """
    sections: dict[str, list[dict]] = {}
    for entry_name in zf.namelist():
        if entry_name.startswith("postgres/") and entry_name.endswith(".json"):
            try:
                sections[entry_name] = json.loads(zf.read(entry_name))
            except Exception:
                sections[entry_name] = []

    def _ids(table: str, col: str) -> set[Any]:
        rows = sections.get(f"postgres/{table}.json", [])
        return {r[col] for r in rows if r.get(col) is not None}

    dangling: list[DanglingReference] = []

    def _check(section: str, field: str, refs: set, target_ids: set) -> None:
        bad = sorted(str(r) for r in refs - target_ids)
        if bad:
            dangling.append(
                DanglingReference(
                    section=section,
                    field=field,
                    count=len(bad),
                    sample_values=bad[:5],
                )
            )

    entity_ids = _ids("entities", "entity_id")
    session_ids = _ids("sessions", "session_id")

    er_rows = sections.get("postgres/entity_relations.json", [])
    _check(
        "entity_relations",
        "source_id",
        {r["source_id"] for r in er_rows if r.get("source_id")},
        entity_ids,
    )
    _check(
        "entity_relations",
        "target_id",
        {r["target_id"] for r in er_rows if r.get("target_id")},
        entity_ids,
    )

    rq_rows = sections.get("postgres/review_queue.json", [])
    _check(
        "review_queue",
        "candidate_a_id",
        {r["candidate_a_id"] for r in rq_rows if r.get("candidate_a_id")},
        entity_ids,
    )
    _check(
        "review_queue",
        "candidate_b_id",
        {r["candidate_b_id"] for r in rq_rows if r.get("candidate_b_id")},
        entity_ids,
    )

    rd_rows = sections.get("postgres/review_decisions.json", [])
    if rd_rows:
        # review_decisions.item_id may reference entities or sessions
        # depending on item_type; report only when item_type='entity'.
        bad_refs: list[str] = []
        for r in rd_rows:
            if r.get("item_type") == "entity" and r.get("item_id") not in entity_ids:
                bad_refs.append(str(r.get("item_id")))
        if bad_refs:
            dangling.append(
                DanglingReference(
                    section="review_decisions",
                    field="item_id",
                    count=len(bad_refs),
                    sample_values=sorted(bad_refs)[:5],
                )
            )

    audit_rows = sections.get("postgres/audit_log.json", [])
    if audit_rows:
        evidence_targets = (
            entity_ids
            | session_ids
            | {r.get("note_id") for r in sections.get("postgres/notes.json", [])}
            | {r.get("audio_id") for r in sections.get("postgres/audio_memos.json", [])}
        )
        bad_refs = [
            str(r.get("reverse_token"))
            for r in audit_rows
            if r.get("reverse_token") and r.get("reverse_token") not in evidence_targets
        ]
        # Note: reverse_token is rarely a hard FK; skipping reporting in v1
        # to avoid false positives. (Left as scaffolding for a follow-up.)
        del bad_refs  # explicit no-op; intentional in v1

    dc_rows = sections.get("postgres/dedup_candidates.json", [])
    run_ids = _ids("deduplication_runs", "run_id")
    _check(
        "dedup_candidates",
        "run_id",
        {r["run_id"] for r in dc_rows if r.get("run_id")},
        run_ids,
    )

    return dangling


def _parent_uuid_collisions(zf: zipfile.ZipFile) -> list[dict]:
    """Pre-check parent-table UUID collisions against destination Postgres.

    Returns a list of ``{table, count, sample_ids}`` dicts; empty when
    no parent UUID in the archive collides with an existing destination
    row. Implements the F4-arbitration "refuse-before-write" contract.

    Each parent table is enumerated separately so the receipt's
    ``collisions`` field can call out which table conflicted.
    """
    meta = config.get_metadata_store()
    out: list[dict] = []
    for table, pk in _PARENT_TABLES:
        entry = f"postgres/{table}.json"
        if entry not in zf.namelist():
            continue
        try:
            rows = json.loads(zf.read(entry))
        except Exception:
            continue
        ids = [str(r[pk]) for r in rows if r.get(pk) is not None]
        if not ids:
            continue
        # Cast, because Postgres won't compare a uuid column with a text array. A check
        # that can't run stops the import (ADR 016).
        existing = meta.fetch_all(
            f"SELECT {pk} AS pk FROM {table} "  # noqa: S608
            f"WHERE {pk}::text = ANY(%s)",
            (ids,),
        )
        clashes = [str(r["pk"]) for r in existing or []]
        if clashes:
            out.append({"table": table, "count": len(clashes), "sample_ids": clashes[:5]})
    return out


def _build_dry_run_plan(
    zf: zipfile.ZipFile,
    manifest: Manifest,
    new_user_email: str,
    *,
    archive_integrity_ok: bool,
) -> ImportPlan:
    """Pure-ish (only Postgres SELECTs against destination state).

    Builds the structured ``ImportPlan`` that the dry-run path returns
    and that the real-import path consults to refuse early.
    """
    entries = _enumerate_archive(zf)
    name_set = {e.name for e in entries}

    declared_sections = [
        SectionSummary(
            name=s.get("name", "?"),
            kind=s.get("kind", "postgres"),
            row_count=int(s.get("row_count", 0)),
        )
        for s in manifest.sections
    ]
    missing_sections = [s.name for s in declared_sections if s.name not in name_set]

    validation_errors = _validate_manifest(manifest)

    dangling = _detect_dangling_references(zf, manifest)

    target_email_available = users_service.get_user_by_email(new_user_email) is None

    parent_collisions = _parent_uuid_collisions(zf)
    no_parent_pk_collisions = not parent_collisions

    preconditions = ImportPreconditions(
        archive_integrity_ok=archive_integrity_ok,
        manifest_present=True,
        manifest_parses=True,
        manifest_version_supported=(manifest.format_version in _SUPPORTED_FORMAT_VERSIONS),
        target_email_available=target_email_available,
        all_required_sections_present=not missing_sections,
        no_parent_pk_collisions=no_parent_pk_collisions,
    )

    would_succeed = all(
        [
            preconditions.archive_integrity_ok,
            preconditions.manifest_present,
            preconditions.manifest_parses,
            preconditions.manifest_version_supported,
            preconditions.target_email_available,
            preconditions.all_required_sections_present,
            preconditions.no_parent_pk_collisions,
            not validation_errors,
        ]
    )

    warnings_list: list[str] = list(validation_errors)
    if parent_collisions:
        warnings_list.append(f"parent_uuid_collisions: {[c['table'] for c in parent_collisions]}")

    exported_user_payload: dict = {
        "id": manifest.exporting_user_id,
        "email": manifest.exported_user_email,
        "role": manifest.exported_user_role,
    }

    return ImportPlan(
        manifest_version=manifest.format_version,
        scope_filter=manifest.scope_filter,
        falkordb_edge_policy=manifest.falkordb_edge_policy,
        exported_user=exported_user_payload,
        sections=declared_sections,
        missing_sections=missing_sections,
        dangling_references=dangling,
        falkordb_external_edge_count=manifest.falkordb_external_edge_count,
        preconditions=preconditions,
        would_succeed=would_succeed,
        warnings=warnings_list,
    )


def _dry_run_import_impl(
    archive_path: Path | str,
    new_user_email: str,
) -> ImportPlan:
    """Internal: see :func:`dry_run_import` for the public contract."""
    archive_path = _resolve_archive_path(str(archive_path))
    if not archive_path.exists():
        raise ImportRefused(
            "archive_integrity_failed", {"detail": f"file not found: {archive_path}"}
        )
    if archive_path.stat().st_size > _MAX_ARCHIVE_BYTES:
        raise ImportRefused(
            "archive_too_large",
            {"size_bytes": archive_path.stat().st_size, "cap": _MAX_ARCHIVE_BYTES},
        )

    try:
        with zipfile.ZipFile(archive_path) as zf:
            bad = _validate_zip_entry_names(zf.namelist())
            if bad:
                raise ImportRefused("archive_unsafe_entry_names", {"bad_entries": bad[:10]})
            for info in zf.infolist():
                if info.file_size > _MAX_PER_ENTRY_BYTES:
                    raise ImportRefused(
                        "archive_too_large",
                        {
                            "entry": info.filename,
                            "uncompressed_size": info.file_size,
                            "per_entry_cap": _MAX_PER_ENTRY_BYTES,
                        },
                    )
            manifest = _parse_manifest(zf)
            user_record_name = f"users/{manifest.exporting_user_id}.json"
            if user_record_name not in zf.namelist():
                raise ImportRefused("missing_user_record", {"expected": user_record_name})

            _audit_event(
                "__user_import__.dry_run_requested",
                user_id=manifest.exporting_user_id,
                input_summary={"archive": archive_path.name, "new_user_email": new_user_email},
            )

            plan = _build_dry_run_plan(
                zf,
                manifest,
                new_user_email,
                archive_integrity_ok=True,
            )

            if plan.would_succeed:
                _audit_event(
                    "__user_import__.dry_run_validation_passed",
                    user_id=manifest.exporting_user_id,
                    input_summary={"archive": archive_path.name},
                    result_summary={"sections": len(plan.sections)},
                )
            else:
                _audit_event(
                    "__user_import__.dry_run_validation_failed",
                    user_id=manifest.exporting_user_id,
                    input_summary={"archive": archive_path.name},
                    result_summary={
                        "missing_sections": plan.missing_sections,
                        "preconditions": plan.preconditions.model_dump(),
                        "warnings": plan.warnings,
                    },
                )
            return plan
    except zipfile.BadZipFile as exc:
        raise ImportRefused("archive_integrity_failed", {"detail": str(exc)}) from exc


# ─── Import: real ───────────────────────────────────────────────────────────


# Columns not carried over. They describe the install the archive came from (LUM-891: what
# its family folder shared, the state of its files on disk, a share still waiting there),
# name rows that are not exported (steps, proposals), undo something done there, or are
# computed by the database, which refuses a value for them.
_IMPORT_DROPPED_COLUMNS: dict[str, frozenset[str]] = {
    "file_index": frozenset({"folder_share", "source_mtime_ns", "source_size"}),
    "captures": frozenset({"share_when_ready"}),
    "email_organize_log": frozenset({"step_id"}),
    "web_messages": frozenset({"action_proposal_id"}),
    "email_sent_log": frozenset({"proposal_id"}),
    "action_log": frozenset({"reverse_action"}),
    "audit_log": frozenset({"reverse_token", "reverse_action"}),
    "memories": frozenset({"content_tsv"}),
    "email_body_text": frozenset({"text_tsv", "digits_tsv"}),
}


def _strip_id_for_serial_table(table: str, row: dict) -> dict:
    """Drop the auto-allocated SERIAL ``id`` column on import.

    Re-using the originating instance's serial id would either collide
    with an existing destination row (forensic re-import case) or jump
    the destination's sequence forward by an unbounded amount. Letting
    Postgres allocate a fresh value is the safe default for these
    tables. Only ``file_index`` ids are referred to, and those are
    translated (:func:`_library_id_map`).
    """
    if table not in _SERIAL_PK_TABLES:
        return row
    return {k: v for k, v in row.items() if k != "id"}


def _sort_web_messages_for_import(rows: list[dict]) -> None:
    """Order ``web_messages`` rows for insertion (LUM-994).

    The export reads rows unordered. A post-086 archive carries ``seq`` (kept as given by
    the order trigger); a pre-086 one has none, so insert in time order and let the
    trigger number the rows.
    """
    rows.sort(
        key=lambda r: (
            r.get("seq") if r.get("seq") is not None else 0,
            str(r.get("created_at") or ""),
            str(r.get("message_id") or ""),
        )
    )


def _assign_import_parents(rows: list[dict]) -> None:
    """Link a pre-tree archive's rows into a line (LUM-1014); run after the import sort.

    For each ``conversation_id`` where **no** row carries the key ``parent_message_id`` (an
    archive from before migration 094, whose chats are linear) each row's parent becomes the
    previous row's ``message_id`` in sort order (``None`` for the first). Rows from a tree
    archive keep their values: an explicit parent plus a given ``seq`` means the database
    trigger never defaults them.
    """
    has_key: dict[Any, bool] = {}
    for r in rows:
        cid = r.get("conversation_id")
        has_key[cid] = has_key.get(cid, False) or "parent_message_id" in r
    previous: dict[Any, Any] = {}
    for r in rows:
        cid = r.get("conversation_id")
        if has_key.get(cid):
            continue
        r["parent_message_id"] = previous.get(cid)
        previous[cid] = r.get("message_id")


def _recount_imported_chats(meta, user_id: str) -> None:
    """Recount an imported member's chats and mark them summarised (LUM-994).

    Each insert fired the count trigger on top of the imported ``message_count``, which
    would double it. An archive's chats arrive with their summaries (``sessions`` rows) or
    deliberately without, and the import must not run the model over them (no catch-up).
    """
    meta.execute(
        # SCOPE-EXEMPT: bookkeeping on the freshly imported member's own rows.
        "UPDATE web_conversations wc SET "
        "message_count = (SELECT COUNT(*) FROM web_messages m "
        "                 WHERE m.conversation_id = wc.conversation_id), "
        "summarised_message_count = (SELECT COUNT(*) FROM web_messages m "
        "                 WHERE m.conversation_id = wc.conversation_id), "
        "summarised_through_seq = (SELECT COALESCE(MAX(m.seq), 0) FROM web_messages m "
        "                 WHERE m.conversation_id = wc.conversation_id) "
        # SCOPE-EXEMPT: owner-keyed, as above.
        "WHERE wc.user_id = %s",
        (user_id,),
    )


# LUM-1013: jsonb columns whose exported value is a Python list/dict. psycopg2 cannot adapt
# those to jsonb on its own, so such a row was skipped on import (``source_refs``, before).
_JSONB_IMPORT_COLUMNS: dict[str, frozenset[str]] = {
    "web_messages": frozenset(
        {"source_refs", "steps", "entity_refs", "cleaned", "proposal", "fact_refs"}
    ),
    "email_organize_log": frozenset({"reverse_token"}),
    "email_classification_rule": frozenset({"match"}),
    "signals": frozenset({"entities", "topics"}),
    "memories": frozenset({"metadata"}),
    "relevance_profiles": frozenset(
        {
            "tracked_locations",
            "tracked_topics",
            "tracked_entities",
            "tracked_keywords",
            "learned_topic_weights",
            "learned_entity_weights",
            "learned_category_weights",
        }
    ),
    "review_decisions": frozenset({"payload"}),
    "dedup_candidates": frozenset({"features"}),
    "routines": frozenset({"steps"}),
    "capture_attachments": frozenset({"metadata"}),
    "sources": frozenset(
        {
            "organize_folder_categories",
            "organize_label_categories",
            "organize_category_since",
            "organize_existing_at",
        }
    ),
}


def _filter_ratings_for_import(meta, new_user_id: str, rows: list[dict]) -> tuple[list[dict], int]:
    """Keep only ratings whose answer landed under the new member (LUM-1047).

    Message ids are kept on import (a global primary key), so on the instance that exported,
    a message can exist yet belong to the exporting member; its rating must not attach to
    someone else's message. Rows whose ``message_id`` is not a UUID are dropped in Python so
    a malformed archive value never reaches SQL. Every kept row carries ``user_id =
    new_user_id``, even when the archive row had none. Returns ``(kept, dropped_count)``.
    """
    import uuid as _uuid

    valid: list[dict] = []
    for r in rows:
        try:
            # user_id is set here, not only rewritten where present: a row without it would
            # insert as 'default' and break the owner invariant (migration 095's comment).
            r = {
                **r,
                "message_id": str(_uuid.UUID(str(r.get("message_id")))),
                "user_id": new_user_id,
            }
        except (ValueError, AttributeError, TypeError):
            continue
        valid.append(r)
    owned: set[str] = set()
    if valid:
        sql = (
            # SCOPE-EXEMPT: owner-keyed read of the new member's own just-imported messages.
            "SELECT message_id FROM web_messages "
            "WHERE user_id = %s AND message_id = ANY(%s::uuid[])"
        )
        params = (new_user_id, [r["message_id"] for r in valid])
        savepoint = getattr(meta, "savepoint", None)
        if savepoint is not None:
            with savepoint():
                found = meta.fetch_all(sql, params)
        else:
            found = meta.fetch_all(sql, params)
        owned = {str(f["message_id"]) for f in found}
    kept = [r for r in valid if r["message_id"] in owned]
    return kept, len(rows) - len(kept)


def _filter_mailbox_rows_for_import(
    meta, new_user_id: str, table: str, rows: list[dict]
) -> tuple[list[dict], int]:
    """Keep only rows about the new member's own mailboxes. A changed archive could name
    another member's mailbox and mail, and later moves would run its token there.
    Returns ``(kept, dropped_count)``."""
    found = meta.fetch_all(
        # SCOPE-EXEMPT: owner-keyed read of the new member's own just-imported sources.
        "SELECT id::text AS id FROM sources WHERE user_id = %s",
        (new_user_id,),
    )
    own = {f["id"] for f in found or []}
    kept = []
    for r in rows:
        source_id = str(r.get("source_id"))
        url = str(r.get("signal_url"))
        if source_id in own and (
            table != "email_organize_log" or url.startswith(f"imap://{source_id}/")
        ):
            kept.append({**r, "user_id": new_user_id})
    return kept, len(rows) - len(kept)


def _null_unimported_projects(meta, new_user_id: str, rows: list[dict]) -> None:
    """Keep a chat's ``project_id`` only when that project row was inserted by this import.

    Another member's shared project is not in the archive, and a project row that failed its
    own CHECK is not there either; a dangling id would abort the import with an FK error.
    """
    wanted = {str(r["project_id"]) for r in rows if r.get("project_id")}
    if not wanted:
        return
    found = meta.fetch_all(
        # SCOPE-EXEMPT: owner-keyed read of the new member's own just-imported projects.
        "SELECT project_id::text AS pid FROM projects WHERE user_id = %s",
        (new_user_id,),
    )
    present = {str(f["pid"]) for f in found or []}
    for r in rows:
        if r.get("project_id") and str(r["project_id"]) not in present:
            r["project_id"] = None


def _insert_rows_for_table(meta, table: str, rows: list[dict]) -> tuple[int, int]:
    """Insert ``rows`` into ``table``; return ``(inserted_count, not_imported_count)``.

    A plain ``INSERT``, so a row that is already there counts as not imported.
    """
    inserted = 0
    skipped = 0
    kinds: set[str] = set()
    for raw in rows:
        row = _strip_id_for_serial_table(table, raw)
        dropped = _IMPORT_DROPPED_COLUMNS.get(table, frozenset())
        row = {k: v for k, v in row.items() if k not in dropped}
        if not row:
            continue
        cols = list(row.keys())
        if not all(_COL_RE.fullmatch(c) for c in cols):
            skipped += 1
            kinds.add("invalid column name")
            continue
        col_list = ", ".join(cols)
        placeholders = ", ".join(["%s"] * len(cols))
        from psycopg2.extras import Json

        jsonb_cols = _JSONB_IMPORT_COLUMNS.get(table, frozenset())
        values = tuple(
            Json(row[c]) if c in jsonb_cols and row[c] is not None else row[c] for c in cols
        )
        sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders})"  # noqa: S608
        try:
            # One savepoint per row (LUM-1018): Postgres aborts the whole transaction on
            # any statement error, so a row that breaks a CHECK (an oversize
            # member_instructions row) would otherwise poison the import, which commits
            # as a rollback and loses the new member too. The store's savepoint is a
            # no-op outside a transaction; fakes without one run the bare statement.
            savepoint = getattr(meta, "savepoint", None)
            if savepoint is not None:
                with savepoint():
                    meta.execute(sql, values)
            else:
                meta.execute(sql, values)
            inserted += 1
        except Exception as exc:
            skipped += 1
            kinds.add(type(exc).__name__)
    if skipped:
        # No row content: the database's message can quote it.
        _log.warning(
            "import: %d %s row(s) not imported (%s)", skipped, table, ", ".join(sorted(kinds))
        )
    return inserted, skipped


def _give_imported_paths(
    rows: list[dict], exporting_user_id: str, new_user_id: str
) -> dict[str, str]:
    """Give each document from disk a path no folder contains; return ``old -> new``.

    Under its old path a folder check or a prune would take it for a file that is gone, or
    for one that belongs to whoever has a file there now. Paperless and mail documents keep
    their path. The new member's id is part of the path, so that two imports of the same
    number and name never share one. A shared copy always takes its original's path,
    whatever the archive says for the copy, so that it can't name a file on this server.
    """
    from services.documents import UPLOAD_ID_PREFIX

    from services import external_document_index as ext_index

    paths: dict[str, str] = {}
    for r in rows:
        old = r.get("file_path")
        if r.get("published_from") is not None or not isinstance(old, str) or not old:
            continue
        if ext_index.is_external_path(old):
            continue
        name = Path(old).name
        # An upload is stored as <uploads>/<member>/<32 hex>_<name>.
        if Path(old).parent.name in (exporting_user_id, "default"):
            m = UPLOAD_ID_PREFIX.match(name)
            name = name[m.end() :] if m else name
        paths[old] = f"{ext_index.IMPORTED_SCHEME}{new_user_id}/{r['id']}/{name}"
    originals = {r["id"]: r.get("file_path") for r in rows if r.get("published_from") is None}
    for r in rows:
        source = r.get("published_from")
        if source is None:
            old = r.get("file_path")
            if isinstance(old, str) and old in paths:
                r["file_path"] = paths[old]
        elif type(source) is int and source in originals:
            old = originals[source]
            r["file_path"] = paths.get(old, old) if isinstance(old, str) else None
    return paths


def _originals_first(rows: list[dict]) -> list[dict]:
    """A shared copy points at its original (``published_from``), which must be in first."""
    return sorted(rows, key=lambda r: r.get("published_from") is not None)


def _library_id_map(meta, new_user_id: str, rows: list[dict]) -> dict[int, int]:
    """``archive id -> new id`` for the originals in ``rows``, matched by ``file_path``."""
    found = meta.fetch_all(
        # SCOPE-EXEMPT: owner-keyed read of the new member's own just-imported documents.
        "SELECT id, file_path FROM file_index WHERE user_id = %s AND published_from IS NULL",
        (new_user_id,),
    )
    new_ids = {f["file_path"]: f["id"] for f in found or []}
    return {
        r["id"]: new_ids[r["file_path"]]
        for r in rows
        if r.get("published_from") is None
        and isinstance(r.get("file_path"), str)
        and r["file_path"] in new_ids
    }


def _insert_library(
    meta, new_user_id: str, rows: list[dict]
) -> tuple[int, int, dict[int, int], set[int]]:
    """Insert ``file_index`` rows; return ``(inserted, not_imported, archive id -> new id,
    archive ids of the originals whose shared copy is in)``.

    Originals first, then the shared copies under their original's new number. A copy
    whose original is not there is not imported: no link beats a link to somebody else's
    document.
    """
    originals = [r for r in rows if r.get("published_from") is None]
    copies = [r for r in rows if r.get("published_from") is not None]
    inserted, skipped = _insert_rows_for_table(meta, "file_index", originals)
    ids = _library_id_map(meta, new_user_id, originals)
    linked = [
        {**r, "published_from": ids[r["published_from"]]}
        for r in copies
        if type(r["published_from"]) is int and r["published_from"] in ids
    ]
    more, more_skipped = _insert_rows_for_table(meta, "file_index", linked)
    # A chat source may name the copy, so the copies need their new numbers too.
    found = meta.fetch_all(
        # SCOPE-EXEMPT: as above.
        "SELECT id, published_from, scope FROM file_index "
        "WHERE user_id = %s AND published_from IS NOT NULL",
        (new_user_id,),
    )
    new_ids = {(f["published_from"], f["scope"]): f["id"] for f in found or []}
    old_ids = {new: old for old, new in ids.items()}
    shared: set[int] = set()
    for r in linked:
        key = (r["published_from"], r.get("scope"))
        if key in new_ids:
            ids[r.get("id")] = new_ids[key]
            shared.add(old_ids[r["published_from"]])
    skipped += more_skipped + len(copies) - len(linked)
    return inserted + more, skipped, ids, shared


def _translate_source_refs(
    rows: list[dict], library_ids: dict[int, int], paths: dict[str, str]
) -> None:
    """Point each chat source at the document's new number and path, or at no document."""
    for row in rows:
        card = row.get("proposal")
        source = card.get("source") if isinstance(card, dict) else None
        if isinstance(source, dict) and source.get("document_id") is not None:
            number = source["document_id"]
            source["document_id"] = library_ids.get(number) if type(number) is int else None
        for ref in row.get("source_refs") or []:
            if not isinstance(ref, dict):
                continue
            if isinstance(ref.get("file_path"), str) and ref["file_path"] in paths:
                ref["file_path"] = paths[ref["file_path"]]
            if ref.get("document_id") is not None or "household" in ref:
                number = ref.get("document_id")
                ref["document_id"] = library_ids.get(number) if type(number) is int else None
                if ref["document_id"] is None:
                    # Or a later read would link another document the reader sees at this path.
                    ref.pop("household", None)


def _import_graph_node(gs, node: dict, new_user_id: str, paths: dict[str, str]) -> bool:
    """MERGE one archived graph node for the new member; ``False`` when it was not written."""
    props = dict(node.get("properties") or {})
    props["user_id"] = new_user_id
    props["lumogis_id"] = node.get("lumogis_id")
    labels = node.get("labels") or ["Node"]
    if not _safe_graph_names(labels, props):
        _log.warning("import: graph node with an unsafe name skipped")
        return False
    if "Document" in labels:  # keyed by its path
        for key in ("lumogis_id", "file_path"):
            if isinstance(props.get(key), str) and props[key] in paths:
                props[key] = paths[props[key]]
    try:
        gs.create_node(labels=labels, properties=props)
    except Exception:
        _log.debug("import: falkor node create failed")
        return False
    return True


def _embed_imported_memories(meta, new_user_id: str, *, embedder, vs) -> int:
    """Make the new member's memories searchable again; return how many are not."""
    rows = meta.fetch_all(
        # SCOPE-EXEMPT: owner-keyed read of the new member's own just-imported memories.
        "SELECT id, bank, content FROM memories WHERE user_id = %s",
        (new_user_id,),
    )
    failed = in_a_row = 0
    for r in rows or []:
        # After three failures in a row the model is taken to be down: a hanging one must
        # not hold the import for one timeout per memory.
        if in_a_row < 3 and memories.embed_memory(
            r["id"],
            user_id=new_user_id,
            bank=r["bank"],
            content=r["content"],
            embedder=embedder,
            vs=vs,
        ):
            in_a_row = 0
        else:
            failed += 1
            in_a_row += 1
    return failed


def _import_user_impl(
    archive_path: Path | str,
    new_user_email: str,
    new_user_password: str,
    new_user_role: Role = "user",
) -> ImportReceipt:
    """Internal: see :func:`import_user` for the public contract."""
    archive_path = _resolve_archive_path(str(archive_path))
    if not archive_path.exists():
        raise ImportRefused(
            "archive_integrity_failed", {"detail": f"file not found: {archive_path}"}
        )
    if archive_path.stat().st_size > _MAX_ARCHIVE_BYTES:
        raise ImportRefused(
            "archive_too_large",
            {"size_bytes": archive_path.stat().st_size, "cap": _MAX_ARCHIVE_BYTES},
        )

    meta = config.get_metadata_store()
    vs = config.get_vector_store()
    embedder = config.get_embedder()

    receipt_warnings: list[str] = []
    leaf_collisions: dict[str, int] = {}
    sections_imported: list[SectionSummary] = []
    qdrant_zero_vector_count = 0
    falkor_nodes_imported = 0
    falkor_edges_imported = 0
    falkor_external_skipped = 0
    library_ids: dict[int, int] = {}
    shared_documents: set[int] = set()
    document_paths: dict[str, str] = {}
    memories_imported = 0
    refused_passages = 0
    refusal_kinds: set[str] = set()

    try:
        with zipfile.ZipFile(archive_path) as zf:
            bad = _validate_zip_entry_names(zf.namelist())
            if bad:
                raise ImportRefused("archive_unsafe_entry_names", {"bad_entries": bad[:10]})
            for info in zf.infolist():
                if info.file_size > _MAX_PER_ENTRY_BYTES:
                    raise ImportRefused(
                        "archive_too_large",
                        {
                            "entry": info.filename,
                            "uncompressed_size": info.file_size,
                            "per_entry_cap": _MAX_PER_ENTRY_BYTES,
                        },
                    )
            manifest = _parse_manifest(zf)
            validation_errors = _validate_manifest(manifest)
            if any("not supported" in e for e in validation_errors if "format_version" in e):
                raise ImportRefused("unsupported_format_version", {"detail": validation_errors})

            user_record_name = f"users/{manifest.exporting_user_id}.json"
            if user_record_name not in zf.namelist():
                raise ImportRefused("missing_user_record", {"expected": user_record_name})

            # Manifest section count check.
            archive_names = set(zf.namelist())
            mismatches = []
            for s in manifest.sections:
                fname = s.get("name", "")
                if fname.startswith("postgres/") and fname in archive_names:
                    try:
                        actual = len(json.loads(zf.read(fname)))
                    except Exception:
                        actual = -1
                    declared = int(s.get("row_count", 0))
                    if actual != declared:
                        mismatches.append(
                            {
                                "section": fname,
                                "declared": declared,
                                "actual": actual,
                            }
                        )
            if mismatches:
                raise ImportRefused("manifest_section_count_mismatch", {"mismatches": mismatches})

            missing_sections = [
                s["name"] for s in manifest.sections if s["name"] not in archive_names
            ]
            if missing_sections:
                raise ImportRefused("missing_sections", {"missing": missing_sections})

            _audit_event(
                "__user_import__.started",
                user_id=manifest.exporting_user_id,
                input_summary={
                    "archive": archive_path.name,
                    "new_user_email": new_user_email,
                    "new_user_role": new_user_role,
                },
            )

            # Email pre-check (race fallback caught later from create_user).
            if users_service.get_user_by_email(new_user_email) is not None:
                raise ImportRefused("email_exists", {"email": new_user_email})

            # Parent UUID pre-check (mirrors dry-run; closes race window).
            parent_collisions = _parent_uuid_collisions(zf)
            if parent_collisions:
                raise ImportRefused(
                    "uuid_collision_on_parent_table", {"collisions": parent_collisions}
                )

            # Mint user + bulk insert in a single transaction.
            #
            # This block holds a **pooled** connection (LUM-816) for its whole
            # duration, and that duration is not short: it reads zip entries and
            # `create_user` runs an argon2 hash, deliberately expensive. That is
            # accepted rather than overlooked — an admin runs one import at a
            # time, so it occupies 1 of `LUMOGIS_PG_POOL_MAX` (10) connections
            # and cannot starve the request path. Splitting it would trade that
            # for a half-imported account on any failure, which is worse.
            try:
                with meta.transaction():
                    try:
                        new_user = users_service.create_user(
                            email=new_user_email,
                            password=new_user_password,
                            role=new_user_role,
                        )
                    except ValueError as exc:
                        raise ImportRefused(
                            "email_exists",
                            {"email": new_user_email, "race_detected": True, "detail": str(exc)},
                        ) from exc
                    except users_service.PasswordPolicyViolationError as exc:
                        raise ImportRefused(
                            "manifest_invalid",
                            {"password_policy": str(exc)},
                        ) from exc
                    new_user_id = new_user.id

                    for table in _USER_EXPORT_TABLES:
                        if table in _EXPORT_ONLY_TABLES:
                            continue
                        entry = f"postgres/{table}.json"
                        if entry not in archive_names:
                            continue
                        try:
                            rows = json.loads(zf.read(entry))
                        except Exception:
                            _log.exception("import: failed to read %s", entry)
                            continue
                        # Re-write user_id to the freshly minted id so
                        # rows survive re-import into a different
                        # instance (where the original UUID does not
                        # exist as a `users` row).
                        for row in rows:
                            row["user_id"] = new_user_id
                            if (
                                table == "capture_attachments"
                                and "storage_key" in row
                                and row["storage_key"] is not None
                            ):
                                # Whatever folder the row names, it is the new member's now:
                                # an edited archive could name another member's.
                                old_key = str(row["storage_key"])
                                leaf = old_key.split("/", 1)[-1]
                                row["storage_key"] = f"{new_user_id}/{leaf}"
                        rows = _originals_first(rows)
                        dropped = 0
                        if table == "file_index":
                            # A row without a number (an edited archive) can't be named.
                            numbered = [r for r in rows if type(r.get("id")) is int]
                            dropped, rows = len(rows) - len(numbered), numbered
                            document_paths = _give_imported_paths(
                                rows, str(manifest.exporting_user_id), new_user_id
                            )
                        if table == "entity_relations":
                            for row in rows:
                                if row.get("evidence_type") == "DOCUMENT":
                                    old = row.get("evidence_id")
                                    if isinstance(old, str):
                                        row["evidence_id"] = document_paths.get(old, old)
                        if table == "web_messages":
                            for row in rows:  # LUM-1222: as the migration does
                                row.setdefault("seeded", True)
                            _sort_web_messages_for_import(rows)
                            _assign_import_parents(rows)
                            _translate_source_refs(rows, library_ids, document_paths)
                        if table == "web_conversations":
                            _null_unimported_projects(meta, new_user_id, rows)
                        if table == "facts":
                            # LUM-1222: shared with that household, not with this one.
                            for row in rows:
                                row["scope"] = "personal"
                                row["text"] = " ".join(str(row.get("text") or "").split())
                        if table == "fact_marks":
                            rows = [
                                r
                                for r in rows
                                if all(
                                    isinstance(w, str)
                                    for w in [*(r.get("words") or []), *(r.get("must") or [])]
                                )
                            ]
                        if table == "member_instructions":
                            # An archive from before migration 148 had one switch.
                            for row in rows:
                                row.setdefault("use_facts", row.get("enabled", True))
                        if rows and table in ("email_mailbox_folder", "email_organize_log"):
                            rows, dropped = _filter_mailbox_rows_for_import(
                                meta, new_user_id, table, rows
                            )
                        if table == "web_message_ratings":
                            rows, dropped = _filter_ratings_for_import(meta, new_user_id, rows)
                        if table == "file_index":
                            inserted, skipped, library_ids, shared_documents = _insert_library(
                                meta, new_user_id, rows
                            )
                        else:
                            inserted, skipped = _insert_rows_for_table(meta, table, rows)
                        if table == "web_messages":
                            _recount_imported_chats(meta, new_user_id)
                        if table == "memories":
                            memories_imported = inserted
                        sections_imported.append(
                            SectionSummary(
                                name=entry,
                                kind="postgres",
                                row_count=inserted,
                            )
                        )
                        # Add, never assign: the ratings filter's drops count too.
                        if dropped + skipped:
                            leaf_collisions[table] = dropped + skipped
            except ImportRefused:
                raise
            except Exception as exc:
                _audit_event(
                    "__user_import__.failed",
                    user_id=manifest.exporting_user_id,
                    input_summary={"archive": archive_path.name, "new_user_email": new_user_email},
                    result_summary={
                        "error_class": type(exc).__name__,
                        "partial_state_warning": True,
                    },
                )
                raise

            capture_media_written = _restore_capture_media_from_zip(
                zf,
                exporting_user_id=str(manifest.exporting_user_id),
                new_user_id=str(new_user_id),
                receipt_warnings=receipt_warnings,
            )
            if capture_media_written:
                sections_imported.append(
                    SectionSummary(
                        name="captures/media",
                        kind="capture_media",
                        row_count=capture_media_written,
                    )
                )

            originals = sum(
                1
                for n in archive_names
                if n.startswith("documents/files/") and not n.endswith("/index.json")
            )
            if originals:
                receipt_warnings.append(f"document_files_not_restored:{originals}")

            if memories_imported:
                try:
                    unsearchable = _embed_imported_memories(
                        meta, new_user_id, embedder=embedder, vs=vs
                    )
                except Exception as exc:  # the account is committed: finish the import
                    _log.warning("import: memories not embedded (%s)", type(exc).__name__)
                    unsearchable = memories_imported
                if unsearchable:
                    receipt_warnings.append(f"memories_not_searchable:{unsearchable}")

            # Qdrant — outside the transaction (different backend).
            # The archive can carry text of a removed source, so the sweep looks again.
            with document_purge.look_at_points_afterwards():
                for entry in [n for n in archive_names if n.startswith("qdrant/")]:
                    coll = entry[len("qdrant/") : -len(".json")]
                    try:
                        points = json.loads(zf.read(entry))
                    except Exception:
                        _log.exception("import: failed to read %s", entry)
                        continue
                    inserted_pts = 0
                    for pt in points:
                        payload = pt.get("payload") or {}
                        payload["user_id"] = new_user_id
                        # The archive's mark is for a vector that is not restored.
                        payload["embed_space"] = ""
                        point_id = pt["id"]
                        if coll == "documents":
                            # A new id: under the old one this would overwrite the passages of a
                            # member who still has them here (documents have no parent collision).
                            point_id = str(
                                uuid.uuid5(uuid.NAMESPACE_URL, f"{new_user_id}::{point_id}")
                            )
                            old = payload.get("file_path")
                            if isinstance(old, str):
                                payload["file_path"] = document_paths.get(old, old)
                            # A shared passage is found by its document's number. Without the
                            # shared copy's row nobody could stop sharing it.
                            number = payload.get("published_from")
                            if number is not None:
                                if type(number) is not int or number not in shared_documents:
                                    continue
                                payload["published_from"] = library_ids[number]
                        text = payload.get("text", "")
                        vec: list[float] | None = None
                        if text and coll == "documents":
                            try:
                                vec = embedder.embed(text)
                            except Exception:
                                qdrant_zero_vector_count += 1
                                try:
                                    vec = [0.0] * embedder.vector_size
                                except Exception:
                                    vec = [0.0] * 768
                        if vec is None:
                            try:
                                vec = [0.0] * embedder.vector_size
                            except Exception:
                                vec = [0.0] * 768
                            qdrant_zero_vector_count += 1
                        try:
                            vs.upsert(collection=coll, id=point_id, vector=vec, payload=payload)
                            inserted_pts += 1
                        except Exception as exc:
                            refused_passages += 1
                            refusal_kinds.add(type(exc).__name__)
                    sections_imported.append(
                        SectionSummary(
                            name=entry,
                            kind="qdrant",
                            row_count=inserted_pts,
                        )
                    )

            if refused_passages:
                _log.warning(
                    "import: %d passage(s) not saved for search (%s)",
                    refused_passages,
                    ", ".join(sorted(refusal_kinds)),
                )
                receipt_warnings.append(f"passages_not_imported:{refused_passages}")

            # FalkorDB re-MERGE — best-effort (per-bank when present; else legacy personal).
            per_bank_nodes = sorted(
                entry.split("/")[1]
                for entry in archive_names
                if entry.startswith("falkordb/")
                and entry.endswith("/nodes.json")
                and entry.count("/") == 2
            )
            if per_bank_nodes:
                for bank in per_bank_nodes:
                    nodes_entry = f"falkordb/{bank}/nodes.json"
                    try:
                        gs = config.get_graph_store(bank)
                    except Exception:
                        gs = None
                    if gs is None or nodes_entry not in archive_names:
                        continue
                    try:
                        nodes = json.loads(zf.read(nodes_entry))
                        for n in nodes:
                            if _import_graph_node(gs, n, new_user_id, document_paths):
                                falkor_nodes_imported += 1
                    except Exception:
                        _log.exception("import: falkor nodes parse failed for bank %s", bank)
                    edges_entry = f"falkordb/{bank}/edges.json"
                    if edges_entry in archive_names:
                        try:
                            edges = json.loads(zf.read(edges_entry))
                            if edges:
                                receipt_warnings.append(
                                    f"falkordb_edges_not_restored:{bank}: re-derive via re-ingest"
                                )
                        except Exception:
                            pass
            else:
                try:
                    gs = config.get_graph_store()
                except Exception:
                    gs = None
                if gs is not None and "falkordb/nodes.json" in archive_names:
                    try:
                        nodes = json.loads(zf.read("falkordb/nodes.json"))
                        for n in nodes:
                            if _import_graph_node(gs, n, new_user_id, document_paths):
                                falkor_nodes_imported += 1
                    except Exception:
                        _log.exception("import: falkor nodes parse failed")
                if "falkordb/edges.json" in archive_names:
                    # Edges require resolved node ids; in v1 we just
                    # skip edge restoration and surface a warning so the
                    # operator knows to re-derive via re-ingest. The
                    # MERGE-by-(from_id,to_id) contract requires
                    # internal id() values which differ on the
                    # destination.
                    try:
                        edges = json.loads(zf.read("falkordb/edges.json"))
                        falkor_external_skipped = 0
                        if edges:
                            receipt_warnings.append(
                                "falkordb_edges_not_restored: re-derive via re-ingest"
                            )
                    except Exception:
                        pass

            archive_filename = archive_path.name

            receipt = ImportReceipt(
                new_user_id=new_user_id,
                archive_filename=archive_filename,
                sections_imported=sections_imported,
                qdrant_zero_vector_count=qdrant_zero_vector_count,
                falkordb_nodes_imported=falkor_nodes_imported,
                falkordb_edges_imported=falkor_edges_imported,
                falkordb_external_edges_skipped=falkor_external_skipped,
                leaf_pk_collisions_per_table=leaf_collisions,
                warnings=receipt_warnings,
            )

            _audit_event(
                "__user_import__.completed",
                user_id=manifest.exporting_user_id,
                input_summary={
                    "archive": archive_filename,
                    "new_user_email": new_user_email,
                    "new_user_role": new_user_role,
                },
                result_summary={
                    "new_user_id": new_user_id,
                    "section_count": len(sections_imported),
                    "qdrant_zero_vector_count": qdrant_zero_vector_count,
                    "leaf_pk_collisions_per_table": leaf_collisions,
                    "warnings": receipt_warnings,
                },
            )
            return receipt
    except zipfile.BadZipFile as exc:
        raise ImportRefused("archive_integrity_failed", {"detail": str(exc)}) from exc


# ─── Public wrappers — refusal-audit catch ──────────────────────────────────
#
# These wrappers exist so every ``ImportRefused`` raised by the
# implementations leaves a distinct ``__user_import__.refused`` audit
# row regardless of where in the precondition chain it fired (path
# resolution / size cap / unsafe entry names / manifest invalid /
# missing user record / parent UUID collision / email collision …).
# ``.failed`` keeps its dedicated lifecycle event for true exceptions
# raised AFTER write-phase entry, so operators can grep:
#   * ``.refused`` → no writes happened, clean rollback
#   * ``.failed``  → partial state possible, investigate
# without consulting payload fields. The wrapper is the single source of
# truth for that contract; the impls never emit ``.refused`` directly.


def _archive_name_hint(archive_path: Path | str) -> str:
    try:
        return Path(str(archive_path)).name
    except Exception:
        return str(archive_path)


def _exporting_user_id_from_archive(archive_path: Path | str) -> str:
    """Best-effort manifest peek so the audit row carries the originating
    user_id when available. Returns ``"unknown"`` if the archive can't
    be opened or the manifest can't be parsed.

    Defensive: catches ``ImportRefused`` and ``OSError`` so this helper
    cannot itself trigger a second refusal during audit emission.
    """
    try:
        resolved = _resolve_archive_path(str(archive_path))
        if not resolved.exists():
            return "unknown"
        with zipfile.ZipFile(resolved) as zf:
            manifest = _parse_manifest(zf)
            return manifest.exporting_user_id
    except (ImportRefused, OSError, zipfile.BadZipFile, Exception):
        return "unknown"


def dry_run_import(archive_path: Path | str, new_user_email: str) -> ImportPlan:
    """Validate an archive without writing anything.

    ``new_user_email`` is required so
    :class:`ImportPreconditions.target_email_available` can be
    evaluated against the destination's ``users`` table without a
    second round-trip from the caller.

    Audit lifecycle:
      * ``__user_import__.dry_run_requested`` on entry (after the
        manifest parses cleanly).
      * ``__user_import__.dry_run_validation_passed`` /
        ``__user_import__.dry_run_validation_failed`` on exit.
      * ``__user_import__.refused`` on every precondition refusal
        (forbidden_path, archive_too_large, unsafe entry names,
        manifest invalid, missing user record, archive integrity
        failed) — emitted by this wrapper, not the impl.
    """
    try:
        return _dry_run_import_impl(archive_path, new_user_email)
    except ImportRefused as exc:
        _audit_refusal(
            exc,
            user_id=_exporting_user_id_from_archive(archive_path),
            archive_name=_archive_name_hint(archive_path),
            new_user_email=new_user_email,
            stage="dry_run",
        )
        raise


def import_user(
    archive_path: Path | str,
    new_user_email: str,
    new_user_password: str,
    new_user_role: Role = "user",
) -> ImportReceipt:
    """Mint a fresh user and bulk-insert the archive's contents.

    Refuses (raises :class:`ImportRefused`) on any precondition failure;
    every refusal — whether before or after ``__user_import__.started``
    — emits a dedicated ``__user_import__.refused`` audit event from
    this wrapper. Wraps the entire write phase in a single explicit
    transaction so a refusal mid-flight (parent UUID race) leaves
    Postgres untouched.

    True failures (uncaught exceptions raised AFTER the write phase
    begins) keep the separate ``__user_import__.failed`` lifecycle
    event emitted by the impl so operators can distinguish refusal
    (clean rollback, no writes) from failure (partial state possible).

    Per-collection Qdrant re-embed is best-effort: failures are
    captured as warnings in the receipt rather than aborting the whole
    import (D12).
    """
    try:
        return _import_user_impl(
            archive_path,
            new_user_email,
            new_user_password,
            new_user_role,
        )
    except ImportRefused as exc:
        _audit_refusal(
            exc,
            user_id=_exporting_user_id_from_archive(archive_path),
            archive_name=_archive_name_hint(archive_path),
            new_user_email=new_user_email,
            stage="real_import",
        )
        raise


__all__ = [
    "export_user",
    "enumerate_user_data_sections",
    "dry_run_import",
    "import_user",
    "list_archives",
    "prune_user_archives",
]
