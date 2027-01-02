#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Restore DR snapshot — Postgres, Qdrant, optional FalkorDB, files (LUM-185, LUM-892).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
source "${SCRIPT_DIR}/lib/common.sh"
# shellcheck source=lib/files.sh
source "${SCRIPT_DIR}/lib/files.sh"

POSTGRES_HOST="${POSTGRES_HOST:-postgres}"
POSTGRES_USER="${POSTGRES_USER:-lumogis}"
POSTGRES_DB="${POSTGRES_DB:-lumogis}"
QDRANT_URL="${QDRANT_URL:-http://qdrant:6333}"

usage() {
  echo "Usage: restore.sh <snapshot-dir> [--reset-schema] [--yes]" >&2
  echo "--reset-schema: empty the whole public schema just before restoring (going back to an older release); runs only after every check passes" >&2
  echo "Non-interactive: RESTORE_CONFIRM=1 RESTORE_SNAPSHOT=<id> restore.sh snapshots/<id> --yes" >&2
  exit 2
}

snapshot_arg=""
confirmed=false
reset_schema=false
for arg in "$@"; do
  case "$arg" in
    --yes) confirmed=true ;;
    --reset-schema) reset_schema=true ;;
    -h | --help) usage ;;
    *)
      if [[ -z "$snapshot_arg" ]]; then
        snapshot_arg="$arg"
      else
        usage
      fi
      ;;
  esac
done

[[ -n "$snapshot_arg" ]] || usage

if [[ "$confirmed" != "true" ]]; then
  if [[ "${RESTORE_CONFIRM:-}" != "1" || -z "${RESTORE_SNAPSHOT:-}" ]]; then
    log_error "restore requires --yes or RESTORE_CONFIRM=1 + RESTORE_SNAPSHOT"
    usage
  fi
fi

# Resolve snapshot dir under backups root
snap_root="$(snapshots_dir)"
if [[ -d "${snap_root}/${snapshot_arg}" ]]; then
  snapshot_dir="${snap_root}/${snapshot_arg}"
elif [[ -d "$snapshot_arg" ]]; then
  snapshot_dir="$snapshot_arg"
else
  log_error "snapshot not found: $snapshot_arg"
  exit 1
fi

validate_snapshot_path "$snapshot_dir"

manifest="${snapshot_dir%/}/manifest.json"
[[ -f "$manifest" ]] || { log_error "manifest.json missing"; exit 1; }

snap_version="$(read_manifest_field "$manifest" '.lumogis_version')"
snap_schema="$(read_manifest_field "$manifest" '.schema_version')"
log_info "restoring $(basename "$snapshot_dir") (taken by Lumogis ${snap_version:-unknown}, manifest schema ${snap_schema:-unknown})"

# LUM-1021: hold the backup lock for the whole restore (fd 9 closes when the script
# exits). A nightly backup that starts meanwhile skips instead of snapshotting a
# half-restored database, and a prune cannot delete the snapshot between its checks
# and the restore.
# Not skipped by RESTORE_SKIP_QUIESCE.
lock_rc=0
acquire_backup_lock || lock_rc=$?
if (( lock_rc == 1 )); then
  log_error "a backup is running; wait for it to finish, then run the restore again — nothing was changed"
  exit 2
elif (( lock_rc != 0 )); then
  log_error "the backup lock cannot be taken (see above); nothing was changed"
  exit 2
fi

# LUM-1021: every restore checks the dump (checksum, then table of contents) before
# anything is changed, so a damaged snapshot never replaces a working database.
if problem="$(postgres_dump_problem "${snapshot_dir%/}/postgres.dump" "$manifest")"; then
  log_error "$problem — nothing was changed"
  exit 1
fi

if [[ "${RESTORE_SKIP_QUIESCE:-}" != "1" ]]; then
  if restore_quiesce_violation; then
    exit 2
  fi
  if restore_falkordb_violation "$manifest"; then
    exit 2
  fi
fi

# Does the snapshot hold a file tree? Schema 1 snapshots and snapshots whose file
# copy failed do not; their databases still restore.
has_files=false
files_damaged=false
if [[ -n "$(read_manifest_field "$manifest" '.stores.files.dir')" ]]; then
  has_files=true
  # Re-read every file against files.list before touching anything. A DR restore
  # with one bad file beats none, so a mismatch is reported and restore goes on.
  files_errors="$(files_verify "$snapshot_dir" --deep)"
  if [[ -n "$files_errors" ]]; then
    while IFS= read -r line; do
      log_error "$line"
    done <<<"$files_errors"
    log_error "file checksum mismatch in snapshot — restore continues; the files listed above are damaged in this snapshot"
    files_damaged=true
  fi
elif [[ "$(read_manifest_field "$manifest" '.stores.files.status')" == "failed" ]]; then
  log_warn "this snapshot holds no files (the file copy failed when it was taken)"
else
  log_warn "snapshot holds no files (schema 1): uploads, inbox and captures are not restored"
fi

export PGPASSWORD="${POSTGRES_PASSWORD:?POSTGRES_PASSWORD required}"
if [[ "$reset_schema" == "true" ]]; then
  # LUM-1021: the reset runs only here, after every check that can stop the restore.
  # The dump matched its manifest checksum, so what is left is failure the checks
  # cannot see (disk full, an interrupted run, a server error). If a pg_restore failure
  # *after* this point is ever seen, the next step is resetting and restoring in one
  # transaction (exploration LUM-1021 Option C: pg_restore -f <tmp.sql>, then psql -1 -f;
  # a piped psql --single-transaction COMMITs a stream that just ends, PostgreSQL BUG #17504).
  # The checks before this point cover the Postgres dump only: a snapshot missing a
  # Qdrant or FalkorDB file fails after the reset ("partial restore"), and the household's
  # way back is the snapshot Going back step 1 took. client_min_messages hides the
  # "drop cascades to ..." NOTICE list (one line per table).
  # One -c string is one implicit transaction: DROP and CREATE commit together or not at
  # all, and a lock_timeout error rolls both back.
  log_info "checks done; emptying the database before the restore (--reset-schema)"
  if ! psql -X -q -v ON_ERROR_STOP=1 -h "$POSTGRES_HOST" -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    -c "SET lock_timeout = '30s'; SET client_min_messages = warning; DROP SCHEMA public CASCADE; CREATE SCHEMA public;"; then
    unset PGPASSWORD
    log_error "could not empty the database; it is unchanged and nothing was restored (if it timed out, something still uses the database: check that Lumogis is stopped)"
    exit 1
  fi
  log_info "restoring the database now; this can take several minutes — do not interrupt it"
fi
if ! pg_restore --clean --if-exists -h "$POSTGRES_HOST" -U "$POSTGRES_USER" -d "$POSTGRES_DB" "${snapshot_dir}/postgres.dump"; then
  unset PGPASSWORD
  log_error "postgres restore failed"
  if [[ "$reset_schema" == "true" ]]; then
    log_error "the database was emptied first (--reset-schema): restore the snapshot you took before going back the same way"
  fi
  exit 1
fi
unset PGPASSWORD

postgres_ok=true
qdrant_ok=true
falkor_ok=true

# LUM-1021: only the collections this manifest lists are replaced. Going back to an
# older snapshot leaves any collection a newer release added (and, if the graph was
# turned on after the update, the newer FalkorDB graph) in place. The older release
# does not read them; a later update would find them stale. No release pair adds one today.
collections="$(jq -r '.stores.qdrant.collections[]? // empty' "$manifest")"
while IFS= read -r coll; do
  [[ -z "$coll" ]] && continue
  rel="$(jq -r --arg c "$coll" '.stores.qdrant.files[$c]' "$manifest")"
  snap_file="${snapshot_dir}/${rel}"

  curl -sf -X DELETE "${QDRANT_URL}/collections/${coll}" >/dev/null 2>&1 || true

  if ! curl -sf -X POST "${QDRANT_URL}/collections/${coll}/snapshots/upload?priority=snapshot" \
    -F "snapshot=@${snap_file}" >/dev/null; then
    log_error "qdrant restore failed for ${coll}"
    qdrant_ok=false
    break
  fi
done <<<"$collections"

if [[ "$qdrant_ok" != "true" ]]; then
  log_error "partial restore: postgres succeeded; qdrant failed — fix qdrant then re-run restore before starting orchestrator"
  exit 1
fi

falkor_skipped="$(jq -r '.stores.falkordb.skipped // false' "$manifest")"
if [[ "$falkor_skipped" != "true" ]]; then
  rel="$(jq -r '.stores.falkordb.file' "$manifest")"
  src="${snapshot_dir}/${rel}"
  dest_dir="$(falkordb_data_dir)"
  dump_dest="${dest_dir}/dump.rdb"
  if [[ -d "$dest_dir" || -d /falkordb-data ]]; then
    mkdir -p "$dest_dir"
    cp "$src" "$dump_dest"
    log_info "falkordb dump copied to ${dump_dest} — start falkordb to load it (it must have been stopped before the restore)"
  else
    log_warn "this snapshot holds a knowledge graph, but this install has no graph files; the graph is not restored, everything else is"
  fi
fi

if [[ "$has_files" == "true" ]]; then
  if ! files_restore "$snapshot_dir" "$(basename "$snapshot_dir")"; then
    log_error "partial restore: databases restored; file restore failed — re-run restore"
    exit 1
  fi
fi

if [[ "$files_damaged" == "true" ]]; then
  log_error "restore finished with damaged files (listed above)"
  exit 1
fi

log_info "restore complete from $(basename "$snapshot_dir")"
log_info "post-restore: start orchestrator + lumogis-web, check /healthz, run sample search/graph ping"
exit 0
