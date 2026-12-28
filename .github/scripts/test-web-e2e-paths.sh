#!/usr/bin/env bash
# LUM-1011 — contract tests for web-e2e-paths.sh (synthetic git repos).
# shellcheck disable=SC2030,SC2031
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
SCRIPT_SRC="$REPO/.github/scripts/web-e2e-paths.sh"

fail() {
  printf 'test-web-e2e-paths: FAIL: %s\n' "$*" >&2
  exit 1
}

# A pull request whose head commit adds the given paths on top of a base commit.
run_pr_case() {
  local expect="$1"
  shift
  local tmp out got
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' RETURN
  cp "$SCRIPT_SRC" "$tmp/gate.sh"
  cd "$tmp"
  git init -q
  git config user.email "lum1011-test@example.invalid"
  git config user.name "lum1011-test"
  echo base > README.md
  git add README.md
  git commit -q -m base
  local base_sha
  base_sha="$(git rev-parse HEAD)"
  for path in "$@"; do
    mkdir -p "$(dirname "$path")"
    echo x >"$path"
  done
  git add -A
  git commit -q -m head
  local head_sha
  head_sha="$(git rev-parse HEAD)"
  out="$(mktemp)"
  (
    export GITHUB_OUTPUT="$out"
    export GITHUB_EVENT_NAME=pull_request
    export BASE_SHA="$base_sha"
    export HEAD_SHA="$head_sha"
    bash gate.sh >/dev/null
  )
  got="$(grep -E '^should_run=' "$out" | tail -n1)"
  [[ "$got" == "should_run=$expect" ]] || fail "case paths=$* expected should_run=$expect, got ${got:-<empty>}"
}

# An event that never reads a diff (no BASE_SHA/HEAD_SHA).
run_event_case() {
  local event="$1" expect="$2" expect_log="${3:-}"
  local tmp out log got
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' RETURN
  cp "$SCRIPT_SRC" "$tmp/gate.sh"
  cd "$tmp"
  out="$(mktemp)"
  log="$(mktemp)"
  (
    export GITHUB_OUTPUT="$out"
    export GITHUB_EVENT_NAME="$event"
    bash gate.sh >"$log" 2>&1
  )
  got="$(grep -E '^should_run=' "$out" | tail -n1)"
  [[ "$got" == "should_run=$expect" ]] || fail "event=$event expected should_run=$expect, got ${got:-<empty>}"
  if [[ -n "$expect_log" ]]; then
    grep -qF "$expect_log" "$log" || fail "event=$event: log lacks '$expect_log'"
  fi
}

echo "test-web-e2e-paths: workflow_dispatch -> true"
run_event_case workflow_dispatch true

echo "test-web-e2e-paths: push -> true, logged as 'push: always runs' (no diff, so a docs-only push still runs)"
run_event_case push true "push: always runs"

echo "test-web-e2e-paths: PR touching clients/lumogis-web/src/x.ts -> true"
run_pr_case true clients/lumogis-web/src/x.ts

echo "test-web-e2e-paths: PR touching docs/x.md only -> false"
run_pr_case false docs/x.md

echo "test-web-e2e-paths: PR touching orchestrator/routes/x.py -> true"
run_pr_case true orchestrator/routes/x.py

echo "test-web-e2e-paths: PR touching postgres/migrations/x.sql -> true (the orchestrator image copies it)"
run_pr_case true postgres/migrations/x.sql

echo "test-web-e2e-paths: PR touching tests/compose/docker-compose.web-e2e-fresh.yml -> true"
run_pr_case true tests/compose/docker-compose.web-e2e-fresh.yml

echo "test-web-e2e-paths: PR touching tests/compose/fake_push_service.py -> true"
run_pr_case true tests/compose/fake_push_service.py

echo "test-web-e2e-paths: PR touching docker-compose.graph.yml -> true (root overlays still match)"
run_pr_case true docker-compose.graph.yml

echo "test-web-e2e-paths: PR touching config/test.env.example -> true"
run_pr_case true config/test.env.example

echo "test-web-e2e-paths: PR touching .env.example -> true (the lane copies it to .env)"
run_pr_case true .env.example

echo "test-web-e2e-paths: PR touching docker/caddy/Caddyfile -> true"
run_pr_case true docker/caddy/Caddyfile

echo "test-web-e2e-paths: PR touching config/models.yaml -> true"
run_pr_case true config/models.yaml

echo "test-web-e2e-paths: PR touching stack-control/main.py -> true"
run_pr_case true stack-control/main.py

echo "test-web-e2e-paths: PR touching .github/scripts/test-web-e2e-paths.sh -> true"
run_pr_case true .github/scripts/test-web-e2e-paths.sh

echo "test-web-e2e-paths: PR touching .github/scripts/sweep-stale-ci-stacks.sh -> true (LUM-1012 shared sweep)"
run_pr_case true .github/scripts/sweep-stale-ci-stacks.sh
echo "test-web-e2e-paths: PR touching .github/scripts/web-e2e-stack.sh -> true (the stack recipe the lane runs)"
run_pr_case true .github/scripts/web-e2e-stack.sh
echo "test-web-e2e-paths: PR touching .github/scripts/test-web-e2e-stack.sh -> true"
run_pr_case true .github/scripts/test-web-e2e-stack.sh
echo "test-web-e2e-paths: PR touching .github/scripts/run-with-memory-watchdog.sh -> true (the lane runs under it)"
run_pr_case true .github/scripts/run-with-memory-watchdog.sh

echo "test-web-e2e-paths: schedule -> non-zero exit"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cp "$SCRIPT_SRC" "$tmp/gate.sh"
if (cd "$tmp" && GITHUB_OUTPUT="$tmp/out" GITHUB_EVENT_NAME=schedule bash gate.sh >/dev/null 2>&1); then
  fail "schedule must exit non-zero"
fi

echo "test-web-e2e-paths: OK"
