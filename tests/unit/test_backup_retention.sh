#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# LUM-485 — retention prune: 7 daily + 4 ISO weekly; failed/orphan dirs preserved.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/backup/lib/common.sh
source "${REPO_ROOT}/scripts/backup/lib/common.sh"

failures=0

assert_eq() {
  local label="$1"
  local expected="$2"
  local actual="$3"
  if [[ "$expected" != "$actual" ]]; then
    echo "FAIL: $label (expected '$expected', got '$actual')" >&2
    failures=$((failures + 1))
  fi
}

assert_contains() {
  local label="$1"
  local needle="$2"
  local haystack="$3"
  if ! grep -qxF "$needle" <<<"$haystack"; then
    echo "FAIL: $label (missing '$needle')" >&2
    failures=$((failures + 1))
  fi
}

assert_not_contains() {
  local label="$1"
  local needle="$2"
  local haystack="$3"
  if grep -qxF "$needle" <<<"$haystack"; then
    echo "FAIL: $label (unexpected '$needle')" >&2
    failures=$((failures + 1))
  fi
}

test_retention_keeps_seven_daily_and_four_weekly() {
  local -a ids=(
    20250223-120000
    20250222-120000
    20250221-120000
    20250220-120000
    20250219-120000
    20250218-120000
    20250217-120000
    20250216-120000
    20250203-120000
    20250127-120000
    20250120-120000
    20250113-120000
    20250106-120000
    20241230-120000
    20241223-120000
  )
  local protected
  protected="$(compute_protected_snapshot_ids 7 4 "${ids[@]}")"
  local count
  count="$(printf '%s\n' "$protected" | sed '/^$/d' | wc -l)"
  assert_eq "protected count" "11" "$count"
  assert_contains "daily newest" "20250223-120000" "$protected"
  assert_contains "daily oldest of seven" "20250217-120000" "$protected"
  assert_contains "weekly pick (week before cutoff)" "20250216-120000" "$protected"
  assert_contains "weekly pick" "20250203-120000" "$protected"
  assert_contains "weekly pick" "20250127-120000" "$protected"
  assert_contains "weekly pick" "20250120-120000" "$protected"
  assert_not_contains "pruned older week" "20250113-120000" "$protected"
  assert_not_contains "pruned old week" "20250106-120000" "$protected"
  assert_not_contains "pruned extra old" "20241230-120000" "$protected"
  assert_not_contains "pruned extra old" "20241223-120000" "$protected"
}

write_manifest() {
  local dir="$1"
  local status="$2"
  mkdir -p "$dir"
  printf '{"verify_status":"%s"}\n' "$status" >"${dir}/manifest.json"
}

test_prune_preserves_failed_and_orphan_dirs() {
  local root
  root="$(mktemp -d)"
  trap 'rm -rf "$root"' RETURN
  export BACKUP_DIR="$root"
  local snap_root
  snap_root="$(snapshots_dir)"
  mkdir -p "$snap_root"

  write_manifest "${snap_root}/20250223-120000" ok
  write_manifest "${snap_root}/20250222-120000" ok
  write_manifest "${snap_root}/20250221-120000" ok
  write_manifest "${snap_root}/20250220-120000" ok
  write_manifest "${snap_root}/20250219-120000" ok
  write_manifest "${snap_root}/20250218-120000" ok
  write_manifest "${snap_root}/20250217-120000" ok
  write_manifest "${snap_root}/20250216-120000" ok
  write_manifest "${snap_root}/20250203-120000" ok
  write_manifest "${snap_root}/20250127-120000" ok
  write_manifest "${snap_root}/20250120-120000" ok
  write_manifest "${snap_root}/20250113-120000" ok
  write_manifest "${snap_root}/20250106-120000" ok
  write_manifest "${snap_root}/20241230-120000" ok
  write_manifest "${snap_root}/20241223-120000" ok
  write_manifest "${snap_root}/20241220-999999" failed
  mkdir -p "${snap_root}/20241219-orphan"

  prune_snapshots

  [[ -d "${snap_root}/20241220-999999" ]] || {
    echo "FAIL: failed snapshot dir was removed" >&2
    failures=$((failures + 1))
  }
  [[ -d "${snap_root}/20241219-orphan" ]] || {
    echo "FAIL: orphan snapshot dir was removed" >&2
    failures=$((failures + 1))
  }
  [[ ! -d "${snap_root}/20241223-120000" ]] || {
    echo "FAIL: unprotected successful snapshot was retained" >&2
    failures=$((failures + 1))
  }
  [[ -d "${snap_root}/20250217-120000" ]] || {
    echo "FAIL: protected daily snapshot was removed" >&2
    failures=$((failures + 1))
  }
}

# Three good snapshots and, under .tmp, what a backup killed half way leaves.
plant_leftover() {
  local snap_root n
  snap_root="$(snapshots_dir)"
  for n in 1 2 3; do
    write_manifest "${snap_root}/2025022${n}-120000" ok
  done
  mkdir -p "${snap_root}/.tmp/20250224-120000/qdrant"
  echo partial >"${snap_root}/.tmp/20250224-120000/postgres.dump"
  echo partial >"${snap_root}/.tmp/.hidden"
}

test_prune_clears_leftover_tmp_and_prunes() {
  local root
  root="$(mktemp -d)"
  export BACKUP_DIR="$root" BACKUP_KEEP_DAILY=1 BACKUP_KEEP_WEEKLY=0
  local snap_root
  snap_root="$(snapshots_dir)"
  plant_leftover

  prune_snapshots

  assert_eq "leftover: snapshots kept" "20250223-120000" \
    "$(find "$snap_root" -mindepth 1 -maxdepth 1 ! -name .tmp -printf '%f\n' | sort)"
  assert_eq "leftover: .tmp emptied" "" "$(ls -A "${snap_root}/.tmp")"
  unset BACKUP_KEEP_DAILY BACKUP_KEEP_WEEKLY
  rm -rf "$root"
}

test_prune_leaves_everything_while_lock_held() {
  local root
  root="$(mktemp -d)"
  export BACKUP_DIR="$root" BACKUP_KEEP_DAILY=1 BACKUP_KEEP_WEEKLY=0
  plant_leftover
  local before
  before="$(find "$(snapshots_dir)" | sort)"

  # Another process holds the lock; exec keeps it on the one pid we kill.
  (
    exec 8>"$(lock_file_path)"
    flock -n 8
    : >"${root}/locked"
    exec sleep 60
  ) &
  local holder=$! i
  for ((i = 0; i < 100; i++)); do
    [[ -e "${root}/locked" ]] && break
    sleep 0.1
  done
  [[ -e "${root}/locked" ]] || assert_eq "lock holder started" yes no

  prune_snapshots

  assert_eq "lock held: nothing touched" "$before" "$(find "$(snapshots_dir)" | sort)"
  kill "$holder"
  wait "$holder" 2>/dev/null || true
  unset BACKUP_KEEP_DAILY BACKUP_KEEP_WEEKLY
  rm -rf "$root"
}

# LUM-1226: the newest good snapshot that holds the files outlives any number of
# databases-only nights. It is the only protection that is not a count.
write_files_manifest() {
  local dir="$1"
  local files_status="$2"
  mkdir -p "$dir"
  printf '{"verify_status":"ok","stores":{"files":{"status":"%s"}}}\n' "$files_status" >"${dir}/manifest.json"
}

kept_snapshots() {
  find "$(snapshots_dir)" -mindepth 1 -maxdepth 1 ! -name .tmp -printf '%f\n' | LC_ALL=C sort
}

# Args: <files status of 1..3 Nov> <of 4..9 Nov>; prunes with keep 3 daily, 0 weekly.
prune_two_spans() {
  local early="$1" late="$2" n
  export BACKUP_KEEP_DAILY=3 BACKUP_KEEP_WEEKLY=0
  for n in 1 2 3; do
    write_files_manifest "$(snapshots_dir)/2026110${n}-030000" "$early"
  done
  for n in 4 5 6 7 8 9; do
    write_files_manifest "$(snapshots_dir)/2026110${n}-030000" "$late"
  done
  prune_snapshots
  unset BACKUP_KEEP_DAILY BACKUP_KEEP_WEEKLY
}

USUAL=$'20261107-030000\n20261108-030000\n20261109-030000'

test_prune_keeps_newest_snapshot_with_files() {
  local root
  root="$(mktemp -d)"
  export BACKUP_DIR="$root"
  prune_two_spans ok failed
  assert_eq "databases-only nights: the newest with files stays" \
    $'20261103-030000\n'"$USUAL" "$(kept_snapshots)"
  rm -rf "$root"
}

test_prune_count_unchanged_without_any_files_snapshot() {
  local root
  root="$(mktemp -d)"
  export BACKUP_DIR="$root"
  prune_two_spans failed failed
  assert_eq "no files snapshot: the usual number" "$USUAL" "$(kept_snapshots)"
  rm -rf "$root"
}

test_prune_count_unchanged_with_files_every_night() {
  local root
  root="$(mktemp -d)"
  export BACKUP_DIR="$root"
  prune_two_spans ok ok
  assert_eq "files every night: the usual number" "$USUAL" "$(kept_snapshots)"
  rm -rf "$root"
}

# A keep number bash cannot count with must not end in an empty protected set.
# Args: <value> <want result> <want snapshots left>; the value comes in KEEP_VAR.
prune_nine_with() {
  local root rc=0 n
  root="$(mktemp -d)"
  export BACKUP_DIR="$root"
  for n in 1 2 3 4 5 6 7 8 9; do
    write_files_manifest "$(snapshots_dir)/2026110${n}-030000" ok
  done
  # A child: an arithmetic error would end this function, and the test with it.
  (
    export BACKUP_KEEP_DAILY=8 BACKUP_KEEP_WEEKLY=0
    export "${KEEP_VAR}=$1"
    prune_snapshots
  ) || rc=$?
  assert_eq "$KEEP_VAR='$1': result" "$2" "$rc"
  assert_eq "$KEEP_VAR='$1': snapshots left" "$3" "$(kept_snapshots | wc -l)"
  rm -rf "$root"
}

test_prune_with_odd_numbers() {
  local value KEEP_VAR
  KEEP_VAR=BACKUP_KEEP_DAILY
  for value in 08 " 8" "8 " +8; do prune_nine_with "$value" 0 8; done
  for value in 7x -1 "3 4"; do prune_nine_with "$value" 1 9; done
  KEEP_VAR=BACKUP_KEEP_WEEKLY
  prune_nine_with 00 0 8
  prune_nine_with 4x 1 9
  # 08 weekly: the ninth snapshot is in an earlier week, so it is kept.
  prune_nine_with 08 0 9
  # Only a warning depends on this one.
  KEEP_VAR=BACKUP_MAX_FAILED_SNAPSHOTS
  prune_nine_with 3x 0 8
}

# One read per manifest: a disk that fails a later read must not cost the files.
test_prune_reads_each_manifest_once() {
  local root reads
  root="$(mktemp -d)"
  reads="$(mktemp)"
  export BACKUP_DIR="$root"
  (
    eval "real_$(declare -f read_manifest_field)"
    read_manifest_field() {
      grep -qxF "$1" "$reads" && return 0
      echo "$1" >>"$reads"
      real_read_manifest_field "$@"
    }
    prune_two_spans ok failed
  )
  assert_eq "second read fails: the newest with files stays" \
    $'20261103-030000\n'"$USUAL" "$(kept_snapshots)"
  rm -rf "$root" "$reads"
}

test_retention_keeps_seven_daily_and_four_weekly
test_prune_with_odd_numbers
test_prune_reads_each_manifest_once
test_prune_keeps_newest_snapshot_with_files
test_prune_count_unchanged_without_any_files_snapshot
test_prune_count_unchanged_with_files_every_night
test_prune_preserves_failed_and_orphan_dirs
test_prune_clears_leftover_tmp_and_prunes
test_prune_leaves_everything_while_lock_held

if (( failures > 0 )); then
  echo "test_backup_retention: $failures failure(s)" >&2
  exit 1
fi

echo "test_backup_retention: OK"
