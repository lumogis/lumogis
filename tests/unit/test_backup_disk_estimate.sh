#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# The free space a backup asks for comes from the databases in the newest good snapshot.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/backup/lib/common.sh
source "${REPO_ROOT}/scripts/backup/lib/common.sh"

failures=0
fail() {
  echo "FAIL: $*" >&2
  failures=$((failures + 1))
}

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
export BACKUP_DIR="$work/backups"

# snap <id> <verify_status> <postgres MiB> <qdrant MiB> <falkordb MiB> (sparse files)
snap() {
  local dir="$BACKUP_DIR/snapshots/$1"
  mkdir -p "$dir/qdrant" "$dir/falkordb" "$dir/files/workspace"
  printf '{"verify_status":"%s"}\n' "$2" >"$dir/manifest.json"
  truncate -s "${3}M" "$dir/postgres.dump"
  truncate -s "${4}M" "$dir/qdrant/docs.snapshot"
  truncate -s "${5}M" "$dir/falkordb/dump.rdb"
  truncate -s 900M "$dir/files/workspace/video.bin"
}

check() { # check <want MiB> <what>
  local got
  got=$(($(estimate_data_usage_bytes) / 1048576))
  [[ "$got" == "$1" ]] || fail "$2: want $1 MiB, got $got MiB"
}

check 320 "no snapshot folder"
mkdir -p "$BACKUP_DIR/snapshots/.tmp"
check 320 "no snapshot"
snap 20261201-030000 ok 10 1 1
check 320 "a small snapshot still asks for the floor"
snap 20261202-030000 ok 300 90 10
check 500 "newest good snapshot; its workspace files are not counted"
snap 20261203-030000 failed 800 1 1
check 500 "a newer failed snapshot is ignored"

if ((failures > 0)); then
  echo "test_backup_disk_estimate: $failures failure(s)" >&2
  exit 1
fi
echo "test_backup_disk_estimate: ok"
