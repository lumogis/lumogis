#!/usr/bin/env bash
# LUM-869 — decide whether the `web-checks` job (Lumogis Web lint, unit tests,
# build and PWA dist check) has anything to look at.
#
# Positive match (should_run=true on pull_request) if any changed path is:
#   - under clients/lumogis-web/ (includes openapi.snapshot.json and codegen.mjs)
#   - .github/workflows/ci.yml or this script (the lane itself changed)
#   - a household doc that tests/docs/userDocs.test.ts reads (LUM-1010): README.md,
#     TELEMETRY.md, docs/help.md, docs/LUMOGIS_REFERENCE_MANUAL.md, docs/deployment/*,
#     docs/guides/* — keep in step with HOUSEHOLD_DOCS in that test. Link targets
#     outside these paths (docs/decisions, docs/operators, docs/public-export) are
#     not matched, so a PR that only renames one of them is checked on push.
# On push the lane always runs: the push gate is the one place a toolchain
# regression on `dev` would otherwise go unseen.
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
  echo "web-checks-paths: unsupported GITHUB_EVENT_NAME=$event" >&2
  exit 1
fi

: "${BASE_SHA:?BASE_SHA must be set for pull_request}"
: "${HEAD_SHA:?HEAD_SHA must be set for pull_request}"

if ! git rev-parse --verify "$BASE_SHA^{commit}" >/dev/null 2>&1; then
  echo "web-checks-paths: invalid or missing BASE_SHA" >&2
  exit 1
fi
if ! git rev-parse --verify "$HEAD_SHA^{commit}" >/dev/null 2>&1; then
  echo "web-checks-paths: invalid or missing HEAD_SHA" >&2
  exit 1
fi

# A variable first, so that a failing git fails the script. --no-renames lists the old
# path of a moved file; quotePath=false keeps a non-ASCII name unquoted.
changed="$(git -c core.quotePath=false diff --no-renames --name-only "$BASE_SHA" "$HEAD_SHA")"

should=false
while IFS= read -r file || [[ -n "${file:-}" ]]; do
  [[ -z "${file}" ]] && continue
  if [[ "$file" == clients/lumogis-web/* ]] \
    || [[ "$file" == ".github/workflows/ci.yml" ]] \
    || [[ "$file" == ".github/scripts/web-checks-paths.sh" ]] \
    || [[ "$file" == "README.md" ]] \
    || [[ "$file" == "TELEMETRY.md" ]] \
    || [[ "$file" == "docs/help.md" ]] \
    || [[ "$file" == "docs/LUMOGIS_REFERENCE_MANUAL.md" ]] \
    || [[ "$file" == docs/deployment/* ]] \
    || [[ "$file" == docs/guides/* ]]; then
    should=true
    break
  fi
done <<<"$changed"

if [[ "$should" == true ]]; then
  echo "should_run=true" >>"$GITHUB_OUTPUT"
else
  echo "should_run=false" >>"$GITHUB_OUTPUT"
fi
