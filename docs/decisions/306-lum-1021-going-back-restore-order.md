# ADR-306: Going back resets the database only after the restore's checks pass
**Status:** Finalised
**Created:** 2026-12-03
**Last updated:** 2026-12-03
**Decided by:** claude-opus-5-5 (/explore --headless LUM-1021); refined in /review-plan arbitration R1
**Finalised by:** /verify-plan --headless 2026-12-03 (claude-opus-5-5)
**Linear:** [LUM-1021](https://linear.app/lumogis/issue/LUM-1021/going-back-empties-the-database-before-it-checks-the-snapshot-so-a)
**Plan:** `.cursor/plans/LUM-1021-going-back-restore-order.plan.md`
**Exploration:** `.cursor/explorations/LUM-1021-going_back_restore_order.md`
**Draft mirror:** `.cursor/adrs/LUM-1021-going_back_restore_order.md`
**Builds on:** [ADR 262](262-lum-980-install-from-published-images.md) (install from two release files), [ADR 278](278-lum-997-release-smoke.md) (release smoke, LUM-997), [ADR 098](098-lum-185-backup-restore.md) (backup/restore, LUM-185); keeps the LUM-999 FalkorDB refusal

## Context

Going back to an older release means restoring the backup taken before the update. That backup cannot be restored over the newer database, because tables the newer release added stop `pg_restore --clean`. So `docs/deployment/upgrading.md` § Going back emptied the `public` schema with a manual `psql` command. The command ran before `restore.sh` checked anything, so a wrong snapshot id, a missing `manifest.json` or a damaged `postgres.dump` left the household with an empty database and no copy of the newer data. The release smoke (`release_smoke.py` `back()`) copied the same order.

Going back also switched the version first, so the restore ran the **older** release's backup image and its `restore.sh`. Any fix inside `restore.sh` therefore helps only if the restore runs before the version switch.

## Decision

`scripts/backup/restore.sh` gains `--reset-schema`. With it, the script empties the `public` schema only after it has resolved the snapshot, found `manifest.json`, taken the backup lock (no backup or prune running), checked that `postgres.dump` is non-empty, matches the `stores.postgres.sha256` its manifest recorded and is readable by `pg_restore --list`, passed the quiesce and FalkorDB checks, and passed the file check, directly before `pg_restore`. The reset runs under `SET lock_timeout = '30s'` in the same implicit transaction (`DROP SCHEMA public CASCADE; CREATE SCHEMA public;`, one `psql -c` string). The dump check (`postgres_dump_problem` in `lib/common.sh`, shared with `verify.sh`) and the lock apply to every restore.

§ Going back becomes: back up now, find the pre-update snapshot (`grep -H '"lumogis_version"' …/manifest.json`), stop orchestrator, lumogis-web, falkordb and lumogis-graph, then run `restore.sh <id> --reset-schema --yes` **while `.env` still names the newer release**, and only then set the previous version, put back its compose file, `pull` and `up -d`. The manual `DROP SCHEMA` step leaves the doc. The release smoke follows the same order (`GOING_BACK_STEPS`), and a lockstep test enforces it.

## Alternatives Considered

- **A check in the doc chained to the manual reset (`verify.sh … && psql …`).** The safety depends on a household copying a compound command, and no hermetic test can show that the schema stays untouched.
- **Reset and restore in one transaction.** Strongest guarantee, but psql `--single-transaction` commits a stream that just ends (a truncated archive), so a safe form needs a sentinel or a temporary SQL file. Kept as a later hardening (in-code note at the reset in `restore.sh`).
- **`make backup-verify` before the reset.** Release installs have no Makefile; it also rewrites the manifest and starts FalkorDB.
- **Drop only tables missing from the dump, rename the schema, or restore into a second database and swap.** Each is fragile with `pg_trgm`, open connections or disk use.
- **A Postgres-only safety dump inside the flag.** A second backup format with no restore path; the full "Back up now" snapshot covers every store.
- **Choosing the backup image on the command line (`LUMOGIS_VERSION=<newer> docker compose run …`).** A household on `release` does not know the number of the release it runs; one more value to mistype.

## Consequences

- A wrong id, a missing manifest, an empty, unreadable or checksum-mismatched dump, a running orchestrator or Lumogis Web, a running FalkorDB, or a running backup all stop the restore with the database untouched. A client still holding table locks makes the reset time out and roll back. A stub-based shell test (`tests/unit/test_backup_restore_reset_schema.sh`, CI lint-and-test) and a live phase in `scripts/integration-backup-roundtrip.sh` (CI `backup-integration`) prove it.
- Every restore now refuses (exit 2) while a backup or prune holds the backup lock, and every restore and nightly `verify.sh` compares the dump with its manifest checksum.
- Going back needs the backup image of the release you are leaving to have `--reset-schema`. That holds from the first release that ships it, for a return to any older release. An older image given the flag answers `Usage: restore.sh <snapshot-dir> [--yes]` and exits 2 without touching anything; the doc names that answer.
- The newer `restore.sh` restores older snapshots. That is already the disaster-recovery contract, and the release smoke's required `UPGRADE-BACK` check proves it on every release.
- The checks before the reset cover the Postgres dump only. A `pg_restore` failure after the reset (disk full, an interrupted run) still leaves a partial database, and a snapshot missing a Qdrant or FalkorDB file fails after the reset as a "partial restore". The fresh snapshot from step 1 is the way back.
- `--reset-schema` assumes the database belongs to Lumogis alone: `DROP SCHEMA public CASCADE` removes every object in `public`.
- Qdrant collections or a FalkorDB graph that a newer release added are not removed by Going back (in-code note at the Qdrant loop).
- Checkout `make rollback` still sends the operator to `make restore` after the images went back (older `restore.sh` over the newer schema); recorded as an in-code note in `scripts/update/rollback.sh`.
- Households no longer type SQL during Going back.

## Implementation notes (verify-plan 2026-12-03)

- The backup lock is taken right after the manifest check, before the dump check and quiesce (the plan put it after quiesce). The lock now also covers the dump check, so a prune cannot remove the snapshot between its checks and the restore.
- The reset string also sets `client_min_messages = warning`, which hides the per-table "drop cascades to …" NOTICE list.
- The pre-flag fallback in the doc runs `verify.sh … && echo snapshot ok`: `verify.sh` can print an info line on a schema-1 snapshot, so "prints nothing" was not a usable success test.
- The unit test's U18 (the real pre-flag `restore.sh` from `ff9092b6`) fails in private CI when that commit is missing and skips in the public repository, whose commits have other hashes.

## Revisit conditions

- A release smoke or a household report shows a `pg_restore` failure **after** the reset → implement the one-transaction form (the in-code note in `restore.sh`).
- Migrations gain down-steps, or Core gains a supported downgrade path → the reset may no longer be needed.
- The Postgres major version changes between releases → Going back also needs the older Postgres data directory, which this procedure does not cover.

## Status history
- 2026-12-03: Draft created by /explore --headless (claude-opus-5-5)
- 2026-12-03: Revised during /review-plan --arbitrate R1 — checksum, backup lock, `lock_timeout`, `lumogis-graph` on the stop line (critique R1, claude-sonnet-5-5)
- 2026-12-03: Finalised by /verify-plan — implementation confirmed decision (lock placement and NOTICE suppression recorded under Implementation notes)
