#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# LUM-1226: the scheduled backup runs, and a failed one is a failed job. Runs the real
# docker/backup/entrypoint.sh with a stub supercronic (BACKUP_CRON_FILE points at a
# temp file) and the real scripts/backup/backup.sh scheduled with stub psql, pg_dump,
# rm and flock first on PATH.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENTRYPOINT="${REPO_ROOT}/docker/backup/entrypoint.sh"
BACKUP_SH="${REPO_ROOT}/scripts/backup/backup.sh"
BASH_BIN="$(command -v bash)"

for tool in jq flock find; do
  command -v "$tool" >/dev/null || { echo "test_backup_schedule: needs $tool" >&2; exit 1; }
done
[[ -f /usr/share/zoneinfo/Australia/Brisbane ]] || { echo "test_backup_schedule: needs tzdata" >&2; exit 1; }

failures=0
case_name=""
fail() {
  echo "FAIL: [$case_name] $*" >&2
  failures=$((failures + 1))
}

root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT

bin="$root/bin"
mkdir -p "$bin" "$root/rmfail"
cat >"$bin/supercronic" <<'STUB'
#!/usr/bin/env bash
printf 'supercronic %s\n' "$*"
STUB
# No data_folder_marks table yet, so the data folder check passes.
cat >"$bin/psql" <<'STUB'
#!/usr/bin/env bash
case "$*" in *to_regclass*) echo f ;; esac
exit 0
STUB
cat >"$bin/pg_dump" <<'STUB'
#!/usr/bin/env bash
exit 1
STUB
printf '#!/usr/bin/env bash\nexit 1\n' >"$root/rmfail/rm"
chmod +x "$bin"/* "$root/rmfail/rm"
export PATH="$bin:$PATH"

work=""
new_case() {
  case_name="$1"
  work="$root/$1"
  mkdir -p "$work/ws" "$work/bk"
  export BACKUP_CRON_FILE="$work/crontab"
  export WORKSPACE_PATH="$work/ws" BACKUP_DIR="$work/bk"
  export POSTGRES_PASSWORD=sekret QDRANT_URL=http://qdrant:6333
  unset TZ BACKUP_ENABLED BACKUP_SCHEDULE_CRON BACKUP_KEEP_DAILY BACKUP_KEEP_WEEKLY
}

rc=0
run() {
  set +e
  "$@" >"$work/out" 2>"$work/err"
  rc=$?
  set -e
}
start() { run "$BASH_BIN" "$ENTRYPOINT" "$@"; }
scheduled() { run "$BASH_BIN" "$BACKUP_SH" scheduled; }

expect_rc() { [[ "$rc" == "$1" ]] || fail "exit $rc, want $1; stderr: $(cat "$work/err")"; }
expect_err() { grep -qF -- "$1" "$work/err" || fail "stderr lacks '$1': $(cat "$work/err")"; }
no_err() { ! grep -qF -- "$1" "$work/err" || fail "stderr holds '$1': $(cat "$work/err")"; }

job_lines() { grep -vE '^(#|SHELL=|PATH=)' "$BACKUP_CRON_FILE" || true; }
# The one job line, and supercronic started on the file it was written to.
expect_job() {
  expect_rc 0
  [[ "$(job_lines)" == "$1" ]] || fail "job lines '$(job_lines)', want '$1'"
  grep -qxF "supercronic -passthrough-logs $BACKUP_CRON_FILE" "$work/out" || fail "supercronic: $(cat "$work/out")"
}
DEFAULT_JOB='0 3 * * * /scripts/backup/backup.sh scheduled'

# S1 defaults: one job line, no user field
new_case s1
start
expect_job "$DEFAULT_JOB"
[[ "$(job_lines | awk '{print $6}')" != "root" ]] || fail "user field in the job line: $(job_lines)"
expect_err "[backup] nightly backup scheduled: 0 3 * * * (time zone UTC, +0000)"
no_err "WARN"

# S2 the household's schedule
new_case s2
export BACKUP_SCHEDULE_CRON='30 2 * * *'
start
expect_job '30 2 * * * /scripts/backup/backup.sh scheduled'

# S3 the stopgap value: schedule only, and a warning
new_case s3
export BACKUP_SCHEDULE_CRON='0 3 * * * /scripts/backup/backup.sh run;'
start
expect_job "$DEFAULT_JOB"
expect_err '[backup] WARN: BACKUP_SCHEDULE_CRON holds a command; only the schedule "0 3 * * *" is used. Remove the command from .env.'

# S3b the old crontab line: the user field goes too
new_case s3b
export BACKUP_SCHEDULE_CRON='0 3 * * *  root /scripts/backup/backup.sh run; /scripts/backup/backup.sh prune'
start
expect_job "$DEFAULT_JOB"
expect_err 'only the schedule "0 3 * * *" is used'

# S4 only the command: the default schedule
new_case s4
export BACKUP_SCHEDULE_CRON='/scripts/backup/backup.sh run;'
start
expect_job "$DEFAULT_JOB"
expect_err "holds a command"

# S5 backups off, in every word the app reads as off
OFF_WORDS=(false 0 no off FALSE ' Off ')
for i in "${!OFF_WORDS[@]}"; do
  new_case "s5-$i"
  export BACKUP_ENABLED="${OFF_WORDS[$i]}"
  start
  expect_job ""
  expect_err "[backup] BACKUP_ENABLED=false: no scheduled backups"
done
# ... and nothing else is off
new_case s5-on
export BACKUP_ENABLED='o ff'
start
expect_job "$DEFAULT_JOB"

# S6 arguments are run, no crontab is written
new_case s6
start echo hi
expect_rc 0
[[ "$(cat "$work/out")" == "hi" ]] || fail "output: $(cat "$work/out")"
[[ ! -e "$BACKUP_CRON_FILE" ]] || fail "crontab written"

# Three good snapshots; with these keep numbers a prune leaves the two newest.
plant_snapshots() {
  local n
  for n in 1 2 3; do
    mkdir -p "$BACKUP_DIR/snapshots/2026110${n}-030000"
    printf '{"verify_status":"ok"}' >"$BACKUP_DIR/snapshots/2026110${n}-030000/manifest.json"
  done
  export BACKUP_KEEP_DAILY=2 BACKUP_KEEP_WEEKLY=0
}
expect_snapshots() {
  local n
  n="$(find "$BACKUP_DIR/snapshots" -mindepth 1 -maxdepth 1 -type d ! -name .tmp | wc -l)"
  [[ "$n" == "$1" ]] || fail "$n snapshots, want $1"
}

# S7 a failing backup: its exit code, and the prune still runs
new_case s7
plant_snapshots
scheduled
expect_rc 1
expect_err "pg_dump failed"
expect_err "nightly backup FAILED (exit 1), see the lines above"
expect_snapshots 2

# S8 a run that ends with 0: exit 0, and the prune ran
for i in "${!OFF_WORDS[@]}"; do
  new_case "s8-$i"
  plant_snapshots
  export BACKUP_ENABLED="${OFF_WORDS[$i]}"
  scheduled
  expect_rc 0
  expect_err "BACKUP_ENABLED=false — skipping run"
  expect_snapshots 2
  no_err "FAILED"
done

# S9 a good run and a failing prune
new_case s9
plant_snapshots
export BACKUP_ENABLED=false
run env PATH="$root/rmfail:$PATH" "$BASH_BIN" "$BACKUP_SH" scheduled
expect_rc 1
expect_err "clean-up after the nightly backup failed (exit 1)"
no_err "nightly backup FAILED"

# S11 the lock file cannot be opened: a failure, not "another backup is running"
new_case s11
plant_snapshots
mkdir "$BACKUP_DIR/.backup.lock"
scheduled
expect_rc 1
expect_err "[backup] ERROR: cannot open the backup lock file $BACKUP_DIR/.backup.lock"
expect_err "nightly backup FAILED (exit 1), see the lines above"
no_err "skipping"
no_err "pg_dump failed"
expect_snapshots 3
run "$BASH_BIN" "$BACKUP_SH" prune
expect_rc 1
expect_snapshots 3

# S11b the lock file opens but cannot be locked
new_case s11b
plant_snapshots
mkdir -p "$work/flockfail"
printf '#!/usr/bin/env bash\nexit 65\n' >"$work/flockfail/flock"
chmod +x "$work/flockfail/flock"
run env PATH="$work/flockfail:$PATH" "$BASH_BIN" "$BACKUP_SH" scheduled
expect_rc 1
expect_err "cannot lock the backup lock file $BACKUP_DIR/.backup.lock (flock exit 65)"
no_err "skipping"
expect_snapshots 3

# S12 another process holds the lock: nothing is done, and that is not a failure
new_case s12
plant_snapshots
exec 8>"$BACKUP_DIR/.backup.lock"
flock -n 8
scheduled
exec 8>&-
expect_rc 0
# release-update.sh reads this line.
expect_err "backup lock held at $BACKUP_DIR/.backup.lock — skipping"
no_err "ERROR"
expect_snapshots 3

# S10 time zone
new_case s10a
export TZ=Australia/Brisban
start
expect_job "$DEFAULT_JOB"
expect_err "[backup] WARN: unknown time zone TZ=Australia/Brisban, using UTC. Names look like Australia/Brisbane."
expect_err "(time zone UTC, +0000)"
new_case s10b
export TZ=Australia/Brisbane
start
expect_job "$DEFAULT_JOB"
expect_err "(time zone Australia/Brisbane, +1000)"
no_err "WARN"

if (( failures > 0 )); then
  echo "test_backup_schedule: $failures failure(s)" >&2
  exit 1
fi
echo "test_backup_schedule: all cases passed"
