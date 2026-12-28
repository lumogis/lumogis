#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# The `bash -c '…' _ "$LIB"` calls expand $1 in the child shell, on purpose.
# shellcheck disable=SC2016
# LUM-1058: the backup refuses (before the lock, before any write or prune) while Core
# would refuse a data folder it can see, and refuses whenever the check itself cannot
# run (default-deny). Runs the real scripts/backup/backup.sh and lib/marks.sh with stub
# psql and pg_dump first on PATH. Parity of the marker rule with Core's _evaluate is
# held by tests/unit/fixtures/marker_rule_cases.json (also run by
# orchestrator/tests/test_marker_rule_cases.py); the case table runs here as D17.
#
# Parity comment: _evaluate (orchestrator/services/data_folders.py) branches mirrored
# in lib/marks.sh: damaged; valid+row match -> ok; valid+row mismatch -> backups
# adopt (ok) or foreign; absent+row -> backups re-mark when it holds snapshots (ok)
# or missing; valid+no row -> backups adopt (ok) or foreign; absent+no row -> ok
# (first mark). Not mirrored: looks_lost, unwritable, oserror.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LIB="${REPO_ROOT}/scripts/backup/lib"
BACKUP_SH="${REPO_ROOT}/scripts/backup/backup.sh"
CASES="${REPO_ROOT}/tests/unit/fixtures/marker_rule_cases.json"

for tool in jq flock find cat; do
  command -v "$tool" >/dev/null || { echo "test_backup_marks: needs $tool" >&2; exit 1; }
done
REAL_JQ="$(command -v jq)"
REAL_FIND="$(command -v find)"
REAL_CAT="$(command -v cat)"
BASH_BIN="$(command -v bash)"

failures=0
case_name=""
fail() {
  echo "FAIL: [$case_name] $*" >&2
  failures=$((failures + 1))
}

root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT

bin="$root/bin"
mkdir -p "$bin"
cat >"$bin/psql" <<'STUB'
#!/usr/bin/env bash
printf 'psql %s\n' "$*" >>"$STUB_WORK/calls.log"
printf 'env PGCONNECT_TIMEOUT=%s PGOPTIONS=%s\n' "${PGCONNECT_TIMEOUT:-}" "${PGOPTIONS:-}" >>"$STUB_WORK/calls.log"
[[ -e "$STUB_WORK/psql_fail" ]] && exit 2
case "$*" in
  *to_regclass*) [[ -e "$STUB_WORK/table" ]] && cat "$STUB_WORK/table"; exit 0 ;;
  *data_folder_marks*)
    [[ -e "$STUB_WORK/psql_fail2" ]] && exit 2
    [[ -e "$STUB_WORK/marks" ]] && cat "$STUB_WORK/marks"
    exit 0 ;;
esac
exit 0
STUB
cat >"$bin/pg_dump" <<'STUB'
#!/usr/bin/env bash
printf 'pg_dump %s\n' "$*" >>"$STUB_WORK/calls.log"
exit 1
STUB
cat >"$bin/jq" <<STUB
#!/usr/bin/env bash
[[ -e "\$STUB_WORK/jq_fail" ]] && exit 5
exec "$REAL_JQ" "\$@"
STUB
cat >"$bin/find" <<STUB
#!/usr/bin/env bash
[[ -e "\$STUB_WORK/find_fail" ]] && exit 5
exec "$REAL_FIND" "\$@"
STUB
chmod +x "$bin"/*
# A PATH with no jq: psql stub, find and cat only.
nojq="$root/nojq"
mkdir -p "$nojq"
ln -s "$bin/psql" "$nojq/psql"
ln -s "$REAL_FIND" "$nojq/find"
ln -s "$REAL_CAT" "$nojq/cat"
export PATH="$bin:$PATH"

A="11111111-1111-4111-8111-111111111111"
B="22222222-2222-4222-8222-222222222222"
WS_PATH="/workspace"

work=""
new_case() {
  case_name="$1"
  work="$root/$1"
  mkdir -p "$work/ws" "$work/bk"
  : >"$work/calls.log"
  export STUB_WORK="$work"
  export WORKSPACE_PATH="$work/ws" BACKUP_DIR="$work/bk"
  export POSTGRES_PASSWORD=sekret POSTGRES_HOST=postgres POSTGRES_USER=lumogis POSTGRES_DB=lumogis
  export QDRANT_URL=http://qdrant:6333
  unset BACKUP_KEEP_DAILY BACKUP_KEEP_WEEKLY
  printf 't' >"$work/table"
  : >"$work/marks"
}

# marker <dir> <folder> <mark_id> | marker <dir> damaged
marker() {
  mkdir -p "$1"
  if [[ "$2" == "damaged" ]]; then
    printf '{not json' >"$1/.lumogis-folder"
  else
    printf '{"folder":"%s","mark_id":"%s","marked_at":"2026-12-01T00:00:00+00:00","note":"x"}' "$2" "$3" >"$1/.lumogis-folder"
  fi
}
# row <folder_id> <mark_id> <path>
row() { printf '%s\t%s\t%s\n' "$1" "$2" "$3" >>"$work/marks"; }

rc=0
run() {
  set +e
  "$@" >"$work/out" 2>"$work/err"
  rc=$?
  set -e
}
check() {
  run "$BASH_BIN" -c 'source "$1/common.sh"; source "$1/files.sh"; source "$1/marks.sh"; marks_check_data_folders' _ "$LIB"
}
backup_run() { run "$BASH_BIN" "$BACKUP_SH" run; }
backup_prune() { run "$BASH_BIN" "$BACKUP_SH" prune; }

expect_rc() { [[ "$rc" == "$1" ]] || fail "exit $rc, want $1; stderr: $(cat "$work/err")"; }
expect_err() { grep -qF -- "$1" "$work/err" || fail "stderr lacks '$1': $(cat "$work/err")"; }
called() { grep -qF -- "$1" "$work/calls.log" || fail "not called: $1"; }
not_called() { ! grep -qF -- "$1" "$work/calls.log" || fail "called: $1"; }
# A refused run writes nothing: no lock, no snapshots folder, no pg_dump.
nothing_written() {
  [[ ! -e "$BACKUP_DIR/.backup.lock" ]] || fail "lock file was created"
  [[ ! -d "$BACKUP_DIR/snapshots" || -z "$(ls -A "$BACKUP_DIR/snapshots" 2>/dev/null)" ]] || [[ "${KEEP_SNAPSHOTS:-}" == 1 ]] || fail "snapshots folder was written"
  not_called "pg_dump"
}
refused_by_backup() { # backup run refuses: exit 1, nothing written
  backup_run
  expect_rc 1
  nothing_written
}

# D1 no table
new_case d1
printf 'f' >"$work/table"
check; expect_rc 0; expect_err "no data_folder_marks table yet"

# D2 table, no rows, no markers
new_case d2
check; expect_rc 0

# D3 workspace row + matching marker: the check lets it through
new_case d3
row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace "$A"
check; expect_rc 0
backup_run; expect_rc 1; expect_err "pg_dump failed"; called "pg_dump"

# D4 workspace row, marker absent
new_case d4
row workspace "$A" "$WS_PATH"
check; expect_rc 1; expect_err "workspace folder"; expect_err "is gone"
refused_by_backup; expect_err "backup refused"

# D5 workspace marker with another mark id
new_case d5
row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace "$B"
check; expect_rc 1; expect_err "different Lumogis database"

# D6 marker present, no workspace row
new_case d6
marker "$work/ws" workspace "$A"
check; expect_rc 1; expect_err "different Lumogis database"

# D7 damaged markers
new_case d7a
row workspace "$A" "$WS_PATH"; marker "$work/ws" damaged
check; expect_rc 1; expect_err "is damaged"
new_case d7b
row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace nope
check; expect_rc 1; expect_err "is damaged"
new_case d7c
row workspace "$A" "$WS_PATH"; printf '[1,2]' >"$work/ws/.lumogis-folder"
check; expect_rc 1; expect_err "is damaged"

# D8 marker side upper case, row lower case -> ok
new_case d8
row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace "${A^^}"
check; expect_rc 0

# D9 backups: absent marker + snapshots -> ok; empty -> missing, no lock
new_case d9a
row backups "$A" "/workspace/backups"
mkdir -p "$work/bk/snapshots/20261201-030000"; printf '{}' >"$work/bk/snapshots/20261201-030000/manifest.json"
check; expect_rc 0
new_case d9b
row backups "$A" "/workspace/backups"
check; expect_rc 1; expect_err "backups folder"
refused_by_backup
new_case d9c
row backups "$A" "/workspace/backups"
mkdir -p "$work/bk/snapshots/.tmp/20261201-030000"; printf '{}' >"$work/bk/snapshots/.tmp/20261201-030000/manifest.json"
check; expect_rc 1   # a manifest at depth 3 is not a snapshot

# D10 backups adopt / wrong folder
new_case d10a
row backups "$A" "/workspace/backups"; marker "$work/bk" backups "$B"
check; expect_rc 0
new_case d10b
row backups "$A" "/workspace/backups"; marker "$work/bk" workspace "$A"
check; expect_rc 1; expect_err "different Lumogis database"

# D11 uploads / captures / outside the workspace
new_case d11a
row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace "$A"
row uploads "$B" "/workspace/uploads"; mkdir -p "$work/ws/uploads"
check; expect_rc 1; expect_err "uploads folder"
new_case d11b
row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace "$A"
row captures "$B" "/workspace/captures"; marker "$work/ws/captures" captures "$B"
check; expect_rc 0
new_case d11c
row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace "$A"
row uploads "$B" "/srv/uploads"
check; expect_rc 0; expect_err "outside the workspace"

# D12 no workspace row: W falls back to /workspace
new_case d12
row uploads "$B" "/workspace/uploads"; mkdir -p "$work/ws/uploads"
check; expect_rc 1; expect_err "uploads folder"

# D13 psql fails
new_case d13
touch "$work/psql_fail"
check; expect_rc 2; expect_err "could not read the data folder marks"
refused_by_backup; expect_err "could not read the data folder marks"

# D14 odd row paths
new_case d14a
row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace "$A"
row uploads "$B" "/workspace/../etc"; row captures "$B" "/workspace//x"
check; expect_rc 0; expect_err "not checked"
new_case d14b
row uploads "$B" "workspace/uploads"
check; expect_rc 2

# D15 the password never reaches an argv
new_case d15
row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace "$A"
check; expect_rc 0
! grep -q sekret "$work/calls.log" || fail "password in calls.log"
! grep -q sekret "$work/err" || fail "password in stderr"

# D16 prune refuses in the D4 state and keeps every snapshot; a passing state prunes
plant_snapshots() {
  local n
  for n in 1 2 3 4 5; do
    mkdir -p "$BACKUP_DIR/snapshots/2026110${n}-030000"
    printf '{"verify_status":"ok"}' >"$BACKUP_DIR/snapshots/2026110${n}-030000/manifest.json"
  done
}
new_case d16a
row workspace "$A" "$WS_PATH"
plant_snapshots; export BACKUP_KEEP_DAILY=1 BACKUP_KEEP_WEEKLY=0
backup_prune; expect_rc 1; expect_err "Nothing was backed up or pruned"
[[ "$(find "$BACKUP_DIR/snapshots" -mindepth 1 -maxdepth 1 | wc -l)" == 5 ]] || fail "prune deleted snapshots while refused"
new_case d16b   # control: the same snapshots are pruned when the check passes
row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace "$A"
plant_snapshots; export BACKUP_KEEP_DAILY=1 BACKUP_KEEP_WEEKLY=0
backup_prune; expect_rc 0
[[ "$(find "$BACKUP_DIR/snapshots" -mindepth 1 -maxdepth 1 | wc -l)" -lt 5 ]] || fail "control: prune did not delete anything"

# D18 stale rows are not checked
new_case d18
row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace "$A"
row inbox "$B" "/workspace/inbox"; row uploads "$B" "/workspace"
check; expect_rc 0

# D19 a marker jq cannot parse still ends in the refusal lines, not jq's exit code
new_case d19
row workspace "$A" "$WS_PATH"; marker "$work/ws" damaged
backup_run; expect_rc 1; expect_err "is damaged"; expect_err "backup refused"; nothing_written

# D20 unexpected psql answers (psql exits 0)
unexpected() { # <case> <table-bytes> [marks-line]
  new_case "$1"
  printf '%s' "$2" >"$work/table"
  [[ -n "${3:-}" ]] && printf '%s\n' "$3" >"$work/marks"
  check; expect_rc 2
  refused_by_backup
}
unexpected d20a ""
unexpected d20b "ERROR"
unexpected d20c "true"
new_case d20d   # t + CR is t
printf 't\r' >"$work/table"; check; expect_rc 0
unexpected d20e t "$(printf 'workspace\t%s' "$A")"
unexpected d20f t "$(printf 'workspace\t%s\t/workspace\textra' "$A")"
unexpected d20g t "$(printf 'bogus\t%s\t/workspace' "$A")"
unexpected d20h t "$(printf 'workspace\tnope\t/workspace')"
unexpected d20i t "$(printf 'workspace\t%s\t' "$A")"

# D21 failure injection in a state that would otherwise pass
d21_state() {
  new_case "$1"
  row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace "$A"
  mkdir -p "$work/bk/snapshots/20261201-030000"
  printf '{}' >"$work/bk/snapshots/20261201-030000/manifest.json"
  KEEP_SNAPSHOTS=1
}
d21_state d21a; touch "$work/jq_fail"
check; expect_rc 1; expect_err "is damaged"; backup_run; expect_rc 1; not_called "pg_dump"
d21_state d21b; row backups "$B" "/workspace/backups"; rm -f "$work/bk/.lumogis-folder"; touch "$work/find_fail"
check; expect_rc 2; backup_run; expect_rc 1; not_called "pg_dump"; backup_prune; expect_rc 1
d21_state d21c; touch "$work/psql_fail2"
check; expect_rc 2; backup_run; expect_rc 1; not_called "pg_dump"
[[ -f "$BACKUP_DIR/snapshots/20261201-030000/manifest.json" ]] || fail "planted snapshot touched"
[[ ! -e "$BACKUP_DIR/.backup.lock" ]] || fail "lock created"
KEEP_SNAPSHOTS=

# D22 missing settings / tools
new_case d22a
POSTGRES_PASSWORD="" check; expect_rc 2; expect_err "POSTGRES_PASSWORD"
! grep -q "parameter null" "$work/err" || fail "bare shell error"
new_case d22b
( PATH="$nojq"; run "$BASH_BIN" -c 'source "$1/common.sh"; source "$1/files.sh"; source "$1/marks.sh"; marks_check_data_folders' _ "$LIB"; echo "$rc" >"$work/rc22" )
[[ "$(cat "$work/rc22")" == 2 ]] || fail "no jq: rc $(cat "$work/rc22")"

# D23 psql timeouts
new_case d23
row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace "$A"
check; expect_rc 0
grep -q 'PGCONNECT_TIMEOUT=10 PGOPTIONS=-c statement_timeout=10000' "$work/calls.log" || fail "timeouts not set: $(cat "$work/calls.log")"

# D24 the exact call form backup.sh uses, under errexit
new_case d24
touch "$work/find_fail"
row backups "$A" "/workspace/backups"
mkdir -p "$work/bk/snapshots/20261201-030000"
run "$BASH_BIN" -c 'set -euo pipefail; source "$1/common.sh"; source "$1/files.sh"; source "$1/marks.sh"; rc=0; marks_check_data_folders || rc=$?; echo "rc=$rc"' _ "$LIB"
grep -qx 'rc=2' "$work/out" || fail "errexit form: $(cat "$work/out")"

# D25 the leftover of a killed backup is removed before the disk check: this df
# reports no free space for as long as the leftover is there
new_case d25
row workspace "$A" "$WS_PATH"; marker "$work/ws" workspace "$A"
left="$work/bk/snapshots/.tmp/20261201-030000"
mkdir -p "$left" "$work/bin"; echo partial >"$left/postgres.dump"
cat >"$work/bin/df" <<'STUB'
#!/usr/bin/env bash
free=999999999
[[ -e "$BACKUP_DIR/snapshots/.tmp/20261201-030000" ]] && free=0
printf 'header\nfs 1 1 %s 1%% /\n' "$free"
STUB
chmod +x "$work/bin/df"
run env PATH="$work/bin:$(printenv PATH)" "$BASH_BIN" "$BACKUP_SH" run
expect_rc 1; expect_err "removed the leftover"; expect_err "pg_dump failed"
[[ ! -e "$left" ]] || fail "leftover still in .tmp"

# D17 shared case table through marks.sh
n=0
while IFS= read -r c; do
  id="$(jq -r .id <<<"$c")"; fid="$(jq -r .folder_id <<<"$c")"
  new_case "d17-$id"
  dir="$work/ws/$fid"; mkdir -p "$dir"
  m="$(jq -r 'if (.marker|type)=="object" then "obj" else .marker end' <<<"$c")"
  case "$m" in
    obj) marker "$dir" "$(jq -r .marker.folder <<<"$c")" "$(jq -r .marker.mark_id <<<"$c")" ;;
    damaged) marker "$dir" damaged ;;
  esac
  if [[ "$(jq -r .snapshots <<<"$c")" == true ]]; then
    mkdir -p "$dir/snapshots/20261201-030000"; printf '{}' >"$dir/snapshots/20261201-030000/manifest.json"
  fi
  run "$BASH_BIN" -c 'source "$1/common.sh"; source "$1/files.sh"; source "$1/marks.sh"; _marks_evaluate "$2" "$3" "$4"' _ "$LIB" "$fid" "$dir" "$(jq -r '.mark.mark_id // empty' <<<"$c")"
  [[ "$(cat "$work/out")" == "$(jq -r .expect <<<"$c")" ]] || fail "case $id: got '$(cat "$work/out")', want $(jq -r .expect <<<"$c")"
  n=$((n + 1))
done < <(jq -c '.[]' "$CASES")
(( n >= 10 )) || { case_name=d17; fail "only $n cases ran"; }

if (( failures > 0 )); then
  echo "test_backup_marks: $failures failure(s)" >&2
  exit 1
fi
echo "test_backup_marks: all cases passed"
