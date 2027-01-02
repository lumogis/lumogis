# ADR-098: Backup and restore — automated Postgres/FalkorDB/Qdrant snapshot

**Status:** Finalised
**Created:** 2026-06-14
**Last updated:** 2026-06-14
**Decided by:** exploration (LUM-185); implemented and finalised by verification (LUM-185)

## Context

Lumogis is local-first; a single disk failure loses the knowledge graph,
document index, sessions, and entity memory — existential for a product built
on long-term personal knowledge. LUM-185 (v1.2) requires automated daily
snapshots of three heterogeneous stores (**Postgres**, **FalkorDB** optional,
**Qdrant**), a *tested* restore, integrity verification, `make backup` /
`make restore` / `make backup-verify`, and an admin backup-status surface.

Constraints shaping the option space: the household instance is **always on**
(downtime-during-backup is undesirable); backups must survive an orchestrator
crash (operational independence); artefacts must be portable across image
versions and individually verifiable; the solution must ship in the public
**AGPL Compose** stack **and** be reusable by a non-Docker install; and it must not overload the existing lossy logical `POST /backup`
route or the user-scoped per-user export (LUM-35 / ADR 016).

## Decision

Implement backup as **store-native dumps driven by a dedicated Compose sidecar
service**, with the dump/restore/verify logic factored into a shared
`scripts/backup/` toolkit that a non-Docker install could reuse.

Per run: `pg_dump -Fc` (Postgres, over the Docker network, no downtime);
Qdrant **snapshot REST API** + download; FalkorDB `BGSAVE` then copy `dump.rdb`
from a read-only `falkordb_data` mount when the FalkorDB overlay is active
(**DUMP/RESTORE** fallback when the volume mount is absent). Write
`manifest.json` + per-store artefacts under **`BACKUP_HOST_DIR`** (host bind) →
in-container **`/backups`** (sidecar) / **`/workspace/backups`** (orchestrator
readers); apply **7 daily / 4 weekly** retention; run an integrity check;
skip FalkorDB when `GRAPH_MODE=disabled`. Surface last-backup time/size/coverage
via **`GET /api/v1/admin/diagnostics/backup-status`** in the LUM-178 System
status panel. The legacy `POST /backup` is repositioned as a lightweight
logical export, not the canonical disaster-recovery path.

**Implementation notes (as-shipped):** `BACKUP_HOST_DIR` is the sole host
relocation knob; orchestrator status readers use a fixed `/workspace/backups`
mount. Restore requires quiescing orchestrator + lumogis-web; Qdrant empty-volume
restore uses Qdrant `POST …/snapshots/upload` multipart recovery (snapshot
embeds collection config). Integration
CI runs backup+verify smoke via `make compose-test-backup`; full wipe/restore
round-trip remains **MS-009** manual until a stable isolated CI path exists.
FalkorDB daily verify pins `redis-check-rdb-v13` to the same `FALKORDB_IMAGE`
tag as the graph service (vended into the backup sidecar at build time).

## Alternatives Considered

- **offen/docker-volume-backup sidecar** — filesystem-level volume tar with
  stop-during-backup; rejected for household downtime and version-locked,
  coarse volume restores.
- **restic/borg sidecar** — dedup/encryption/offsite; deferred as the future
  opt-in **offsite** path, not the v1 local baseline (still needs native dumps).
- **In-orchestrator `/backup` + APScheduler** — rejected: couples the backup to
  the process whose failure makes backups matter, and keeps a lossy re-embed
  restore.
- **Host cron + `docker exec`** / **Ofelia** / **whole-volume tar** — ruled out
  (host coupling, extra service, coarse/version-locked).

## Consequences

**Easier:** consistent, portable, individually-verifiable backups with no
downtime; a single shared toolkit serves Compose and any non-Docker install; a
tested restore unblocks LUM-187 (update/rollback); admin visibility reuses
LUM-178.

**Harder / new:** one new Compose service to maintain; FalkorDB capture method
validated on dev stack (BGSAVE primary); Qdrant snapshot is single-node only
(acceptable for self-host); restore is a documented, gated operator procedure
(by design).

**Future chunks must know:** the canonical DR artefact layout + `manifest.json`
schema; that `/backup` is no longer the DR path; that offsite/encryption is a
separate later opt-in (restic/S3); that the backup-status endpoint is read-only.

## Revisit conditions

- **Offsite / encryption demand** → revisit restic/S3 as a child of LUM-185 with
  the shared scripts as the pre-dump step.
- **Qdrant adds non-REST or multi-node backup** → reconsider full-storage vs
  per-collection snapshot strategy.
- **FalkorDB ships a first-class export** beyond RDB/`DUMP` → re-evaluate the
  graph capture method.
- **Notification dispatcher (ADR 077) ships** → move the ">24h" warning fully
  onto the inbox channel (**LUM-424**).

## Status history

- 2026-06-14: Draft created in exploration (LUM-185).
- 2026-06-14: Finalised by verification (LUM-185) — implementation confirmed decision.
- 2026-06-15: Hardening shipped — FalkorDB `BGSAVE` waits for `LASTSAVE` advance before copying `dump.rdb`; Qdrant backup fails when `/collections` is unreachable; restore enforces quiesce via orchestrator/lumogis-web `/healthz` probes; FalkorDB restore follows manifest inclusion (not current `GRAPH_MODE`). Operator runbook: `docs/guides/backup-restore.md`.
- 2026-12-07: public-boundary wording (LUM-1065)
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-25: Amended (LUM-1175) — the free-disk check estimates from the databases in the newest verified snapshot (at least 256 MiB, plus a quarter); before, it measured an empty folder of the backup image. Whoever holds the backup lock deletes what a killed backup left in `snapshots/.tmp`; before, such a leftover stopped the retention for good. A restore on an install without the FalkorDB data folder warns, skips the graph and restores the rest; the import that could never succeed there is gone. FalkorDB must run for a backup and be stopped for a restore; the in-app updater follows both.
- 2026-12-29: Amended (LUM-1226): the scheduled backup had never run since this record. The crontab line held a user field (`root`), which supercronic does not know, so it failed with `root: command not found`, and the clean-up after it made the job end as succeeded. The one job is now `backup.sh scheduled`, which ends with the backup's result. The round-trip test restores a snapshot that the scheduler made, and checks that a failing backup is a failed job. A backup lock that cannot be opened is a failure, no longer a skip.
