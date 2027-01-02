#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# LUM-1059 — contract tests for with-egress-lock.sh against a fake `docker` on PATH. No Docker.
# Holders and long-running commands wait on a release file, never on a fixed sleep, so no case
# depends on wall-clock timing on a loaded runner.
# The single-quoted `bash -c` bodies are meant to expand in the child, not here.
# shellcheck disable=SC2016
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
WRAPPER="$REPO/.github/scripts/with-egress-lock.sh"
TMP="$(mktemp -d)"
# Kill any lock holder or wrapper still running, so a failing case cannot leave one behind.
trap 'jobs -p | xargs -r kill 2>/dev/null || true; touch "$TMP/release"; rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin" "$TMP/net"
CALLS="$TMP/calls.log"
L="$TMP/lockdir/egress.lock"
export TMP L

fail() {
  printf 'test-with-egress-lock: FAIL: %s\n' "$*" >&2
  if [[ -f "$CALLS" ]]; then sed 's/^/  calls: /' "$CALLS" >&2; fi
  if [[ -f "$TMP/out" ]]; then sed 's/^/  out: /' "$TMP/out" >&2; fi
  exit 1
}

cat >"$TMP/bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >>"$TMP/calls.log"
case "$1" in
  compose)
    printf '%s' "${FAKE_COMPOSE_OUT:-}"
    exit "${FAKE_DOCKER_RC:-0}" ;;
  network)
    case "$2" in
      ls) for id in ${FAKE_NETWORK_IDS:-}; do echo "$id"; done; exit 0 ;;
      inspect)
        # Real docker prints JSON without this exact template, which would never match 172.31.
        case "$*" in
          *"--format {{.Name}}|{{index .Labels \"com.docker.compose.project\"}}|{{range .IPAM.Config}}{{.Subnet}} {{end}} "*) ;;
          *) exit 1 ;;
        esac
        cat "$TMP/net/${*: -1}"; exit 0 ;;
    esac ;;
esac
exit 0
EOF
chmod +x "$TMP/bin/docker"
export PATH="$TMP/bin:$PATH"

# run <args...>: runs the wrapper, captures output in $TMP/out and the status in $rc.
run() {
  : >"$CALLS"
  rc=0
  "$WRAPPER" "$@" >"$TMP/out" 2>&1 || rc=$?
}
expect_rc() { [[ "$rc" == "$1" ]] || fail "$2: expected rc $1, got $rc"; }
expect_out() { grep -qF -- "$1" "$TMP/out" || fail "$2: output lacks '$1'"; }
expect_no_calls() { ! grep -q "$1" "$CALLS" || fail "$2: calls.log has '$1'"; }

# A holder that takes the lock, signals ready, and waits for the release file.
start_holder() {
  rm -f "$TMP/ready" "$TMP/release"
  bash -c 'exec 9>>"$L"; flock 9; echo held >"$TMP/ready"; until [ -e "$TMP/release" ]; do sleep 0.1; done' &
  holder=$!
  local i
  for ((i = 0; i < 100; i++)); do [[ -e "$TMP/ready" ]] && return 0; sleep 0.1; done
  fail "holder never took the lock"
}
mkdir -p "$(dirname "$L")"

# T1 status pass-through
run --lock-file "$L" -- bash -c 'echo CMD >>"$TMP/calls.log"; exit 0'
expect_rc 0 T1a
run --lock-file "$L" -- bash -c 'exit 7'
expect_rc 7 T1b

# T2 sweep shape and order: three compose calls, one per project, before the command
run --lock-file "$L" -- bash -c 'echo CMD >>"$TMP/calls.log"'
expect_rc 0 T2
[[ "$(grep -c '^docker compose' "$CALLS")" == 3 ]] || fail "T2: want exactly three compose calls"
[[ "$(grep -n '^CMD' "$CALLS" | cut -d: -f1)" -gt "$(grep -n '^docker compose' "$CALLS" | tail -1 | cut -d: -f1)" ]] || fail "T2: sweep must precede CMD"
for pair in \
  "lum618-egress-containment|docker-compose.egress-containment-test.yml" \
  "lum625-imap-egress|docker-compose.egress-imap-test.yml" \
  "lum572-egress-guard|docker-compose.egress-guard-test.yml"; do
  p="${pair%%|*}"
  f="${pair#*|}"
  [[ -f "$REPO/tests/compose/$f" ]] || fail "T2: fixture $f does not exist"
  line=$(grep -F -- "-p $p " "$CALLS" || true)
  [[ -n "$line" ]] || fail "T2: no sweep for $p"
  for want in "--project-directory $REPO" "-f $REPO/tests/compose/$f" "down -v --remove-orphans --timeout 5"; do
    [[ "$line" == *"$want"* ]] || fail "T2: $p call lacks '$want'"
  done
done

# T3 sweep failure continues, compose output shown indented
FAKE_DOCKER_RC=1 FAKE_COMPOSE_OUT='boom: network in use' run --lock-file "$L" -- bash -c 'echo CMD >>"$TMP/calls.log"'
expect_rc 0 T3
for p in lum618-egress-containment lum625-imap-egress lum572-egress-guard; do
  expect_out "sweep: compose down failed for $p" T3
done
expect_out "    boom: network in use" T3
grep -q '^CMD' "$CALLS" || fail "T3: command did not run"

# T4 contention times out without sweeping
start_holder
run --lock-file "$L" --wait 1 -- bash -c 'echo CMD >>"$TMP/calls.log"'
expect_rc 75 T4
expect_out "::error::with-egress-lock:" T4
expect_no_calls '^docker' T4
expect_no_calls '^CMD' T4
touch "$TMP/release"
wait "$holder"

# T5 waits, then runs
start_holder
: >"$CALLS"
"$WRAPPER" --lock-file "$L" --wait 60 -- bash -c 'echo CMD >>"$TMP/calls.log"' >"$TMP/out" 2>&1 &
waiter=$!
for ((i = 0; i < 100; i++)); do grep -qF 'waiting up to 60s' "$TMP/out" && break; sleep 0.1; done
grep -qF 'waiting up to 60s' "$TMP/out" || fail "T5: wrapper never reported waiting"
touch "$TMP/release"
rc=0
wait "$waiter" || rc=$?
wait "$holder"
expect_rc 0 T5
expect_out "acquired after" T5
grep -q '^CMD' "$CALLS" || fail "T5: command did not run"

# T6 a dead holder frees the lock
start_holder
kill -9 "$holder"
wait "$holder" 2>/dev/null || true
run --lock-file "$L" --wait 30 -- bash -c 'echo CMD >>"$TMP/calls.log"'
expect_rc 0 T6
grep -q '^CMD' "$CALLS" || fail "T6: command did not run"

# T7 the lock spans the command's life
rm -f "$TMP/a" "$TMP/release"
"$WRAPPER" --lock-file "$L" -- bash -c 'echo started >"$TMP/a"; until [ -e "$TMP/release" ]; do sleep 0.1; done' >"$TMP/out_a" 2>&1 &
wa=$!
for ((i = 0; i < 100; i++)); do [[ -e "$TMP/a" ]] && break; sleep 0.1; done
[[ -e "$TMP/a" ]] || fail "T7: first wrapper never started its command"
run --lock-file "$L" --wait 0 -- true
expect_rc 75 T7
touch "$TMP/release"
rc=0
wait "$wa" || rc=$?
expect_rc 0 "T7 (first wrapper)"

# T8 lock directory is created
run --lock-file "$TMP/new/dir/x.lock" -- true
expect_rc 0 T8
[[ -e "$TMP/new/dir/x.lock" ]] || fail "T8: lock file not created"

# T9 exec keeps the pid, so a cancel's signals reach the proof
rm -f "$TMP/c.pid"
"$WRAPPER" --lock-file "$L" -- bash -c 'echo $$ >"$TMP/c.pid"' >"$TMP/out" 2>&1 &
wpid=$!
wait "$wpid" || true
[[ "$(cat "$TMP/c.pid")" == "$wpid" ]] || fail "T9: command pid $(cat "$TMP/c.pid") differs from wrapper pid $wpid (exec missing)"

# T10 default lock path under HOME
HOME="$TMP/home" run -- true
expect_rc 0 T10
[[ -e "$TMP/home/.cache/lumogis-ci/egress-live.lock" ]] || fail "T10: default lock file missing"
expect_out "with-egress-lock: lock $TMP/home/.cache/lumogis-ci/egress-live.lock" T10

# T11 every fixture pinning the egress subnet is in the wrapper's table
while IFS= read -r f; do
  grep -qF "$(basename "$f")" "$WRAPPER" || fail "T11: $(basename "$f") pins 172.31. but is not in the wrapper's table"
done < <(grep -l '172\.31\.' "$REPO"/tests/compose/*.yml)

# T12 a foreign network on 172.31.x is named, never removed
printf '%s\n' 'lumogis-ci-x_default|lumogis-ci-x|172.31.0.0/16 ' >"$TMP/net/n1"
printf '%s\n' 'lum625-imap-egress_egress|lum625-imap-egress|172.31.0.0/24 ' >"$TMP/net/n2"
printf '%s\n' 'other|none-project|172.27.0.0/16 ' >"$TMP/net/n3"
printf '%s\n' 'bare||172.31.5.0/24 ' >"$TMP/net/n4"
FAKE_NETWORK_IDS="n1 n2 n3 n4" run --lock-file "$L" --subnet-wait 0 -- bash -c 'echo CMD >>"$TMP/calls.log"'
expect_rc 0 T12
expect_out "::warning::with-egress-lock: network lumogis-ci-x_default (compose project lumogis-ci-x) holds 172.31.0.0/16" T12
expect_out "network bare (compose project none) holds 172.31.5.0/24" T12
[[ "$(grep -c '::warning::' "$TMP/out")" == 2 ]] || fail "T12: want exactly two warnings"
! grep -q 'lum625-imap-egress_egress' "$TMP/out" || fail "T12: own project's network was named"
! grep -q 'other' "$TMP/out" || fail "T12: non-172.31 network was named"
expect_no_calls 'network rm' T12
expect_no_calls 'prune' T12
grep -q '^CMD' "$CALLS" || fail "T12: command did not run"

# T13 waits for another CI job's network to go, then runs without a warning (LUM-1138)
: >"$CALLS"
FAKE_NETWORK_IDS="n1" "$WRAPPER" --lock-file "$L" --subnet-wait 60 -- bash -c 'echo CMD >>"$TMP/calls.log"' >"$TMP/out" 2>&1 &
waiter=$!
for ((i = 0; i < 100; i++)); do grep -qF 'waiting up to 60s for it to go' "$TMP/out" && break; sleep 0.1; done
expect_out "network lumogis-ci-x_default of another CI job holds 172.31.0.0/16; waiting up to 60s" T13
expect_no_calls '^CMD' T13
rm "$TMP/net/n1"
rc=0
wait "$waiter" || rc=$?
expect_rc 0 T13
expect_out "172.31.0.0/24 free after" T13
! grep -q '::warning::' "$TMP/out" || fail "T13: warned about a network that is gone"
grep -q '^CMD' "$CALLS" || fail "T13: command did not run"

# T14 the wait ends: the network is named and the command still runs
printf '%s\n' 'lumogis-ci-x_default|lumogis-ci-x|172.31.0.0/16 ' >"$TMP/net/n1"
FAKE_NETWORK_IDS="n1" run --lock-file "$L" --subnet-wait 3 -- bash -c 'echo CMD >>"$TMP/calls.log"'
expect_rc 0 T14
expect_out "::warning::with-egress-lock: network lumogis-ci-x_default" T14
grep -q '^CMD' "$CALLS" || fail "T14: command did not run"

# T15 a network that is not CI's is named at once, never waited for
FAKE_NETWORK_IDS="n4" run --lock-file "$L" -- true
expect_rc 0 T15
expect_out "network bare (compose project none) holds 172.31.5.0/24" T15
! grep -q 'waiting up to' "$TMP/out" || fail "T15: waited for a network that is not CI's"

# T16 the network of a job's service containers is another CI job's too
printf '%s\n' 'github_network_22608f0a||172.31.0.0/16 ' >"$TMP/net/n5"
FAKE_NETWORK_IDS="n5" run --lock-file "$L" --subnet-wait 3 -- true
expect_rc 0 T16
expect_out "network github_network_22608f0a of another CI job holds 172.31.0.0/16; waiting up to 3s" T16

# Negative cases
run --lock-file "$L" --bogus 1 -- true
expect_rc 2 N1
run --lock-file "$L" --wait 5
expect_rc 2 N2
run --lock-file "$L" --wait abc -- true
expect_rc 2 N3
run --lock-file "$L" --subnet-wait abc -- true
expect_rc 2 N3b
DOCKER_HOST=tcp://1.2.3.4:2375 run --lock-file "$L" -- true
expect_rc 2 N4
expect_no_calls '^docker' N4
DOCKER_HOST=unix:///var/run/docker.sock run --lock-file "$L" -- true
expect_rc 0 N4b
[[ "$(grep -c '^docker compose' "$CALLS")" == 3 ]] || fail "N4b: want three sweep lines"

# N5: no flock on PATH
mkdir -p "$TMP/noflock"
for tool in bash dirname mkdir; do ln -sf "$(command -v "$tool")" "$TMP/noflock/$tool"; done
cp "$TMP/bin/docker" "$TMP/noflock/docker"
rc=0
PATH="$TMP/noflock" "$(command -v bash)" "$WRAPPER" --lock-file "$L" -- true >"$TMP/out" 2>&1 || rc=$?
expect_rc 2 N5
expect_out "flock(1) required" N5

# N6: HOME unset or empty
rc=0
env -u HOME "$WRAPPER" -- true >"$TMP/out" 2>&1 || rc=$?
expect_rc 2 N6a
expect_out "with-egress-lock: HOME is not set" N6a
rc=0
HOME='' "$WRAPPER" -- true >"$TMP/out" 2>&1 || rc=$?
expect_rc 2 N6b
expect_out "with-egress-lock: HOME is not set" N6b

# N7: unwritable lock directory (a mode bit does not bind root)
if [[ "$(id -u)" == 0 ]]; then
  echo "test-with-egress-lock: N7 skipped (running as root)"
else
  mkdir -p "$TMP/ro"
  chmod 555 "$TMP/ro"
  run --lock-file "$TMP/ro/x.lock" -- true
  chmod 755 "$TMP/ro"
  expect_rc 2 N7
  expect_out "with-egress-lock: cannot open lock file" N7
  ! grep -q '^[^ ]*bash:' "$TMP/out" || fail "N7: raw bash error reached the log"
fi

# N8: any flock failure other than conflict/timeout is exit 2, never "held"
mkdir -p "$TMP/badflock"
printf '#!/bin/sh\nexit 1\n' >"$TMP/badflock/flock"
chmod +x "$TMP/badflock/flock"
PATH="$TMP/badflock:$PATH" run --lock-file "$L" -- bash -c 'echo CMD >>"$TMP/calls.log"'
expect_rc 2 N8
expect_out "flock failed (rc 1)" N8
! grep -q 'held\|::error::' "$TMP/out" || fail "N8: reported as a held lock"
expect_no_calls '^docker' N8
expect_no_calls '^CMD' N8

echo "test-with-egress-lock: OK"
