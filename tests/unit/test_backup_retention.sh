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

test_retention_keeps_seven_daily_and_four_weekly
test_prune_preserves_failed_and_orphan_dirs
test_prune_clears_leftover_tmp_and_prunes
test_prune_leaves_everything_while_lock_held

if (( failures > 0 )); then
  echo "test_backup_retention: $failures failure(s)" >&2
  exit 1
fi

echo "test_backup_retention: OK"
