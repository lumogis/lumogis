#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# Contract tests for web-e2e-stack.sh against stubbed docker, curl, jq, openssl, make and node on
# PATH, in a throwaway copy of the repo layout. The stubs log every call to $TMP/calls.log, and the
# `docker` stub exits 99 on a subcommand the script is not known to use, so a new docker call in
# the script cannot pass this test silently.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
FAKE="$TMP/repo"
BIN="$TMP/bin"
CALLS="$TMP/calls.log"
mkdir -p "$FAKE/.github/scripts" "$FAKE/config" "$FAKE/clients/lumogis-web/scripts" "$FAKE/clients/lumogis-web/playwright-report" "$BIN"
cp "$REPO/.github/scripts/web-e2e-stack.sh" "$FAKE/.github/scripts/web-e2e-stack.sh"
: >"$FAKE/.env.example"
{
  echo "POSTGRES_USER=marker-user"
  echo "POSTGRES_PASSWORD=marker-pass"
  echo "POSTGRES_DB=marker-db"
} >"$FAKE/config/test.env.example"
printf 'MemAvailable:    4194304 kB\n' >"$TMP/meminfo-ok"
printf 'MemAvailable:     524288 kB\n' >"$TMP/meminfo-low"
STACK="$FAKE/.github/scripts/web-e2e-stack.sh"

fail() {
  printf 'test-web-e2e-stack: FAIL: %s\n' "$*" >&2
  [[ -f "$CALLS" ]] && sed 's/^/  calls: /' "$CALLS" >&2
  [[ -f "$TMP/out" ]] && sed 's/^/  out: /' "$TMP/out" >&2
  exit 1
}

# ── stubs ────────────────────────────────────────────────────────────────────────────────────────
cat >"$BIN/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >>"$CALLS"
case "$1" in
  compose)
    shift
    [[ "$1" == "version" ]] && exit 0
    [[ "$1" == "--env-file" ]] && shift 2
    case "$1" in
      build) echo "DOCKER_BUILD_STARTED"; exit 0 ;;
      up | kill | down) exit 0 ;;
      logs) echo "fake compose logs"; exit 0 ;;
      ps) printf '%s\n' ${FAKE_RUNNING:-postgres qdrant}; exit 0 ;;
      port)
        case "$2" in caddy) echo "0.0.0.0:32771" ;; postgres) echo "0.0.0.0:32772" ;; push-service) echo "0.0.0.0:32773" ;; esac
        exit 0 ;;
    esac ;;
  ps | inspect) exit 0 ;;
esac
echo "fake docker: unexpected call: $*" >&2
exit 99
EOF
cat >"$BIN/curl" <<'EOF'
#!/usr/bin/env bash
echo "curl $*" >>"$CALLS"
if [[ "$*" == *"-w"* ]]; then printf '000'; exit 0; fi
if [[ "$*" == *"/api/v1/setup/status"* ]]; then
  printf '{"needs_setup": %s}' "${FAKE_NEEDS_SETUP:-true}"
fi
exit 0
EOF
cat >"$BIN/jq" <<'EOF'
#!/usr/bin/env bash
echo "jq $*" >>"$CALLS"
grep -q '"needs_setup": true'
EOF
cat >"$BIN/openssl" <<'EOF'
#!/usr/bin/env bash
echo "openssl $*" >>"$CALLS"
n=$(( $(grep -c '^openssl' "$CALLS") ))
printf 'Secret%02dAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n' "$n"
EOF
cat >"$BIN/make" <<'EOF'
#!/usr/bin/env bash
echo "make $*" >>"$CALLS"
env | sort >"$MAKE_ENV_DUMP"
exit "${FAKE_MAKE_STATUS:-0}"
EOF
cat >"$BIN/node" <<'EOF'
#!/usr/bin/env bash
echo "node $*" >>"$CALLS"
exit "${FAKE_NODE_STATUS:-0}"
EOF
# The memory watchdog is stubbed here (its own contract has its own test): it records what it is
# given and the env it sees, then runs the command after `--`.
cat >"$FAKE/.github/scripts/run-with-memory-watchdog.sh" <<'EOF'
#!/usr/bin/env bash
echo "watchdog $*" >>"$CALLS"
echo "WATCHDOG_ENV_FILE=${LUMOGIS_E2E_ENV_FILE:-unset}" >>"$CALLS"
while [[ "$1" != "--" ]]; do shift; done
shift
exec "$@"
EOF
chmod +x "$BIN"/* "$FAKE/.github/scripts/run-with-memory-watchdog.sh"

export CALLS MAKE_ENV_DUMP="$TMP/make.env"
# On a CI runner GITHUB_ACTIONS is already true, and run_stack passes it on. Start without it:
# only case (3) sets it, because the script then prints ::add-mask:: lines with the passwords.
unset GITHUB_ACTIONS

# run_stack <args...>: the script in the fake repo with stubs first on PATH; output to $TMP/out.
run_stack() {
  : >"$CALLS"
  (
    cd "$FAKE"
    env -i HOME="$TMP" PATH="$BIN:/usr/bin:/bin" CALLS="$CALLS" MAKE_ENV_DUMP="$MAKE_ENV_DUMP" \
      WEB_E2E_MEMINFO="${WEB_E2E_MEMINFO:-$TMP/meminfo-ok}" \
      ${COMPOSE_PROJECT_NAME+COMPOSE_PROJECT_NAME="$COMPOSE_PROJECT_NAME"} \
      ${GITHUB_ACTIONS+GITHUB_ACTIONS="$GITHUB_ACTIONS"} \
      ${FAKE_NEEDS_SETUP+FAKE_NEEDS_SETUP="$FAKE_NEEDS_SETUP"} \
      ${FAKE_MAKE_STATUS+FAKE_MAKE_STATUS="$FAKE_MAKE_STATUS"} \
      ${FAKE_NODE_STATUS+FAKE_NODE_STATUS="$FAKE_NODE_STATUS"} \
      ${COMPOSE_FILE+COMPOSE_FILE="$COMPOSE_FILE"} \
      bash "$STACK" "$@"
  ) >"$TMP/out" 2>&1
}
status_of() { set +e; run_stack "$@"; local s=$?; set -e; echo "$s"; }
expect_status() {
  local want="$1" got
  shift
  got="$(status_of "$@")"
  [[ "$got" == "$want" ]] || fail "expected exit $want from '$*', got $got"
}

export COMPOSE_PROJECT_NAME="lumogis-e2e-test-1"

# (1) A missing or invalid project name is a usage error.
(unset COMPOSE_PROJECT_NAME; expect_status 2 down) || exit 1
(COMPOSE_PROJECT_NAME="Lumogis_Bad Name"; expect_status 2 down) || exit 1
(COMPOSE_PROJECT_NAME="other-project"; expect_status 2 down) || exit 1

# (2) `up` writes a 0600 env file with every key, and the Postgres values come from the env file.
rm -f "$TMP/e2e.env"
expect_status 0 up --env-out "$TMP/e2e.env"
[[ "$(stat -c %a "$TMP/e2e.env")" == "600" ]] || fail "env file mode is not 600"
for key in LUMOGIS_WEB_SMOKE_EMAIL LUMOGIS_WEB_SMOKE_PASSWORD LUMOGIS_E2E_SETUP_EMAIL LUMOGIS_E2E_SETUP_PASSWORD \
  DEMO_MEMBER_EMAIL DEMO_MEMBER_PASSWORD PLAYWRIGHT_BASE_URL LUMOGIS_E2E_SETUP_BASE_URL LUMOGIS_E2E_PUSH_URL \
  POSTGRES_HOST POSTGRES_PORT POSTGRES_USER POSTGRES_PASSWORD POSTGRES_DB; do
  grep -q "^$key=." "$TMP/e2e.env" || fail "env file lacks $key"
done
grep -qx 'POSTGRES_PASSWORD=marker-pass' "$TMP/e2e.env" || fail "POSTGRES_PASSWORD is not the value from the env file"
grep -qx 'POSTGRES_USER=marker-user' "$TMP/e2e.env" || fail "POSTGRES_USER is not the value from the env file"
grep -qx 'PLAYWRIGHT_BASE_URL=http://127.0.0.1:32771' "$TMP/e2e.env" || fail "base url is not the resolved caddy port"
grep -qx 'LUMOGIS_E2E_PUSH_URL=http://127.0.0.1:32773' "$TMP/e2e.env" || fail "push service port not resolved"
if grep -q VAPID "$TMP/e2e.env" "$TMP/out"; then fail "a push key left the script"; fi
grep -qx 'POSTGRES_PORT=32772' "$TMP/e2e.env" || fail "postgres port not resolved"
# the script holds no credential literal of its own
if grep -qE 'lumogis-dev|POSTGRES_PASSWORD=[A-Za-z0-9]' "$REPO/.github/scripts/web-e2e-stack.sh"; then fail "web-e2e-stack.sh holds a Postgres password literal"; fi
# the generated passwords are never printed
if grep -q 'Secret0' "$TMP/out"; then fail "a generated password reached the output"; fi

# (3) On GitHub Actions both passwords are masked before anything is written or built.
rm -f "$TMP/e2e.env"
GITHUB_ACTIONS=true expect_status 0 up --env-out "$TMP/e2e.env"
masks="$(grep -c '^::add-mask::' "$TMP/out" || true)"
[[ "$masks" == "2" ]] || fail "expected two ::add-mask:: lines, got $masks"
first_mask="$(grep -n '^::add-mask::' "$TMP/out" | head -1 | cut -d: -f1)"
build_line="$(grep -n 'DOCKER_BUILD_STARTED' "$TMP/out" | head -1 | cut -d: -f1)"
(( first_mask < build_line )) || fail "the masks were printed after the build started"

# (4) A host that is short of memory fails before any docker call.
WEB_E2E_MEMINFO="$TMP/meminfo-low" expect_status 1 up --env-out "$TMP/never.env"
if grep -q '^docker compose --env-file' "$CALLS"; then fail "docker ran although memory was low"; fi
[[ ! -e "$TMP/never.env" ]] || fail "an env file was written on a failed start"

# (5) A stack that is not unclaimed is refused.
FAKE_NEEDS_SETUP=false expect_status 1 up --env-out "$TMP/never.env"
grep -q 'not unclaimed' "$TMP/out" || fail "the not-unclaimed message is missing"

# (6) run: extras, validation, the env the suite sees, and the watchdog's on-trip string.
expect_status 0 run --env-in "$TMP/e2e.env" --suite journey --also settings_structure,chat_drawer
grep -qx 'LUMOGIS_E2E_EXTRA_SPECS=settings_structure,chat_drawer' "$MAKE_ENV_DUMP" || fail "extras not exported to make"
grep -qx 'LUMOGIS_E2E_SUITE=journey' "$MAKE_ENV_DUMP" || fail "suite not exported"
grep -q '^LUMOGIS_E2E_COMPOSE_FILES=docker-compose.yml:tests/compose/docker-compose.web-e2e-ci.yml:tests/compose/docker-compose.web-e2e-fresh.yml$' "$MAKE_ENV_DUMP" \
  || fail "LUMOGIS_E2E_COMPOSE_FILES is not the stack's compose list (the helper would fall back to a long-lived stack)"
grep -qx 'LUMOGIS_E2E_ENV_FILE=config/test.env.example' "$MAKE_ENV_DUMP" || fail "LUMOGIS_E2E_ENV_FILE not exported"
grep -qx 'LUMOGIS_E2E_FRESH_STACK=1' "$MAKE_ENV_DUMP" || fail "fresh stack flag missing"
grep -qx 'CI=true' "$MAKE_ENV_DUMP" || fail "CI=true missing (the JSON reporter)"
grep -qF -- "--on-trip docker compose --env-file \"\$LUMOGIS_E2E_ENV_FILE\" kill" "$CALLS" || fail "the on-trip string was expanded or changed"
grep -qx 'WATCHDOG_ENV_FILE=config/test.env.example' "$CALLS" || fail "LUMOGIS_E2E_ENV_FILE is not exported to the watchdog's shell"
expect_status 2 run --env-in "$TMP/e2e.env" --suite journey --also 'a;b'
expect_status 2 run --env-in "$TMP/e2e.env" --suite full --also a
expect_status 2 run --env-in "$TMP/e2e.env" --suite everything
expect_status 2 run --env-in "$TMP/missing.env" --suite journey

# (7) Exit codes: run returns make's status; summary reports a missing report as 2.
FAKE_MAKE_STATUS=1 expect_status 1 run --env-in "$TMP/e2e.env" --suite full
FAKE_MAKE_STATUS=3 expect_status 3 run --env-in "$TMP/e2e.env" --suite full
rm -f "$FAKE/clients/lumogis-web/playwright-report/results.json"
expect_status 2 summary
echo '{}' >"$FAKE/clients/lumogis-web/playwright-report/results.json"
FAKE_NODE_STATUS=1 expect_status 1 summary
expect_status 0 summary

# (8) down removes the stack's volumes and orphans.
expect_status 0 down
grep -qx 'docker compose --env-file config/test.env.example down -v --remove-orphans' "$CALLS" || fail "down did not run 'down -v --remove-orphans'"

# (9) No internal names in the shipped script or workflow. The pattern is built from pieces, so
# this file never holds the literal names, and the file is not scanned for them.
a="lumogis""-app"
b="lumogis""-devtools"
c="port""folio"
d="con""ductor"
e="\\.cur""sor/"
pattern="${a}|${b}|${c}|${d}|cycle branch|cycle/|${e}|\\.cla""ude"
if grep -nE "$pattern" "$REPO/.github/scripts/web-e2e-stack.sh" "$REPO/.github/workflows/web-e2e.yml"; then
  fail "an internal name is in a shipped file"
fi
if grep -qF "$a" "$0"; then fail "this test file holds the literal repository name"; fi

# (10) Contract pin: the subcommand list and an unknown subcommand.
expect_status 0 --help
listed="$(sed -n 's/^usage: web-e2e-stack.sh {\(.*\)}$/\1/p' "$TMP/out" | tr '|' ' ')"
[[ "$listed" == "up run summary diagnostics down" ]] || fail "--help lists '$listed'"
expect_status 2 frobnicate

# (11) Transcription check: the docker compose calls of up and down are the workflow's, in order.
: >"$CALLS"
rm -f "$TMP/e2e.env"
run_stack up --env-out "$TMP/e2e.env"
expected="$(cat <<'EOF'
docker compose --env-file config/test.env.example build orchestrator lumogis-web stack-control caddy
docker compose --env-file config/test.env.example up -d --wait --wait-timeout 480 postgres qdrant push-service stack-control lumogis-web orchestrator caddy
docker compose --env-file config/test.env.example ps --services --status running
docker compose --env-file config/test.env.example port caddy 80
docker compose --env-file config/test.env.example port postgres 5432
docker compose --env-file config/test.env.example port push-service 9000
EOF
)"
actual="$(grep '^docker compose --env-file' "$CALLS")"
[[ "$actual" == "$expected" ]] || { printf 'expected:\n%s\nactual:\n%s\n' "$expected" "$actual" >&2; fail "docker compose calls of up differ from the workflow's"; }

# (12) The workflow's shape, by awk (no YAML library): the install steps come before `up`, the
# summary, diagnostics and down steps run on failure too, the run step sets TMPDIR, and no inline
# copy of a step the script owns is left.
WF="$REPO/.github/workflows/web-e2e.yml"
step_line() { grep -n "$1" "$WF" | head -1 | cut -d: -f1; }
up_line="$(step_line 'web-e2e-stack.sh up')"
ci_line="$(step_line 'npm ci')"
[[ -n "$up_line" && -n "$ci_line" ]] || fail "workflow lacks the up step or npm ci"
(( ci_line < up_line )) || fail "npm ci must come before the up step"
for sub in summary diagnostics down; do
  # The last match: the second try after a memory stop also calls `down`, before its own `up`.
  line="$(grep -n "web-e2e-stack.sh $sub" "$WF" | tail -1 | cut -d: -f1)"
  [[ -n "$line" ]] || fail "workflow has no web-e2e-stack.sh $sub step"
  # the step's `if:` is on one of the lines just above its `run:`
  awk -v n="$line" 'NR >= n - 8 && NR < n && /if:.*(always\(\)|failure\(\))/ {found = 1} END {exit !found}' "$WF" \
    || fail "the $sub step does not run on failure (no always() or failure() in its if:)"
done
run_line="$(step_line 'web-e2e-stack.sh run')"
awk -v n="$run_line" 'NR >= n - 8 && NR < n && /TMPDIR: \$\{\{ runner.temp \}\}/ {found = 1} END {exit !found}' "$WF" \
  || fail "the run step does not set TMPDIR"
if grep -nE 'openssl rand|needs_setup|port_of' "$WF"; then fail "the workflow still holds a step the script owns"; fi

# (13) Only the watchdog's status 3, and only on the journey suite, gets a second try.
# shellcheck disable=SC2016  # the text of the workflow, not an expansion
grep -qF 'if [[ "$rc" == 3 && "$LUMOGIS_E2E_SUITE" == journey ]]; then' "$WF" || fail "the second try is not limited to status 3 on the journey suite"
grep -qF "if: steps.prove.outputs.watchdog_stopped == 'true'" "$WF" || fail "the second try does not depend on the watchdog's stop"
[[ "$(grep -c 'web-e2e-stack.sh run' "$WF")" == 2 ]] || fail "want one run step and one second try"
# The first try's evidence is saved before its stack goes, and uploaded however the second ends.
save_line="$(step_line 'diagnostics --out first-try/')"
upload="$(grep -A4 -F "if: always() && steps.prove.outputs.watchdog_stopped == 'true'" "$WF" || true)"
if [[ -z "$save_line" ]] || (( save_line >= $(step_line 'web-e2e-stack.sh down') )) || [[ "$upload" != *"path: first-try/"* ]]; then
  fail "the first try is not saved before down and uploaded after the second try"
fi

echo "test-web-e2e-stack: OK"
