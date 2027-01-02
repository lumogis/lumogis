#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Regression (LUM-1021): going back to an older release must never touch the database
# before the restore's checks pass. Runs the real scripts/backup/restore.sh with stub
# psql, pg_restore, curl and redis-cli first on PATH; each stub logs its argv to
# calls.log. "psql never called" means no psql line in calls.log.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RESTORE="${REPO_ROOT}/scripts/backup/restore.sh"
VERIFY="${REPO_ROOT}/scripts/backup/verify.sh"
# The last commit whose restore.sh predates --reset-schema (U18).
PRE_FLAG_COMMIT="ff9092b6"
PRE_FLAG_USAGE="Usage: restore.sh <snapshot-dir> [--yes]"
RESET_SQL="SET lock_timeout = '30s'; SET client_min_messages = warning; DROP SCHEMA public CASCADE; CREATE SCHEMA public;"

for tool in jq realpath sha256sum flock; do
  command -v "$tool" >/dev/null || { echo "test_backup_restore_reset_schema: needs $tool" >&2; exit 1; }
done

failures=0
fail() {
  echo "FAIL: [$case_name] $*" >&2
  failures=$((failures + 1))
}

root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT

# --- stubs: log argv, behave according to marker files in $STUB_WORK ---
bin="$root/bin"
mkdir -p "$bin"
cat >"$bin/psql" <<'EOF'
#!/usr/bin/env bash
printf 'psql %s\n' "$*" >>"$STUB_WORK/calls.log"
[[ -e "$STUB_WORK/psql_fail" ]] && exit 3
exit 0
EOF
cat >"$bin/pg_restore" <<'EOF'
#!/usr/bin/env bash
printf 'pg_restore %s\n' "$*" >>"$STUB_WORK/calls.log"
case "${1:-}" in
  --list) [[ -e "$STUB_WORK/dump_bad" ]] && exit 1 ;;
  --clean) [[ -e "$STUB_WORK/restore_bad" ]] && exit 1 ;;
esac
exit 0
EOF
cat >"$bin/curl" <<'EOF'
#!/usr/bin/env bash
printf 'curl %s\n' "$*" >>"$STUB_WORK/calls.log"
[[ -e "$STUB_WORK/healthz_up" ]] && exit 0
exit 22
EOF
cat >"$bin/redis-cli" <<'EOF'
#!/usr/bin/env bash
printf 'redis-cli %s\n' "$*" >>"$STUB_WORK/calls.log"
if [[ -e "$STUB_WORK/falkor_up" ]]; then echo PONG; exit 0; fi
echo "Could not connect to Redis" >&2
exit 1
EOF
chmod +x "$bin"/*
export PATH="$bin:$PATH"

# --- per-case fresh work dir and pinned environment ---
case_name=""
work=""
new_case() {
  case_name="$1"
  work="$root/$1"
  mkdir -p "$work/backups/snapshots" "$work/workspace"
  : >"$work/calls.log"
  export STUB_WORK="$work"
  # Pinned, not inherited: a developer shell or a sourced .env can export these.
  export BACKUP_DIR="$work/backups"
  export POSTGRES_PASSWORD=x POSTGRES_HOST=postgres POSTGRES_USER=lumogis POSTGRES_DB=lumogis
  export ORCHESTRATOR_URL=http://orchestrator:8000 LUMOGIS_WEB_URL=http://lumogis-web
  export QDRANT_URL=http://qdrant:6333 FALKORDB_HOST=falkordb FALKORDB_PORT=6379
  export WORKSPACE_PATH="$work/workspace" FALKORDB_DATA_DIR="$work/falkor"
  unset RESTORE_SKIP_QUIESCE RESTORE_CONFIRM RESTORE_SNAPSHOT
}

# mksnap <id> [no-manifest|empty-dump|falkor|bad-sha|no-sha]
mksnap() {
  local id="$1" variant="${2:-}"
  local dir="$BACKUP_DIR/snapshots/$id"
  mkdir -p "$dir"
  if [[ "$variant" == "empty-dump" ]]; then
    : >"$dir/postgres.dump"
  else
    printf 'PGDMP fake dump for %s\n' "$id" >"$dir/postgres.dump"
  fi
  [[ "$variant" == "no-manifest" ]] && return 0
  local sha falkor
  sha="$(sha256sum "$dir/postgres.dump" | awk '{print $1}')"
  [[ "$variant" == "bad-sha" ]] && sha="$(printf '0%.0s' {1..64})"
  falkor='{"skipped": true}'
  if [[ "$variant" == "falkor" ]]; then
    mkdir -p "$dir/falkordb"
    printf 'REDIS0011' >"$dir/falkordb/dump.rdb"
    falkor='{"skipped": false, "file": "falkordb/dump.rdb"}'
  fi
  jq -n --arg sha "$sha" --argjson falkor "$falkor" --arg variant "$variant" '{
      schema_version: 2,
      lumogis_version: "0.13.1",
      stores: {
        postgres: (if $variant == "no-sha" then {file: "postgres.dump"} else {file: "postgres.dump", sha256: $sha} end),
        qdrant: {collections: []},
        falkordb: $falkor
      }
    }' >"$dir/manifest.json"
}

rc=0
run() {
  set +e
  "$@" >"$work/out" 2>"$work/err"
  rc=$?
  set -e
}
restore() { run bash "$RESTORE" "$@"; }

expect_rc() { [[ "$rc" == "$1" ]] || fail "exit $rc, want $1; stderr: $(cat "$work/err")"; }
expect_err() { grep -qF -- "$1" "$work/err" || fail "stderr lacks '$1': $(cat "$work/err")"; }
expect_err_line() { grep -qxF -- "$1" "$work/err" || fail "stderr lacks the line '$1': $(cat "$work/err")"; }
no_psql() { ! grep -q '^psql ' "$work/calls.log" || fail "psql was called: $(grep '^psql ' "$work/calls.log")"; }
called() { grep -qF -- "$1" "$work/calls.log" || fail "not called: $1"; }
not_called() { ! grep -qF -- "$1" "$work/calls.log" || fail "called: $1"; }
# line number of the first calls.log line containing $1 (0 if none)
log_at() { local n; n="$(grep -nF -m1 -- "$1" "$work/calls.log" | cut -d: -f1)"; echo "${n:-0}"; }
err_at() { local n; n="$(grep -nF -m1 -- "$1" "$work/err" | cut -d: -f1)"; echo "${n:-0}"; }
in_order() { # in_order <a> <b> <c> (line numbers, all > 0, strictly increasing)
  local prev=0 n
  for n in "$@"; do
    if (( n <= prev )); then fail "out of order or missing: $*"; return; fi
    prev=$n
  done
}

# U1 unknown id
new_case u1
restore 20990101-000000 --reset-schema --yes
expect_rc 1; expect_err "snapshot not found"; no_psql; not_called "pg_restore"

# U2 path outside the backups root
new_case u2
mkdir -p "$work/elsewhere/snap"
printf 'x' >"$work/elsewhere/snap/postgres.dump"
printf '{}' >"$work/elsewhere/snap/manifest.json"
restore "$work/elsewhere/snap" --reset-schema --yes
[[ "$rc" != 0 ]] || fail "exit 0 for a path outside the root"
expect_err "snapshot path outside backups root"; no_psql

# U3 missing manifest
new_case u3
mksnap 20261120-100000 no-manifest
restore 20261120-100000 --reset-schema --yes
expect_rc 1; expect_err "manifest.json missing"; no_psql

# U4 empty dump
new_case u4
mksnap 20261120-100000 empty-dump
restore 20261120-100000 --reset-schema --yes
expect_rc 1; expect_err "postgres.dump missing or empty — nothing was changed"; no_psql; not_called "pg_restore"

# U5 unreadable dump
new_case u5
mksnap 20261120-100000
touch "$work/dump_bad"
restore 20261120-100000 --reset-schema --yes
expect_rc 1; expect_err "pg_restore --list failed on postgres.dump — nothing was changed"
called "pg_restore --list"; not_called "pg_restore --clean"; no_psql

# U6 orchestrator answering /healthz
new_case u6
mksnap 20261120-100000
touch "$work/healthz_up"
restore 20261120-100000 --reset-schema --yes
expect_rc 2; expect_err "stop orchestrator before restore"; no_psql; not_called "pg_restore --clean"

# U7 FalkorDB running, dump in snapshot, data dir mounted
new_case u7
mksnap 20261120-100000 falkor
mkdir -p "$FALKORDB_DATA_DIR"
touch "$work/falkor_up"
restore 20261120-100000 --reset-schema --yes
expect_rc 2; expect_err "stop falkordb before restore"; no_psql; not_called "pg_restore --clean"

# U8 happy path with the flag
new_case u8
mksnap 20261120-100000
restore 20261120-100000 --reset-schema --yes
expect_rc 0
in_order "$(log_at "pg_restore --list")" "$(log_at "$RESET_SQL")" "$(log_at "pg_restore --clean --if-exists")"
psql_line="$(grep '^psql ' "$work/calls.log" || true)"
for want in "-v ON_ERROR_STOP=1" "-h postgres" "-d lumogis" "lock_timeout"; do
  [[ "$psql_line" == *"$want"* ]] || fail "psql argv lacks '$want': $psql_line"
done
expect_err_line "[backup] restoring 20261120-100000 (taken by Lumogis 0.13.1, manifest schema 2)"
in_order "$(err_at "[backup] restoring 20261120-100000")" "$(err_at "emptying the database")" "$(err_at "do not interrupt it")"

# U9 no flag: the normal restore is unchanged
new_case u9
mksnap 20261120-100000
restore 20261120-100000 --yes
expect_rc 0; no_psql; called "pg_restore --clean --if-exists"

# U10 the reset fails
new_case u10
mksnap 20261120-100000
touch "$work/psql_fail"
restore 20261120-100000 --reset-schema --yes
expect_rc 1; expect_err "could not empty the database; it is unchanged"; not_called "pg_restore --clean"

# U11 pg_restore fails after the reset
new_case u11
mksnap 20261120-100000
touch "$work/restore_bad"
restore 20261120-100000 --reset-schema --yes
expect_rc 1
expect_err "the database was emptied first (--reset-schema): restore the snapshot you took before going back the same way"

# U12 usage
new_case u12
restore --help
expect_rc 2; expect_err "[--reset-schema]"
mksnap 20261120-100000
restore a b --yes
expect_rc 2; no_psql

# U13 RESTORE_CONFIRM + RESTORE_SNAPSHOT instead of --yes
new_case u13
mksnap 20261120-100000
run env RESTORE_CONFIRM=1 RESTORE_SNAPSHOT=20261120-100000 bash "$RESTORE" 20261120-100000 --reset-schema
expect_rc 0; called "$RESET_SQL"
: >"$work/calls.log"
restore 20261120-100000 --reset-schema
expect_rc 2; no_psql

# U14 checksum mismatch: stops before --list and before any reset
new_case u14
mksnap 20261120-100000 bad-sha
restore 20261120-100000 --reset-schema --yes
expect_rc 1; expect_err "postgres.dump does not match the checksum in manifest.json — nothing was changed"
no_psql; not_called "pg_restore"

# U15 manifest without a checksum: warn, --list only, then go on
new_case u15
mksnap 20261120-100000 no-sha
restore 20261120-100000 --reset-schema --yes
expect_rc 0; expect_err "records no checksum for postgres.dump"
in_order "$(log_at "pg_restore --list")" "$(log_at "$RESET_SQL")" "$(log_at "pg_restore --clean")"

# U16 backup lock held (flock locks belong to the open file description, so the
# child's flock -n on its own descriptor of the same file fails)
new_case u16
mksnap 20261120-100000
exec 8>"$BACKUP_DIR/.backup.lock"
flock -n 8
restore 20261120-100000 --reset-schema --yes
expect_rc 2; expect_err "a backup is running"; no_psql; not_called "pg_restore --clean"
: >"$work/calls.log"
run env RESTORE_SKIP_QUIESCE=1 bash "$RESTORE" 20261120-100000 --reset-schema --yes
expect_rc 2; expect_err "a backup is running"; no_psql; not_called "pg_restore --clean"
exec 8>&-

# U16b the lock file cannot be opened: refused too, and not blamed on a running backup
new_case u16b
mksnap 20261120-100000
mkdir "$BACKUP_DIR/.backup.lock"
restore 20261120-100000 --reset-schema --yes
expect_rc 2; expect_err "the backup lock cannot be taken"; no_psql; not_called "pg_restore --clean"
if grep -qF "a backup is running" "$work/err"; then fail "says a backup is running"; fi

# U17 verify.sh keeps its messages (the moved dump check, second caller)
for variant in empty-dump:"postgres.dump missing or empty" \
  dump_bad:"pg_restore --list failed on postgres.dump" \
  bad-sha:"postgres.dump does not match the checksum in manifest.json"; do
  new_case "u17-${variant%%:*}"
  if [[ "${variant%%:*}" == "dump_bad" ]]; then
    mksnap 20261120-100000
    touch "$work/dump_bad"
  else
    mksnap 20261120-100000 "${variant%%:*}"
  fi
  run bash "$VERIFY" "$BACKUP_DIR/snapshots/20261120-100000"
  expect_rc 1; expect_err_line "${variant#*:}"
done

# U18 a restore.sh from before the flag answers with the Usage line the doc quotes
new_case u18
if git -C "$REPO_ROOT" cat-file -e "${PRE_FLAG_COMMIT}^{commit}" 2>/dev/null; then
  mkdir -p "$work/old"
  git -C "$REPO_ROOT" archive "$PRE_FLAG_COMMIT" scripts/backup | tar -x -C "$work/old"
  mksnap 20261120-100000
  run bash "$work/old/scripts/backup/restore.sh" 20261120-100000 --reset-schema --yes
  expect_rc 2
  [[ "$(head -n1 "$work/err")" == "$PRE_FLAG_USAGE" ]] || fail "first stderr line: $(head -n1 "$work/err")"
  no_psql
elif [[ -n "${CI:-}" && "${GITHUB_REPOSITORY:-}" != "lumogis/lumogis" ]]; then
  # Private CI checks out full history (ci.yml fetch-depth: 0), so a skip there would hide
  # the check. The public export has its own commit hashes and never holds this one.
  fail "${PRE_FLAG_COMMIT} not in this clone (CI checks out full history)"
else
  echo "SKIP U18: ${PRE_FLAG_COMMIT} not in this clone"
fi

# U19/U20 a snapshot with a graph, on an install with and without the graph files
add_files() { # add_files <id>: one workspace file in the snapshot
  local dir="$BACKUP_DIR/snapshots/$1"
  mkdir -p "$dir/files/workspace/uploads"
  printf 'from the snapshot' >"$dir/files/workspace/uploads/a.txt"
  (cd "$dir/files/workspace" && sha256sum uploads/a.txt) >"$dir/files.list"
  jq '.stores.files = {dir: "files/workspace", list: "files.list", file_count: 1, bytes: 17, excludes: []}' \
    "$dir/manifest.json" >"$dir/manifest.new"
  mv "$dir/manifest.new" "$dir/manifest.json"
}
graph_warning="this snapshot holds a knowledge graph, but this install has no graph files"
if [[ -d /falkordb-data ]]; then
  echo "SKIP U19: /falkordb-data exists on this host"
else
  new_case u19
  mksnap 20261120-100000 falkor
  add_files 20261120-100000
  touch "$work/falkor_up"
  restore 20261120-100000 --yes
  expect_rc 0; expect_err "$graph_warning"; expect_err "restore complete"
  [[ "$(cat "$WORKSPACE_PATH/uploads/a.txt" 2>/dev/null)" == "from the snapshot" ]] || fail "files not restored"
fi

new_case u20
mksnap 20261120-100000 falkor
add_files 20261120-100000
mkdir -p "$FALKORDB_DATA_DIR"
restore 20261120-100000 --yes
expect_rc 0
[[ "$(cat "$FALKORDB_DATA_DIR/dump.rdb" 2>/dev/null)" == "REDIS0011" ]] || fail "graph dump not copied"
[[ -f "$WORKSPACE_PATH/uploads/a.txt" ]] || fail "files not restored"
! grep -qF -- "$graph_warning" "$work/err" || fail "warned although the graph files are there"

if ((failures > 0)); then
  echo "test_backup_restore_reset_schema: $failures failure(s)" >&2
  exit 1
fi
echo "test_backup_restore_reset_schema: ok"
