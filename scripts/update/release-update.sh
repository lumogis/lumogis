#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# The in-app updater: carries out ONE update of a Release install and records each
# phase in <install>/.lumogis-state/update-status.json. It runs only inside the
# stack-control image, as root, with --network none, as PID 1 of a short-lived
# container that stack-control launches (POST /update/start) outside the Compose
# project, so it outlives every container it recreates. Core and the Web page read
# the status file; nothing here talks to them.
#
# Order: preflight -> capture -> pull (the running stack is untouched) -> backup ->
# up -> health + migrations -> done. A failure before `up` restores the image names
# the pull moved and stops; a failure from `up` on rolls back (restoring the data
# first when migrations ran, after a safety snapshot of the current data).
#
# Environment (set by stack-control, validated here before any docker call):
#   COMPOSE_PROJECT_NAME, LUMOGIS_UPDATE_TARGET (X.Y.Z), LUMOGIS_UPDATE_RUN_ID
#   (16 hex), LUMOGIS_UPDATE_STATE_DIR (<install>/.lumogis-state), LUMOGIS_HEALTH_RETRIES.
#
# Every long docker call runs as a background child that this script `wait`s on
# (run_step): bash defers a trap until a foreground child ends, and as PID 1 it has
# no default signal handling, so without that a `docker stop` would wait out its
# grace period and SIGKILL without a terminal status.
set -euo pipefail

UPDATE_SCRIPT_NAME=updater
# shellcheck source=scripts/update/common.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"

# The keys of build_release_compose.IMAGES; test_update_manifest.py keeps the
# script, Core and the release builder equal.
LUMOGIS_SERVICES="orchestrator lumogis-web stack-control backup caddy lumogis-graph lumogis-cleaner"
VERSION_RE='^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'

PHASE="preflight"
RESULT=""
CODE=""
TERMINAL=""
STEP_PID=""
TRY_PID=""
HB_PID=""
FROM_VERSION=""
SNAPSHOT_ID=""
SAFETY_ID=""
RESTORED="false"
SCHEMA_BEFORE=""
STARTED_AT=""
TARGET=""
RUN_ID=""
PROJECT=""
STATE=""
STATE_FILE=""
HEARTBEAT=""
LOG_NAME=""
OWNER=""
HEALTH_TIMEOUT=0

# --- status, heartbeat, log ---------------------------------------------------

now_utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }

# status_write <phase> [result] [code]: the whole document, built in python3 and
# written with os.replace from a temp file in the state folder (atomic; a planted
# link at the target is replaced, never followed). Never holds .env values.
status_write() {
  PHASE="$1"
  RESULT="${2:-}"
  CODE="${3:-}"
  U_RUN_ID="$RUN_ID" U_FROM="$FROM_VERSION" U_TARGET="$TARGET" U_PHASE="$PHASE" \
    U_RESULT="$RESULT" U_CODE="$CODE" U_SNAP="$SNAPSHOT_ID" U_SAFE="$SAFETY_ID" \
    U_RESTORED="$RESTORED" U_STARTED="$STARTED_AT" U_HEALTH="$HEALTH_TIMEOUT" \
    U_LOG="$LOG_NAME" U_STATE="$STATE" U_NOW="$(now_utc)" python3 -c '
import json, os, tempfile
e = os.environ
def nz(k):
    return e.get(k) or None
doc = {
    "schema": 1, "run_id": e["U_RUN_ID"], "from_version": nz("U_FROM"),
    "target_version": e["U_TARGET"], "phase": e["U_PHASE"], "result": nz("U_RESULT"),
    "code": nz("U_CODE"), "snapshot_id": nz("U_SNAP"), "safety_snapshot_id": nz("U_SAFE"),
    "restored": e["U_RESTORED"] == "true", "started_at": e["U_STARTED"],
    "updated_at": e["U_NOW"], "finished_at": e["U_NOW"] if e.get("U_RESULT") else None,
    "health_timeout_sec": int(e["U_HEALTH"]), "log_file": e["U_LOG"],
}
st = os.stat(".")
fd, tmp = tempfile.mkstemp(dir=e["U_STATE"], prefix=".status-")
try:
    with os.fdopen(fd, "w") as f:
        json.dump(doc, f, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o644)
    try:
        os.chown(tmp, st.st_uid, st.st_gid)
    except PermissionError:
        pass
    os.replace(tmp, os.path.join(e["U_STATE"], "update-status.json"))
except BaseException:
    if os.path.exists(tmp):
        os.unlink(tmp)
    raise
' || warn "could not write the status file"
}

set_phase() { status_write "$1"; }

# The final status. Idempotent: the first terminal state wins.
terminal() {
  [[ -z "$TERMINAL" ]] || return 0
  TERMINAL=1
  status_write "done" "$1" "${2:-}"
  hb_stop
}

# Refreshed with temp + rename, never touch (a planted link is replaced, not followed).
hb_write() {
  local t
  t="$(mktemp "$STATE/.hb.XXXXXX")" || return 0
  date +%s >"$t"
  chmod 0644 "$t"
  chown -h "$OWNER" "$t" 2>/dev/null || true
  mv -fT "$t" "$HEARTBEAT" 2>/dev/null || rm -f "$t"
}

heartbeat_start() {
  (
    trap 'kill "${SLP:-0}" 2>/dev/null; exit 0' TERM
    while :; do
      hb_write
      sleep 15 &
      SLP=$!
      wait "$SLP" || true
    done
  ) &
  HB_PID=$!
}

hb_stop() {
  if [[ -n "$HB_PID" ]]; then
    kill -TERM "$HB_PID" 2>/dev/null || true
    wait "$HB_PID" 2>/dev/null || true
    HB_PID=""
  fi
}

prune_logs() {
  local n=0 _mt path
  while read -r _mt path; do
    n=$((n + 1))
    if [[ "$n" -gt 5 ]]; then rm -f -- "$path"; fi
  done < <(find "$STATE" -maxdepth 1 -type f -name 'update-*.log' -printf '%T@ %p\n' | sort -rn)
}

# --- steps ----------------------------------------------------------------------

# run_step <timeout_s> <cmd...>: a background child the script `wait`s on, so a
# signal runs the trap at once. 124 = timed out. Output stays with the caller's
# redirection (the log, or a temp file when it has to be parsed).
run_step() {
  local secs="$1" rc=0
  shift
  timeout "$secs" "$@" &
  STEP_PID=$!
  wait "$STEP_PID" || rc=$?
  STEP_PID=""
  if [[ "$rc" -eq 124 ]]; then warn "step timed out after ${secs}s: ${1:-} ${2:-} ${3:-}"; fi
  return "$rc"
}

# try <code> <cmd...>: a run_step call, or a function that may `die` (which only
# ends its own subshell). Failure goes to fail_with <code>.
try() {
  local code="$1" rc=0
  shift
  if [[ "$1" == "run_step" ]]; then
    "$@" || rc=$?
  else
    ( "$@" ) &
    TRY_PID=$!
    wait "$TRY_PID" || rc=$?
    TRY_PID=""
  fi
  if [[ "$rc" -ne 0 ]]; then fail_with "$code"; fi
}

# What a failure means depends on how far the update got.
fail_with() {
  local code="$1"
  warn "update failed: $code (phase $PHASE)"
  case "$PHASE" in
    downloading | backing_up)
      if restore_image_names "$STATE_FILE"; then
        finish_update_marker "$STATE_FILE"
        terminal failed "$code"
      else
        terminal rollback_failed tags_not_restored
      fi
      ;;
    restarting | checking) rollback "$code" ;;
    rolling_back) terminal rollback_failed "$code" ;;
    *) terminal failed "$code" ;;
  esac
  exit 1
}

kill_children() {
  local p i
  for p in "$STEP_PID" "$TRY_PID"; do
    [[ -n "$p" ]] || continue
    kill -TERM "$p" 2>/dev/null || true
    for i in $(seq 1 50); do
      kill -0 "$p" 2>/dev/null || break
      /bin/sleep 0.1
    done
    kill -KILL "$p" 2>/dev/null || true
  done
}

# A signal or an unexpected exit, by phase (the error table of the plan).
abort_by_phase() {
  [[ -z "$TERMINAL" ]] || return 0
  warn "update stopped in phase $PHASE"
  case "$PHASE" in
    downloading | backing_up)
      kill_children
      if restore_image_names "$STATE_FILE"; then
        finish_update_marker "$STATE_FILE"
        terminal failed stopped
      else
        terminal rollback_failed tags_not_restored
      fi
      ;;
    restarting | checking)
      kill_children
      terminal rollback_failed stopped
      ;;
    rolling_back)
      # Never interrupt a destructive step: the safety snapshot and the restore run
      # as labelled containers that finish by themselves.
      terminal rollback_failed stopped
      ;;
    *)
      kill_children
      terminal failed stopped
      ;;
  esac
}

on_signal() {
  trap - TERM INT HUP
  abort_by_phase || true
  exit 1
}

on_exit() {
  local rc=$?
  trap - EXIT
  abort_by_phase || true
  hb_stop
  exit "$rc"
}

# --- docker reads -----------------------------------------------------------------

schema_count() {
  local out
  out="$(docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "SELECT count(*) FROM schema_migrations"' 2>/dev/null)" || return 1
  out="${out//[[:space:]]/}"
  [[ "$out" =~ ^[0-9]+$ ]] || return 1
  printf '%s\n' "$out"
}

running_orchestrator_version() {
  local cid
  cid="$(docker compose ps -q orchestrator | head -1)"
  [[ -n "$cid" ]] || return 1
  docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$cid" \
    | sed -n 's/^LUMOGIS_IMAGE_VERSION=//p' | head -1
}

# "service<TAB>image" for the Lumogis services the compose config names (the
# image name comes from the config, so a household mirror prefix is still checked).
lumogis_images() {
  docker compose config --format json | python3 -c '
import json, sys
doc = json.load(sys.stdin)
for s in sys.argv[1].split():
    img = (doc.get("services", {}).get(s) or {}).get("image")
    if img:
        print(s + "\t" + img)
' "$LUMOGIS_SERVICES"
}

pulled_version() {
  docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$1" \
    | sed -n 's/^LUMOGIS_IMAGE_VERSION=//p' | head -1
}

pulled_compose_fp() {
  docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$1" \
    | sed -n 's/^LUMOGIS_COMPOSE_FINGERPRINT=//p' | head -1
}

local_compose_fp() {
  [[ -f docker-compose.yml ]] || return 0
  sed -n 's/^# lumogis-compose: *//p' docker-compose.yml | head -1
}

capture_step() {
  capture_rollback_state "$STATE_FILE" "$STATE/rollback-compose.override.yml"
  # Through a file, never through the log: the update must not parse its own output.
  printf '%s' "${ROLLBACK_KEPT_FROM:-}" >"$STATE/.capture-kept-from"
}

# A name the compose files no longer list could not be put back after a failure.
check_recorded_image_names() {
  _rollback_state_lines "$STATE_FILE" >/dev/null && return 0
  finish_update_marker "$STATE_FILE" # nothing was updated
  die "the running images are not the ones the compose files name now: .env or a compose file changed since Lumogis was last started. Back up, run 'docker compose up -d' first, then update again. Nothing was downloaded or stopped."
}

# Every Lumogis service that runs must now have an image of the target version, and
# the orchestrator one built for this compose file. The running stack is untouched.
check_pulled_images() {
  local imgs running svc img v fp checked=""
  imgs="$(lumogis_images)" || { warn "could not read the image names from the compose file"; fail_with version_mismatch; }
  running="$(docker compose ps --services --status running)"
  while IFS=$'\t' read -r svc img; do
    [[ -n "$svc" ]] || continue
    grep -qx "$svc" <<<"$running" || continue
    v="$(pulled_version "$img")"
    if [[ "$v" != "$TARGET" ]]; then
      warn "$svc: the pulled image is version '${v:-unknown}', not $TARGET"
      fail_with version_mismatch
    fi
    checked="$checked $svc"
    if [[ "$svc" == "orchestrator" ]]; then
      fp="$(pulled_compose_fp "$img")"
      if [[ -z "$fp" || "$fp" != "$(local_compose_fp)" ]]; then
        warn "orchestrator: the pulled image was built for another docker-compose.yml"
        fail_with compose_mismatch
      fi
    fi
  done <<<"$imgs"
  if [[ "$checked" != *" orchestrator"* ]]; then
    warn "the orchestrator image was not found in the compose config"
    fail_with version_mismatch
  fi
}

# Prints the snapshot id of a `backup complete:` line, or nothing.
_snapshot_id_of() {
  grep -Eo 'backup complete: [0-9]{8}-[0-9]{6}' "$1" | tail -1 | awk '{print $3}'
}

# backup.sh's own skip lines only: verify.sh also logs 'skipping falkordb RDB envelope check'
# on a good backup, which must not read as a skipped one.
_backup_skipped() {
  grep -qE 'BACKUP_ENABLED=false — skipping run|backup lock held .* — skipping' "$1"
}

backup_step() {
  local out rc=0 snap
  out="$(mktemp "$STATE/.backup-out.XXXXXX")"
  if [[ -n "$(docker compose ps -q --status running backup 2>/dev/null)" ]]; then
    run_step 7200 docker compose exec -T backup /scripts/backup/backup.sh run >"$out" 2>&1 || rc=$?
  else
    run_step 7200 docker compose run --rm --no-deps -T backup /scripts/backup/backup.sh run >"$out" 2>&1 || rc=$?
  fi
  cat "$out"
  snap="$(_snapshot_id_of "$out")" || snap=""
  if _backup_skipped "$out"; then
    rm -f "$out"
    fail_with backup_skipped
  elif grep -q 'saved databases only' "$out"; then
    rm -f "$out"
    fail_with backup_partial
  elif [[ "$rc" -ne 0 || -z "$snap" ]]; then
    rm -f "$out"
    fail_with backup_failed
  fi
  rm -f "$out"
  SNAPSHOT_ID="$snap"
  status_write backing_up
  try backup_failed run_step 1800 docker compose run --rm --no-deps -T backup /scripts/backup/verify.sh "/backups/snapshots/$SNAPSHOT_ID"
  # The snapshot and the count now describe the same moment.
  SCHEMA_BEFORE="$(schema_count)" || fail_with backup_failed
}

# The safety snapshot before an automatic restore (upgrading.md § Going back step 1).
safety_snapshot() {
  local out rc=0 snap
  out="$(mktemp "$STATE/.safety-out.XXXXXX")"
  run_step 7200 docker compose run --rm --no-deps -T --name "$PROJECT-lumogis-updater-safety" \
    --label lumogis.updater=1 --label "lumogis.updater.project=$PROJECT" \
    backup /scripts/backup/backup.sh run >"$out" 2>&1 || rc=$?
  cat "$out"
  snap="$(_snapshot_id_of "$out")" || snap=""
  if [[ -z "$snap" ]] || _backup_skipped "$out" \
    || { [[ "$rc" -ne 0 ]] && ! grep -q 'saved databases only' "$out"; }; then
    rm -f "$out"
    return 1
  fi
  rm -f "$out"
  SAFETY_ID="$snap"
  return 0
}

# FalkorDB is stopped late: the safety snapshot needs it running, the restore needs
# it stopped. The writers are stopped by name, whatever their state: a crash-looping
# container is not listed as running, and a new Core runs its migrations at every
# start, so it could create tables in the middle of the restore.
rollback() {
  local code="$1" s services stop_list="" after="" need_restore="" falkordb=""
  set_phase rolling_back
  if ! ( check_rollback_images_present "$STATE_FILE" ); then
    terminal rollback_failed tags_not_restored
    exit 1
  fi
  if ! services="$(docker compose config --services)"; then
    services="$(printf 'orchestrator\nlumogis-web\n'; docker compose ps -a --services || true)"
  fi
  for s in orchestrator lumogis-web lumogis-graph; do
    if grep -qx "$s" <<<"$services"; then stop_list="$stop_list $s"; fi
  done
  if grep -qx falkordb <<<"$services"; then falkordb=1; fi
  if [[ -n "$stop_list" ]]; then
    # shellcheck disable=SC2086  # a list of service names
    if ! run_step 300 docker compose stop $stop_list; then
      terminal rollback_failed rollback_up_failed
      exit 1
    fi
  fi

  after="$(schema_count)" || after=""
  if [[ -z "$after" ]]; then
    run_step 300 docker compose up -d --no-deps --pull never postgres || true
    after="$(schema_count)" || after=""
  fi
  if [[ -z "$after" || "$after" != "$SCHEMA_BEFORE" ]]; then need_restore=1; fi

  if [[ -n "$need_restore" ]]; then
    # A half-finished `up` can leave FalkorDB down.
    if [[ -n "$falkordb" ]]; then
      run_step 300 docker compose up -d --no-deps --pull never --wait --wait-timeout 120 falkordb || true
    fi
    if ! safety_snapshot; then
      # Stopped, so that a restore by hand is not refused.
      if [[ -n "$falkordb" ]]; then run_step 300 docker compose stop falkordb || true; fi
      terminal rollback_failed safety_backup_failed
      exit 1
    fi
    status_write rolling_back
    if [[ -n "$falkordb" ]] && ! run_step 300 docker compose stop falkordb; then
      terminal rollback_failed rollback_up_failed
      exit 1
    fi
    # Still the NEW backup image; it reads a snapshot the old backup image wrote.
    if ! run_step 7200 docker compose run --rm --no-deps -T --name "$PROJECT-lumogis-updater-restore" \
      --label lumogis.updater=1 --label "lumogis.updater.project=$PROJECT" \
      backup /scripts/backup/restore.sh "$SNAPSHOT_ID" --reset-schema --yes; then
      terminal rollback_failed restore_failed
      exit 1
    fi
    RESTORED="true"
    status_write rolling_back
  fi

  if ! restore_image_names "$STATE_FILE"; then
    terminal rollback_failed tags_not_restored
    exit 1
  fi
  if ! run_step 900 docker compose up -d --pull never; then
    terminal rollback_failed rollback_up_failed
    exit 1
  fi
  if ! ( wait_for_health "" "$LUMOGIS_HEALTH_RETRIES" && check_migrations ); then
    terminal rollback_failed rollback_health_failed
    exit 1
  fi
  finish_update_marker "$STATE_FILE"
  terminal rolled_back "$code"
  exit 1
}

# --- main -------------------------------------------------------------------------

require_env() {
  local dir
  [[ "${LUMOGIS_UPDATE_TARGET:-}" =~ $VERSION_RE ]] || { echo "bad LUMOGIS_UPDATE_TARGET" >&2; exit 2; }
  [[ "${LUMOGIS_UPDATE_RUN_ID:-}" =~ ^[0-9a-f]{16}$ ]] || { echo "bad LUMOGIS_UPDATE_RUN_ID" >&2; exit 2; }
  [[ "${COMPOSE_PROJECT_NAME:-}" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || { echo "bad COMPOSE_PROJECT_NAME" >&2; exit 2; }
  LUMOGIS_HEALTH_RETRIES="${LUMOGIS_HEALTH_RETRIES:-200}"
  [[ "$LUMOGIS_HEALTH_RETRIES" =~ ^[0-9]+$ && "$LUMOGIS_HEALTH_RETRIES" -ge 1 ]] || { echo "bad LUMOGIS_HEALTH_RETRIES" >&2; exit 2; }
  dir="${LUMOGIS_UPDATE_STATE_DIR:-}"
  [[ "$dir" == /* && "$dir" == */.lumogis-state && -d "$dir" && ! -L "$dir" ]] \
    || { echo "bad LUMOGIS_UPDATE_STATE_DIR" >&2; exit 2; }
  TARGET="$LUMOGIS_UPDATE_TARGET"
  RUN_ID="$LUMOGIS_UPDATE_RUN_ID"
  PROJECT="$COMPOSE_PROJECT_NAME"
  STATE="$dir"
  HEALTH_TIMEOUT=$((LUMOGIS_HEALTH_RETRIES * 3))
}

main() {
  require_env
  # The install folder, at the same path as on the host; Compose interpolates ${PWD}.
  cd "${STATE%/.lumogis-state}"
  PWD="$(pwd)"
  export PWD
  export LUMOGIS_HEALTH_PROBE=docker
  export LUMOGIS_HEALTH_RETRIES
  OWNER="$(stat -c '%u:%g' .)"
  STATE_FILE="$STATE/previous-images.txt"
  HEARTBEAT="$STATE/update-heartbeat"
  LOG_NAME="update-$RUN_ID.log"
  STARTED_AT="$(now_utc)"

  # O_EXCL: fails on any existing path, a dangling link included.
  local log="$STATE/$LOG_NAME"
  if [[ -e "$log" || -L "$log" ]] || ! ( set -o noclobber; umask 027; : >"$log" ) 2>/dev/null; then
    echo "log file exists or cannot be created" >&2
    exit 2
  fi
  chmod 0640 "$log"
  chown -h "$OWNER" "$log" 2>/dev/null || true
  exec >>"$log" 2>&1
  prune_logs

  trap on_exit EXIT
  trap on_signal TERM INT HUP
  heartbeat_start
  rm -f "$STATE/.capture-kept-from"
  log "update $RUN_ID to $TARGET started"

  # --- preflight
  status_write preflight
  FROM_VERSION="$(running_orchestrator_version)" || FROM_VERSION=""
  [[ -n "$FROM_VERSION" ]] || fail_with preflight_failed
  schema_count >/dev/null || fail_with preflight_failed
  status_write preflight
  docker compose config -q || fail_with compose_invalid

  # --- capture (tags the running images, writes the state file and the marker)
  try capture_failed capture_step
  # The updater runs as root; the household must be able to remove the marker and rewrite the state file.
  chown -h "$OWNER" "$STATE_FILE" "$STATE/update-in-progress" "$STATE/rollback-compose.override.yml" "$STATE/.capture-kept-from" 2>/dev/null || true
  [[ -s "$STATE_FILE" ]] || fail_with capture_failed
  if [[ -s "$STATE/.capture-kept-from" ]]; then
    warn "an earlier update's rollback state was kept; the recorded images are not the ones running now"
    fail_with capture_failed
  fi
  try capture_failed check_rollback_images_present "$STATE_FILE"
  try capture_failed check_recorded_image_names

  # --- download: changes no running container
  set_phase downloading
  try pull_failed run_step 1500 docker compose pull
  check_pulled_images

  # --- backup, then verify the snapshot
  set_phase backing_up
  backup_step

  # --- restart on the pulled images (--pull never: exactly the ones just checked)
  set_phase restarting
  try up_failed run_step 900 docker compose up -d --pull never

  # --- health and migrations
  set_phase checking
  try health_failed wait_for_health "" "$LUMOGIS_HEALTH_RETRIES"
  try migrations_failed check_migrations

  prune_rollback_tags "$STATE_FILE"
  finish_update_marker "$STATE_FILE"
  terminal succeeded
  log "update to $TARGET complete"
  exit 0
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
