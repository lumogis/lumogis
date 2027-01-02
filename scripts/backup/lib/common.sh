#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Shared helpers for Lumogis DR backup scripts (LUM-185).
set -euo pipefail

BACKUP_LOG_PREFIX="${BACKUP_LOG_PREFIX:-[backup]}"

# Manifest schema written by backup.sh. 2 = schema 1 + stores.files (LUM-892).
# shellcheck disable=SC2034  # read by backup.sh
BACKUP_MANIFEST_SCHEMA=2

log_info() {
  echo "${BACKUP_LOG_PREFIX} $*" >&2
}

log_warn() {
  echo "${BACKUP_LOG_PREFIX} WARN: $*" >&2
}

log_error() {
  echo "${BACKUP_LOG_PREFIX} ERROR: $*" >&2
}

backup_root_dir() {
  echo "${BACKUP_DIR:-/backups}"
}

snapshots_dir() {
  echo "$(backup_root_dir)/snapshots"
}

snapshot_tmp_dir() {
  echo "$(snapshots_dir)/.tmp"
}

lock_file_path() {
  echo "$(backup_root_dir)/.backup.lock"
}

env_default() {
  local name="$1"
  local default="$2"
  if [[ -n "${!name:-}" ]]; then
    printf '%s' "${!name}"
  else
    printf '%s' "$default"
  fi
}

resolve_backup_include_falkordb() {
  local explicit="${BACKUP_INCLUDE_FALKORDB:-}"
  if [[ -n "$explicit" ]]; then
    case "${explicit,,}" in
      1 | true | yes | on) echo "true" ;;
      *) echo "false" ;;
    esac
    return
  fi
  local graph_mode
  graph_mode="$(env_default GRAPH_MODE disabled)"
  local falkor_url
  falkor_url="$(env_default FALKORDB_URL "")"
  if [[ "${graph_mode,,}" != "disabled" && -n "$falkor_url" ]]; then
    echo "true"
  else
    echo "false"
  fi
}

# Returns 0 with the lock held on fd 9, 1 when another process holds it, and 2
# (with an error line) when the lock file cannot be opened or locked at all.
# Callers must tell 1 from 2: only 1 means that a backup is already running.
# Every step is checked by hand because callers use `||`, which turns set -e off.
acquire_backup_lock() {
  local lock rc=0
  lock="$(lock_file_path)"
  if ! mkdir -p "$(backup_root_dir)" || ! exec 9>"$lock"; then
    log_error "cannot open the backup lock file $lock"
    return 2
  fi
  flock -n 9 || rc=$?
  case "$rc" in
    0) return 0 ;;
    1)
      log_warn "backup lock held at $lock — skipping"
      return 1
      ;;
    *)
      log_error "cannot lock the backup lock file $lock (flock exit $rc)"
      return 2
      ;;
  esac
}

release_backup_lock() {
  flock -u 9 2>/dev/null || true
}

# Call only while holding the backup lock: a killed backup holds no flock, so
# whatever is under .tmp then is its leftover. Never fails the run.
clear_snapshot_tmp() {
  local tmp_root
  tmp_root="$(snapshot_tmp_dir)"
  [[ -n "$(find "$tmp_root" -mindepth 1 -print -quit 2>/dev/null || true)" ]] || return 0
  if find "$tmp_root" -mindepth 1 -delete; then
    log_info "removed the leftover of an interrupted backup under $tmp_root"
  else
    log_warn "could not remove everything under $tmp_root"
  fi
}

sha256_file() {
  sha256sum "$1" | awk '{print $1}'
}

file_bytes() {
  stat -c '%s' "$1"
}

iso_now_utc() {
  date -u +"%Y-%m-%dT%H:%M:%SZ"
}

snapshot_id_now() {
  date -u +"%Y%m%d-%H%M%S"
}

read_manifest_field() {
  local manifest="$1"
  local field="$2"
  jq -r "$field // empty" "$manifest" 2>/dev/null || true
}

# The one check that a snapshot's postgres.dump can be restored (LUM-1021): used by
# verify.sh and, before anything is changed, by restore.sh. Prints one problem line
# on stdout and returns 0 when there is a problem; prints nothing on stdout and
# returns 1 when the dump is fine. The checksum is the one backup.sh recorded in the
# manifest; it catches damage pg_restore --list cannot see (truncation, bit rot).
# Args: <dump> <manifest> (the manifest may be missing: then no checksum is compared)
# Note the inverted status (0 = problem): call it only as `if problem="$(...)"`.
postgres_dump_problem() {
  local dump="$1"
  local manifest="$2"
  if [[ ! -s "$dump" ]]; then
    echo "postgres.dump missing or empty"
    return 0
  fi
  local want=""
  if [[ -f "$manifest" ]]; then
    want="$(read_manifest_field "$manifest" '.stores.postgres.sha256')"
  fi
  if [[ -n "$want" ]]; then
    if [[ "$want" != "$(sha256_file "$dump")" ]]; then
      echo "postgres.dump does not match the checksum in manifest.json"
      return 0
    fi
  elif [[ -f "$manifest" ]]; then
    log_warn "manifest.json records no checksum for postgres.dump; checking its table of contents only"
  fi
  if ! pg_restore --list "$dump" >/dev/null 2>&1; then
    echo "pg_restore --list failed on postgres.dump"
    return 0
  fi
  return 1
}

# Readers (verify, restore, status) accept every schema we have ever written.
manifest_schema_supported() {
  case "${1:-}" in
    1 | 2) return 0 ;;
    *) return 1 ;;
  esac
}

write_manifest_json() {
  local path="$1"
  local json="$2"
  printf '%s\n' "$json" >"$path"
}

preflight_disk_headroom() {
  local required_raw="${1:-0}"
  local required
  required="$(printf '%.0f' "$required_raw" 2>/dev/null || echo 0)"
  local backup_root
  backup_root="$(backup_root_dir)"
  mkdir -p "$backup_root"
  local avail
  avail="$(df -Pk "$backup_root" | awk 'NR==2 {printf "%.0f", $4 * 1024}')"
  if [[ -z "$avail" ]] || (( avail < required )); then
    log_error "insufficient disk: need ${required} bytes free at ${backup_root}, have ${avail:-0}"
    return 1
  fi
  return 0
}

# Free space a backup needs for the databases: their size in the newest good
# snapshot, at least 256 MiB, plus a quarter. Not the live database size: the
# dump is compressed, so that would refuse backups that fit.
estimate_data_usage_bytes() {
  local floor=$((256 * 1024 * 1024)) total=0 snap_root id part bytes
  snap_root="$(snapshots_dir)"
  if [[ -d "$snap_root" ]]; then
    while IFS= read -r id; do
      [[ "$(read_manifest_field "${snap_root}/${id}/manifest.json" '.verify_status')" == "ok" ]] || continue
      for part in postgres.dump qdrant falkordb; do
        [[ -e "${snap_root}/${id}/${part}" ]] || continue
        bytes="$(du -sb "${snap_root}/${id}/${part}" | awk '{printf "%.0f", $1}')"
        total=$((total + bytes))
      done
      break
    done < <(find "$snap_root" -mindepth 1 -maxdepth 1 -type d ! -name '.tmp' -printf '%f\n' | LC_ALL=C sort -r)
  fi
  if ((total < floor)); then total=$floor; fi
  echo $((total + total / 4))
}

validate_snapshot_path() {
  local candidate="$1"
  local root
  root="$(realpath "$(snapshots_dir)")"
  local resolved
  resolved="$(realpath "$candidate")"
  case "$resolved" in
    "$root"/*) return 0 ;;
    *)
      log_error "snapshot path outside backups root: $resolved"
      return 1
      ;;
  esac
}

# Given successful snapshot ids (YYYYMMDD-HHMMSS), print ids to retain (newest-first order).
# Args: keep_daily keep_weekly id [id ...]
compute_protected_snapshot_ids() {
  local keep_daily="${1:-7}"
  local keep_weekly="${2:-4}"
  shift 2 || true
  local -a successful_sorted=()
  if (( $# > 0 )); then
    IFS=$'\n' successful_sorted=($(printf '%s\n' "$@" | LC_ALL=C sort -r))
    unset IFS
  fi

  declare -A protected=()
  local i=0
  for id in "${successful_sorted[@]}"; do
    [[ -z "$id" ]] && continue
    if (( i < keep_daily )); then
      protected["$id"]=1
      i=$((i + 1))
    fi
  done

  if (( ${#successful_sorted[@]} > 0 )); then
    local oldest_daily="${successful_sorted[$((keep_daily - 1))]:-${successful_sorted[-1]}}"
    local cutoff_week
    cutoff_week="$(date -u -d "${oldest_daily:0:8} 00:00:00" +%G-W%V 2>/dev/null || echo "")"
    declare -A week_pick=()
    for id in "${successful_sorted[@]}"; do
      [[ -z "$id" ]] && continue
      [[ -n "${protected[$id]:-}" ]] && continue
      local wk
      wk="$(date -u -d "${id:0:8} 00:00:00" +%G-W%V 2>/dev/null || echo "")"
      [[ -z "$wk" || "$wk" == "$cutoff_week" ]] && continue
      if [[ -z "${week_pick[$wk]:-}" ]]; then
        week_pick["$wk"]="$id"
      fi
    done
    local wcount=0
    for wk in $(printf '%s\n' "${!week_pick[@]}" | LC_ALL=C sort -r); do
      if (( wcount >= keep_weekly )); then
        break
      fi
      protected["${week_pick[$wk]}"]=1
      wcount=$((wcount + 1))
    done
  fi

  for id in "${successful_sorted[@]}"; do
    [[ -z "$id" ]] && continue
    if [[ -n "${protected[$id]:-}" ]]; then
      printf '%s\n' "$id"
    fi
  done
}

# Prints the number, or fails. Blanks around it and a plus sign are fine; 10# reads
# 08 as eight, not as a bad octal number.
whole_number() {
  [[ "$1" =~ ^[[:space:]]*\+?([0-9]+)[[:space:]]*$ ]] || return 1
  printf '%s' "$((10#${BASH_REMATCH[1]}))"
}

# Retention is count-based. After a loss the marker check (lib/marks.sh) cannot see
# (the database and the data folder lost together, one wiped disk), good snapshots
# rotate out over the following runs. A size-drop guard was considered and not built:
# it needs a threshold, and a household that deletes much of its library on purpose
# would then keep snapshots for ever (LUM-1058).
# One exception to the count: the newest good snapshot that holds the files is
# always kept, so databases-only nights cannot push it out (LUM-1226).
prune_snapshots() {
  local keep_daily keep_weekly max_failed
  # A number bash cannot count with would protect nothing and delete nearly every
  # snapshot, so stop here.
  if ! keep_daily="$(whole_number "$(env_default BACKUP_KEEP_DAILY 7)")" \
    || ! keep_weekly="$(whole_number "$(env_default BACKUP_KEEP_WEEKLY 4)")"; then
    log_error "BACKUP_KEEP_DAILY and BACKUP_KEEP_WEEKLY must be whole numbers; no snapshot was removed"
    return 1
  fi
  # Only for the warning below.
  max_failed="$(whole_number "$(env_default BACKUP_MAX_FAILED_SNAPSHOTS 3)")" || max_failed=3

  local snap_root
  snap_root="$(snapshots_dir)"

  local lock_rc=0
  acquire_backup_lock || lock_rc=$?
  if (( lock_rc == 1 )); then
    log_warn "prune skipped: backup lock held"
    return 0
  elif (( lock_rc != 0 )); then
    return 1
  fi
  clear_snapshot_tmp

  local -a successful=()
  local -a failed=()
  local -a orphan=()
  # Snapshots whose file copy succeeded. Taken in the same read as verify_status: a
  # manifest that cannot be read counts as failed and is never removed.
  local -A with_files=()

  shopt -s nullglob
  for dir in "$snap_root"/*/; do
    [[ -d "$dir" ]] || continue
    local base
    base="$(basename "$dir")"
    [[ "$base" == ".tmp" ]] && continue
    local manifest="${dir%/}/manifest.json"
    if [[ ! -f "$manifest" ]]; then
      orphan+=("$base")
      continue
    fi
    local status files_status
    read -r status files_status < <(read_manifest_field "$manifest" '"\(.verify_status) \(.stores.files.status?)"') || true
    if [[ "$status" == "ok" ]]; then
      [[ "$files_status" == "ok" ]] && with_files["$base"]=1
      successful+=("$base")
    else
      failed+=("$base")
    fi
  done
  shopt -u nullglob

  local failed_count=$(( ${#failed[@]} + ${#orphan[@]} ))
  if (( failed_count > max_failed )); then
    log_warn "${failed_count} failed/orphan snapshot dirs exceed BACKUP_MAX_FAILED_SNAPSHOTS=${max_failed}"
  fi

  declare -A protected=()
  local id
  while IFS= read -r id; do
    [[ -z "$id" ]] && continue
    protected["$id"]=1
  done < <(compute_protected_snapshot_ids "$keep_daily" "$keep_weekly" "${successful[@]}")

  IFS=$'\n' successful_sorted=($(printf '%s\n' "${successful[@]}" | LC_ALL=C sort -r))
  unset IFS

  for id in "${successful_sorted[@]}"; do
    [[ -z "$id" ]] && continue
    if [[ -n "${with_files[$id]:-}" ]]; then
      protected["$id"]=1
      break
    fi
  done

  for id in "${successful_sorted[@]}"; do
    [[ -z "$id" ]] && continue
    if [[ -z "${protected[$id]:-}" ]]; then
      log_info "prune removing snapshot $id"
      rm -rf "${snap_root}/${id}"
    fi
  done

  release_backup_lock
}

falkordb_data_dir() {
  echo "${FALKORDB_DATA_DIR:-/var/lib/falkordb/data}"
}

falkordb_dump_rdb_path() {
  local dir dump
  dir="$(falkordb_data_dir)"
  dump="${dir}/dump.rdb"
  if [[ -s "$dump" ]]; then
    echo "$dump"
    return 0
  fi
  if [[ -s /falkordb-data/dump.rdb ]]; then
    echo /falkordb-data/dump.rdb
    return 0
  fi
  dump="$(find "$dir" /falkordb-data -maxdepth 2 -name dump.rdb -size +0c 2>/dev/null | head -1 || true)"
  if [[ -n "$dump" ]]; then
    echo "$dump"
    return 0
  fi
  return 1
}

falkordb_redis_cli() {
  redis-cli -h "${FALKORDB_HOST:-falkordb}" -p "${FALKORDB_PORT:-6379}" "$@"
}

# Wait for BGSAVE to finish and copy dump.rdb only after LASTSAVE advances.
# Refuses to copy a pre-existing dump.rdb from before BGSAVE (stale graph backup).
falkordb_wait_for_bgsave_dump() {
  local dest="$1"
  local last_before last_now tries=0 dump_src

  last_before="$(falkordb_redis_cli LASTSAVE 2>/dev/null || true)"
  if [[ -z "$last_before" ]]; then
    log_error "falkordb LASTSAVE unavailable — cannot confirm fresh BGSAVE dump"
    return 1
  fi

  falkordb_redis_cli BGSAVE >/dev/null 2>&1 || true

  local max_tries=45
  if [[ -n "${FALKORDB_BGSAVE_WAIT_SECONDS:-}" ]]; then
    max_tries="$FALKORDB_BGSAVE_WAIT_SECONDS"
  fi

  while (( tries < max_tries )); do
    last_now="$(falkordb_redis_cli LASTSAVE 2>/dev/null || true)"
    if [[ -n "$last_now" && "$last_now" != "$last_before" ]]; then
      dump_src="$(falkordb_dump_rdb_path || true)"
      if [[ -n "$dump_src" ]]; then
        cp "$dump_src" "$dest"
        return 0
      fi
    fi
    sleep 1
    tries=$((tries + 1))
  done

  log_error "timed out waiting for fresh falkordb dump.rdb after BGSAVE"
  return 1
}

# Returns 0 when orchestrator or lumogis-web health endpoints respond (writers likely up).
restore_quiesce_violation() {
  local orch_url web_url
  orch_url="${ORCHESTRATOR_URL:-http://orchestrator:8000}"
  web_url="${LUMOGIS_WEB_URL:-http://lumogis-web}"

  if curl -sf --max-time 2 "${orch_url}/healthz" >/dev/null 2>&1; then
    log_error "stop orchestrator before restore (healthz responding at ${orch_url})"
    return 0
  fi
  if curl -sf --max-time 2 "${web_url}/healthz" >/dev/null 2>&1; then
    log_error "stop lumogis-web before restore (healthz responding at ${web_url})"
    return 0
  fi
  return 1
}

# True (and logs why) when the snapshot carries a FalkorDB dump that restore.sh
# would copy into the data directory while FalkorDB is still running. A running
# engine saves its in-memory graph over the restored dump.rdb when it is stopped
# or restarted, so the restored graph would be lost without an error (LUM-999).
# With no data directory mounted the graph is not restored, so nothing is refused.
restore_falkordb_violation() {
  local manifest="$1"
  [[ "$(jq -r '.stores.falkordb.skipped // false' "$manifest")" == "true" ]] && return 1
  [[ "$(jq -r '.stores.falkordb.file // ""' "$manifest")" == "" ]] && return 1
  [[ -d "$(falkordb_data_dir)" || -d /falkordb-data ]] || return 1
  if redis-cli -h "${FALKORDB_HOST:-falkordb}" -p "${FALKORDB_PORT:-6379}" PING 2>/dev/null | grep -q PONG; then
    log_error "stop falkordb before restore: it is running and would save its current graph over the restored one when it stops (docker compose stop falkordb)"
    return 0
  fi
  return 1
}

falkordb_redis_check_rdb_bin() {
  echo "${FALKORDB_REDIS_CHECK_RDB_BIN:-/usr/local/bin/redis-check-rdb-v13}"
}

falkordb_redis_check_rdb_loader() {
  echo "${FALKORDB_REDIS_CHECK_RDB_LOADER:-/opt/falkordb-redis-check/ld.so}"
}

falkordb_redis_check_rdb_libdir() {
  echo "${FALKORDB_REDIS_CHECK_RDB_LIBDIR:-/opt/falkordb-redis-check/lib}"
}

falkordb_redis_check_rdb_ready() {
  local bin loader libdir
  bin="$(falkordb_redis_check_rdb_bin)"
  loader="$(falkordb_redis_check_rdb_loader)"
  libdir="$(falkordb_redis_check_rdb_libdir)"
  [[ -x "$bin" && -x "$loader" && -d "$libdir" ]]
}

falkordb_redis_check_rdb() {
  local file="$1"
  local bin loader libdir
  bin="$(falkordb_redis_check_rdb_bin)"
  loader="$(falkordb_redis_check_rdb_loader)"
  libdir="$(falkordb_redis_check_rdb_libdir)"
  if falkordb_redis_check_rdb_ready; then
    "$loader" --library-path "$libdir" "$bin" "$file"
  else
    "$bin" "$file"
  fi
}
