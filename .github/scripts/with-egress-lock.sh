#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# LUM-1059 — run a live egress proof under a host-wide lock, after removing the leftovers of the
# three fixed-name egress stacks.
#
# Why. The live egress proofs mount the real docker/egress-proxy/squid.conf, which matches
# sources by fixed addresses in 172.31.0.0/24, and their compose projects have fixed names. All
# self-hosted runners share one Docker daemon, so two proofs that overlap (from different jobs,
# refs or workflows) fail at `compose up` with "Pool overlaps", or tear down each other's
# stack. This wrapper takes one flock, removes the three stacks by exact project name while it
# holds the lock, then runs the proof.
#
# Why not `concurrency.queue`: actionlint v1.7.12 rejects the key. Revisit when actionlint
# accepts it and job-level support is confirmed; the sweep stays either way.
#
# Why not sweep-stale-ci-stacks.sh: that script removes stacks by age and only if the project
# name and an ownership label match the lumogis-ci-<lane>-... contract. The egress fixtures have
# fixed names and no label, and widening that contract would weaken the one script that removes
# stacks by age. This one runs `docker compose down` on three hard-coded names, never by prefix
# or label, and never prunes.
#
# Usage: with-egress-lock.sh [--wait SECONDS] [--subnet-wait SECONDS] [--lock-file PATH] -- command [args...]
#   --wait SECONDS    how long to wait for the lock (default 600)
#   --subnet-wait SECONDS  how long to wait, holding the lock, while another CI job's network
#                     holds an address in 172.31.x (default 360; LUM-1138)
#   --lock-file PATH  test seam; no workflow passes it (default $HOME/.cache/lumogis-ci/egress-live.lock)
#
# Exit status: the command's own status (the command is exec'd, so it keeps this process's pid
# and no wrapper process stays between the step shell and the command); 75 when the lock was
# not acquired within --wait; 2 for bad arguments, a non-local DOCKER_HOST, missing flock, an
# unset HOME, a lock file that cannot be opened, or any other flock failure. Every exit-2
# message starts with `with-egress-lock:`.
#
# Stable surface (a future general host lock for shared test stacks may rely on it): the lock
# path under $HOME/.cache/lumogis-ci/, fd-based `flock -w` with a timeout below the job timeout,
# exit 75 on conflict or timeout, and a sweep only under the lock. The project table below is
# the part that changes: a new live egress proof with a fixed project is added to it.
#
# NOT covered by the lock: a hand-run RC stack (`make verify-public-rc*`) brings up
# docker-compose.egress.yml, whose network pins 172.31.0.0/24 without taking this lock, so the
# proofs fail at `compose up` while it runs. Any other network the daemon's default pool gave an
# address in 172.31.0.0/16 does the same. If it belongs to another CI job (project lumogis-ci-*,
# or a github_network_* of its service containers) this script waits for that job to finish; it
# names every other one, and never removes any.
# The durable fix is a daemon `default-address-pools` setting that leaves 172.31.0.0/16 out.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

# project|fixture (relative to the repo root). The only stacks this script ever removes.
PROJECTS=(
  "lum618-egress-containment|tests/compose/docker-compose.egress-containment-test.yml"
  "lum625-imap-egress|tests/compose/docker-compose.egress-imap-test.yml"
  "lum572-egress-guard|tests/compose/docker-compose.egress-guard-test.yml"
)

wait_s=600
subnet_wait_s=360
lock=""
while (($#)); do
  case "$1" in
    --wait)
      (($# >= 2)) || { echo "with-egress-lock: --wait needs a value" >&2; exit 2; }
      wait_s="$2"; shift 2 ;;
    --subnet-wait)
      (($# >= 2)) || { echo "with-egress-lock: --subnet-wait needs a value" >&2; exit 2; }
      subnet_wait_s="$2"; shift 2 ;;
    --lock-file)
      (($# >= 2)) || { echo "with-egress-lock: --lock-file needs a value" >&2; exit 2; }
      lock="$2"; shift 2 ;;
    --) shift; break ;;
    *) echo "with-egress-lock: unknown option: $1" >&2; exit 2 ;;
  esac
done
(($#)) || { echo "with-egress-lock: no command given (use -- command ...)" >&2; exit 2; }
[[ "$wait_s" =~ ^[0-9]+$ ]] || { echo "with-egress-lock: --wait must be a whole number of seconds" >&2; exit 2; }
[[ "$subnet_wait_s" =~ ^[0-9]+$ ]] || { echo "with-egress-lock: --subnet-wait must be a whole number of seconds" >&2; exit 2; }

if [[ -z "$lock" ]]; then
  if [[ -z "${HOME:-}" ]]; then
    echo "with-egress-lock: HOME is not set; cannot place the lock" >&2
    exit 2
  fi
  lock="$HOME/.cache/lumogis-ci/egress-live.lock"
fi
echo "with-egress-lock: lock $lock"

command -v flock >/dev/null 2>&1 || { echo "with-egress-lock: flock(1) required" >&2; exit 2; }

# Same rule as sweep-stale-ci-stacks.sh: this removes stacks, so only on the local daemon.
if [[ -n "${DOCKER_HOST:-}" && "$DOCKER_HOST" != unix://* ]]; then
  echo "with-egress-lock: refusing a non-local DOCKER_HOST" >&2
  exit 2
fi

# Append, never truncate: someone else may hold the file. The brace group runs in this shell, so
# fd 9 stays open for the command.
if ! mkdir -p "$(dirname "$lock")" 2>/dev/null || ! { exec 9>>"$lock"; } 2>/dev/null; then
  echo "with-egress-lock: cannot open lock file $lock" >&2
  exit 2
fi

# -E 75 so only a real conflict or timeout returns 75; any other flock failure is a different rc.
rc=0
flock -n -E 75 9 || rc=$?
if ((rc == 75)); then
  echo "with-egress-lock: waiting up to ${wait_s}s for $lock"
  start=$SECONDS
  rc=0
  flock -w "$wait_s" -E 75 9 || rc=$?
  if ((rc == 75)); then
    echo "::error::with-egress-lock: another live egress proof held $lock for over ${wait_s}s"
    exit 75
  fi
  if ((rc == 0)); then
    echo "with-egress-lock: acquired after $((SECONDS - start))s"
  fi
fi
if ((rc != 0)); then
  echo "with-egress-lock: flock failed (rc $rc) on $lock" >&2
  exit 2
fi

# Under the lock: no CI egress proof is live now, so leftovers of a cancelled one can go. A
# failed `down` is logged and skipped; the proof's own `compose up` then fails loudly if the
# leftover still blocks it.
for entry in "${PROJECTS[@]}"; do
  project="${entry%%|*}"
  fixture="${entry#*|}"
  if ! out=$(docker compose --project-directory "$REPO" -p "$project" -f "$REPO/$fixture" down -v --remove-orphans --timeout 5 2>&1); then
    echo "with-egress-lock: sweep: compose down failed for $project"
    printf '%s\n' "$out" | sed 's/^/    /'
  fi
done
echo "with-egress-lock: swept leftover egress stacks"

# Print `name|project|subnet` for every network outside the three projects that holds 172.31.x.
# Every docker call ends `|| true` so this can never fail the wrapper.
foreign_subnets() {
  local ids id line name project subnets s subnet
  ids=$(docker network ls -q 2>/dev/null || true)
  for id in $ids; do
    line=$(docker network inspect --format '{{.Name}}|{{index .Labels "com.docker.compose.project"}}|{{range .IPAM.Config}}{{.Subnet}} {{end}}' "$id" 2>/dev/null || true)
    [[ -n "$line" ]] || continue
    IFS='|' read -r name project subnets <<<"$line"
    [[ " $subnets" == *" 172.31."* ]] || continue
    case "$project" in
      lum618-egress-containment | lum625-imap-egress | lum572-egress-guard) continue ;;
    esac
    subnet=""
    for s in $subnets; do
      if [[ "$s" == 172.31.* ]]; then subnet="$s"; break; fi
    done
    printf '%s|%s|%s\n' "$name" "$project" "$subnet"
  done
  return 0
}

# LUM-1138: another CI job's network goes away by itself when that job ends, so wait for it: its
# stack's (project lumogis-ci-*), or the one GitHub's runner makes for a job's service containers
# (github_network_*, no project). In one run, ci.yml's `needs` already puts the proofs after the
# job with service containers. A second run on the same host can hold the range for longer than
# the wait: that job takes about 30 minutes, so only its end is covered.
# Any other holder is not CI's and may stay for good: name it and go on.
wait_for_ci_subnets() {
  local start=$SECONDS said="" held
  while held=$(foreign_subnets | grep -E '^([^|]*\|lumogis-ci-|github_network_)' | head -1 || true) && [[ -n "$held" ]]; do
    if ((SECONDS - start >= subnet_wait_s)); then return 0; fi
    if [[ -z "$said" ]]; then
      echo "with-egress-lock: network ${held%%|*} of another CI job holds ${held##*|}; waiting up to ${subnet_wait_s}s for it to go"
      said=1
    fi
    sleep 1
  done
  if [[ -n "$said" ]]; then echo "with-egress-lock: 172.31.0.0/24 free after $((SECONDS - start))s"; fi
  return 0
}

# Diagnose only: name what still holds the range.
warn_foreign_subnets() {
  local name project subnet
  while IFS='|' read -r name project subnet; do
    [[ -n "$name" ]] || continue
    echo "::warning::with-egress-lock: network $name (compose project ${project:-none}) holds $subnet; live egress proofs that pin 172.31.0.0/24 will fail at compose up until it is removed, or until the daemon's default-address-pools exclude 172.31.0.0/16"
  done < <(foreign_subnets)
  return 0
}
wait_for_ci_subnets || true
warn_foreign_subnets || true

# The command inherits fd 9: the lock is held until it and every child that inherited the fd
# exit, and the kernel releases it on any death, including a cancel killing the process tree.
exec "$@"
