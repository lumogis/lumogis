#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# A fresh, unclaimed, slim Lumogis stack in its own Compose project, with the Playwright suite run
# against it. The browser-test workflow (.github/workflows/web-e2e.yml) calls this script, and so
# can a local run (see "By hand" below). One copy of the recipe means a change to it is proven by
# every push to dev.
#
#   web-e2e-stack.sh up          --env-out <file>
#   web-e2e-stack.sh run         --env-in <file> --suite journey|full [--also <name>[,<name>...]]
#   web-e2e-stack.sh summary
#   web-e2e-stack.sh diagnostics --out <dir>
#   web-e2e-stack.sh down
#   web-e2e-stack.sh --help
#
# CONTRACT. Callers outside this workflow depend on these subcommands, flags, env-file keys and
# exit codes. Change them only together with every caller, and keep case (10) of
# test-web-e2e-stack.sh in step. Exit codes: 0 ok, 1 failure, 2 usage or validation error,
# 3 the memory watchdog stopped the run.
#
# Environment (inputs):
#   COMPOSE_PROJECT_NAME   required; must match ^lumogis-[a-z0-9][a-z0-9-]{0,60}$
#   COMPOSE_FILE           default: the three-file list below
#   LUMOGIS_E2E_ENV_FILE   default config/test.env.example (also supplies the throwaway Postgres values)
#   LUMOGIS_E2E_OWNER      default "local"; the CI workflow sets "ci" (its stale-stack sweep reads the label)
#   LUMOGIS_E2E_RUN_ID     default the epoch seconds; used in the generated e-mail addresses
#   WEB_E2E_MIN_START_MB   default 1536; `up` refuses to start below this MemAvailable
#   WEB_E2E_MEMINFO        test seam: replaces /proc/meminfo
#
# The env file written by `up` (mode 0600) holds: LUMOGIS_WEB_SMOKE_EMAIL/PASSWORD,
# LUMOGIS_E2E_SETUP_EMAIL/PASSWORD, DEMO_MEMBER_EMAIL/PASSWORD, PLAYWRIGHT_BASE_URL,
# LUMOGIS_E2E_SETUP_BASE_URL, LUMOGIS_E2E_PUSH_URL (the invented push service),
# POSTGRES_HOST/PORT/USER/PASSWORD/DB. The credentials are generated per
# run for a loopback-only throwaway stack and are never printed (GitHub Actions: masked first).
#
# By hand (a checkout with docker, jq, openssl, curl, node):
#   export COMPOSE_PROJECT_NAME=lumogis-e2e-hand-1
#   bash .github/scripts/web-e2e-stack.sh up --env-out /tmp/e2e.env
#   bash .github/scripts/web-e2e-stack.sh run --env-in /tmp/e2e.env --suite journey
#   bash .github/scripts/web-e2e-stack.sh down; rm -f /tmp/e2e.env
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

DEFAULT_COMPOSE_FILE="docker-compose.yml:tests/compose/docker-compose.web-e2e-ci.yml:tests/compose/docker-compose.web-e2e-fresh.yml"
SUBCOMMANDS="up run summary diagnostics down"

err() {
  if [[ "${GITHUB_ACTIONS:-}" == "true" ]]; then
    printf '::error::%s\n' "$*" >&2
  else
    printf 'web-e2e-stack: %s\n' "$*" >&2
  fi
}

usage_error() {
  err "$*"
  exit 2
}

usage() {
  printf 'usage: web-e2e-stack.sh {%s}\n' "${SUBCOMMANDS// /|}"
  printf '  up          --env-out <file>\n'
  printf '  run         --env-in <file> --suite journey|full [--also <name>[,<name>...]]\n'
  printf '  summary\n'
  printf '  diagnostics --out <dir>\n'
  printf '  down\n'
}

setup_env() {
  [[ -n "${COMPOSE_PROJECT_NAME:-}" ]] || usage_error "COMPOSE_PROJECT_NAME is required"
  [[ "$COMPOSE_PROJECT_NAME" =~ ^lumogis-[a-z0-9][a-z0-9-]{0,60}$ ]] \
    || usage_error "COMPOSE_PROJECT_NAME must match ^lumogis-[a-z0-9][a-z0-9-]{0,60}\$"
  export COMPOSE_PROJECT_NAME
  export COMPOSE_FILE="${COMPOSE_FILE:-$DEFAULT_COMPOSE_FILE}"
  ENVF="${LUMOGIS_E2E_ENV_FILE:-config/test.env.example}"
  export LUMOGIS_E2E_ENV_FILE="$ENVF"
  export LUMOGIS_E2E_OWNER="${LUMOGIS_E2E_OWNER:-local}"
}

compose() {
  docker compose --env-file "$ENVF" "$@"
}

# The value of KEY in the env file (the first match), or empty.
env_file_value() {
  local line
  line="$(grep -m1 "^$1=" "$ENVF" 2>/dev/null || true)"
  printf '%s' "${line#*=}"
}

cmd_up() {
  local env_out=""
  while (($#)); do
    case "$1" in
      --env-out) env_out="${2:-}"; shift 2 ;;
      *) usage_error "up: unknown option: $1" ;;
    esac
  done
  [[ -n "$env_out" ]] || usage_error "up: --env-out <file> is required"

  local tool
  for tool in jq openssl curl; do
    command -v "$tool" >/dev/null 2>&1 || { err "required tool missing: $tool"; exit 1; }
  done
  docker compose version >/dev/null 2>&1 || { err "docker compose is not available"; exit 1; }

  local meminfo="${WEB_E2E_MEMINFO:-/proc/meminfo}" min_mb="${WEB_E2E_MIN_START_MB:-1536}" avail_mb
  avail_mb=$(( $(awk '/^MemAvailable:/ {print $2}' "$meminfo") / 1024 ))
  if (( avail_mb < min_mb )); then
    err "host has ${avail_mb} MB available; the lane needs about ${min_mb} MB beside any other stack"
    exit 1
  fi
  printf 'web-e2e-stack: %s MB available\n' "$avail_mb"

  # Per-run credentials: generated, masked BEFORE they are written anywhere. No `set -x`.
  # The policy is length-only (>= 12), and `tr` strips characters, so this is about 30 long.
  local admin_pw member_pw run_id admin_email member_email
  admin_pw="$(openssl rand -base64 24 | tr -d '/+=\n')"
  member_pw="$(openssl rand -base64 24 | tr -d '/+=\n')"
  if [[ "${GITHUB_ACTIONS:-}" == "true" ]]; then
    echo "::add-mask::$admin_pw"
    echo "::add-mask::$member_pw"
  fi
  run_id="${LUMOGIS_E2E_RUN_ID:-$(date +%s)}"
  admin_email="e2e-admin-${run_id}@example.com"
  member_email="e2e-member-${run_id}@example.com"

  local pg_user pg_password pg_db
  pg_user="$(env_file_value POSTGRES_USER)"
  pg_password="$(env_file_value POSTGRES_PASSWORD)"
  pg_db="$(env_file_value POSTGRES_DB)"
  [[ -n "$pg_user" && -n "$pg_password" && -n "$pg_db" ]] \
    || { err "$ENVF does not define POSTGRES_USER, POSTGRES_PASSWORD and POSTGRES_DB"; exit 1; }

  if [[ ! -f .env ]]; then
    [[ -f .env.example ]] || { err "missing .env.example"; exit 1; }
    cp .env.example .env
  fi

  # LUM-933: a throwaway P-256 key pair for web push, read by the fresh overlay. In the DER form of
  # an EC key the private number is bytes 8 to 39 and the public point the last 65.
  local vapid_der
  vapid_der="$(openssl ecparam -name prime256v1 -genkey -noout -outform DER | base64 -w0)"
  LUMOGIS_E2E_VAPID_PRIVATE_KEY="$(base64 -d <<<"$vapid_der" | tail -c +8 | head -c 32 | base64 -w0 | tr '+/' '-_' | tr -d '=')"
  LUMOGIS_E2E_VAPID_PUBLIC_KEY="$(base64 -d <<<"$vapid_der" | tail -c 65 | base64 -w0 | tr '+/' '-_' | tr -d '=')"
  export LUMOGIS_E2E_VAPID_PRIVATE_KEY LUMOGIS_E2E_VAPID_PUBLIC_KEY

  compose build orchestrator lumogis-web stack-control caddy
  compose up -d --wait --wait-timeout 480 postgres qdrant push-service stack-control lumogis-web orchestrator caddy

  local running
  running="$(compose ps --services --status running || true)"
  if grep -qx ollama <<<"$running"; then
    err "ollama must not be running in the slim web-e2e stack"
    exit 1
  fi
  printf 'web-e2e-stack: ollama is not in the running services (%s)\n' "${running:-<none>}"

  # Docker assigns the host ports; read them back. `| head -1` because `docker compose port` can
  # print one line per address family (same guard as scripts/update/common.sh).
  port_of() {
    local out line
    out="$(compose port "$1" "$2" 2>/dev/null || true)"
    line="${out%%$'\n'*}"
    echo "${line##*:}"
  }
  local caddy_port pg_port push_port base_url
  caddy_port="$(port_of caddy 80)"
  pg_port="$(port_of postgres 5432)"
  push_port="$(port_of push-service 9000)"
  [[ "$caddy_port" =~ ^[0-9]+$ ]] || { err "caddy host port not resolved"; exit 1; }
  [[ "$pg_port" =~ ^[0-9]+$ ]] || { err "postgres host port not resolved"; exit 1; }
  [[ "$push_port" =~ ^[0-9]+$ ]] || { err "push service host port not resolved"; exit 1; }
  base_url="http://127.0.0.1:${caddy_port}"
  printf 'web-e2e-stack: caddy on %s, postgres on %s\n' "$caddy_port" "$pg_port"

  local ready=0 _
  for _ in $(seq 1 90); do
    # /api/v1/setup/status needs no sign-in and is served by Core through Caddy. /health requires
    # a Bearer once AUTH_ENABLED=true, so on this unclaimed stack it can only 401.
    if curl -sf --connect-timeout 2 "$base_url/" >/dev/null \
      && curl -sf --connect-timeout 2 "$base_url/api/v1/setup/status" >/dev/null; then
      ready=1
      break
    fi
    sleep 2
  done
  if (( ready != 1 )); then
    err "readiness curl gate timed out (last status: $(curl -s -o /dev/null -w '%{http_code}' "$base_url/api/v1/setup/status" || true))"
    exit 1
  fi
  local status
  status="$(curl -sf "$base_url/api/v1/setup/status")" || {
    err "GET /api/v1/setup/status did not answer 2xx through Caddy"
    exit 1
  }
  if ! printf '%s' "$status" | jq -e '.needs_setup == true' >/dev/null; then
    err "stack is not unclaimed: bootstrap env leaked into the fresh overlay (setup/status: $status)"
    exit 1
  fi
  echo "web-e2e-stack: Caddy and Core reachable; the install is unclaimed"

  (
    umask 077
    {
      echo "LUMOGIS_WEB_SMOKE_EMAIL=$admin_email"
      echo "LUMOGIS_WEB_SMOKE_PASSWORD=$admin_pw"
      echo "LUMOGIS_E2E_SETUP_EMAIL=$admin_email"
      echo "LUMOGIS_E2E_SETUP_PASSWORD=$admin_pw"
      echo "DEMO_MEMBER_EMAIL=$member_email"
      echo "DEMO_MEMBER_PASSWORD=$member_pw"
      echo "PLAYWRIGHT_BASE_URL=$base_url"
      echo "LUMOGIS_E2E_SETUP_BASE_URL=$base_url"
      echo "LUMOGIS_E2E_PUSH_URL=http://127.0.0.1:$push_port"
      echo "POSTGRES_HOST=127.0.0.1"
      echo "POSTGRES_PORT=$pg_port"
      echo "POSTGRES_USER=$pg_user"
      echo "POSTGRES_PASSWORD=$pg_password"
      echo "POSTGRES_DB=$pg_db"
    } >"$env_out"
  )
  chmod 600 "$env_out"
}

cmd_run() {
  local env_in="" suite="" also=""
  while (($#)); do
    case "$1" in
      --env-in) env_in="${2:-}"; shift 2 ;;
      --suite) suite="${2:-}"; shift 2 ;;
      --also) also="${2:-}"; shift 2 ;;
      *) usage_error "run: unknown option: $1" ;;
    esac
  done
  [[ -n "$env_in" && -f "$env_in" ]] || usage_error "run: --env-in <file> must name an existing env file"
  [[ "$suite" == "journey" || "$suite" == "full" ]] || usage_error "run: --suite must be journey or full"
  if [[ -n "$also" ]]; then
    [[ "$suite" == "journey" ]] || usage_error "run: --also needs --suite journey"
    local name
    local -a names
    IFS=',' read -r -a names <<<"$also"
    for name in "${names[@]}"; do
      [[ "$name" =~ ^[A-Za-z0-9_-]+$ ]] || usage_error "run: bad spec name in --also"
    done
  fi

  set -a
  # shellcheck disable=SC1090
  . "$env_in"
  set +a
  export LUMOGIS_E2E_SUITE="$suite"
  export LUMOGIS_E2E_EXTRA_SPECS="$also"
  export LUMOGIS_E2E_EXPECT_ADMIN=1
  export LUMOGIS_E2E_FRESH_STACK=1
  export LUMOGIS_E2E_NO_EMBEDDER=1
  export LUMOGIS_PUBLIC_ORIGIN=
  export CI="${CI:-true}"
  # Always set, so tests/e2e/e2e-postgres.ts can never fall back to a long-lived stack from .env.
  export LUMOGIS_E2E_COMPOSE_FILES="$COMPOSE_FILE"

  # A stale report from an earlier run must never be read by the summary.
  rm -f clients/lumogis-web/playwright-report/results.json
  # The --on-trip string is expanded by the watchdog's shell, so LUMOGIS_E2E_ENV_FILE is exported above.
  bash .github/scripts/run-with-memory-watchdog.sh \
    --min-avail-mb 500 --max-psi-full 10 \
    --on-trip 'docker compose --env-file "$LUMOGIS_E2E_ENV_FILE" kill' \
    -- make web-e2e-prove
}

cmd_summary() {
  local report=clients/lumogis-web/playwright-report/results.json
  if [[ ! -f "$report" ]]; then
    echo "no Playwright report: the suite did not run" | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
    exit 2
  fi
  node clients/lumogis-web/scripts/playwright-skip-summary.mjs "$report"
}

cmd_diagnostics() {
  local out=""
  while (($#)); do
    case "$1" in
      --out) out="${2:-}"; shift 2 ;;
      *) usage_error "diagnostics: unknown option: $1" ;;
    esac
  done
  [[ -n "$out" ]] || usage_error "diagnostics: --out <dir> is required"
  mkdir -p "$out"
  {
    compose logs --tail=2000 --no-color || true
    echo "--- docker ps -a ---"
    docker ps -a || true
    echo "--- free -m ---"
    free -m || true
    echo "--- df -h /tmp ---"
    df -h /tmp || true
    echo "--- /proc/pressure/memory ---"
    cat /proc/pressure/memory || true
    echo "--- OOMKilled ---"
    local id
    for id in $(docker ps -aq --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME"); do
      docker inspect --format '{{.Name}} OOMKilled={{.State.OOMKilled}}' "$id" || true
    done
  } >"$out/docker-compose.log" 2>&1
}

# No `prune` and no image removal: the Docker daemon is shared with other jobs and with any
# household stack on the host. Teardown is scoped to this project; callers own the images.
cmd_down() {
  compose down -v --remove-orphans || true
}

main() {
  local sub="${1:-}"
  case "$sub" in
    --help | -h) usage; exit 0 ;;
    up | run | summary | diagnostics | down) ;;
    "") usage >&2; exit 2 ;;
    *) err "unknown subcommand: $sub"; usage >&2; exit 2 ;;
  esac
  shift
  setup_env
  "cmd_$sub" "$@"
}

main "$@"
