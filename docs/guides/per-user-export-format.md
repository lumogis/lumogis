# Per-user export archive format

Reference for the ZIP archive produced by `POST /api/v1/me/export` and
consumed by `POST /api/v1/admin/user-imports`. Owned by the per-user
backup export plan; this document is the wire-level contract.

## Top-level layout

```
README.txt                         ← what is where, in plain words
manifest.json                      ← required, parsed first
users/<exporting_user_id>.json     ← required, credentials redacted
postgres/<table>.json              ← one per user-scoped Postgres table
qdrant/<collection>.json           ← one per Qdrant collection (vectors omitted)
falkordb/nodes.json                ← FalkorDB nodes the user authored
falkordb/edges.json                ← FalkorDB intra-user edges
captures/media/<storage_key>       ← photos and recordings of notes
documents/files/<id>-<name>        ← original files the member gave Lumogis
documents/files/index.json         ← the list of those files
```

Every entry lives at a relative path; absolute paths, Windows drive
prefixes, NUL bytes, and any path containing `..` are rejected at
import time as `archive_unsafe_entry_names`.

## `manifest.json`

```json
{
  "format_version": 1,
  "exported_at": "2026-04-18T10:00:00+00:00",
  "exporting_user_id": "u_a1b2c3...",
  "exported_user_email": "alice@example.com",
  "exported_user_role": "user",
  "scope_filter": "authored_by_me",
  "falkordb_edge_policy": "personal_intra_user_authored",
  "sections": [
    {"name": "postgres/notes.json", "kind": "postgres", "row_count": 42},
    {"name": "qdrant/documents.json", "kind": "qdrant", "row_count": 17},
    {"name": "falkordb/nodes.json", "kind": "falkordb", "row_count": 9},
    {"name": "users/u_a1b2c3.json", "kind": "user_record", "row_count": 1}
  ],
  "falkordb_external_edge_count": 0,
  "warnings": []
}
```

`warnings` names each part that could not be read while the archive was made, as
`<store>:<name>:<error class>`: `postgres:<table>`, `users:record`, `documents:files` (the list
of chat attachments, or a folder of the member's files), `qdrant:<collection>` and
`falkordb:<bank>`. `README.txt` lists the same parts without the error class. Such a part
never fails the export; downloading again gets it.

`format_version` is `1` for this release. The orchestrator refuses to
import archives carrying any other version (`unsupported_format_version`).

`scope_filter` is always `authored_by_me` in v1: every section contains
only rows the exporting user authored, where authorship is
`(scope IN ('personal','shared') AND user_id = $me)` for tables with a
`scope` column and `user_id = $me` otherwise. Shared rows authored by
another user are intentionally excluded — they belong to that other
user's export.

`falkordb_edge_policy` is always `personal_intra_user_authored`: edges
where either endpoint belongs to a different user are recorded only as
a count in `falkordb_external_edge_count`, never serialised.

## Credential redaction (D5)

`users/<exporting_user_id>.json` contains the row from the `users`
table with every credential-shaped column blanked to `null`:

* `password_hash`
* anything ending in `_secret`, `_token`, `_credential`, or `_jti`

The legacy `refresh_token_jti` column was dropped in migration 037
; the `_jti` suffix rule above still blanks any future
jti-shaped column by construction.

The destination instance mints a fresh password during import via
`NewUserSpec.password`; the source-instance credential never leaves
the originating database.

## Per-table format

Each `postgres/<table>.json` is a JSON array of row dicts as Postgres
returned them — column names verbatim, values JSON-encoded with
`default=str` (timestamps as ISO-8601 strings, UUIDs as plain strings,
JSONB as parsed objects).

`postgres/member_instructions.json` holds the member's personal instructions
(one row) and is restored by import; a row that does not fit the table's
limits (1,000 characters per box) is skipped without failing the import. The row also holds the
two switches for facts (`use_facts`, `notice_facts`); an archive made without them takes
`use_facts` from `enabled`.

`postgres/facts.json` holds the member's own facts, kept and offered, shared ones included, and is
restored by import. Every fact imports as not shared: it was shared with that household, not with
this one. `postgres/fact_marks.json` holds salted hashes of the words of deleted, corrected and
refused facts, never their text, so that they stay forgotten after a move. Saved chat messages name
the facts an answer used by id (`fact_refs`).

`postgres/projects.json` holds the member's own projects (personal and shared) with their
instructions. A chat's `project_id` in `web_conversations.json` is kept on import only when that
project row came in with the archive; otherwise it is cleared, so a chat that sat in another
member's shared project imports as an ordinary chat. A project's **files are not exported**: they
are links to Library documents, and the documents travel in `file_index`.

`postgres/reminders.json` holds the member's own reminders (text, date, time of day, zone, repeat
and state) and is restored by import.

The hard-coded allowlist of per-user tables lives in
`orchestrator/services/user_export.py::_USER_EXPORT_TABLES`. The
regression test
`orchestrator/tests/test_user_export_tables_exhaustive.py` fails when a
new migration adds a `user_id`-bearing table without listing it.

## Original document files

`documents/files/` holds the files the member uploaded or attached in a chat, byte for byte,
also those without a document: a scan without readable text, an upload that still waits or whose
reading failed, and a file an admin moved aside with the Data check. They are found by walking the
member's own upload and note-media folders (the folders that deleting the account removes), so a
file that stayed on disk after its document was deleted is there too. Lumogis's own files (the
weekly review, earlier export archives) are not.

Two kinds of files are not in the archive and not named as left out. For a file attached to a mail
that is not sent yet, only its name is in the rows (`postgres/email_attachment_staged.json`). A file
from before sign-in that no row names stays on the server when the account is deleted.

Each entry is `<id>-<file name>`: `document-<file_index id>`, `chat-<chat attachment id>`, or
`upload-<n>` for a file found in a folder, which names no document. A photo or recording of a
note is under `captures/media/` and not repeated here. `documents/files/index.json` lists the
entries, and the manifest has a section of kind `document_files` plus a `document_files` object
naming every file that is **not** in the archive, with one of these reasons:

| Reason                  | Meaning                                                                 |
| ----------------------- | ----------------------------------------------------------------------- |
| `not_stored_by_lumogis` | Lumogis only read it: a watched folder, a mailbox or Paperless keeps it |
| `original_not_imported` | An imported document: the original did not come along with the import   |
| `missing_on_disk`       | The file was no longer there                                            |
| `too_large`             | The file alone is over the archive's size limit                         |
| `archive_full`          | The rest of the archive left no room for it                             |
| `read_failed`           | The file could not be read                                              |

A file that is left out never fails the export. `README.txt` lists the same files in plain words,
and the photos and recordings of notes that are left out (`capture_media.omissions`).

A photo or recording of a note that does not fit, is gone or cannot be read is left out in the
same way. `capture_media.omissions[].reason` is then `missing_on_disk`, `too_large`,
`archive_full` or `read_failed` (`stat_failed` when the file could not even be looked at), and
`capture_media.included_files`, the section count and `captures/media/index.json` count only the
files that are in the archive. Note media get the room before the documents do.

Import does **not** put these files back: the documents' text and records are restored, and the
receipt carries `document_files_not_restored:<count>`. A Lumogis from before this section existed
refuses the archive as `manifest_invalid`.

## UUID PK collision handling

UUID primary keys are preserved across the round-trip. Two tiers:

* **Parent tables** (`entities`, `sessions`, `projects`, `notes`, `audio_memos`,
  `signals`, `sources`, `deduplication_runs`, `web_conversations`, `captures`): a single
  existing UUID in the destination database refuses the entire import with
  `409 uuid_collision_on_parent_table`. Parent tables are FK targets;
  silently skipping a parent row would leave child rows orphaned or
  cascade-dropped. A check that cannot run fails the import.
  So an import beside the member the archive came from is refused as soon as one row of a
  parent table is still there. A member who has only documents or memories is not refused,
  and keeps theirs. The same goes for shared items kept when an account was deleted: one in
  a parent table causes a refusal until an admin removes it under Shared items, kept
  documents alone don't. Shared items stay shared, so the new household sees them at once.
* **Leaf tables**: a row the database does not accept (its key is already there, or it
  breaks another rule) is not imported; the rest goes on.
  `ImportReceipt.leaf_pk_collisions_per_table` counts these rows per table, whatever
  the reason, and `row_count` in `sections_imported` counts only what was written. The
  Import dialog names the counts. The server log has one line per table with the number
  and the kind of error, without row content.

## What an import does not carry over

* **Tables that are in the archive but never imported:** `speaker_member_identity` and
  `speaker_identity_log` (they belong to this install's speakers), and
  `email_attachment_staged` (files attached to a mail not yet sent are not in the archive).
* **Columns that describe the old install:** family folder state and file times of
  documents, a note still waiting to be shared, the sorting step behind a mailbox change,
  and the proposal behind a chat answer or a sent mail.
* **Undo:** the action and audit history arrives, but `reverse_token` and `reverse_action`
  are dropped, so an imported history can't be undone. The mailbox sorting history keeps
  its undo, for the member's own mailboxes.
* **Columns the database computes itself** (the search columns of memories and mail text)
  are computed again.
* **Row numbers** (`id` columns that count up) are assigned anew. Library documents are
  referred to by number: a shared copy, a chat answer's sources and the shared text
  passages in search follow the new number. A number that has no document in the archive
  is dropped (and with it the mark that the source was a household document), a shared copy
  without its original is not imported, and a shared passage without its imported copy
  is not imported.
* **Paths of documents from disk:** every such document gets the path
  `imported://<new member's id>/<number in the archive>/<file name>`. No library or upload folder contains
  it, so a folder check or **Prune** never takes it for a missing file. An upload's file
  name loses its 32 character storage id. The shared copy, entity relations, chat sources,
  search passages and graph `Document` nodes follow. Paperless and mail documents keep
  their path. The file itself is not here: if you put the original into a library folder or
  upload it again, that is a second document.

Everything else arrives, including routines with the approval the member gave them.
Memories are embedded again from their rows; where that fails the memory is kept and the
receipt carries `memories_not_searchable:<count>` (after three failures in a row the rest
is counted without being tried). Where the search index refuses a text passage, the receipt
carries `passages_not_imported:<count>`; if there are many, delete the account and its shared
items, then import the ZIP again. An archive made before these rules imports the same way.

## Qdrant + FalkorDB

When the knowledge graph runs as its own service, Lumogis cannot read it here and the
`falkordb/` files are empty. The graph's entries, and the notes and documents its links come
from, are in `postgres/entities.json`, `postgres/entity_relations.json` and
`postgres/entity_edges.json`.

Qdrant points are exported with their payload only (no vectors). The
import path re-embeds `documents` payloads via the configured embedder
and writes a zero-vector for every other collection or any document
where embedding fails (counted as
`ImportReceipt.qdrant_zero_vector_count` so operators can re-embed
later).

FalkorDB nodes are MERGEd by `(labels, lumogis_id)` with `user_id`
re-pointed to the freshly minted user. v1 does **not** restore edges —
operators are expected to re-derive the graph by re-ingesting; the
receipt carries a `falkordb_edges_not_restored` warning when edge
data was present.

## Refusal reason → HTTP status

| `refusal_reason`                    | HTTP |
| ----------------------------------- | ---- |
| `archive_too_large`                 | 413  |
| `archive_integrity_failed`          | 400  |
| `archive_unsafe_entry_names`        | 400  |
| `manifest_invalid`                  | 400  |
| `missing_user_record`               | 400  |
| `manifest_section_count_mismatch`   | 400  |
| `missing_sections`                  | 400  |
| `unsupported_format_version`        | 400  |
| `forbidden_path`                    | 403  |
| `email_exists`                      | 409  |
| `uuid_collision_on_parent_table`    | 409  |

The mapping is canonical in `orchestrator/routes/admin_users.py::_REFUSAL_TO_STATUS`.

Refusals always carry a structured detail body of the form
`{"refusal_reason": "...", "payload": {...}}` so operators can grep on
`refusal_reason` without parsing free text.

## Policy cap vs host storage exhaustion (413 vs 507)

**413 Content Too Large** is returned for refusal reason `archive_too_large`
when the incoming archive exceeds the configured policy cap
(`_MAX_ARCHIVE_BYTES` in the orchestrator) before streaming persistence
completes. That refusal is a **policy** boundary — it is **not** the same
semantics as the host running out of disk.

**507 Insufficient Storage** is **reserved** for genuine host-level write
failures while materialising an export or import artifact (for example
`OSError(errno.ENOSPC)` during ZIP writes). Current builds may still surface
generic 5xx on those paths; this guide does **not** claim they emit 507 today.

> **Reserved (not emitted in current builds):** a future implementation may
> map `ENOSPC`-class failures to **507** with structured logging and tests.
> Until that ships, clients must not assume 507 on storage exhaustion.

For the deprecated admin NDJSON export and its **410 Gone** successor
pointer, see **## Legacy `GET /api/v1/admin/export` — `410 Gone`**.

## Audit lifecycle (refused vs failed)

The import service distinguishes two failure-shaped outcomes that
operators care about for very different reasons:

| Audit `action_name`                          | Stage              | What it means                                                                |
| -------------------------------------------- | ------------------ | ---------------------------------------------------------------------------- |
| `__user_import__.dry_run_requested`          | dry-run entry      | Manifest parsed cleanly; about to evaluate preconditions.                    |
| `__user_import__.dry_run_validation_passed`  | dry-run exit       | `would_succeed=true`. No writes happened.                                    |
| `__user_import__.dry_run_validation_failed`  | dry-run exit       | `would_succeed=false`. No writes happened.                                   |
| `__user_import__.started`                    | real-import entry  | All preconditions passed; about to begin writes inside `MetadataStore.transaction()`. |
| `__user_import__.completed`                  | real-import exit   | Writes committed. Receipt was returned.                                      |
| `__user_import__.refused`                    | any precondition   | **Clean rollback. No writes happened.** Emitted by the public refusal-catch wrapper for every `ImportRefused` raised at any stage (forbidden_path, archive_too_large, archive_unsafe_entry_names, manifest_invalid, missing_user_record, missing_sections, manifest_section_count_mismatch, unsupported_format_version, email_exists, uuid_collision_on_parent_table, archive_integrity_failed). |
| `__user_import__.failed`                     | post-write only    | An uncaught exception escaped *after* writes had begun. **Investigate** — partial state on the destination is possible. Distinct event from `.refused` so operators can grep on action name alone. |

Implementation note: `services/user_export.py` keeps the `_impl`
functions free of refusal-side audit emission; the public
`dry_run_import` / `import_user` wrappers catch `ImportRefused` and
write the `__user_import__.refused` row exactly once. This is the
single source of truth for the contract — adding a new refusal reason
needs no changes to audit-emission code, and the `.failed` lifecycle
event stays unambiguously reserved for the partial-state case.

## HTTP success semantics

| Operation                                                | Status                                | Body                              |
| -------------------------------------------------------- | ------------------------------------- | --------------------------------- |
| `POST /api/v1/me/export` self                            | `200 OK`                              | `application/zip` stream          |
| `POST /api/v1/me/export` admin-on-behalf, target unknown | `404 Not Found`                       | `{"detail": {"error": "user not found", "target_user_id": "..."}}` |
| `POST /api/v1/me/export` non-admin, target ≠ self        | `403 Forbidden`                       | "admin role required to export another user" |
| `POST /api/v1/admin/user-imports` `dry_run=true` ok      | `200 OK`                              | `ImportPlan` JSON (non-mutating). |
| `POST /api/v1/admin/user-imports` `dry_run=false` ok     | **`201 Created` + `Location` header** | `ImportReceipt` JSON; `Location: /api/v1/admin/users/{new_user_id}` points at the freshly-minted account. |

Dry-run is intentionally **not** 201 — it creates no resource, so
returning 201 + `Location` would be a lie. Only the real import path
mints a `users` row.

## Legacy `GET /api/v1/admin/export` — `410 Gone`

The pre-existing NDJSON dumper at `GET /api/v1/admin/export` (mounted
at `/export` because the admin router has no path prefix) returns
`410 Gone` in this build. The original ADR draft kept it byte-for-byte
unchanged for one release; this build superseded that per direct
instruction. The 410 detail body always points at the successor:

```json
{
  "detail": {
    "error": "deprecated",
    "successor": "POST /api/v1/me/export",
    "see": "…"
  }
}
```

Pinned by `tests/test_user_export_routes.py::test_legacy_admin_export_returns_410_with_successor`.

## CSRF / Bearer posture (v1)

`POST /api/v1/me/export` and `POST /api/v1/admin/user-imports` carry
`Depends(require_same_origin)`. **Bearer-authenticated calls bypass
the dep by design** in v1; the bypass is documented and pinned by
`tests/test_user_export_routes.py::test_export_route_with_bearer_skips_csrf_intentionally`.
A counterpart unit test
(`test_csrf_dependency_still_enforces_for_non_bearer_writes`) proves
`require_same_origin` itself still 403s on the cookie / no-Bearer
path so the bypass remains a *narrow* exception, not a CSRF off-switch.

The dep becomes the active CSRF defence the moment cookie-session
auth ships in `cross_device_lumogis_web`. Both regression tests must
change at the same time as that posture change.
