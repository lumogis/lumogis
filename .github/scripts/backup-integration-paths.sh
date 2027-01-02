#!/usr/bin/env bash
# LUM-486 — decide whether PR CI should run `make compose-test-backup` (lumogis-test-backup DR round-trip).
#
# Positive match (should_run=true on pull_request) if any changed path is:
#   - scripts/backup/**
#   - scripts/integration-backup-roundtrip.sh
#   - tests/integration/seed_backup_roundtrip_data.sh
#   - tests/integration/test_backup_restore_roundtrip.sh
#   - tests/integration/backup_roundtrip_files.py   (LUM-892 file half of the round trip)
#   - tests/unit/test_backup_files.sh
#   - tests/unit/test_backup_schedule.sh
#   - orchestrator/services/{media_storage,backup_status,documents,captures}.py,
#     orchestrator/routes/admin.py and orchestrator/config.py (the round-trip
#     helper calls them; admin.py writes the stop-entities list, LUM-922)
#   - scripts/update/rescue-*.sh (the round trip runs the container rescues)
#   - docker/backup/**
#   - docker-compose.yml
#   - docker-compose.falkordb.yml
#   - tests/compose/docker-compose.backup-roundtrip.yml, tests/compose/docker-compose.backup-roundtrip.falkordb.yml (LUM-1012)
#   - .github/scripts/sweep-stale-ci-stacks.sh and its test (LUM-1012; the lane's sweep and teardown)
#   - config/test.env.example
#   - Makefile
#   - .github/workflows/ci.yml
#   - .github/scripts/backup-integration-paths.sh
#
# Environment: GITHUB_EVENT_NAME, GITHUB_OUTPUT (required). For pull_request:
# BASE_SHA, HEAD_SHA (PR base and head commits). No network.
set -euo pipefail

: "${GITHUB_OUTPUT:?GITHUB_OUTPUT must be set}"
event="${GITHUB_EVENT_NAME:?GITHUB_EVENT_NAME must be set}"

if [[ "$event" == "push" ]]; then
  echo "should_run=true" >>"$GITHUB_OUTPUT"
  exit 0
fi

if [[ "$event" != "pull_request" ]]; then
  echo "backup-integration-paths: unsupported GITHUB_EVENT_NAME=$event" >&2
  exit 1
fi

: "${BASE_SHA:?BASE_SHA must be set for pull_request}"
: "${HEAD_SHA:?HEAD_SHA must be set for pull_request}"

if ! git rev-parse --verify "$BASE_SHA^{commit}" >/dev/null 2>&1; then
  echo "backup-integration-paths: invalid or missing BASE_SHA" >&2
  exit 1
fi
if ! git rev-parse --verify "$HEAD_SHA^{commit}" >/dev/null 2>&1; then
  echo "backup-integration-paths: invalid or missing HEAD_SHA" >&2
  exit 1
fi

# A variable first, so that a failing git fails the script. --no-renames lists the old
# path of a moved file; quotePath=false keeps a non-ASCII name unquoted.
changed="$(git -c core.quotePath=false diff --no-renames --name-only "$BASE_SHA" "$HEAD_SHA")"

should=false
while IFS= read -r file || [[ -n "${file:-}" ]]; do
  [[ -z "${file}" ]] && continue
  if [[ "$file" == scripts/backup/* ]] \
    || [[ "$file" == "scripts/integration-backup-roundtrip.sh" ]] \
    || [[ "$file" == "tests/integration/seed_backup_roundtrip_data.sh" ]] \
    || [[ "$file" == "tests/integration/test_backup_restore_roundtrip.sh" ]] \
    || [[ "$file" == "tests/unit/test_backup_retention.sh" ]] \
    || [[ "$file" == "tests/integration/backup_roundtrip_files.py" ]] \
    || [[ "$file" == "tests/unit/test_backup_files.sh" ]] \
    || [[ "$file" == "tests/unit/test_backup_schedule.sh" ]] \
    || [[ "$file" == "orchestrator/services/media_storage.py" ]] \
    || [[ "$file" == "orchestrator/services/backup_status.py" ]] \
    || [[ "$file" == "orchestrator/services/documents.py" ]] \
    || [[ "$file" == "orchestrator/services/captures.py" ]] \
    || [[ "$file" == "orchestrator/config.py" ]] \
    || [[ "$file" == "orchestrator/routes/admin.py" ]] \
    || [[ "$file" == scripts/update/rescue-*.sh ]] \
    || [[ "$file" == docker/backup/* ]] \
    || [[ "$file" == "docker-compose.yml" ]] \
    || [[ "$file" == "docker-compose.falkordb.yml" ]] \
    || [[ "$file" == "tests/compose/docker-compose.backup-roundtrip.yml" ]] \
    || [[ "$file" == "tests/compose/docker-compose.backup-roundtrip.falkordb.yml" ]] \
    || [[ "$file" == ".github/scripts/sweep-stale-ci-stacks.sh" ]] \
    || [[ "$file" == ".github/scripts/test-sweep-stale-ci-stacks.sh" ]] \
    || [[ "$file" == "config/test.env.example" ]] \
    || [[ "$file" == "Makefile" ]] \
    || [[ "$file" == ".github/workflows/ci.yml" ]] \
    || [[ "$file" == ".github/scripts/backup-integration-paths.sh" ]]; then
    should=true
    break
  fi
done <<<"$changed"

if [[ "$should" == true ]]; then
  echo "should_run=true" >>"$GITHUB_OUTPUT"
else
  echo "should_run=false" >>"$GITHUB_OUTPUT"
fi
