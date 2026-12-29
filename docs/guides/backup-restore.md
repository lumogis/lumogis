# Backup and restore (disaster recovery)

> Status: Active  
> Last reviewed: 2026-06-18  
> Verified against commit: 2e9320e  
> Owner: Docs Librarian

Lumogis ships **instance-scoped disaster recovery** for the Docker Compose stack: scheduled snapshots of Postgres, Qdrant, (when graph is enabled) FalkorDB, **and your uploaded documents, inbox files and capture photos and voice notes** into a host directory you control.

> **Snapshots hold your household's original documents and photos, unencrypted.** A `BACKUP_HOST_DIR` on a USB disk, a NAS share or a synced folder carries them too. Treat the backup folder like the documents themselves.

## What is covered

The **Backups** section of **Settings → Health and backups** (admins) shows this list for your install ("Covered" and "Not covered"). It is a fixed list built by Core:

| Covered | Not covered |
| --- | --- |
| Database (accounts, settings, document index) | Your library folders, including the family folder (`INGEST_PATHS` / `FILESYSTEM_ROOT`): your own folders, back them up with your usual tools |
| Search index | The `.env` settings file: it holds the secrets Lumogis generated on first start, including the key that decrypts saved passwords. Keep a copy, and keep the file readable only by you |
| Knowledge graph (when on) | Downloaded AI models: downloaded again when needed |
| Uploaded documents (`ai-workspace/uploads`) | |
| Inbox documents (`ai-workspace/inbox`, and `quarantine/`) | |
| Capture photos and voice notes (`ai-workspace/captures`) | |
| The stop-entities list (`ai-workspace/config/stop_entities.txt`) | |

The file copy is the workspace folder (`WORKSPACE_HOST_DIR`, default `./ai-workspace`) minus `backups/` and `mcp/`. Anything Lumogis writes under the workspace is covered; a path you moved outside it (`LUMOGIS_UPLOADS_PATH`, `LUMOGIS_INBOX_PATH`, `CAPTURE_MEDIA_ROOT`, `STOP_ENTITIES_PATH`) is listed as not covered, with its location.

The stop-entities list is the phrase list an admin edits under Settings → Names Lumogis won't learn, in the Household view. In earlier releases it lived inside the orchestrator container and was lost on every recreate; on its first boot the orchestrator copies the shipped list to `config/stop_entities.txt` once and never overwrites it after that. `make update` and `make build` first copy a list that was edited inside the old container (`make rescue-stop-entities` runs that step alone). A restore puts your list back over the shipped one, which is moved to `restore-displaced/`.

`quarantine/` (inbox files that failed to ingest) is backed up and restored on purpose: it is household data waiting for a person, and restored files go back to `quarantine/`, never into the inbox.

The card also warns when documents or captures the database knows about are **missing from disk** (`files_missing`). If you did not delete them, restore them from a backup.

## Quick operator commands

| Command | Purpose |
| --- | --- |
| `make backup` | Run one DR snapshot now |
| `make backup-verify` | Re-verify the latest snapshot and refresh manifest status |
| `make backup-prune` | Apply retention (7 daily + 4 weekly successful snapshots) |
| `make restore SNAPSHOT=YYYYMMDD-HHMMSS` | Restore a snapshot. It starts at once, without asking you to confirm |

Without `make` (an install from the release files), the same commands are `docker compose run --rm backup /scripts/backup/backup.sh run` and `docker compose run --rm --no-deps -it backup /scripts/backup/restore.sh YYYYMMDD-HHMMSS --yes`, with the orchestrator, Lumogis Web and FalkorDB stopped for a restore: see [Upgrading](../deployment/upgrading.md#backup-and-restore).

## The nightly backup

The `backup` service runs a backup every night at 03:00 and then removes the snapshots that retention no longer keeps. The newest snapshot with a complete copy of your files is never cleaned up, however often later file copies fail. A backup that cannot take its lock file (`.backup.lock` in the backup folder) is a failure, not a skipped night.

**Time zone.** 03:00 means 03:00 in the time zone set by `TZ` in `.env`. The default is `UTC`, which is 13:00 in Brisbane, for example. Set your own, such as `TZ=Australia/Brisbane` or `TZ=Europe/Berlin`, then run `docker compose up -d`. A backup that was missed because the computer was off at that hour is not made up later.

**Check that it ran.**

- **Settings → Health and backups** shows the age of the last verified snapshot and warns when it is older than 24 hours.
- `ls ai-workspace/backups/snapshots/` (or your `BACKUP_HOST_DIR`) lists a new folder for each night. The folder names are the date and time in UTC.
- `docker compose logs backup` shows, when the service starts, a line such as `nightly backup scheduled: 0 3 * * * (time zone UTC, +0000)`. After a night's run it says `job succeeded`, or, when the backup or its clean-up did not work, `error running command` with the reason in the lines above (`nightly backup FAILED` for the backup itself). A mistyped `TZ` is reported when the service starts (`unknown time zone`) and UTC is used.

The log starts again when the backup container is recreated, for example by an update. The snapshot folders stay.

**If you added the command to `.env`.** Scheduled backups did not start in earlier versions, and some households worked round it by writing the backup command into `BACKUP_SCHEDULE_CRON`. Only the schedule in front of the command is used now, and the log says so. Remove the command and leave just the schedule, or delete the line.

## Layout

Host path (default `./ai-workspace/backups`, override with `BACKUP_HOST_DIR`):

```
backups/
  snapshots/
    YYYYMMDD-HHMMSS/
      manifest.json       # schema_version 2 (1 = databases only; both are readable)
      postgres.dump
      qdrant/*.snapshot
      falkordb/dump.rdb   # when graph enabled
      files/workspace/    # uploads, inbox, captures
      files.list          # sha256 of every file (sha256sum -c format)
      files.inodes        # hash cache for the next snapshot (no file names)
  backup_*.zip            # legacy logical exports (POST /backup) — not DR
  users/                  # per-user export archives
```

Inside containers:

- Orchestrator reads **`/workspace/backups`** (fixed path).
- Backup sidecar writes **`/backups`** (same host bind via Compose) and reads and restores the workspace at **`/workspace`** (the same host folder the orchestrator uses, `WORKSPACE_HOST_DIR`).

### Files in a snapshot

- **One physical copy of each unchanged file.** Snapshots are hard-linked against the previous one (`rsync --link-dest`), so a daily backup of a large library adds only what changed. Hard links protect against deletion and overwrite, **not against disk failure**: that is the job of an offsite copy. Run `make backup-verify ARGS="/backups/snapshots/<snapshot-id> --deep"` by hand about once a month; it re-reads every file against `files.list`. Nothing schedules it, because a full read of the library every week costs too much on a household disk. A snapshot that failed verification is never used as the base of the next one, so the next backup is a full copy from the workspace and corruption is not carried forward.
- **Snapshot files are owned by root and read-only on purpose.** The orchestrator mounts the backup folder read-write, and hard links make every retained snapshot share one file, so a single write would change them all. Do not `chmod` or `chown` files inside `snapshots/`.
- **Filesystems.** The backup folder must support hard links. On CIFS/NTFS shares (and some Docker Desktop binds) the copy is retried without owner and permission changes; if hard links are missing too, each snapshot is a full copy and the log says so (`hard links unavailable`). If the copy still fails, the snapshot keeps the databases and the card shows the files as missing from the backup.
- **Where to put the backup folder.** The default `ai-workspace/backups`, or a folder **outside** the workspace. Never another folder inside it: the backup excludes it, but the orchestrator's ownership repair walks it on every boot.
- **The first backup after upgrading** copies and hashes the whole library and can take longer than the 900 s warning once.
- **The backup image carries the backup scripts.** An install from the release files gets the new ones with `docker compose pull`. In a git checkout `make update` rebuilds every Lumogis image, the backup image included; after updating a checkout any other way, run `docker compose build` once, or backups may stay database-only (the card says "The latest backup has no copy of uploaded documents or captures"). Rolling the backup image back to a version before schema 2 cannot verify or restore schema-2 snapshots.
- **Avoid updating at the backup hour** (03:00 by default): `make update` recreates the backup container, which stops a backup that is running at that moment.

## Configuration (.env)

| Variable | Default | Notes |
| --- | --- | --- |
| `BACKUP_HOST_DIR` | `./ai-workspace/backups` | Host bind only — relocation knob |
| `BACKUP_ENABLED` | `true` | Set `false` and `docker compose stop backup` to opt out. `0`, `no` and `off` switch backups off too |
| `BACKUP_SCHEDULE_CRON` | `0 3 * * *` | The schedule only, no command. Container-local time: set `TZ` for local 03:00 |
| `BACKUP_KEEP_DAILY`, `BACKUP_KEEP_WEEKLY` | `7`, `4` | How many snapshots to keep. Whole numbers: with anything else nothing is cleaned up and the nightly job fails |
| `BACKUP_STALE_HOURS` | `24` | Admin UI stale warning |
| `BACKUP_INCLUDE_FALKORDB` | auto | `true` when `GRAPH_MODE` ≠ `disabled` and `FALKORDB_URL` set |
| `WORKSPACE_HOST_DIR` | `./ai-workspace` | Host folder mounted at `/workspace` in the orchestrator **and** the backup sidecar |

Do **not** set `BACKUP_DIR` to relocate backups — use `BACKUP_HOST_DIR` on the host.

### Capture photos and voice notes

Captures live in `<workspace>/captures` (`ai-workspace/captures` by default). Before this change they sat inside the orchestrator container and were deleted by every image update. `make update` and `make build` copy any captures still inside the old container to the workspace first (`make rescue-captures` does the same by hand). If you run `docker compose up -d --build` yourself, run `make rescue-captures` first. If you mounted `/opt/lumogis/data` yourself, set `LUMOGIS_DATA_DIR=/opt/lumogis/data` to keep using it. An explicit `CAPTURE_MEDIA_ROOT` or `LUMOGIS_DATA_DIR` must point at a mounted path, or the files are lost on recreate and are not backed up.

## Restore procedure

1. **Stop** `orchestrator`, `lumogis-web` and, when the knowledge graph is on, `falkordb`: `docker compose stop orchestrator lumogis-web falkordb`. Restore probes `/healthz` on the first two and pings FalkorDB, and **refuses** if any of them still responds (override only for maintainer scripts: `RESTORE_SKIP_QUIESCE=1`). FalkorDB must be stopped *before* the restore: a running FalkorDB saves its current graph over the restored `dump.rdb` when it stops, and the restored graph is lost without an error.
2. Run `make restore SNAPSHOT=<id>`. It starts at once, without asking you to confirm. It runs the backup container with `--no-deps`, so Compose does not start FalkorDB again for it; Postgres and Qdrant stay running. Restoring a snapshot an **older** release took, over a newer database, needs `--reset-schema`. Follow [Upgrading § Going back](../deployment/upgrading.md#going-back).
3. If the snapshot manifest includes FalkorDB (not `skipped`), restore copies `dump.rdb` **even when graph is currently disabled** — match the snapshot, not today's `GRAPH_MODE`. An install without the graph files (a git checkout without `docker-compose.falkordb.yml`) skips the graph with a warning and restores everything else.
4. Start the stack again with `docker compose up -d`. FalkorDB loads the restored `dump.rdb` as it starts. Never *restart* a running FalkorDB to load a restored dump.
5. Start orchestrator + web; check `/healthz` and a sample search.

Restore order: Postgres → Qdrant (recreate collections from manifest meta, upload snapshots) → FalkorDB → files.

**Files.** Before touching anything, restore re-reads every file in the snapshot against `files.list`; a mismatch is reported and the restore still goes on (one bad file beats no restore), then exits non-zero. Files are **copied into the workspace and nothing is deleted**: a file that differs from the snapshot is moved to `ai-workspace/restore-displaced/<snapshot-id>/` first, and files that exist only in the workspace stay where they are (the log lists them). Restored files are owned by `LUMOGIS_RUN_UID` (from `.env`) or, if it is unset, by the owner of the workspace folder, so a restore on a new machine does not leave the old machine's user id behind. If that owner is root (a workspace folder that Docker itself created), the orchestrator hands the files to its runtime user on its next boot. Only the owner gets write permission back; a group-writable workspace loses `g+w` on restored files.

A snapshot made before file backup (schema 1) restores the databases only; restore logs `snapshot holds no files` and, after the stack starts, the card warns about documents missing from disk.

**Data folder markers.** Core refuses to start when a data folder it marked no longer has its `.lumogis-folder` marker, or holds another database's marker. A snapshot holds the workspace markers and the database's record of them, so restoring **the database and the workspace together, before `docker compose up -d`**, brings them back in step. If only one of the two comes back, Core refuses to start until the other does, or until you set `LUMOGIS_MOUNT_CHECK_RESET=<ids>` in `.env` for one start when you are starting fresh on purpose. A refused start changes nothing, so it is safe to run the restore after one. On a new machine the backups folder is not part of a snapshot, so Core accepts the backups folder as it finds it (it says so in its log). See [Troubleshooting](troubleshooting.md#lumogis-did-not-start-a-data-folder-does-not-look-right). A backup run applies the same check before it copies anything: while Core would refuse a folder the backup can see, the backup and its clean-up stop and log the reason, and the existing snapshots are kept. The check cannot help when the database and the data folder are lost together (one wiped disk holding both): that looks like a fresh install to Core and to the backup, so copy your snapshots off the machine as well.

**Backup capture notes:** FalkorDB dumps wait for `BGSAVE` and require `LASTSAVE` to advance before copying `dump.rdb`. Qdrant backup **fails** if `/collections` is unreachable (no silent empty-vector snapshot).

## On a new machine

1. **Install the release that took the snapshot.** `lumogis_version` in the snapshot's `manifest.json` names it. Use that release's `docker-compose.yml` (`https://github.com/lumogis/lumogis/releases/download/v<version>/docker-compose.yml`). A snapshot from a git checkout says `dev`: use the same or a newer checkout.
2. Copy your old `.env`, and `docker-compose.override.yml` if you have one. Check the folder paths in them. For a release install, set `LUMOGIS_VERSION=<version>` in `.env`.
3. Copy your snapshots into the backup folder (`ai-workspace/backups/snapshots/` unless `BACKUP_HOST_DIR` says otherwise).
4. Start only the databases: `docker compose up -d --wait postgres qdrant`.
5. Restore:

   ```bash
   docker compose run --rm --no-deps -it backup /scripts/backup/restore.sh <YYYYMMDD-HHMMSS> --yes
   ```

   The database is empty, so there is no `--reset-schema` (releases before 0.15.0 don't know it). In a git checkout newer than the snapshot, add `--reset-schema`.
6. Start Lumogis: `docker compose up -d`. For a release install, keep `LUMOGIS_VERSION` pinned. To get updates again, which updates Lumogis to the newest release: back up (`docker compose run --rm backup /scripts/backup/backup.sh run`), set `LUMOGIS_VERSION=release`, download the current `docker-compose.yml` (`https://github.com/lumogis/lumogis/releases/latest/download/docker-compose.yml`), then directly run `docker compose pull && docker compose up -d`.

A snapshot does not hold these; copy them yourself:

- your library folders
- `.env` and `docker-compose.override.yml`
- AI models (downloaded again)
- attachments waiting to be sent
- LibreChat's own database, if you use it

## Legacy POST /backup

`POST /backup` remains a **logical JSON zip export** (lossy, no FalkorDB, Qdrant vectors omitted). Use **`make backup`** for DR.

## In Lumogis Web

**Settings → Health and backups** → **Backups** shows last verified snapshot, age, size (the disk this snapshot actually uses, not the logical size), store coverage, the Covered / Not covered lists, and warnings: a stale backup, a backup that has no copy of the files, and documents or captures missing from disk.

## See also

- Decision record: [`docs/decisions/098-lum-185-backup-restore.md`](../decisions/098-lum-185-backup-restore.md) (**ADR 098**)
