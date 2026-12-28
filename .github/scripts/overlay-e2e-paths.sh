#!/usr/bin/env bash
# Decide whether the overlay GUI E2E (WDIO + tauri-driver) should run (path gate).
#
# On pull_request: should_run=true if any changed path matches the contract below
#   (the Lumogis Search overlay tree, this workflow, or this path script).
# On workflow_dispatch: should_run=true unconditionally.
# On push / other events: exit non-zero (parity with web-e2e-paths / security-audit-paths).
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

if [[ "$event" != "pull_request" ]]; then
  echo "overlay-e2e-paths: unsupported GITHUB_EVENT_NAME=$event" >&2
  exit 1
fi

: "${BASE_SHA:?BASE_SHA must be set for pull_request}"
: "${HEAD_SHA:?HEAD_SHA must be set for pull_request}"

if ! git rev-parse --verify "$BASE_SHA^{commit}" >/dev/null 2>&1; then
  echo "overlay-e2e-paths: invalid or missing BASE_SHA" >&2
  exit 1
fi
if ! git rev-parse --verify "$HEAD_SHA^{commit}" >/dev/null 2>&1; then
  echo "overlay-e2e-paths: invalid or missing HEAD_SHA" >&2
  exit 1
fi

matches_path() {
  local file="$1"
  if [[ "$file" == clients/lumogis-search/* ]]; then
    return 0
  fi
  if [[ "$file" == ".github/workflows/overlay-e2e.yml" ]] \
    || [[ "$file" == ".github/scripts/overlay-e2e-paths.sh" ]]; then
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
