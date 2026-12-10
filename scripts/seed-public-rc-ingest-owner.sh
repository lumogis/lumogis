#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# Set INBOX_OWNER_USER_ID in repo-root .env for RC ingest-path watcher tests.
# Safety: requires COMPOSE_PROJECT_NAME=lumogis-test.

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

ENV_FILE="${INTEGRATION_ENV_FILE:-config/test.env.example}"

eval "$(python3 "$ROOT/scripts/rc_test_env_defaults.py" "$ROOT/$ENV_FILE")"

if [[ "${COMPOSE_PROJECT_NAME:-}" != "lumogis-test" ]]; then
  echo "seed-public-rc-ingest-owner: refusing (COMPOSE_PROJECT_NAME=${COMPOSE_PROJECT_NAME:-<unset>}, expected lumogis-test)" >&2
  exit 2
fi

export COMPOSE_PROFILES=
export COMPOSE_FILE=docker-compose.yml:tests/compose/docker-compose.test.yml:tests/compose/docker-compose.public-rc-stack.yml

docker compose --env-file "$ROOT/$ENV_FILE" exec -T --workdir /project/orchestrator orchestrator \
  python -m scripts.seed_public_rc_ingest_owner
