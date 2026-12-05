#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# Remove CI compose stacks that a dead or cancelled run left on a shared Docker daemon.
#
# Origin: LUM-1011 wrote this as an inline step of web-e2e.yml; LUM-1012 extracted it so the
# backup round trip and the web-e2e lane use one copy (this code deletes things on a daemon that
# may also run a household's own stack, the worst place for two drifting copies).
#
# Two modes:
#   sweep:    sweep-stale-ci-stacks.sh --prefix <p> --label <key>=ci --max-age-min <n> \
#                                      --keep <own-project> [--now-epoch <n>]
#             Removes every project that has the prefix, the ownership label, is not --keep and
#             whose newest container is older than <n> minutes. Then orphan volumes and networks
#             of the prefix older than <n> minutes that nothing uses.
#   teardown: sweep-stale-ci-stacks.sh --teardown <project> --label <key>=ci
#             Removes one named project now, whatever its age (the lane's own `always()` step).
#
# Safety, in this order: only a prefix of the form `lumogis-ci-<lane>-`, only a label whose value
# is `ci` (a local run carries `local` and is never touched), `--keep` is the caller's own project,
# nothing is ever bulk-cleaned, and the daemon must be local (`DOCKER_HOST` unset or `unix://`). Image tags
# are removed on an EXACT `dev-<project>` match: `dev-x-1` must not take `dev-x-10` with it.
# `--now-epoch` is the only test seam for the clock. It is an argument, not an environment
# variable, so a stray export on a runner can never make live stacks look stale. No workflow
# passes it.
#
# Not swept: image tags of a project that has no container. A run cancelled during
# `compose build` leaves tags and no container; their age cannot be judged, because a build-cache
# hit re-tags an old image, so `Created` can be days old for a run in progress on the other runner.
# The lane's `always()` teardown step removes them after a cancel; only a runner that died
# mid-build leaves tags, and those hold no memory.
#
# Exit codes (stated here so nobody "fixes" them): 2 when the script cannot run (bad arguments,
# a non-local DOCKER_HOST), because then a lane is misconfigured; 0 when it runs and a removal
# fails (`sweep: ... failed` is printed), so a stuck leftover never blocks the lane.
#
# `scripts/test-env.sh gc` is a separate sweep for tier-2 projects with its own label scheme
# (`$LABEL=db`). Converge them only if that scheme moves to `org.lumogis.<lane>`.
set -euo pipefail

usage() {
  echo "usage: $0 --prefix <lumogis-ci-lane-> --label <key>=ci --max-age-min <n>=60+ --keep <project> [--now-epoch <n>]" >&2
  echo "       $0 --teardown <lumogis-ci-lane-run-attempt> --label <key>=ci" >&2
  exit 2
}

die() {
  echo "sweep: refusing: $*" >&2
  exit 2
}

prefix="" label="" max_age="" keep="" teardown="" now_arg=""
while (( $# )); do
  case "$1" in
    --prefix) [[ $# -ge 2 ]] || usage; prefix="$2"; shift 2 ;;
    --label) [[ $# -ge 2 ]] || usage; label="$2"; shift 2 ;;
    --max-age-min) [[ $# -ge 2 ]] || usage; max_age="$2"; shift 2 ;;
    --keep) [[ $# -ge 2 ]] || usage; keep="$2"; shift 2 ;;
    --teardown) [[ $# -ge 2 ]] || usage; teardown="$2"; shift 2 ;;
    --now-epoch) [[ $# -ge 2 ]] || usage; now_arg="$2"; shift 2 ;;
    *) usage ;;
  esac
done

# ---- validation: nothing below runs a docker command until every argument is accepted
[[ "$label" =~ ^[a-z0-9.-]+=ci$ ]] || die "--label must look like org.lumogis.<lane>=ci (got '${label}')"
if [[ -n "$now_arg" && ! "$now_arg" =~ ^[0-9]+$ ]]; then die "--now-epoch must be an integer"; fi
if [[ -n "${DOCKER_HOST:-}" && "${DOCKER_HOST}" != unix://* ]]; then
  die "DOCKER_HOST is not a local socket"
fi
if [[ -n "$teardown" ]]; then
  [[ -z "$prefix$max_age$keep" ]] || die "--teardown takes only --label"
  [[ "$teardown" =~ ^lumogis-ci-[a-z0-9-]+-[0-9]+-[0-9]+$ ]] \
    || die "--teardown project must look like lumogis-ci-<lane>-<run>-<attempt> (got '${teardown}')"
else
  [[ "$prefix" =~ ^lumogis-ci-[a-z0-9-]+-$ ]] || die "--prefix must look like lumogis-ci-<lane>- (got '${prefix}')"
  if [[ ! "$max_age" =~ ^[0-9]+$ ]] || (( max_age < 60 )); then die "--max-age-min must be an integer of 60 or more"; fi
  [[ -n "$keep" && "$keep" == "$prefix"* ]] || die "--keep must be the caller's own project, starting with the prefix"
fi

# A timestamp that cannot be read counts as brand new, so it is kept: on a shared daemon an unknown
# age must never read as "stale" (the inline LUM-1011 step answered 0 here, which removed it).
epoch() { date -d "$1" +%s 2>/dev/null || echo 9999999999; }

# Containers, networks and volumes of one project. Containers need BOTH labels (the project and the
# lane's ownership label); networks and volumes only carry the compose project label, and the
# project name was matched exactly by the caller.
remove_by_label() {
  local p="$1" ids
  ids="$(docker ps -aq --filter "label=com.docker.compose.project=$p" --filter "label=$label")" \
    || { echo "sweep: listing containers failed for $p"; ids=""; }
  if [[ -n "$ids" ]]; then
    # shellcheck disable=SC2086  # word-splitting the id list is intended
    docker rm -f -v $ids >/dev/null || echo "sweep: container removal failed for $p"
  fi
  docker network ls -q --filter "label=com.docker.compose.project=$p" \
    | xargs -r docker network rm >/dev/null || echo "sweep: network removal failed for $p"
  docker volume ls -q --filter "label=com.docker.compose.project=$p" \
    | xargs -r docker volume rm >/dev/null || echo "sweep: volume removal failed for $p"
}

# The only "remove this CI project" implementation (LUM-1012 D12).
remove_project() {
  local p="$1"
  docker compose -p "$p" down -v --remove-orphans --timeout 5 >/dev/null 2>&1 \
    || echo "sweep: compose down failed for $p"
  # Always follow with the label-based removal: it is scoped by the project and the ownership
  # label, so it is safe, and it catches anything compose down left (or could not see).
  remove_by_label "$p"
  # Exact tag match: the tag after the last colon must be exactly dev-<project>.
  docker image ls --format '{{.Repository}}:{{.Tag}}' \
    | awk -v want="dev-$1" '{ i = match($0, /:[^:]*$/); if (i && substr($0, i + 1) == want) print }' \
    | xargs -r docker image rm >/dev/null 2>&1 \
    || echo "sweep: image removal failed for $p"
}

if [[ -n "$teardown" ]]; then
  echo "sweep: tearing down $teardown"
  remove_project "$teardown"
  exit 0
fi

now="${now_arg:-$(date +%s)}"
cutoff=$(( now - max_age * 60 ))

# Pass 1: stale projects that carry the ownership label.
mapfile -t projects < <(docker ps -a --filter "label=$label" \
  --format '{{.Label "com.docker.compose.project"}}' | sort -u)
for p in "${projects[@]}"; do
  [[ -n "$p" && "$p" == "$prefix"* && "$p" != "$keep" ]] || continue
  newest=0
  while read -r id; do
    [[ -n "$id" ]] || continue
    ts="$(epoch "$(docker inspect --format '{{.Created}}' "$id")")"
    if (( ts > newest )); then newest=$ts; fi
  done < <(docker ps -aq --filter "label=com.docker.compose.project=$p")
  if (( newest > cutoff )); then
    echo "sweep: keeping $p (newest container is under ${max_age} min old)"
    continue
  fi
  echo "sweep: removing stale project $p"
  remove_project "$p"
done

# Pass 2: volumes of this prefix whose containers are already gone.
docker volume ls --filter "label=com.docker.compose.project" \
  --format '{{.Name}} {{.Label "com.docker.compose.project"}}' | while read -r name proj; do
  [[ "$proj" == "$prefix"* && "$proj" != "$keep" ]] || continue
  [[ -z "$(docker ps -aq --filter "volume=$name")" ]] || continue
  (( $(epoch "$(docker volume inspect --format '{{.CreatedAt}}' "$name")") < cutoff )) || continue
  echo "sweep: removing orphan volume $name"
  docker volume rm "$name" >/dev/null 2>&1 || echo "sweep: volume removal failed for $name"
done

# Pass 3: networks of this prefix with no containers.
docker network ls --filter "label=com.docker.compose.project" \
  --format '{{.ID}} {{.Label "com.docker.compose.project"}}' | while read -r id proj; do
  [[ "$proj" == "$prefix"* && "$proj" != "$keep" ]] || continue
  [[ -z "$(docker network inspect --format '{{range .Containers}}x{{end}}' "$id")" ]] || continue
  (( $(epoch "$(docker network inspect --format '{{.Created}}' "$id")") < cutoff )) || continue
  echo "sweep: removing orphan network $id ($proj)"
  docker network rm "$id" >/dev/null 2>&1 || echo "sweep: network removal failed for $id"
done
exit 0
