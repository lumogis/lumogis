#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# LUM-894 — scripts/test-env.sh: `auto` tier resolution, image-tag determinism,
# and refusal of unimplemented tiers. Needs neither Docker nor a network:
# LUMOGIS_TEST_ENV_CHANGED_FILES stands in for the git diff.
# LUM-1100 — fixtures: `--with` / `fixtures` resolution, and the Home Assistant
# wiring (both compose files on up and down, tokens by name only, token
# directory removed) against a recording `docker` stub, so no Docker is needed.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TE="${REPO_ROOT}/scripts/test-env.sh"

failures=0

assert_eq() {
  local label="$1" expected="$2" actual="$3"
  if [[ "$expected" != "$actual" ]]; then
    echo "FAIL: $label (expected '$expected', got '$actual')" >&2
    failures=$((failures + 1))
  fi
}

tier_for() {
  # $1 = changed files (newline-separated); rest = command
  local files="$1"
  shift
  LUMOGIS_TEST_ENV_CHANGED_FILES="$files" "$TE" tier -- "$@" | cut -d' ' -f1
}

assert_eq "integration command picks tier 2" 2 \
  "$(tier_for "README.md" python -m pytest tests/integration -q)"
assert_eq "make test-integration picks tier 2" 2 \
  "$(tier_for "" make test-integration)"
assert_eq "make test picks tier 2 (it collects the integration directory)" 2 \
  "$(tier_for "" make test)"
assert_eq "make -k test picks tier 2" 2 \
  "$(tier_for "" make -k test)"
assert_eq "make test-kg picks tier 1" 1 \
  "$(tier_for "" make test-kg)"
assert_eq "migration change picks tier 2" 2 \
  "$(tier_for "postgres/migrations/099-x.sql" make lint)"
assert_eq "adapter change picks tier 2" 2 \
  "$(tier_for $'docs/a.md\norchestrator/adapters/qdrant_store.py' make lint)"
assert_eq "visibility change picks tier 2" 2 \
  "$(tier_for "orchestrator/visibility.py" make lint)"
assert_eq "web-only change picks tier 1" 1 \
  "$(tier_for "clients/lumogis-web/src/App.tsx" make web-test)"
assert_eq "empty diff picks tier 1" 1 \
  "$(tier_for "" make lint)"
assert_eq "prefix match is anchored" 1 \
  "$(tier_for "docs/postgres/notes.md" make lint)"

# A base that cannot be resolved falls towards MORE coverage, and says so.
out="$(env -u LUMOGIS_TEST_ENV_CHANGED_FILES "$TE" tier --base refs/heads/does-not-exist-lum894 -- make lint)"
assert_eq "unresolvable base picks tier 2" 2 "${out%% *}"
[[ "$out" == *"cannot diff"* ]] || { echo "FAIL: unresolvable base gives no reason: $out" >&2; failures=$((failures + 1)); }

# The tag is a pure function of the image inputs.
t1="$("$TE" tag)"
t2="$("$TE" tag)"
assert_eq "tag is deterministic" "$t1" "$t2"
[[ "$t1" =~ ^lumogis-test-runner:[0-9a-f]{16}$ ]] || { echo "FAIL: tag shape: $t1" >&2; failures=$((failures + 1)); }

# Tiers 3 and 4 are not built yet; asking for one must fail loudly, before Docker.
set +e
err="$("$TE" run --tier 3 -- true 2>&1)"
rc=$?
set -e
assert_eq "tier 3 exits 2" 2 "$rc"
[[ "$err" == *"not implemented"* ]] || { echo "FAIL: tier 3 message: $err" >&2; failures=$((failures + 1)); }

# ── fixtures (LUM-1100) ──────────────────────────────────────────────────────

fixtures_for() {
  # $1 = changed files (newline-separated); the command is never an input
  local files="$1"
  LUMOGIS_TEST_ENV_CHANGED_FILES="$files" "$TE" fixtures | cut -d' ' -f1
}

# B1 an empty diff picks nothing, however a test is invoked: the command is
# never matched, or every mock-only unit test that names Home Assistant would
# pull an image and boot it.
assert_eq "B1 empty diff picks no fixture" none "$(fixtures_for "")"
# B2
assert_eq "B2 a fixture file picks home-assistant" home-assistant \
  "$(fixtures_for "docker/test-env/ha/configuration.yaml")"
assert_eq "B2 and tier 2" 2 "$(tier_for "docker/test-env/ha/configuration.yaml" make lint)"
# B3 tier-2 paths do not imply the fixture
assert_eq "B3 tier-2 paths do not imply the fixture" none \
  "$(fixtures_for $'README.md\norchestrator/tests/integration/test_chat_search_live.py')"
# B4
assert_eq "B4 --with none turns auto off" none \
  "$(LUMOGIS_TEST_ENV_CHANGED_FILES=docker/test-env/house/house-night.json "$TE" fixtures --with none | cut -d' ' -f1)"
# B4b `fixtures` takes the --opt=value forms `run` takes
assert_eq "B4b --with=none turns auto off" none \
  "$(LUMOGIS_TEST_ENV_CHANGED_FILES=docker/test-env/house/house-night.json "$TE" fixtures --with=none | cut -d' ' -f1)"
# B8
out="$(env -u LUMOGIS_TEST_ENV_CHANGED_FILES "$TE" fixtures --base refs/heads/does-not-exist-lum1100)"
assert_eq "B8 unresolvable base adds no fixture" none "${out%% *}"
[[ "$out" == *"cannot diff"* ]] || { echo "FAIL: B8 gives no reason: $out" >&2; failures=$((failures + 1)); }
# B10 `tier` agrees with `fixtures`: whenever the diff picks the fixture, the tier is 2
for path in docker/test-env/compose.ha.yml docker/test-env/prepare_ha.py \
    docker/test-env/ha/scripts.yaml docker/test-env/house/frigate_stub.py \
    orchestrator/tests/integration/_ha_guard.py \
    orchestrator/tests/integration/test_home_assistant_fixture_live.py; do
  assert_eq "B10 $path picks home-assistant" home-assistant "$(fixtures_for "$path")"
  assert_eq "B10 $path picks tier 2" 2 "$(tier_for "$path" make lint)"
done
# B11 the script's own wiring and mock-only unit tests do not pull Home Assistant
assert_eq "B11 scripts/test-env.sh is not a fixture path" none "$(fixtures_for "scripts/test-env.sh")"
assert_eq "B11 a mock-only unit test is not a fixture path" none \
  "$(fixtures_for "orchestrator/tests/test_home_assistant_component.py")"

# B12 the merged project is valid (needs the compose CLI, not a daemon)
if docker compose version >/dev/null 2>&1; then
  if ! LUMOGIS_TEST_ENV_PG_PASSWORD=x LUMOGIS_TEST_ENV_RUNNER_IMAGE=x LUMOGIS_TEST_HA_TZ=Asia/Kolkata \
      docker compose -p b12 -f "$REPO_ROOT/docker/test-env/compose.dbs.yml" \
        -f "$REPO_ROOT/docker/test-env/compose.ha.yml" config -q; then
    echo "FAIL: B12 the merged compose project does not validate" >&2
    failures=$((failures + 1))
  fi
else
  echo "B12 skipped: no docker compose"
fi

# A `docker` on PATH that records every call (argv joined by the unit separator,
# one line per call) and answers 0 to everything, so `run` can be driven end to
# end with no Docker. The stub also plays prepare_ha.py: it writes two tokens
# into --token-dir, or fails when mode is "prepare-fails".
US=$'\x1f'
make_docker_stub() {
  local dir="$1" mode="$2"
  mkdir -p "$dir/rt"
  cat >"$dir/docker" <<STUB
#!/usr/bin/env bash
dir="$dir"
touch "\$dir/called"
line=""
for a in "\$@"; do line+="\$a"\$'\x1f'; done
printf '%s\n' "\$line" >>"\$dir/calls"
prev=""
is_prepare=0
is_runner=0
token_dir=""
for a in "\$@"; do
  [[ "\$a" == *prepare_ha.py ]] && is_prepare=1
  [[ "\$a" == *-runner ]] && is_runner=1
  [[ "\$prev" == --token-dir ]] && token_dir="\$a"
  prev="\$a"
done
if [[ "\$is_prepare" == 1 ]]; then
  [[ "$mode" == prepare-fails ]] && exit 1
  printf 'stub-owner-token-B13' >"\$token_dir/owner"
  printf 'stub-user-token-B13' >"\$token_dir/user"
fi
if [[ "\$is_runner" == 1 ]]; then
  printf 'LUMOGIS_TEST_HA_TOKEN=%s\nLUMOGIS_TEST_HA_USER_TOKEN=%s\n' \
    "\${LUMOGIS_TEST_HA_TOKEN-}" "\${LUMOGIS_TEST_HA_USER_TOKEN-}" >"\$dir/runner_env"
fi
exit 0
STUB
  chmod +x "$dir/docker"
}

stubdirs=()
cleanup_stubs() { [[ ${#stubdirs[@]} -eq 0 ]] || rm -rf "${stubdirs[@]}"; }
trap cleanup_stubs EXIT

run_with_stub() {
  # $1 = stub dir; rest = test-env.sh arguments. Prints stderr, sets run_rc.
  local dir="$1"
  shift
  set +e
  run_err="$(PATH="$dir:$PATH" XDG_RUNTIME_DIR="$dir/rt" LUMOGIS_TEST_ENV_NO_BUILD=1 \
    LUMOGIS_TEST_ENV_CHANGED_FILES=README.md "$TE" "$@" 2>&1 >/dev/null)"
  run_rc=$?
  set -e
}

# B5-B7 refusals come before Docker: the stub is never called.
stub="$(mktemp -d)"
stubdirs+=("$stub")
make_docker_stub "$stub" ok
run_with_stub "$stub" run --tier 1 --with home-assistant -- true
assert_eq "B5 --tier 1 with a fixture exits 2" 2 "$run_rc"
[[ "$run_err" == *"needs tier 2"* ]] || { echo "FAIL: B5 message: $run_err" >&2; failures=$((failures + 1)); }
assert_eq "B5 Docker was not touched" "" "$([[ -e "$stub/called" ]] && echo called)"
run_with_stub "$stub" run --with frigate -- true
assert_eq "B6 unknown fixture exits 2" 2 "$run_rc"
[[ "$run_err" == *"unknown fixture 'frigate'"* ]] || { echo "FAIL: B6 message: $run_err" >&2; failures=$((failures + 1)); }
run_with_stub "$stub" run --with none --with home-assistant -- true
assert_eq "B7 none mixed with a fixture exits 2" 2 "$run_rc"
assert_eq "B6/B7 Docker was not touched" "" "$([[ -e "$stub/called" ]] && echo called)"

# B13 a full run against the recording stub
stub="$(mktemp -d)"
stubdirs+=("$stub")
make_docker_stub "$stub" ok
run_with_stub "$stub" run --with home-assistant -- true
assert_eq "B13 run exits 0" 0 "$run_rc"
both="-f${US}${REPO_ROOT}/docker/test-env/compose.dbs.yml${US}-f${US}${REPO_ROOT}/docker/test-env/compose.ha.yml${US}"
up_line="$(grep -F "${US}up${US}" "$stub/calls" | grep -F "compose${US}" | head -1 || true)"
down_line="$(grep -F "${US}down${US}" "$stub/calls" | head -1 || true)"
[[ "$up_line" == *"$both"* ]] || { echo "FAIL: B13 up lacks both compose files: $up_line" >&2; failures=$((failures + 1)); }
[[ "$down_line" == *"$both"* ]] || { echo "FAIL: B13 down lacks both compose files: $down_line" >&2; failures=$((failures + 1)); }
runner_line="$(grep -F -- "-runner${US}" "$stub/calls" | head -1 || true)"
[[ "$runner_line" == *"-e${US}LUMOGIS_TEST_HA_TOKEN${US}-e${US}LUMOGIS_TEST_HA_USER_TOKEN${US}"* ]] \
  || { echo "FAIL: B13 runner call does not pass the tokens by name: $runner_line" >&2; failures=$((failures + 1)); }
if grep -q -e 'stub-owner-token-B13' -e 'stub-user-token-B13' "$stub/calls"; then
  echo "FAIL: B13 a token value is on a docker command line" >&2
  failures=$((failures + 1))
fi
grep -q '^LUMOGIS_TEST_HA_TOKEN=stub-owner-token-B13$' "$stub/runner_env" \
  || { echo "FAIL: B13 the owner token did not reach the runner's environment" >&2; failures=$((failures + 1)); }
grep -q '^LUMOGIS_TEST_HA_USER_TOKEN=stub-user-token-B13$' "$stub/runner_env" \
  || { echo "FAIL: B13 the user token did not reach the runner's environment" >&2; failures=$((failures + 1)); }
prepare_ha_line="$(grep -F "prepare_ha.py" "$stub/calls" | head -1 || true)"
[[ -n "$prepare_ha_line" && "$prepare_ha_line" != *POSTGRES_PASSWORD* ]] \
  || { echo "FAIL: B13 prepare-ha call missing or carries the database password: $prepare_ha_line" >&2; failures=$((failures + 1)); }
assert_eq "B13 no token directory is left" "" "$(find "$stub/rt" -name '*-ha-token.*' | head -1)"
[[ "$run_err" != *stub-owner-token-B13* && "$run_err" != *stub-user-token-B13* ]] \
  || { echo "FAIL: B13 a token is in the script's output" >&2; failures=$((failures + 1)); }

# B13b a run that chose no fixture still tears down with BOTH files (teardown
# and `gc` never need to know which fixtures a run chose), and starts only the
# databases.
stub="$(mktemp -d)"
stubdirs+=("$stub")
make_docker_stub "$stub" ok
run_with_stub "$stub" run --tier 2 --with none -- true
assert_eq "B13b run exits 0" 0 "$run_rc"
up_line="$(grep -F "${US}up${US}" "$stub/calls" | grep -F "compose${US}" | head -1 || true)"
down_line="$(grep -F "${US}down${US}" "$stub/calls" | head -1 || true)"
[[ "$up_line" != *compose.ha.yml* ]] || { echo "FAIL: B13b up names the Home Assistant file: $up_line" >&2; failures=$((failures + 1)); }
[[ "$down_line" == *"$both"* ]] || { echo "FAIL: B13b down lacks both compose files: $down_line" >&2; failures=$((failures + 1)); }
if grep -qF "prepare_ha.py" "$stub/calls"; then
  echo "FAIL: B13b Home Assistant was prepared without being asked" >&2
  failures=$((failures + 1))
fi

# B9 a fixture the diff chose is dropped, with its own reason, when --tier 1 is
# explicit (only a NAMED fixture refuses tier 1).
stub="$(mktemp -d)"
stubdirs+=("$stub")
make_docker_stub "$stub" ok
set +e
run_err="$(PATH="$stub:$PATH" XDG_RUNTIME_DIR="$stub/rt" LUMOGIS_TEST_ENV_NO_BUILD=1 \
  LUMOGIS_TEST_ENV_CHANGED_FILES=docker/test-env/ha/scripts.yaml "$TE" run --tier 1 -- true 2>&1 >/dev/null)"
run_rc=$?
set -e
assert_eq "B9 diff-chosen fixture with --tier 1 runs at tier 1" 0 "$run_rc"
[[ "$run_err" == *"fixtures: none (--tier 1 given)"* ]] \
  || { echo "FAIL: B9 fixtures line: $run_err" >&2; failures=$((failures + 1)); }
if grep -qF "prepare_ha.py" "$stub/calls"; then
  echo "FAIL: B9 Home Assistant was prepared at tier 1" >&2
  failures=$((failures + 1))
fi
# B9b the same diff at auto tier is promoted to tier 2 with the fixture
stub="$(mktemp -d)"
stubdirs+=("$stub")
make_docker_stub "$stub" ok
set +e
run_err="$(PATH="$stub:$PATH" XDG_RUNTIME_DIR="$stub/rt" LUMOGIS_TEST_ENV_NO_BUILD=1 \
  LUMOGIS_TEST_ENV_CHANGED_FILES=docker/test-env/ha/scripts.yaml "$TE" run -- true 2>&1 >/dev/null)"
run_rc=$?
set -e
assert_eq "B9b auto run with a fixture path succeeds" 0 "$run_rc"
[[ "$run_err" == *"tier 2"* && "$run_err" == *"fixtures: home-assistant"* ]] \
  || { echo "FAIL: B9b tier/fixtures lines: $run_err" >&2; failures=$((failures + 1)); }
grep -qF "prepare_ha.py" "$stub/calls" \
  || { echo "FAIL: B9b Home Assistant was not prepared" >&2; failures=$((failures + 1)); }

# B14 the same, but preparation fails
stub="$(mktemp -d)"
stubdirs+=("$stub")
make_docker_stub "$stub" prepare-fails
run_with_stub "$stub" run --with home-assistant -- true
assert_eq "B14 a failed preparation exits 2" 2 "$run_rc"
[[ "$run_err" == *"Home Assistant preparation failed"* ]] || { echo "FAIL: B14 message: $run_err" >&2; failures=$((failures + 1)); }
grep -qF "logs${US}--tail${US}200${US}homeassistant${US}frigate-stub${US}" "$stub/calls" \
  || { echo "FAIL: B14 no log tail of the fixture services" >&2; failures=$((failures + 1)); }
down_line="$(grep -F "${US}down${US}" "$stub/calls" | head -1 || true)"
[[ "$down_line" == *"$both"* ]] || { echo "FAIL: B14 down lacks both compose files: $down_line" >&2; failures=$((failures + 1)); }
if grep -qF -- "-runner${US}" "$stub/calls"; then
  echo "FAIL: B14 the runner started after a failed preparation" >&2
  failures=$((failures + 1))
fi
assert_eq "B14 no token directory is left" "" "$(find "$stub/rt" -name '*-ha-token.*' | head -1)"

if [[ "$failures" -gt 0 ]]; then
  echo "test_test_env: $failures failure(s)" >&2
  exit 1
fi
echo "test_test_env: ok"
