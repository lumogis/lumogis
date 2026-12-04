# ADR-285: Refuse to boot on a lost data folder; stored cross-store integrity report
**Status:** Finalised
**Created:** 2026-11-23
**Last updated:** 2026-11-23
**Decided by:** claude-opus-5-5 (/explore --headless LUM-970); revised at /review-plan --self and --arbitrate R1; finalised by /verify-plan --headless
**Linear:** [LUM-970](https://linear.app/lumogis/issue/LUM-970/refuse-to-start-when-a-data-volume-isnt-mounted-and-show-an-integrity)
**Plan:** `.cursor/plans/LUM-970-mount-check-integrity-report.plan.md`
**Exploration:** `.cursor/explorations/LUM-970-mount_check_integrity_report.md`
**Draft mirror:** `.cursor/adrs/LUM-970-mount_check_integrity_report.md`
**Extends:** [ADR 248](248-lum-892-backup-uploads-capture-media.md) (Lumogis-owned files live in the workspace). Reuses its missing-file queries and adds the folder list as a shared rule.

## Context

Docker's short `-v` syntax creates a missing host folder as an empty directory. After a restore, a moved `WORKSPACE_HOST_DIR` or `BACKUP_HOST_DIR`, or an unplugged disk, Core starts on an empty folder: Lumogis looks empty, and new uploads and captures land where nothing backs them up. Nothing detects this. ADR 248 added a cached missing-file *count* on the backup card. The graph orphan GC (ADR 259) deletes silently and covers the graph only. The fix must tell a lost mount apart from a fresh install, and from the first boot of an existing install after this change, which has data but no markers. It must not refuse over the household's read-only library folder (`/data`).

## Decision

**Mount check (Pass 1).**
- **Folders.** `services/data_folders.py` owns one list of Lumogis-owned data folders: `uploads`, `captures`, `inbox`, `workspace`, `backups`. They are resolved with the existing resolvers and deduplicated by path. `backup_status.py` reads the same list.
- **Markers and marks.** Each folder holds a hidden marker `.lumogis-folder` (`{"folder", "mark_id", "marked_at"}`). Postgres table `data_folder_marks` records which folders were marked, with which `mark_id`.
- **Boot rule.** In `main.py` `lifespan`, after the auth gate and before the watcher, plugins and scheduler, Core refuses to boot when:
  - a marked folder's marker is missing;
  - a marked folder carries another `mark_id`;
  - an unmarked folder has Postgres rows pointing into it and none of a sample of up to 20 of their files exist (the first-mark cross-check);
  - a marker cannot be read or written.

  Every failing folder is named in one message, with the host variable to fix and the override. Otherwise unmarked folders are marked.
- **A refused boot writes nothing.** Every folder is evaluated first; markers and marks are written only when no folder refuses, so a crash-looping container never changes disk or marks before a restore. The writability pre-check (`os.access`) is not proof: a write that still fails while marking stops the boot with that folder `unwritable`, and folders marked before it stay marked (each is consistent).
- **Backups folder exception.** The backups folder is outside every snapshot while `data_folder_marks` is inside the database dump, so after a correct restore its marker can disagree with the restored mark. For `backups` only, a valid marker with another or no mark is adopted (WARNING), and a missing marker is re-marked when `snapshots/` holds a backup. A missing marker with no backups still refuses.
- **Library folder.** `/data` and the library roots get no marker. They raise a warn-only `library_folder_missing` diagnostic.
- **Override.** `LUMOGIS_MOUNT_CHECK_RESET=<folder ids|all>` re-marks only the named folders that would refuse. While it is set, Admin → System status warns `mount_check_override_set`.
- **Doctor.** `make doctor` shows the same check host-side. It maps bind sources from `docker compose config` and reads the marks via `psql` in the Postgres container. Folder ids are shared through `scripts/doctor/data-folders.json`, which a test compares with the Python list.

**Integrity report (Pass 2).**
- **Finding kinds.** A scheduled job (`LUMOGIS_INTEGRITY_CHECK_CRON`, default `30 4 * * *`; on/off `LUMOGIS_INTEGRITY_CHECK_ENABLED`) and an admin on-demand run (full, or re-check selected findings) write `integrity_runs` and `integrity_findings`. The kinds are:
  - `file_untracked` (uploads and captures only);
  - `file_missing` (ADR 248 queries, listed instead of counted);
  - `document_no_vectors`;
  - `vectors_orphaned` (`documents` and `conversations`);
  - `checksum_mismatch`, resuming from a cursor under `LUMOGIS_INTEGRITY_CHECKSUM_BUDGET_SECONDS` (default 600; skips empty and text-derived hashes).
- **One runner.** A session `pg_try_advisory_lock` on a dedicated connection allows one runner at a time.
- **Admin page.** `/admin/integrity` offers per-finding re-ingest, remove and download, each with a confirm. Remove moves files aside instead of deleting them, and purges rows through the existing `document_purge`. Nothing is removed automatically.
- **Actions per kind.** A checksum mismatch offers download only: re-ingesting would record the changed bytes as correct and erase the evidence; the remedy is a restore. Files of deleted documents (`purged_documents` paths) are counted, not listed, because `purge_document` leaves the upload file on disk (a gap folded into LUM-188).
- **Admin reach over members' files.** An admin may download a member's untracked or changed file and remove a member's broken document. This follows the existing admin-on-behalf export (`POST /api/v1/me/export` with `target_user_id`). Every action and download writes an audit row first and is refused when the audit cannot be written. Downloads are limited to the root of the finding's own area.
- **Mount-blind bulk prune is gated.** The shipped `POST /settings/prune` (removes every index row whose file is gone) refuses while any data folder is not `ok` or a library root is empty, so a lost mount cannot wipe the index through it.

## Alternatives Considered

See `.cursor/explorations/LUM-970-mount_check_integrity_report.md`.

- **Row-derived check only (no marks):** cannot protect folders with no rows (backups, a cleared inbox) or detect a foreign folder. It is kept only as the first-mark step.
- **Check in the entrypoint, or doctor only:** duplicates the Python resolvers in bash and needs `psql` before uvicorn. Doctor cannot refuse a boot.
- **Immich-style sticky `…_IGNORE_MOUNT_CHECK_ERRORS=true`:** a forgotten value switches the protection off for every folder, quietly. A scoped reset re-establishes protection.
- **Marker in `/data`:** it is mounted `:ro` and belongs to the household. The watcher has no delete handler, so a lost library loses nothing, and a warning is enough.
- **Report computed on read:** no history, no re-check, no checksum cursor, and too slow on page load.
- **Compose `create_host_path: false`:** only catches a missing path, not an empty mount point, and changes every install's compose. Kept as a Later hardening in LUM-970.

## Consequences

- **Easier:** a lost or swapped data folder stops Lumogis with a message that names the folder and the fix, instead of failing silently. Admins get one place that lists every disagreement between disk, Postgres and Qdrant, with safe, confirmed fixes. The backup card, the mount check and the report share one folder list.
- **Harder:**
  - A household that deliberately empties a data folder must set the override once.
  - A restore that brings back Postgres but not the workspace, or the other way round, now refuses to boot until both are back. The restore guide must say so.
  - Each boot reads a few marker files and runs one `SELECT`. The first boot after upgrade also samples up to 20 files per folder.
  - **Known gap:** a refused boot is visible only in `docker compose logs orchestrator` and `make doctor`; Lumogis Web shows Core as unreachable. An in-app message is Later in LUM-970. The upgrade boot samples Lumogis-written files (uploads, capture attachments) first, which households do not move by hand.
- **Future chunks must know:**
  - Any new Lumogis-owned data folder (for example LUM-890 Family storage) must be added to `data_folders.py` and `scripts/doctor/data-folders.json`, as well as living under the workspace (ADR 248).
  - Code that writes into a data folder must not start before the `lifespan` mount check.
  - The integrity report never deletes. Its actions go through existing purge and reingest services.
  - The graph keeps its own GC (ADR 259).

## Revisit conditions

- If Core ever runs more than one process (LUM-832 lifted), first mark needs a lock too.
- If the first-mark sample (none of up to 20) refuses a healthy upgraded install in the field, or misses a reported lost mount, switch to a ratio rule.
- If the release compose moves to long-form binds with `create_host_path: false`, the marker check stays, because it also catches an empty mount point. Revisit only the doctor message.
- If a full integrity check on a 10 000-file / 100 000-point workspace takes more than 10 minutes, split the Qdrant scan across nights like the checksum pass.
- If Lumogis Server (LUM-490) resumes, its native layout needs its own folder list entries.

## Status history
- 2026-11-23: Draft created by /explore (headless, `run-workflow` LUM-970)
- 2026-11-23: Revised during /review-plan --self: two-phase write (a refused boot writes nothing) and the backups-folder adoption rule, because a disaster-recovery restore on a new machine otherwise refused a correct restore (`foreign` on backups).
- 2026-11-23: Revised during /review-plan --arbitrate R1 (critique R1, claude-sonnet-5-5): checksum mismatch offers no re-ingest; deleted-document files counted not listed; admin reach over members' files decided with audit-first; `POST /settings/prune` gated on the mount check; phase-2 write failure and the refused-boot visibility gap stated. No earlier decision overturned.

- 2026-11-23: Finalised by /verify-plan — implementation confirmed the decision. Additions found in implementation and verification, none of which changes a decision above: (1) while a data folder is not in place the Data check skips its missing-file producer and refuses **remove** on `file_missing` / `document_no_vectors` (409 `data_folder_problem`), the same hazard as the prune gate; (2) a partial `purge_document` returns 502 `purge_partial` and keeps the finding open; (3) the library roots are `FILESYSTEM_ROOT` plus `INGEST_PATHS`, and a root skipped as not mounted resolves none of its findings; (4) an invalid integrity cron falls back to the default instead of stopping the boot; (5) retention runs after every nightly run, also a failed one; (6) the orphan re-check confirms the source row even when the vector store cannot read the point, and honours in-flight ingest jobs. Known cost: re-checks of `file_missing`, `document_no_vectors`, orphan sources and checksums run per finding (≤ 200, on the worker thread), not as one batched query per kind (note in `services/integrity/checks.py` `recheck_many`). The live `lumogis-test` PoC and the Playwright spec were not run in the implementing session; the boot rules were exercised against a real Postgres and real folders.
