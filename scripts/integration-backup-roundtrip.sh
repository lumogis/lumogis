#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# LUM-484 — disposable-compose DR round-trip: seed → backup → wipe data volumes →
# restore → assert Postgres + Qdrant (+ FalkorDB when overlay present) fixtures survived.
#
# LUM-892 — also the files: an uploaded document and a capture photo are seeded in a
# disposable workspace (WORKSPACE_HOST_DIR=./ai-workspace/workspace-test), the
# workspace is wiped with the volumes, and after restore the document must be
# openable and the capture must download byte-identical. A second wipe proves the
# check is not vacuous. The same run covers the root-only shell tests, a snapshot
# whose files carry a foreign uid, and the stopped-container capture rescue.
#
# LUM-922 — the admin's stop-entities list rides along: it is written through the
# admin route into <workspace>/config, must be in force after restore and gone
# after the second wipe, and the stopped-container rescue copies an edited list.
#
# LUM-1012 — runs in a compose project of its own with no host ports and memory caps
# (docker-compose.backup-roundtrip*.yml), so two CI runs on one Docker daemon cannot collide.
# The wipe really wipes (`down`, then a checked `volume rm`) and the stores are proven empty
# before the restore; the graph read fails loudly.
#
# Safety: runs only as `lumogis-test-backup` (local default) or `lumogis-ci-backup-<run>-<attempt>`
# (CI, BACKUP_ROUNDTRIP_PROJECT); never touches the dev stack. No host ports
# (docker-compose.backup-roundtrip*.yml): every read goes over the compose network.

# The single-quoted snippets passed to backup_sh are run by sh INSIDE the container,
# so their $1 must not expand here.
# shellcheck disable=SC2016
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

ENV_FILE="${INTEGRATION_ENV_FILE:-config/test.env.example}"

log() {
  echo "[integration-backup-roundtrip] $*" >&2
}

export COMPOSE_PROFILES=
# LUM-1012: per-run project in CI. Deliberately NOT read from COMPOSE_PROJECT_NAME, which a
# developer shell often sets to the dev stack's name.
# The Makefile target `compose-test-backup` still passes QDRANT_HOST_PORT; the overlay resets every
# port, so it is inert. Drop it from that recipe the next time the Makefile is edited (LUM-1012).
export COMPOSE_PROJECT_NAME="${BACKUP_ROUNDTRIP_PROJECT:-lumogis-test-backup}"

# The guard runs before the EXIT trap and before any docker call: a refused name must never reach
# `compose down -v` (the trap would run it on whatever project the name points at).
if [[ "$COMPOSE_PROJECT_NAME" != "lumogis-test-backup" && ! "$COMPOSE_PROJECT_NAME" =~ ^lumogis-ci-backup-[0-9]+-[0-9]+$ ]]; then
  log "refusing: project must be lumogis-test-backup or lumogis-ci-backup-<run>-<attempt> (got ${COMPOSE_PROJECT_NAME})"
  exit 2
fi

FALKORDB_OVERLAY="${ROOT}/docker-compose.falkordb.yml"
INCLUDE_FALKORDB=false
if [[ -f "$FALKORDB_OVERLAY" ]]; then
  INCLUDE_FALKORDB=true
  export COMPOSE_FILE=docker-compose.yml:docker-compose.falkordb.yml:tests/compose/docker-compose.backup-roundtrip.yml:tests/compose/docker-compose.backup-roundtrip.falkordb.yml
else
  export COMPOSE_FILE=docker-compose.yml:tests/compose/docker-compose.backup-roundtrip.yml
fi

BACKUP_INCLUDE_FALKORDB="${BACKUP_INCLUDE_FALKORDB:-$INCLUDE_FALKORDB}"
if [[ "$INCLUDE_FALKORDB" != "true" ]]; then
  BACKUP_INCLUDE_FALKORDB=false
fi
export BACKUP_INCLUDE_FALKORDB

ENTITY_ID="${BACKUP_ROUNDTRIP_ENTITY_ID:-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee}"
ENTITY_NAME="${BACKUP_ROUNDTRIP_ENTITY_NAME:-DR Roundtrip Seed Entity}"
POINT_ID="${BACKUP_ROUNDTRIP_POINT_ID:-11111111-2222-3333-4444-555555555555}"
COLLECTION="${BACKUP_ROUNDTRIP_COLLECTION:-dr_roundtrip_docs}"
GRAPH_NAME="${FALKORDB_GRAPH_NAME:-lumogis}"
FALKOR_VOLUME="${COMPOSE_PROJECT_NAME}_falkordb_data"

compose() {
  docker compose --env-file "$ROOT/$ENV_FILE" "$@"
}

# `up --wait` with a bound; on failure print what was unhealthy before the EXIT trap tears it down.
up_wait() {
  if compose up -d --wait --wait-timeout "${BACKUP_ROUNDTRIP_WAIT_TIMEOUT:-300}" "$@"; then
    return 0
  fi
  log "compose up --wait failed for: $* (project ${COMPOSE_PROJECT_NAME})"
  compose ps -a >&2 || true
  # Every service of the project, not only the requested ones: on 20 Nov the useful log was
  # another container's. The project has at most six services.
  log "---- logs: all services of ${COMPOSE_PROJECT_NAME} (last 100 lines each)"
  compose logs --no-color --tail 100 >&2 || true
  exit 1
}

# Every `compose run` whose stdout is read uses --quiet-build: the repo compose
# builds Lumogis images on each run (pull_policy: build, LUM-980), and the build
# progress would otherwise land in the captured output.
qdrant_point_count() {
  local collection="$1"
  compose run --rm --no-deps --quiet-build backup \
    curl -sf -X POST "http://qdrant:6333/collections/${collection}/points/count" \
    -H 'Content-Type: application/json' \
    -d '{}' | jq -r '.result.count'
}

# redis-cli exits 0 on an error reply, and FalkorDB errors carry no ERR prefix ("errMsg: …";
# checked 2026-11-24, falkordb v4.18.1). A result set has the column header and the statistics line.
falkor_graph_read_name() {
  local out rc=0
  out="$(compose exec -T falkordb redis-cli GRAPH.QUERY "$GRAPH_NAME" \
    "MATCH (n:Entity {lumogis_id: '${ENTITY_ID}'}) RETURN n.name LIMIT 1" 2>&1)" || rc=$?
  if (( rc != 0 )) || ! grep -qx 'n.name' <<<"$out" || ! grep -q '^Query internal execution time' <<<"$out"; then
    log "graph read failed (exit ${rc}): $(printf '%s' "$out" | tr '\n' ' ' | tail -c 300)"
    return 1
  fi
  printf '%s\n' "$out"
}

# Runs a shell snippet as root in the backup container (the workspace and the
# snapshots hold root-owned files the runner cannot touch). $1 is the script,
# further args become $1.. inside it.
backup_sh() {
  local snippet="$1"
  shift
  compose run --rm --no-deps --quiet-build --entrypoint sh backup -c "$snippet" _ "$@"
}

clear_test_workspace() {
  backup_sh 'find /workspace -mindepth 1 -delete' >/dev/null 2>&1 || true
}

# The orchestrator image, as the runtime (non-root) uid, to reach the service code.
orchestrator_py() {
  compose run --rm --no-deps --user "$(id -u):$(id -g)" \
    -e PYTHONPATH=/app -e POSTGRES_HOST=postgres -e POSTGRES_PORT=5432 \
    -v "$ROOT/tests:/integration-tests:ro" \
    ${SEED_MOUNT[@]+"${SEED_MOUNT[@]}"} \
    --entrypoint python orchestrator /integration-tests/integration/backup_roundtrip_files.py "$@"
}
SEED_MOUNT=()

# Both folder checks run before the EXIT trap, whose cleanup empties the mounted
# workspace (LUM-1226). Compose gets the value as it is, so the value itself is
# resolved: symlinks and absolute paths included.
require_test_folder() {
  local name="$1" want got
  want="$(realpath -m -- "$ROOT")/ai-workspace/$2"
  got="$(cd "$ROOT" && realpath -m -- "${!name}")"
  if [[ "$got" != "$want" ]]; then
    log "refusing: ${name} must resolve to ${want} (got ${got})"
    exit 2
  fi
}

# LUM-892: a disposable workspace. Refuse anything but the test folder: this run
# wipes it, and the default ./ai-workspace holds the developer's real documents.
export WORKSPACE_HOST_DIR="${WORKSPACE_HOST_DIR:-./ai-workspace/workspace-test}"
require_test_folder WORKSPACE_HOST_DIR workspace-test
WORKSPACE_DIR="$ROOT/ai-workspace/workspace-test"
mkdir -p "$WORKSPACE_DIR"

# LUM-1226: the same for the backups folder. This run prunes, and a BACKUP_HOST_DIR
# from the shell wins over the env file.
export BACKUP_HOST_DIR="${BACKUP_HOST_DIR:-./ai-workspace/backups-test}"
require_test_folder BACKUP_HOST_DIR backups-test

ENV_ASIDE="$ROOT/.env.roundtrip.local"
# Left by a killed run, and .env was written anew since: two files, don't choose.
if [[ -e "$ENV_ASIDE" && -e "$ROOT/.env" ]] && ! cmp -s "$ROOT/.env" "$ROOT/$ENV_FILE"; then
  log "refusing: an earlier run left your .env as ${ENV_ASIDE}, and .env has changed since; keep one of them"
  exit 2
fi

cleanup() {
  local rc=$?
  trap - EXIT
  log "tearing down ${COMPOSE_PROJECT_NAME}"
  clear_test_workspace
  compose down -v --remove-orphans >/dev/null 2>&1 || true
  if [[ "$COMPOSE_PROJECT_NAME" == lumogis-ci-backup-* ]]; then
    bash "$ROOT/.github/scripts/sweep-stale-ci-stacks.sh" --teardown "$COMPOSE_PROJECT_NAME" \
      --label org.lumogis.backup-roundtrip=ci >/dev/null 2>&1 || true
  fi
  [[ -n "${SEED_TMP:-}" ]] && rm -rf "$SEED_TMP"
  # The developer's own .env, moved aside below.
  if [[ -e "$ENV_ASIDE" ]]; then mv -f "$ENV_ASIDE" "$ROOT/.env"; fi
  exit "$rc"
}
trap cleanup EXIT

# docker-compose.yml services declare env_file: .env (same as compose-test-doctor).
# A .env already moved aside belongs to a run that was killed: keep that one.
if [[ -e "$ROOT/.env" && ! -e "$ENV_ASIDE" ]]; then mv "$ROOT/.env" "$ENV_ASIDE"; fi
cp -f "$ROOT/$ENV_FILE" "$ROOT/.env"

log "removing leftovers of ${COMPOSE_PROJECT_NAME}, if any"
compose down -v --remove-orphans --timeout 5 >/dev/null || { log "could not remove leftovers of ${COMPOSE_PROJECT_NAME}"; exit 1; }

log "building the backup and orchestrator images"
compose build backup orchestrator

log "clearing the test workspace"
clear_test_workspace

# Rescue, stopped-container path: a created (never started) old-style orchestrator
# container holds three captures in its writable layer; the rescue must copy them
# into the workspace, and a second run must find them already there.
log "rescue-captures: stopped-container path"
compose up --no-start --no-deps --pull never orchestrator >/dev/null
rescue_cid="$(compose ps -a -q orchestrator | head -1)"
if [[ -z "$rescue_cid" ]]; then
  log "could not create the orchestrator container for the rescue test"
  exit 1
fi
rescue_src="$(mktemp -d)"
mkdir -p "$rescue_src/captures/u/c/a"
for n in 1 2 3; do printf 'rescue-%s\n' "$n" >"$rescue_src/captures/u/c/a/$n.bin"; done
docker cp "$rescue_src/captures" "$rescue_cid:/opt/lumogis/data/"
rescue_out="$(bash "$ROOT/scripts/update/rescue-captures.sh" 2>&1)" || {
  log "rescue-captures failed: $rescue_out"
  exit 1
}
grep -q 'rescued 3 capture files' <<<"$rescue_out" || { log "rescue did not report 3 files: $rescue_out"; exit 1; }
for n in 1 2 3; do
  cmp -s "$rescue_src/captures/u/c/a/$n.bin" "$WORKSPACE_DIR/captures/u/c/a/$n.bin" \
    || { log "rescued file $n differs or is missing"; exit 1; }
done
rescue_out="$(bash "$ROOT/scripts/update/rescue-captures.sh" 2>&1)" || {
  log "second rescue-captures run failed: $rescue_out"
  exit 1
}
grep -q 'rescued 0 capture files.*(3 already there)' <<<"$rescue_out" \
  || { log "second rescue run did not find the 3 files already there: $rescue_out"; exit 1; }

# LUM-922 — the same container and the admin's stop-entities list: the image's own
# list is left alone, an edited one (docker cp puts it in the writable layer) is
# copied into <workspace>/config, and a different list already there is never
# overwritten.
log "rescue-stop-entities: stopped-container path"
rescue_out="$(bash "$ROOT/scripts/update/rescue-stop-entities.sh" 2>&1)" || {
  log "rescue-stop-entities failed on an unedited list: $rescue_out"
  exit 1
}
grep -q 'not edited in this container' <<<"$rescue_out" \
  || { log "rescue-stop-entities did not leave the image's list alone: $rescue_out"; exit 1; }
printf 'dr roundtrip rescued phrase\n' >"$rescue_src/stop_entities.txt"
docker cp "$rescue_src/stop_entities.txt" "$rescue_cid:/app/config/stop_entities.txt"
rescue_out="$(bash "$ROOT/scripts/update/rescue-stop-entities.sh" 2>&1)" || {
  log "rescue-stop-entities failed: $rescue_out"
  exit 1
}
grep -q 'rescued the stop-entities list' <<<"$rescue_out" \
  || { log "rescue-stop-entities did not report the copy: $rescue_out"; exit 1; }
cmp -s "$rescue_src/stop_entities.txt" "$WORKSPACE_DIR/config/stop_entities.txt" \
  || { log "the rescued stop-entities list differs or is missing"; exit 1; }
printf 'a later edit in the old container\n' >"$rescue_src/stop_entities.txt"
docker cp "$rescue_src/stop_entities.txt" "$rescue_cid:/app/config/stop_entities.txt"
rescue_out="$(bash "$ROOT/scripts/update/rescue-stop-entities.sh" 2>&1)" || {
  log "rescue-stop-entities failed on a conflict: $rescue_out"
  exit 1
}
grep -q 'it was kept' <<<"$rescue_out" \
  || { log "rescue-stop-entities did not report the kept list: $rescue_out"; exit 1; }
grep -qx 'dr roundtrip rescued phrase' "$WORKSPACE_DIR/config/stop_entities.txt" \
  || { log "rescue-stop-entities overwrote the list already in the workspace"; exit 1; }
rm -f "$ROOT"/.lumogis-state/stop_entities.from-container-*.txt
rm -rf "$rescue_src"
compose rm -f -s orchestrator >/dev/null 2>&1 || true
clear_test_workspace

# The shell unit tests as root, inside the backup image: the root-only block
# (--chown, read-only snapshots, restore owner) cannot run on a CI host as non-root.
log "tests/unit/test_backup_files.sh as root in the backup image"
compose run --rm --no-deps -v "$ROOT:/src:ro" --entrypoint bash backup /src/tests/unit/test_backup_files.sh

if [[ "$INCLUDE_FALKORDB" == "true" ]]; then
  log "starting postgres + qdrant + falkordb"
  up_wait postgres qdrant falkordb
else
  log "docker-compose.falkordb.yml absent — postgres + qdrant DR round-trip only"
  up_wait postgres qdrant
fi

log "seeding fixtures"
seed_falkor_env=()
if [[ "$INCLUDE_FALKORDB" == "true" ]]; then
  seed_falkor_env=(-e SEED_FALKORDB=1)
fi
compose run --rm --no-deps \
  -e BACKUP_ROUNDTRIP_ENTITY_ID="$ENTITY_ID" \
  -e BACKUP_ROUNDTRIP_ENTITY_NAME="$ENTITY_NAME" \
  -e BACKUP_ROUNDTRIP_POINT_ID="$POINT_ID" \
  -e BACKUP_ROUNDTRIP_COLLECTION="$COLLECTION" \
  "${seed_falkor_env[@]}" \
  -e "BACKUP_INCLUDE_FALKORDB=${BACKUP_INCLUDE_FALKORDB}" \
  -v "$ROOT/tests:/integration-tests:ro" \
  backup \
  bash /integration-tests/integration/seed_backup_roundtrip_data.sh

entity_count_before="$(compose exec -T postgres \
  psql -U lumogis -d lumogis -tA -c "SELECT count(*) FROM entities WHERE entity_id = '${ENTITY_ID}'::uuid")"
qdrant_count_before="$(qdrant_point_count "$COLLECTION")"
graph_before=""
if [[ "$INCLUDE_FALKORDB" == "true" ]]; then
  graph_before="$(falkor_graph_read_name)" || exit 1
fi

if [[ "$entity_count_before" != "1" || "$qdrant_count_before" != "1" ]]; then
  log "seed failed (entities=${entity_count_before}, qdrant=${qdrant_count_before})"
  exit 1
fi

# LUM-892 — files: migrations first (captures tables), then the upload + capture seed.
log "migrating and seeding the uploaded document and the capture photo"
# (config/test.env.example points POSTGRES_HOST at the host's published port; inside
# the compose network the database is postgres:5432.)
compose run --rm --no-deps --user "$(id -u):$(id -g)" \
  -e POSTGRES_HOST=postgres -e POSTGRES_PORT=5432 \
  --entrypoint python orchestrator db_migrations.py >/dev/null
orchestrator_py seed
SEED_TMP="$(mktemp -d)"
cp "$WORKSPACE_DIR/dr-roundtrip-seed.json" "$SEED_TMP/seed.json"
chmod 755 "$SEED_TMP"
chmod 644 "$SEED_TMP/seed.json"

# A foreign uid on the seeded files simulates a snapshot taken on another machine.
backup_sh 'chown -R 4242:4242 /workspace/uploads/dr-roundtrip /workspace/captures'
log "foreign-uid seed files in place (uid 4242)"
if [[ "$INCLUDE_FALKORDB" == "true" ]] && ! grep -Fq "$ENTITY_NAME" <<<"$graph_before"; then
  log "falkordb seed failed — graph read did not return entity name"
  log "graph response: ${graph_before}"
  exit 1
fi

# The scheduled backup, as a household gets it: the service itself with a schedule of
# every minute, and nobody calls backup.sh. The snapshot it makes is the one the rest
# of this script checks and restores.
SNAPSHOTS_DIR="$ROOT/ai-workspace/backups-test/snapshots"
SCHEDULE_TIMEOUT=180

snapshot_names() {
  find "$SNAPSHOTS_DIR" -mindepth 1 -maxdepth 1 -type d ! -name .tmp -printf '%f\n' 2>/dev/null | LC_ALL=C sort || true
}

start_scheduled_backup() {
  BACKUP_SCHEDULE_CRON='* * * * *' compose up -d --no-deps backup
}

backup_log() {
  compose logs --no-color backup 2>&1
}

log "waiting for a scheduled backup (up to ${SCHEDULE_TIMEOUT}s)"
snapshots_before="$(snapshot_names)"
start_scheduled_backup
latest=""
deadline=$((SECONDS + SCHEDULE_TIMEOUT))
while (( SECONDS < deadline )); do
  service_log="$(backup_log)" || service_log=""
  if grep -q 'job succeeded' <<<"$service_log"; then
    for snap in $(comm -13 <(printf '%s\n' "$snapshots_before") <(snapshot_names)); do
      if [[ "$(jq -r '.verify_status' "$SNAPSHOTS_DIR/$snap/manifest.json" 2>/dev/null)" == "ok" ]]; then
        latest="$snap"
      fi
    done
    [[ -n "$latest" ]] && break
  fi
  sleep 5
done
if [[ -z "$latest" ]]; then
  log "no scheduled backup within ${SCHEDULE_TIMEOUT}s; log of the backup service:"
  backup_log >&2 || true
  exit 1
fi
backup_log | grep -E 'nightly backup scheduled|backup complete|job succeeded' >&2 || true
compose rm -sf backup >/dev/null
log "snapshot=${latest}"

# A scheduled backup that fails is a failed job. A new container, so its log holds
# only this run.
log "scheduled backup with qdrant down must fail"
snapshots_noted="$(snapshot_names)"
compose kill qdrant >/dev/null
start_scheduled_backup
failed_seen=false
deadline=$((SECONDS + SCHEDULE_TIMEOUT))
while (( SECONDS < deadline )); do
  service_log="$(backup_log)" || service_log=""
  if grep -q 'nightly backup FAILED' <<<"$service_log" && grep -q 'error running command' <<<"$service_log"; then
    failed_seen=true
    break
  fi
  sleep 5
done
service_log="$(backup_log)" || service_log=""
if [[ "$failed_seen" != "true" ]]; then
  log "no failed job within ${SCHEDULE_TIMEOUT}s; log of the backup service:"
  printf '%s\n' "$service_log" >&2
  exit 1
fi
compose rm -sf backup >/dev/null
up_wait qdrant
if [[ "$(snapshot_names)" != "$snapshots_noted" ]] || grep -q 'job succeeded' <<<"$service_log"; then
  log "the failed scheduled backup changed the snapshots or was logged as succeeded; log of the backup service:"
  printf '%s\n' "$service_log" >&2
  exit 1
fi
grep -E 'nightly backup FAILED|error running command|qdrant' <<<"$service_log" >&2 || true
log "ok — the failed scheduled backup is a failed job and left no snapshot"

# LUM-892 — the snapshot's files: counted, root-owned, read-only, and not writable
# by the runtime uid even though the orchestrator mounts the backup dir read-write.
file_count="$(backup_sh 'jq -r ".stores.files.file_count // 0" "/backups/snapshots/$1/manifest.json"' "$latest")"
files_status="$(backup_sh 'jq -r ".stores.files.status // empty" "/backups/snapshots/$1/manifest.json"' "$latest")"
files_ownership="$(backup_sh 'jq -r ".stores.files.ownership // empty" "/backups/snapshots/$1/manifest.json"' "$latest")"
if (( file_count < 2 )) || [[ "$files_status" != "ok" || "$files_ownership" != "root_readonly" ]]; then
  log "snapshot files store wrong (file_count=${file_count} status=${files_status} ownership=${files_ownership})"
  exit 1
fi
not_root_ro="$(backup_sh 'find "/backups/snapshots/$1/files/workspace" -type f \( ! -user 0 -o -perm /222 \) | wc -l' "$latest" | tr -d '[:space:]')"
if [[ "$not_root_ro" != "0" ]]; then
  log "${not_root_ro} snapshot files are not root-owned and read-only"
  exit 1
fi
probe="$(backup_sh 'find "/backups/snapshots/$1/files/workspace" -type f | head -1' "$latest" | tr -d '\r')"
if ! compose run --rm --no-deps --user "$(id -u):$(id -g)" --entrypoint sh backup -c 'test -r "$1"' _ "$probe"; then
  log "runtime uid cannot read a snapshot file; the append probe below would prove nothing"
  exit 1
fi
if compose run --rm --no-deps --user "$(id -u):$(id -g)" --entrypoint sh backup -c ': >> "$1"' _ "$probe" 2>/dev/null; then
  log "the runtime uid could append to a snapshot file ($probe)"
  exit 1
fi
# The backup status card reads manifest.json as the non-root orchestrator user.
if ! compose run --rm --no-deps --user "$(id -u):$(id -g)" --entrypoint sh backup \
  -c 'test -r "/backups/snapshots/$1/manifest.json"' _ "$latest"; then
  log "manifest.json is not readable by the runtime uid: the backup status card cannot read it"
  exit 1
fi
log "snapshot files: ${file_count} files, root-owned, read-only"

if [[ "$INCLUDE_FALKORDB" == "true" ]]; then
  falkor_skipped="$(compose run --rm --no-deps --quiet-build backup \
    jq -r '.stores.falkordb.skipped // false' "/backups/snapshots/${latest}/manifest.json")"
  if [[ "$falkor_skipped" == "true" ]]; then
    log "backup manifest skipped falkordb — cannot run graph round-trip"
    exit 1
  fi
fi

log "removing the stack's containers (volumes kept), then wiping data volumes and the test workspace"
# `down` (no -v), not `stop`: Docker refuses `volume rm` while a stopped container still
# references the volume, which made this wipe a silent no-op before LUM-1012.
compose down --remove-orphans --timeout 30 >/dev/null || { log "compose down failed before the wipe"; exit 1; }
clear_test_workspace
volumes=(
  "${COMPOSE_PROJECT_NAME}_postgres_data"
  "${COMPOSE_PROJECT_NAME}_qdrant_data"
)
if [[ "$INCLUDE_FALKORDB" == "true" ]]; then
  volumes+=("$FALKOR_VOLUME")
fi
for vol in "${volumes[@]}"; do
  if ! docker volume rm "$vol" >/dev/null; then
    log "could not remove volume ${vol}; containers holding it:"
    docker ps -a --filter "volume=${vol}" >&2 || true
    exit 1
  fi
  if docker volume inspect "$vol" >/dev/null 2>&1; then
    log "volume ${vol} still exists after removal"
    exit 1
  fi
done
log "wiped: ${volumes[*]}"

if [[ "$INCLUDE_FALKORDB" == "true" ]]; then
  log "starting fresh postgres + qdrant + falkordb"
  up_wait postgres qdrant falkordb
else
  log "starting fresh postgres + qdrant"
  up_wait postgres qdrant
fi

# LUM-1012: the fixtures must be gone now; if they are not, the wipe did nothing and the
# restore assertions below would prove nothing.
# `|| echo error`: a failed read must reach the message below, and can never equal the wanted answer.
entity_count_wiped="$(compose exec -T postgres \
  psql -U lumogis -d lumogis -tA -c "SELECT count(*) FROM entities WHERE entity_id = '${ENTITY_ID}'::uuid")" || entity_count_wiped=error
# A positive answer, not "the count failed": the collection must answer 404 (an error is not "empty").
qdrant_status_wiped="$(compose run --rm --no-deps --quiet-build backup \
  curl -s -o /dev/null -w '%{http_code}' "http://qdrant:6333/collections/${COLLECTION}")" || qdrant_status_wiped=error
workspace_left="$(backup_sh 'find /workspace -mindepth 1 | head -1')"
if [[ "$entity_count_wiped" != "0" || "$qdrant_status_wiped" != "404" || -n "$workspace_left" ]]; then
  log "wipe did not empty the stores (entities=${entity_count_wiped}, qdrant collection HTTP ${qdrant_status_wiped:-none}, workspace ${workspace_left:-empty})"
  exit 1
fi
if [[ "$INCLUDE_FALKORDB" == "true" ]]; then
  graph_wiped="$(falkor_graph_read_name)" || exit 1
  if grep -Fq "$ENTITY_NAME" <<<"$graph_wiped"; then log "wipe did not empty the graph"; exit 1; fi
fi
log "wipe verified: fixtures absent before restore"

if [[ "$INCLUDE_FALKORDB" == "true" ]]; then
  log "restoring snapshot (falkordb stopped for dump load)"
  compose stop falkordb >/dev/null 2>&1 || true
else
  log "restoring snapshot"
fi
compose run --rm --no-deps \
  -e RESTORE_SKIP_QUIESCE=1 \
  -e RESTORE_CONFIRM=1 \
  -e RESTORE_SNAPSHOT="$latest" \
  -e "BACKUP_INCLUDE_FALKORDB=${BACKUP_INCLUDE_FALKORDB}" \
  backup \
  /scripts/backup/restore.sh "${latest}" --yes

if [[ "$INCLUDE_FALKORDB" == "true" ]]; then
  log "restarting falkordb to load restored dump.rdb"
  up_wait falkordb
fi

entity_count_after="$(compose exec -T postgres \
  psql -U lumogis -d lumogis -tA -c "SELECT count(*) FROM entities WHERE entity_id = '${ENTITY_ID}'::uuid")"
qdrant_count_after="$(qdrant_point_count "$COLLECTION")"
graph_after=""
if [[ "$INCLUDE_FALKORDB" == "true" ]]; then
  graph_after="$(falkor_graph_read_name)" || exit 1
fi

if [[ "$entity_count_after" != "1" || "$qdrant_count_after" != "1" ]]; then
  log "assertion failed after restore (entities=${entity_count_after}, qdrant=${qdrant_count_after})"
  exit 1
fi
if [[ "$INCLUDE_FALKORDB" == "true" ]] && ! grep -Fq "$ENTITY_NAME" <<<"$graph_after"; then
  log "falkordb assertion failed after restore — graph read did not return entity name"
  log "graph response: ${graph_after}"
  exit 1
fi

# LUM-892 — files after restore: owned by the workspace owner (not the foreign uid),
# then proven through the service code as the non-root runtime uid.
want_uid="$(id -u)"
upload_file=/workspace/uploads/dr-roundtrip/1_roundtrip.txt
got_uid="$(backup_sh 'stat -c %u "$1"' "$upload_file" | tr -d '[:space:]')"
if [[ "$got_uid" != "$want_uid" ]]; then
  log "restored $upload_file is owned by uid ${got_uid}, expected ${want_uid} (the workspace owner)"
  exit 1
fi
cap_blob="$(backup_sh 'find /workspace/captures -type f -name "blob.*" | head -1' | tr -d '\r')"
cap_uid="$(backup_sh 'stat -c %u "$1"' "$cap_blob" | tr -d '[:space:]')"
if [[ -z "$cap_blob" || "$cap_uid" != "$want_uid" ]]; then
  log "restored capture blob '${cap_blob}' is owned by uid '${cap_uid}', expected ${want_uid}"
  exit 1
fi
log "restored files carry the workspace owner's uid"
orchestrator_py assert-restored

# Negative control: wipe the workspace again; the same rows must now be reported missing.
log "negative control: wiping the workspace again"
clear_test_workspace
SEED_MOUNT=(-v "$SEED_TMP:/seed:ro")
orchestrator_py assert-missing --seed-json /seed/seed.json
SEED_MOUNT=()

log "running in-container smoke (backup + verify)"
compose run --rm \
  -e "BACKUP_INCLUDE_FALKORDB=${BACKUP_INCLUDE_FALKORDB}" \
  -v "$ROOT/tests:/integration-tests:ro" \
  backup \
  bash /integration-tests/integration/test_backup_restore_roundtrip.sh

# LUM-1021 — Going back: restore.sh --reset-schema empties the database only after its
# checks pass. A table a newer release added (with a foreign key into the snapshot's
# tables) stops a plain restore, as in the 0.14.0-rc.1 smoke.
log "going back (LUM-1021): a newer release's table, then restore with --reset-schema"
reset_restore() {
  local snap="$1"
  shift
  compose run --rm --no-deps \
    -e RESTORE_SKIP_QUIESCE=1 \
    -e RESTORE_CONFIRM=1 \
    -e RESTORE_SNAPSHOT="$snap" \
    -e "BACKUP_INCLUDE_FALKORDB=${BACKUP_INCLUDE_FALKORDB}" \
    backup \
    /scripts/backup/restore.sh "$snap" "$@" --yes
}
pg_query() {
  compose exec -T postgres psql -v ON_ERROR_STOP=1 -U lumogis -d lumogis -tA -c "$1"
}
pg_query "CREATE TABLE lum1021_newer_release (entity_id UUID REFERENCES entities(entity_id)); INSERT INTO lum1021_newer_release VALUES ('${ENTITY_ID}'::uuid);" >/dev/null
if [[ "$INCLUDE_FALKORDB" == "true" ]]; then
  compose stop falkordb >/dev/null 2>&1 || true
fi

# A wrong snapshot id must leave the database untouched.
if reset_restore 19990101-000000 --reset-schema; then
  log "restore of an unknown snapshot id with --reset-schema succeeded"
  exit 1
fi
newer_rows="$(pg_query "SELECT count(*) FROM lum1021_newer_release")"
if [[ "$newer_rows" != "1" ]]; then
  log "a refused --reset-schema restore changed the database (lum1021_newer_release rows=${newer_rows:-none})"
  exit 1
fi

# Control: without the flag the newer table must stop the restore; otherwise the
# --reset-schema proof below would prove nothing.
# leaves a mixed schema; the --reset-schema restore must follow — do not move this after it
if reset_restore "$latest"; then
  log "control did not reproduce the newer-table failure; the reset-schema proof below would prove nothing"
  exit 1
fi

if ! reset_restore "$latest" --reset-schema; then
  log "restore with --reset-schema failed for ${latest}"
  exit 1
fi
newer_gone="$(pg_query "SELECT to_regclass('public.lum1021_newer_release') IS NULL")"
entity_count_reset="$(pg_query "SELECT count(*) FROM entities WHERE entity_id = '${ENTITY_ID}'::uuid")"
trgm_count="$(pg_query "SELECT count(*) FROM pg_extension WHERE extname = 'pg_trgm'")"
qdrant_count_reset="$(qdrant_point_count "$COLLECTION")"
if [[ "$newer_gone" != "t" || "$entity_count_reset" != "1" || "$trgm_count" != "1" || "$qdrant_count_reset" != "1" ]]; then
  log "assertion failed after --reset-schema restore (newer table gone=${newer_gone}, entities=${entity_count_reset}, pg_trgm=${trgm_count}, qdrant=${qdrant_count_reset})"
  exit 1
fi
if [[ "$INCLUDE_FALKORDB" == "true" ]]; then
  up_wait falkordb
  graph_reset="$(falkor_graph_read_name)" || exit 1
  if ! grep -Fq "$ENTITY_NAME" <<<"$graph_reset"; then
    log "falkordb assertion failed after --reset-schema restore — graph read did not return entity name"
    log "graph response: ${graph_reset}"
    exit 1
  fi
fi
log "ok — --reset-schema: a bad id leaves the database untouched; a newer table is removed and the snapshot restored"

if [[ "$INCLUDE_FALKORDB" == "true" ]]; then
  log "ok — full DR volume-wipe round-trip passed (postgres + qdrant + falkordb)"
else
  log "ok — DR volume-wipe round-trip passed (postgres + qdrant; falkordb overlay absent)"
fi
