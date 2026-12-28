#!/usr/bin/env bash
# LUM-60 / LUM-1011 — decide whether web-e2e CI should run stack + Playwright (path gate).
#
# On push (to dev): should_run=true unconditionally ("push: always runs"). A push never diffs:
#   with cancel-in-progress, a docs-only push that cancels an earlier code push would diff only
#   against that push and leave the code untested. Same as backup-integration-paths.sh.
# On workflow_dispatch: should_run=true unconditionally.
# On pull_request: should_run=true if any changed path matches the contract below. The diff is
#   BASE_SHA..HEAD_SHA, cumulative over the whole PR, so it has no such hole.
# On other events: exit non-zero (parity with security-audit-paths).
#
# Environment: GITHUB_OUTPUT (required), GITHUB_EVENT_NAME, and for pull_request:
# BASE_SHA, HEAD_SHA. No network.
set -euo pipefail

: "${GITHUB_OUTPUT:?GITHUB_OUTPUT must be set}"
event="${GITHUB_EVENT_NAME:?GITHUB_EVENT_NAME must be set}"

if [[ "$event" == "workflow_dispatch" ]]; then
  echo "should_run=true" >>"$GITHUB_OUTPUT"
  exit 0
fi

if [[ "$event" == "push" ]]; then
  echo "web-e2e-paths: push: always runs"
  echo "should_run=true" >>"$GITHUB_OUTPUT"
  exit 0
fi

if [[ "$event" != "pull_request" ]]; then
  echo "web-e2e-paths: unsupported GITHUB_EVENT_NAME=$event" >&2
  exit 1
fi

: "${BASE_SHA:?BASE_SHA must be set for pull_request}"
: "${HEAD_SHA:?HEAD_SHA must be set for pull_request}"

if ! git rev-parse --verify "$BASE_SHA^{commit}" >/dev/null 2>&1; then
  echo "web-e2e-paths: invalid or missing BASE_SHA" >&2
  exit 1
fi
if ! git rev-parse --verify "$HEAD_SHA^{commit}" >/dev/null 2>&1; then
  echo "web-e2e-paths: invalid or missing HEAD_SHA" >&2
  exit 1
fi

matches_path() {
  local file="$1"
  if [[ "$file" == clients/lumogis-web/* ]]; then
    return 0
  fi
  # The stack under test: Core, its controller, its config and the images' inputs.
  if [[ "$file" == orchestrator/* ]] || [[ "$file" == stack-control/* ]] \
    || [[ "$file" == config/* ]] || [[ "$file" == docker/* ]] \
    || [[ "$file" == postgres/* ]] || [[ "$file" == ".env.example" ]]; then
    return 0
  fi
  if [[ "$file" == caddy/* ]]; then
    return 0
  fi
  if [[ "$file" == docker-compose*.yml ]] || [[ "$file" == tests/compose/docker-compose*.yml ]] || [[ "$file" == tests/compose/fake_push_service.py ]]; then
    return 0
  fi
  if [[ "$file" == ".github/workflows/web-e2e.yml" ]] \
    || [[ "$file" == ".github/scripts/sweep-stale-ci-stacks.sh" ]] \
    || [[ "$file" == ".github/scripts/web-e2e-stack.sh" ]] \
    || [[ "$file" == ".github/scripts/test-web-e2e-stack.sh" ]] \
    || [[ "$file" == ".github/scripts/run-with-memory-watchdog.sh" ]] \
    || [[ "$file" == ".github/scripts/web-e2e-paths.sh" ]] \
    || [[ "$file" == ".github/scripts/test-web-e2e-paths.sh" ]]; then
    return 0
  fi
  if [[ "$file" == "Makefile" ]]; then
    return 0
  fi
  return 1
}

# A variable first, so that a failing git fails the script. --no-renames lists the old
# path of a moved file; quotePath=false keeps a non-ASCII name unquoted.
changed="$(git -c core.quotePath=false diff --no-renames --name-only "$BASE_SHA" "$HEAD_SHA")"

should=false
while IFS= read -r file || [[ -n "${file:-}" ]]; do
  [[ -z "${file}" ]] && continue
  if matches_path "$file"; then
    should=true
    break
  fi
done <<<"$changed"

if [[ "$should" == true ]]; then
  echo "should_run=true" >>"$GITHUB_OUTPUT"
else
  echo "should_run=false" >>"$GITHUB_OUTPUT"
fi
