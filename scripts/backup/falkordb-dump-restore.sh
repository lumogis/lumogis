#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# FalkorDB export: a fresh BGSAVE dump, copied (LUM-185).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
source "${SCRIPT_DIR}/lib/common.sh"

FALKOR_HOST="${FALKORDB_HOST:-falkordb}"
FALKOR_PORT="${FALKORDB_PORT:-6379}"
REDIS_CLI=(redis-cli -h "$FALKOR_HOST" -p "$FALKOR_PORT")

cmd="${1:-}"
out="${2:-}"

usage() {
  echo "Usage: falkordb-dump-restore.sh export <output.rdb-path>" >&2
  exit 2
}

export_graph() {
  local dest="$1"
  mkdir -p "$(dirname "$dest")"
  if falkordb_wait_for_bgsave_dump "$dest"; then
    return 0
  fi
  log_error "DUMP fallback: timed out waiting for fresh dump.rdb"
  return 1
}

case "$cmd" in
  export) [[ -n "$out" ]] || usage; export_graph "$out" ;;
  *) usage ;;
esac
