# ADR-314: The Data check counts chat attachment files as tracked (LUM-1051)

**Status:** Finalised
**Created:** 2026-12-07
**Last updated:** 2026-12-07
**Decided by:** exploration (headless), planning and plan review (LUM-1051)
**Finalised by:** verification 2026-12-07 (claude-opus-5-5)
**Amends:** [ADR 285](285-lum-970-mount-check-integrity-report.md) (mount check and Data check): the list of tracked sources for `file_untracked`
**Relates:** [ADR 291](291-lum-1017-chat-attachments.md) (chat attachments)

## Context

The Data check (ADR 285, LUM-970) reports a file under `uploads/` or `captures/` as `file_untracked` when no `file_index` row, capture attachment, audio memo or live ingest job names it. It offers an admin Remove that moves the file into `integrity-removed/`. Chat attachments (ADR 291, LUM-1017) store files under `uploads/<user_id>/` with a `chat_attachments.stored_path` row. Many of them never get a `file_index` row: unsent drafts, files with no extractor ("not filed"), and photos with no readable text. The Data check never read `chat_attachments`, so it reported these files after the 15-minute grace period. The re-check before an action agreed, and Remove broke the chat that showed the file.

## Decision

`chat_attachments.stored_path` (where not NULL) is a tracked source in both the `file_untracked` producer (`iter_file_untracked`) and the re-check before an action (`_tracked`) in `orchestrator/services/integrity/checks.py`. It is compared as an absolute path string, as `audio_memos.file_path` is. `stored_upload_path` resolves under the same resolved uploads root that the walk uses (`config.resolve_uploads_path()`), so the forms match. `services/upload_storage.py::stored_upload_path` carries a note that any new caller must register its rows with these tracked sources, and the `checks.py` module docstring lists the chat-attachment writer and deleters.

## Alternatives Considered

- **One shared source table for producer and re-check:** an abstraction for three entries. It would not have caught this miss, because the writer never knew the list existed.
- **Skip chat-attachment files by name in the walk:** they share the Library's naming scheme, and real orphans would be hidden.
- **Store chat attachments elsewhere, or always file them in Library:** a storage and product change against ADR 291's "not filed" rule.
- **Guard only the Remove action:** the nightly report would still list every unfiled chat photo.

## Consequences

- Unfiled chat files are no longer reported, and Remove or Download on an old finding answers 409 `finding_resolved` (the finding is marked resolved by the re-check). Open findings from earlier runs resolve at the end of the next run.
- A chat attachment row that still names a file keeps that file out of the report. Rows go with their chat (cascade) or through the chat-attachment deleters, which remove the row before the file, so a deleted chat's files are reported again only if they were left behind.
- Any future writer under `uploads/` or `captures/` must add its path column to both tracked sets. The note at `stored_upload_path` and the `checks.py` writers docstring say so.
- Files already moved aside before the fix are not repaired automatically. The CHANGELOG tells an admin to move them back from `integrity-removed/<date>/uploads/<member>/`.
- The Data check still has no `file_missing` producer for `chat_attachments` rows; a chat turn marks such a row `storage_missing` instead.

## Revisit conditions

- A third writer appears under `uploads/` or `captures/` (for example project files, LUM-1040). At that point, reconsider a shared source table.
- Chat attachment storage moves out of `uploads/`, or every attachment gets a `file_index` row. The source can then be dropped.
- The Data check gains a `file_missing` producer for `chat_attachments`. It must use the same path form.

## Evidence

- Tests: `test_untracked_tracks_chat_attachment_files`, `test_remove_refuses_a_chat_attachment_file_as_resolved`, `test_chat_attachment_rows_track_only_their_own_paths` in `orchestrator/tests/integration/test_integrity_postgres.py` (live Postgres). The first two fail on the unfixed code.
- **Primary issue:** LUM-1051.

## Status history

- 2026-12-07: Draft created in exploration (headless, LUM-1051).
- 2026-12-07: Finalised by verification. The implementation matched the draft decision; no deviation.
- 2026-12-07: References reworded for the public tree (no change to the decision).
