#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# LUM-1025 — contract tests for run-with-memory-watchdog.sh against fake /proc files.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
WD="$REPO/.github/scripts/run-with-memory-watchdog.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
export WATCHDOG_MEMINFO="$TMP/meminfo" WATCHDOG_PSI="$TMP/psi" GITHUB_STEP_SUMMARY="$TMP/summary"

fail() {
  printf 'test-run-with-memory-watchdog: FAIL: %s\n' "$*" >&2
  [[ -f "$TMP/out" ]] && sed 's/^/  out: /' "$TMP/out" >&2
  exit 1
}
mem() { printf 'MemTotal:        8125440 kB\nMemAvailable:    %s kB\n' "$(($1 * 1024))" >"$WATCHDOG_MEMINFO"; }
psi() { printf 'some avg10=0.00 avg60=0.00 avg300=0.00 total=0\nfull avg10=%s avg60=0.00 avg300=0.00 total=0\n' "$1" >"$WATCHDOG_PSI"; }
run() { set +e; "$WD" --interval 0.2 "$@" >"$TMP/out" 2>&1; rc=$?; set -e; }

# 1. Plenty of memory: the command's own status passes through, and the summary is written.
mem 4000; psi 0.00; : >"$GITHUB_STEP_SUMMARY"
run -- bash -c 'exit 0'
[[ $rc -eq 0 ]] || fail "healthy run: want 0, got $rc"
run -- bash -c 'sleep 0.5; exit 7'
[[ $rc -eq 7 ]] || fail "failing command: want its status 7, got $rc"
grep -q 'lowest available 4000 MB' "$GITHUB_STEP_SUMMARY" || fail "summary missing the lowest reading"

# 2. Memory drops mid-run: trip, run --on-trip, kill the whole process group (grandchild too).
mem 4000; psi 0.00
( sleep 1; mem 300 ) &
run --on-trip "touch '$TMP/tripped'" -- bash -c "sleep 60 & echo \$! >'$TMP/grandchild'; wait"
[[ $rc -eq 3 ]] || fail "low memory: want 3, got $rc"
[[ -f "$TMP/tripped" ]] || fail "--on-trip did not run"
grep -q '::error::memory watchdog stopped the lane' "$TMP/out" || fail "no ::error:: line"
gc="$(cat "$TMP/grandchild")"
if kill -0 "$gc" 2>/dev/null; then kill "$gc"; fail "grandchild $gc survived the trip"; fi
grep -q 'Memory watchdog stopped the lane' "$GITHUB_STEP_SUMMARY" || fail "summary does not say it tripped"

# 3. One low sample is not enough (--samples 3 needs three in a row).
mem 300; psi 0.00
( sleep 0.3; mem 4000 ) &
run --samples 3 -- bash -c 'sleep 1.5'
[[ $rc -eq 0 ]] || fail "single dip: want 0, got $rc"

# 4. Memory pressure alone trips it.
mem 4000; psi 25.50
run -- bash -c 'sleep 60'
[[ $rc -eq 3 ]] || fail "high pressure: want 3, got $rc"
grep -q 'full avg10=25.50' "$TMP/out" || fail "pressure value not reported"

# 5. No PSI file (older kernel) and no MemAvailable line: never trips on missing data.
rm -f "$WATCHDOG_PSI"; printf 'MemTotal: 1 kB\n' >"$WATCHDOG_MEMINFO"
run -- bash -c 'sleep 0.6'
[[ $rc -eq 0 ]] || fail "missing /proc data: want 0, got $rc"

# 6. Usage errors.
run --bogus 1 -- true
[[ $rc -eq 2 ]] || fail "unknown option: want 2, got $rc"
run --interval 1
[[ $rc -eq 2 ]] || fail "no command: want 2, got $rc"

echo "test-run-with-memory-watchdog: OK"
