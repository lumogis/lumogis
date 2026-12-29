#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Instance-scoped DR backup — Postgres, files, Qdrant, optional FalkorDB (LUM-185, LUM-892).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
source "${SCRIPT_DIR}/lib/common.sh"
# shellcheck source=lib/files.sh
source "${SCRIPT_DIR}/lib/files.sh"
# shellcheck source=lib/marks.sh
source "${SCRIPT_DIR}/lib/marks.sh"

POSTGRES_HOST="${POSTGRES_HOST:-postgres}"
POSTGRES_USER="${POSTGRES_USER:-lumogis}"
POSTGRES_DB="${POSTGRES_DB:-lumogis}"
QDRANT_URL="${QDRANT_URL:-http://qdrant:6333}"

cmd="${1:-run}"

# Refuse before writing or deleting anything while Core would refuse a data folder
# the backup can see (LUM-1058). A refused run leaves no lock, no temp folder, no
# snapshot and no prune. Any unexpected failure of the check refuses too.
require_data_folders_in_place() {
  local rc=0
  marks_check_data_folders || rc=$?
  if (( rc == 0 )); then
    return 0
  fi
  exit 1
}

# BACKUP_ENABLED in the words the app reads as off (backups_enabled in
# orchestrator/services/backup_status.py); entrypoint.sh has the same list.
backups_switched_off() {
  local value="${BACKUP_ENABLED:-true}"
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  case "${value,,}" in
    0 | false | no | off) return 0 ;;
    *) return 1 ;;
  esac
}

# A backup that refuses or fails writes no record: the admin backup card sees only
# the last good snapshot and warns backup_stale once it is older than
# BACKUP_STALE_HOURS. A "last backup failed because..." record would be a new status
# mechanism, not built (LUM-1058); whoever changes how a run reports its result is
# the one to add it here.
run_backup() {
  if backups_switched_off; then
    log_info "BACKUP_ENABLED=false — skipping run"
    exit 0
  fi

  require_data_folders_in_place

  local lock_rc=0
  acquire_backup_lock || lock_rc=$?
  case "$lock_rc" in
    0) ;;
    1) exit 0 ;; # another backup is running
    *) exit 1 ;;
  esac
  # Before the disk check, so the leftover's space counts as free.
  clear_snapshot_tmp

  # Manifests finalised before LUM-892 are 0600 (mktemp); the non-root orchestrator
  # reads them for the status card.
  find "$(snapshots_dir)" -maxdepth 2 -name manifest.json -exec chmod 644 {} + 2>/dev/null || true

  local started
  started="$(date +%s)"
  local snap_id
  snap_id="$(snapshot_id_now)"
  local tmp_dir final_dir
  tmp_dir="$(snapshot_tmp_dir)/${snap_id}"
  final_dir="$(snapshots_dir)/${snap_id}"
  mkdir -p "$tmp_dir"

  cleanup_tmp() {
    rm -rf "$tmp_dir"
  }
  trap cleanup_tmp ERR

  local prev_files required
  prev_files="$(files_previous_snapshot)"
  required=$(( $(estimate_data_usage_bytes) + $(files_estimate_bytes "$prev_files") ))
  if ! preflight_disk_headroom "$required"; then
    cleanup_tmp
    release_backup_lock
    exit 1
  fi

  export PGPASSWORD="${POSTGRES_PASSWORD:?POSTGRES_PASSWORD required}"
  if ! pg_dump -Fc -h "$POSTGRES_HOST" -U "$POSTGRES_USER" "$POSTGRES_DB" >"${tmp_dir}/postgres.dump"; then
    log_error "pg_dump failed"
    cleanup_tmp
    release_backup_lock
    exit 1
  fi
  unset PGPASSWORD

  # File tree (uploads, inbox, captures). Runs after pg_dump while the stack is
  # live: a document deleted in between has a row and no file in the snapshot,
  # and the restored stack reports it as missing (backup status files_missing).
  # A file uploaded in that window has no row and is harmless.
  local files_store_json files_rc=0 files_partial=false
  files_store_json="$(files_snapshot "$tmp_dir")" || files_rc=$?
  case "$files_rc" in
    0) ;;
    3) files_partial=true ;;
    *)
      log_error "file tree copy failed"
      cleanup_tmp
      release_backup_lock
      exit 1
      ;;
  esac

  local qdrant_json='{"collections":[],"collections_meta":{},"files":{}}'
  local collections collections_resp
  if ! collections_resp="$(curl -sf "${QDRANT_URL}/collections")"; then
    log_error "qdrant /collections request failed — refusing backup with empty vectors"
    cleanup_tmp
    release_backup_lock
    exit 1
  fi
  collections="$(echo "$collections_resp" | jq -r '.result.collections[].name' 2>/dev/null || true)"
  if [[ -n "$collections" ]]; then
    mkdir -p "${tmp_dir}/qdrant"
    local coll meta_json files_json
    meta_json='{}'
    files_json='{}'
    while IFS= read -r coll; do
      [[ -z "$coll" ]] && continue
      local cfg size distance
      cfg="$(curl -sf "${QDRANT_URL}/collections/${coll}")"
      size="$(echo "$cfg" | jq -r '.result.config.params.vectors.size // .result.config.params.vectors.default.size // empty')"
      distance="$(echo "$cfg" | jq -r '.result.config.params.vectors.distance // .result.config.params.vectors.default.distance // "Cosine"')"
      meta_json="$(echo "$meta_json" | jq --arg c "$coll" --argjson sz "${size:-384}" --arg dist "${distance:-Cosine}" \
        '. + {($c): {vector_size: ($sz|tonumber), distance: $dist}}')"

      curl -sf -X POST "${QDRANT_URL}/collections/${coll}/snapshots" >/dev/null
      local snap_name
      snap_name="$(curl -sf "${QDRANT_URL}/collections/${coll}/snapshots" | jq -r '.result[-1].name // empty')"
      if [[ -z "$snap_name" ]]; then
        log_error "no qdrant snapshot for ${coll}"
        cleanup_tmp
        release_backup_lock
        exit 1
      fi
      local out_file="qdrant/${coll}.snapshot"
      curl -sf "${QDRANT_URL}/collections/${coll}/snapshots/${snap_name}" -o "${tmp_dir}/${out_file}"
      files_json="$(echo "$files_json" | jq --arg c "$coll" --arg f "$out_file" '. + {($c): $f}')"
      curl -sf -X DELETE "${QDRANT_URL}/collections/${coll}/snapshots/${snap_name}" >/dev/null 2>&1 || true
    done <<<"$collections"
    qdrant_json="$(jq -n \
      --argjson cols "$(echo "$collections" | jq -R . | jq -s .)" \
      --argjson meta "$meta_json" \
      --argjson files "$files_json" \
      '{collections: $cols, collections_meta: $meta, files: $files}')"
  fi

  local include_falkor method falkor_skipped falkor_file falkor_engine
  include_falkor="$(resolve_backup_include_falkordb)"
  method="bgsave"
  falkor_skipped="false"
  falkor_file="falkordb/dump.rdb"
  falkor_engine=""
  if [[ "$include_falkor" == "true" ]]; then
    mkdir -p "${tmp_dir}/falkordb"
    if redis-cli -h "${FALKORDB_HOST:-falkordb}" -p "${FALKORDB_PORT:-6379}" \
      --rdb "${tmp_dir}/${falkor_file}" >/dev/null 2>&1 \
      && [[ -s "${tmp_dir}/${falkor_file}" ]]; then
      method="redis_rdb"
      falkor_engine="$(redis-cli -h "${FALKORDB_HOST:-falkordb}" -p "${FALKORDB_PORT:-6379}" INFO server 2>/dev/null | awk -F: '/redis_version/ {gsub(/\r/,"",$2); print $2; exit}')"
    elif [[ -d "$(falkordb_data_dir)" || -d /falkordb-data ]]; then
      if falkordb_wait_for_bgsave_dump "${tmp_dir}/${falkor_file}"; then
        method="bgsave"
        falkor_engine="$(falkordb_redis_cli INFO server 2>/dev/null | awk -F: '/redis_version/ {gsub(/\r/,"",$2); print $2; exit}')"
      elif ! "${SCRIPT_DIR}/falkordb-dump-restore.sh" export "${tmp_dir}/${falkor_file}"; then
        log_error "falkordb backup failed after BGSAVE"
        cleanup_tmp
        release_backup_lock
        exit 1
      else
        method="dump_restore"
      fi
    elif ! "${SCRIPT_DIR}/falkordb-dump-restore.sh" export "${tmp_dir}/${falkor_file}"; then
      log_error "falkordb backup failed (no ro mount and redis export failed)"
      cleanup_tmp
      release_backup_lock
      exit 1
    else
      method="dump_restore"
    fi
  else
    falkor_skipped="true"
  fi

  local pg_sha pg_bytes pg_engine qdrant_engine
  pg_sha="$(sha256_file "${tmp_dir}/postgres.dump")"
  pg_bytes="$(file_bytes "${tmp_dir}/postgres.dump")"
  pg_engine="$(pg_dump --version | awk '{print $3}')"
  qdrant_engine="$(curl -sf "${QDRANT_URL}/" | jq -r '.version // empty' 2>/dev/null || echo "")"

  local falkor_manifest
  if [[ "$falkor_skipped" == "true" ]]; then
    falkor_manifest='{"file":"falkordb/dump.rdb","method":"bgsave","skipped":true,"engine_version":null}'
  else
    falkor_manifest="$(jq -n \
      --arg file "$falkor_file" \
      --arg method "$method" \
      --arg eng "${falkor_engine:-}" \
      --arg sha "$(sha256_file "${tmp_dir}/${falkor_file}")" \
      --argjson bytes "$(file_bytes "${tmp_dir}/${falkor_file}")" \
      '{file:$file, method:$method, skipped:false, engine_version:($eng|if .=="" then null else . end), sha256:$sha, bytes:$bytes}')"
  fi

  local manifest
  manifest="$(jq -n \
    --arg created "$(iso_now_utc)" \
    --arg version "$(env_default LUMOGIS_IMAGE_VERSION dev)" \
    --arg compose "$(env_default COMPOSE_PROJECT_NAME lumogis)" \
    --arg graph "$(env_default GRAPH_MODE disabled)" \
    --arg pg_sha "$pg_sha" \
    --argjson pg_bytes "$pg_bytes" \
    --arg pg_eng "$pg_engine" \
    --arg q_eng "$qdrant_engine" \
    --argjson qdrant "$qdrant_json" \
    --argjson falkor "$falkor_manifest" \
    --argjson files "$files_store_json" \
    --argjson schema "$BACKUP_MANIFEST_SCHEMA" \
    '{
      schema_version: $schema,
      created_at: $created,
      verified_at: null,
      lumogis_version: $version,
      stores: {
        postgres: {file: "postgres.dump", sha256: $pg_sha, bytes: $pg_bytes, engine_version: $pg_eng},
        qdrant: ($qdrant + {engine_version: ($q_eng|if .=="" then null else . end)}),
        falkordb: $falkor,
        files: $files
      },
      compose_project: $compose,
      graph_mode: $graph,
      verify_status: "unknown",
      verify_errors: []
    }')"

  write_manifest_json "${tmp_dir}/manifest.json" "$manifest"

  if ! BACKUP_DIR="$(backup_root_dir)" "${SCRIPT_DIR}/verify.sh" "$tmp_dir"; then
    log_error "verify failed on staged snapshot"
    cleanup_tmp
    release_backup_lock
    exit 1
  fi

  mkdir -p "$(snapshots_dir)"
  mv "$tmp_dir" "$final_dir"
  trap - ERR

  BACKUP_DIR="$(backup_root_dir)" "${SCRIPT_DIR}/verify.sh" "$final_dir" --rewrite-manifest

  local elapsed=$(( $(date +%s) - started ))
  log_info "backup complete: ${snap_id} (${elapsed}s)"
  if (( elapsed > 900 )); then
    log_warn "backup took ${elapsed}s (>15 min)"
  fi

  release_backup_lock

  # A database-only snapshot still counts as a successful one for retention
  # (prune_snapshots keeps by count), but the newest snapshot that holds files is
  # kept however long the file copy keeps failing (LUM-1226). The admin backup
  # card warns on every such run (backup_files_not_in_snapshot, LUM-892).
  if [[ "$files_partial" == "true" ]]; then
    log_error "backup saved databases only; the file copy failed (see above)"
    exit 1
  fi
}

# What the scheduler runs: a backup, then the clean-up, and a result that says
# whether the backup worked. The clean-up also runs after a failed backup: a failed
# file copy leaves a databases-only snapshot, and those would otherwise pile up.
# Both run as children, because run_backup calls exit.
run_scheduled() {
  local run_rc=0 prune_rc=0
  "${BASH_SOURCE[0]}" run || run_rc=$?
  "${BASH_SOURCE[0]}" prune || prune_rc=$?
  if (( run_rc != 0 )); then
    log_error "nightly backup FAILED (exit ${run_rc}), see the lines above"
    exit "$run_rc"
  fi
  if (( prune_rc != 0 )); then
    log_error "clean-up after the nightly backup failed (exit ${prune_rc})"
  fi
  exit "$prune_rc"
}

case "$cmd" in
  run) run_backup ;;
  scheduled) run_scheduled ;;
  prune)
    require_data_folders_in_place
    prune_snapshots
    ;;
  *)
    echo "Usage: backup.sh run|prune|scheduled" >&2
    exit 2
    ;;
esac
