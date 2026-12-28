#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# Shared helpers for scripts/update/{update,rollback}.sh (LUM-187).

log() { printf '==> %s\n' "$*"; }
warn() { printf 'WARN: %s\n' "$*" >&2; }
die() { printf '%s: FAIL: %s\n' "${UPDATE_SCRIPT_NAME:-update}" "$*" >&2; exit 1; }

# Print KEY's value from ./.env the way Compose reads it: the last KEY= line wins,
# an optional `export ` prefix, surrounding quotes stripped, and for an unquoted
# value a ` #` comment dropped. Prints nothing when the file or the key is absent.
_dotenv_value() {
  local key="$1" line val
  [[ -f .env ]] || return 0
  line="$(grep -E "^[[:space:]]*(export[[:space:]]+)?${key}=" .env | tail -1)" || return 0
  val="${line#*=}"
  val="${val#"${val%%[![:space:]]*}"}"
  if [[ "$val" == \"*\"* ]]; then
    val="${val#\"}"; val="${val%%\"*}"
  elif [[ "$val" == \'*\'* ]]; then
    val="${val#\'}"; val="${val%%\'*}"
  else
    val="${val%% #*}"
    val="${val%"${val##*[![:space:]]}"}"
  fi
  printf '%s' "$val"
}

# Rename the graph overlay in ./.env COMPOSE_FILE (docker-compose.premium.yml was renamed
# to docker-compose.graph.yml). Idempotent; fixed literal swap; backs up .env first.
# Sets MIGRATED_ENV_BACKUP to the backup path when it changed .env. Pure bash for the
# rewrite, so CR line endings and a missing final newline survive on any sed.
migrate_graph_overlay_name() {
  local old="docker-compose.premium.yml" new="docker-compose.graph.yml"
  local key_re='^[[:space:]]*(export[[:space:]]+)?COMPOSE_FILE[[:space:]]*[=:]'
  # A whole entry: bounded by the key's = or :, a separator, a quote, space, # or a path /.
  local entry_re="^(.*[=:;/\"'[:space:]#])docker-compose\\.premium\\.yml([:;\"'[:space:]#].*)?\$"
  local tmp backup line eol changed replaced=""
  MIGRATED_ENV_BACKUP=""

  # The shell value wins over .env, so editing .env would not help it.
  case "${COMPOSE_FILE:-}" in *"$old"*)
    die "COMPOSE_FILE in your shell names $old; change it to $new (and in .env if it is there) and run make update again. Nothing was changed." ;;
  esac
  [[ -f .env ]] || return 0

  # The temp file holds every .env secret: owner-only, and removed on every exit.
  tmp="$(umask 077; mktemp .env.migrate.XXXXXX)" || die "cannot create a temporary file; .env is unchanged"
  # shellcheck disable=SC2064  # expand $tmp now
  trap "rm -f '$tmp'" EXIT
  while true; do
    eol=$'\n'
    if ! IFS= read -r line; then
      [[ -n "$line" ]] || break
      eol=""
    fi
    if [[ "$line" =~ $key_re ]]; then
      while [[ "$line" =~ $entry_re ]]; do
        line="${BASH_REMATCH[1]}${new}${BASH_REMATCH[2]}"
        replaced=1
      done
    fi
    printf '%s%s' "$line" "$eol"
    [[ -n "$eol" ]] || break
  done <.env >"$tmp"

  # Nothing renamed: leave .env alone, even if the copy differs (a NUL byte is dropped).
  if [[ -z "$replaced" ]] || cmp -s "$tmp" .env; then
    rm -f "$tmp"
    trap - EXIT
    return 0
  fi

  # Only COMPOSE_FILE lines may differ, and no line may appear or vanish.
  changed="$(diff .env "$tmp" | grep -E '^[<>] ' || true)"
  if [[ "$(wc -l <.env)" -ne "$(wc -l <"$tmp")" ]] \
    || grep -qvE '^[<>] [[:space:]]*(export[[:space:]]+)?COMPOSE_FILE[[:space:]]*[=:]' <<<"$changed"; then
    die "renaming the graph overlay in .env failed its check; .env is unchanged"
  fi

  [[ -w .env ]] || die "cannot write .env; run make update as the user that owns it"
  backup=".env.bak-$(date -u +%Y%m%dT%H%M%SZ)"
  [[ ! -e "$backup" ]] || backup="$backup.$$"
  ( umask 077; cp -p .env "$backup" ) && chmod 600 "$backup" \
    || die "cannot back up .env; .env is unchanged"
  # Write into the existing file: a new inode (mv) would lose the owner and any ACL.
  cat "$tmp" >.env || die "writing .env failed; restore it with: cp $backup .env"
  rm -f "$tmp"
  trap - EXIT
  MIGRATED_ENV_BACKUP="$backup"
  log "renamed $old to $new in .env COMPOSE_FILE (backup: $backup)"
}

# Append the generated rollback override to COMPOSE_FILE for image pinning.
# Exporting COMPOSE_FILE overrides the one in .env, so the .env value (where
# households set their overlays: ghcr, gpu, falkordb, ...) is carried over first;
# otherwise rollback would start the previous images without those overlays
# (LUM-990 MS-1, 2026-11-18).
compose_with_rollback_override() {
  local override="$1" files sep
  [[ -f "$override" ]] || die "missing rollback override at $override (re-run make update to regenerate)"
  files="${COMPOSE_FILE:-$(_dotenv_value COMPOSE_FILE)}"
  sep="${COMPOSE_PATH_SEPARATOR:-$(_dotenv_value COMPOSE_PATH_SEPARATOR)}"
  sep="${sep:-:}"
  export COMPOSE_FILE="${files:-docker-compose.yml}${sep}${override}"
}

# --- Rollback images (LUM-984) ----------------------------------------------
# `make update` rebuilds the Lumogis images under the same compose tag, so the
# running image loses its only name. Before anything is pulled or built, the
# update tags every running service's image
#   lumogis-rollback/<project>/<service>:<UTC time>
# and records that tag as the rollback ref. The prefix is local-only: it is never
# pulled (pull_policy: never in the override) and never pushed. The same constant
# lives in write_rollback_override.py; a test keeps the pair equal.
ROLLBACK_REPO_PREFIX="lumogis-rollback/"
# <p> and <s> are the output of _rollback_name_part; <ts> is one UTC time per capture.
ROLLBACK_REF_RE='^lumogis-rollback/[a-z0-9]([a-z0-9-]*[a-z0-9])?/[a-z0-9]([a-z0-9-]*[a-z0-9])?:[0-9]{8}T[0-9]{6}Z$'

# True when the ref is one of our local rollback tags (the one prefix test).
_is_rollback_ref() { [[ "$1" == "${ROLLBACK_REPO_PREFIX}"* ]]; }

# Prints "lumogis-rollback/<project>/" for a ref that matches the grammar;
# prints nothing and returns 1 otherwise (a hand-edited state prunes nothing).
_rollback_ref_project() {
  local ref="$1"
  if [[ "$ref" =~ $ROLLBACK_REF_RE ]]; then
    printf '%s%s/\n' "$ROLLBACK_REPO_PREFIX" "$(printf '%s' "${ref#"$ROLLBACK_REPO_PREFIX"}" | cut -d/ -f1)"
    return 0
  fi
  return 1
}

# A Docker path component: lower-case [a-z0-9] runs joined by '-'. A name that is
# already valid is used as is. Any other name is normalised and gets the POSIX
# cksum of the raw name, so two raw names that normalise alike stay distinct.
_rollback_name_part() {
  local text="$1" norm
  if [[ "$text" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ ]]; then
    printf '%s\n' "$text"
    return 0
  fi
  norm="$(printf '%s' "$text" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9][^a-z0-9]*/-/g; s/^-//; s/-$//')"
  [[ -n "$norm" ]] || norm=x
  printf '%s-%s\n' "$norm" "$(printf '%s' "$text" | cksum | awk '{print $1}')"
}

# `capture_rollback_state` writes it; `update.sh` removes it once the stack is healthy;
# `rollback.sh` removes it once its own health gate passes (D8).
finish_update_marker() { rm -f "$(dirname "$1")/update-in-progress"; }

# Generate the rollback override from the state file, at the moment it is used.
# The state file is the only record; the override is a pure function of it and .env.
write_rollback_override_from_state() {
  local state_file="$1" override_file="$2" write_script="$3" tmp
  mkdir -p "$(dirname "$override_file")"
  tmp="$(mktemp "$override_file.XXXXXX")"
  if ! python3 "$write_script" "$state_file" "$tmp" --env-file "${ROOT:-.}/.env"; then
    rm -f "$tmp"
    die "failed to write rollback compose override"
  fi
  chmod 0644 "$tmp"
  mv -f "$tmp" "$override_file"
}

# Record per-service image refs for rollback. Each running service's image is
# tagged lumogis-rollback/<project>/<service>:<UTC time> first (LUM-984), so the
# image keeps a name when the update rebuilds the compose tag.
#
# The state file is written atomically and only when every service was tagged.
# It is the only record; rollback.sh derives the override from it.
capture_rollback_state() {
  local state_file="$1"
  local override_file="$2"
  local marker
  marker="$(dirname "$state_file")/update-in-progress"
  ROLLBACK_KEPT_FROM=""

  # D8: an earlier update that never passed its health gate keeps its state while
  # the stack still fails the gate, so these images (possibly broken) never become
  # the rollback target and their prune never deletes the last good images.
  if [[ -f "$marker" && -s "$state_file" ]]; then
    local first_ref kept_ts _svc _img
    IFS=$'\t' read -r _svc _img first_ref <"$state_file" || true
    if _is_rollback_ref "$first_ref"; then kept_ts="${first_ref##*:}"; else kept_ts="an earlier update"; fi
    if ! ( wait_for_stack_ready "$(orchestrator_health_url)" 1 ) >/dev/null 2>&1; then
      log "the previous update (rollback state from $kept_ts) did not pass its health check and the stack is not healthy now, so its rollback state is kept: 'make rollback' still goes back to the images that ran before it. To record the images running now instead, delete $marker and run 'make update' again."
      # shellcheck disable=SC2034  # read by update.sh, which sources this file
      ROLLBACK_KEPT_FROM="$kept_ts"
      return 0
    fi
    log "the previous update did not pass its health check in time, but the stack is healthy now: recording the running images for rollback."
  fi

  log "recording per-service image refs for rollback -> $state_file"
  mkdir -p "$(dirname "$state_file")"

  local ts made="" state_tmp svc cid out img id project ref err t
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  state_tmp="$(mktemp "$state_file.XXXXXX")"

  while IFS= read -r svc; do
    [[ -z "$svc" ]] && continue
    cid="$(docker compose ps -q "$svc" 2>/dev/null | head -1)"
    [[ -z "$cid" ]] && continue
    # Project last: tab is IFS whitespace, so an empty middle field would collapse.
    if ! out="$(docker inspect --format '{{.Config.Image}}{{"\t"}}{{.Image}}{{"\t"}}{{index .Config.Labels "com.docker.compose.project"}}' "$cid" 2>&1)"; then
      while IFS= read -r t; do
        if [[ -n "$t" ]]; then docker rmi "$t" >/dev/null 2>&1 || true; fi
      done <<<"$made"
      rm -f "$state_tmp"
      die "could not read the running $svc container ($cid) to record its image: $out. Nothing was changed; run 'make update' again."
    fi
    IFS=$'\t' read -r img id project <<<"$out"
    [[ -n "$project" ]] || project="${COMPOSE_PROJECT_NAME:-default}"
    ref="${ROLLBACK_REPO_PREFIX}$(_rollback_name_part "$project")/$(_rollback_name_part "$svc"):$ts"
    if ! err="$(docker tag "$id" "$ref" 2>&1)"; then
      while IFS= read -r t; do
        if [[ -n "$t" ]]; then docker rmi "$t" >/dev/null 2>&1 || true; fi
      done <<<"$made"
      rm -f "$state_tmp"
      die "could not keep the running $svc image ($id) for rollback. Docker said: $err. Most likely the image is no longer on this host, because it was rebuilt or pulled after the container started; then the version running now cannot be rolled back to. Nothing was changed. To update, run 'make build' (it copies captures and the stop-entities list out of the old container before restarting on this checkout), then 'make update' again, which records the new images for the next rollback."
    fi
    made="${made}${ref}"$'\n'
    printf '%s\t%s\t%s\n' "$svc" "$img" "$ref" >>"$state_tmp"
  done < <(docker compose config --services 2>/dev/null)

  # D9: nothing running means nothing to roll back to. Keeping the state from the
  # update before would make `make rollback` silently go back two versions.
  if [[ ! -s "$state_tmp" ]]; then
    rm -f "$state_tmp" "$state_file" "$override_file" "$marker"
    warn "no running Lumogis services, so there is nothing to roll back to; the rollback state from the previous update was removed"
    return 0
  fi

  chmod 0644 "$state_tmp"
  mv -f "$state_tmp" "$state_file"
  : >"$marker"
  log "recorded rollback images -> $state_file"
}

# Stop before touching the stack when a recorded rollback tag is gone.
check_rollback_images_present() {
  local state_file="$1" svc img ref missing=""
  while IFS=$'\t' read -r svc img ref; do
    [[ -z "$ref" ]] && continue
    _is_rollback_ref "$ref" || continue
    docker image inspect "$ref" >/dev/null 2>&1 || missing="${missing}${missing:+, }$svc ($ref)"
  done <"$state_file"
  if [[ -n "$missing" ]]; then
    die "the previous image for: $missing is no longer on this host (removed by 'docker image prune -a' or 'docker system prune -a'?). Rollback cannot restore it, and nothing was stopped. To go back, check out the previous version and run 'make update'."
  fi
}

# Pull the recorded refs that live in a registry (state files from before LUM-984
# hold digests). A local rollback tag is never pulled.
pull_rollback_registry_refs() {
  local state_file="$1" svc img ref
  while IFS=$'\t' read -r svc img ref; do
    [[ -z "$ref" ]] && continue
    _is_rollback_ref "$ref" && continue
    docker pull "$ref" || warn "could not pull $ref (may already be local)"
  done <"$state_file"
}

# After a healthy update, remove this project's rollback tags that the current
# state does not reference. Never fails the caller; plain `rmi`, never -f, so
# Docker still refuses to remove the last name of an image a container uses.
prune_rollback_tags() {
  local state_file="$1" keep="" prefixes="" nl=$'\n' ref prefix t p drop _svc _img
  [[ -s "$state_file" ]] || return 0
  while IFS=$'\t' read -r _svc _img ref; do
    prefix="$(_rollback_ref_project "$ref")" || continue
    keep="${keep}${ref}${nl}"
    case "$nl$prefixes" in *"$nl$prefix$nl"*) ;; *) prefixes="${prefixes}${prefix}${nl}" ;; esac
  done <"$state_file"
  [[ -n "$keep" ]] || return 0
  while IFS= read -r t; do
    [[ -n "$t" ]] || continue
    drop=""
    while IFS= read -r p; do
      if [[ -n "$p" && "$t" == "$p"* ]]; then drop=1; fi
    done <<<"$prefixes"
    [[ -n "$drop" ]] || continue
    case "$nl$keep" in *"$nl$t$nl"*) continue ;; esac
    docker rmi "$t" >/dev/null 2>&1 || warn "could not remove old rollback tag $t"
  done < <(docker image ls --format '{{.Repository}}:{{.Tag}}' 2>/dev/null)
  return 0
}

# The orchestrator's health URL on this host. Asks compose for the published
# port, so ORCHESTRATOR_HOST_PORT (environment or .env) and override files are
# honoured; a hard-coded :8000 failed every update on a moved port (LUM-900).
# LUMOGIS_HEALTH_URL still wins. Call it after `docker compose up`.
orchestrator_health_url() {
  if [[ -n "${LUMOGIS_HEALTH_URL:-}" ]]; then
    printf '%s\n' "$LUMOGIS_HEALTH_URL"
    return 0
  fi
  local addr port
  addr="$(docker compose port orchestrator 8000 2>/dev/null | head -1 || true)"
  port="${addr##*:}"
  [[ "$port" =~ ^[0-9]+$ ]] || port=8000
  printf 'http://127.0.0.1:%s/healthz\n' "$port"
}

# --- Health and migration gates ----------------------------------------------
# One probe of the orchestrator. Default: curl on the host port. With
# LUMOGIS_HEALTH_PROBE=docker (the in-app updater, which runs with --network none
# and cannot reach the host port) it reads Docker's own health status instead,
# resolving the container on every attempt because `up` replaces it. Returns 0
# when healthy, 1 to keep waiting, 2 when the container is crash-looping (the
# reason is in _HEALTH_FATAL), so a Core that dies on boot fails the gate at once.
_HEALTH_BASE_RESTARTS=""
_HEALTH_FATAL=""
_stack_healthy() {
  local health_url="$1" cid out status restarts health
  if [[ "${LUMOGIS_HEALTH_PROBE:-}" != "docker" ]]; then
    # Never pass curl's own exit code on: its 2 (failed to initialise) would read
    # as "crash-looping" below.
    curl -sf --connect-timeout 2 "$health_url" >/dev/null 2>&1 || return 1
    return 0
  fi
  cid="$(docker compose ps -q orchestrator 2>/dev/null | head -1)" || cid=""
  [[ -n "$cid" ]] || return 1
  out="$(docker inspect --format '{{.State.Status}} {{.RestartCount}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$cid" 2>/dev/null)" || return 1
  read -r status restarts health <<<"$out"
  [[ "$restarts" =~ ^[0-9]+$ ]] || restarts=0
  if [[ -z "$_HEALTH_BASE_RESTARTS" ]]; then _HEALTH_BASE_RESTARTS="$restarts"; fi
  if [[ "$status" == "exited" || "$status" == "dead" ]]; then
    _HEALTH_FATAL="the orchestrator container is $status"
    return 2
  fi
  if (( restarts >= _HEALTH_BASE_RESTARTS + 3 )); then
    _HEALTH_FATAL="the orchestrator container restarted $((restarts - _HEALTH_BASE_RESTARTS)) times while starting"
    return 2
  fi
  [[ "$health" == "healthy" ]]
}

# Wait for the orchestrator to answer /healthz (or to be healthy in Docker).
wait_for_health() {
  local health_url="$1"
  local health_retries="$2"

  log "waiting for health: ${health_url:-the orchestrator container}"
  _HEALTH_BASE_RESTARTS=""
  _HEALTH_FATAL=""
  local i rc
  for i in $(seq 1 "$health_retries"); do
    if _stack_healthy "$health_url"; then
      return 0
    else
      rc=$?
    fi
    if [[ "$rc" -eq 2 ]]; then
      warn "$_HEALTH_FATAL"
      warn "check logs: docker compose logs --tail=200 orchestrator"
      die "health gate failed — consider 'make rollback' (restores previous images)"
    fi
    if [[ "$i" -eq "$health_retries" ]]; then
      warn "orchestrator did not become healthy within $((health_retries * 3))s"
      warn "check logs: docker compose logs --tail=200 orchestrator"
      die "health gate failed — consider 'make rollback' (restores previous images)"
    fi
    sleep 3
  done
}

# Verify migrations applied and boot did not log migration errors. `docker compose
# logs` shows only the current container, which `up` just created, so the grep
# never reads lines from an earlier one.
check_migrations() {
  log "checking migration status"
  local dry_out
  if ! dry_out="$(docker compose exec -T orchestrator python3 /app/db_migrations.py --dry-run 2>&1)"; then
    warn "$dry_out"
    die "migration dry-run failed — stack may be running with incomplete schema"
  fi
  if echo "$dry_out" | grep -q 'pending migration(s) would be applied'; then
    warn "$dry_out"
    die "pending migrations remain after restart — update did not apply schema changes"
  fi

  if docker compose logs orchestrator 2>&1 | tail -300 | grep -qE \
    '\[entrypoint\] WARNING: migration runner exited non-zero|\[migrations\] ERROR while applying'; then
    die "orchestrator boot logs report migration errors — inspect: docker compose logs orchestrator"
  fi
}

# Wait for /healthz then verify migrations applied and boot did not log migration errors.
wait_for_stack_ready() {
  wait_for_health "$1" "$2"
  check_migrations
}

# --- Put the previous image names back (in-app update, LUM-1088) -------------
# The pull moves the compose image names (`:release`) onto new images. This puts
# each moved name back on the image the rollback tag holds, so every later `up`
# (a graph toggle, a restart, a retry) starts the old images again. Only used by
# the in-app updater; `make rollback` still pins an override.
#
# The state file is validated whole (_rollback_state_lines, also the updater's
# capture check) before anything is tagged: each line is
# svc<TAB>img<TAB>ref with svc a service name, ref one of our rollback tags and
# img a name `docker compose config --images` lists. Any bad line -> return 2,
# nothing tagged. Then, per line: a digest-pinned name (`@`) is skipped (a pull
# cannot move it and `docker tag` refuses to create one), and so is a name that
# already resolves to the ref's image ID. Returns 0 when every line was skipped or
# re-tagged, 1 (naming the services) when a tag failed.
_rollback_state_lines() {
  local state_file="$1" svc img ref images line_img found
  local lines=()
  [[ -s "$state_file" ]] || { warn "no rollback state at $state_file"; return 2; }
  images="$(docker compose config --images 2>/dev/null)" || { warn "docker compose config --images failed"; return 2; }
  while IFS=$'\t' read -r svc img ref; do
    [[ -z "$svc$img$ref" ]] && continue
    if [[ ! "$svc" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || [[ ! "$ref" =~ $ROLLBACK_REF_RE ]]; then
      warn "refusing the rollback state: bad line for '$svc'"
      return 2
    fi
    found=""
    while IFS= read -r line_img; do
      if [[ "$line_img" == "$img" ]]; then found=1; break; fi
    done <<<"$images"
    if [[ -z "$found" ]]; then
      warn "refusing the rollback state: $svc image is not one of this install's images"
      return 2
    fi
    lines+=("$svc"$'\t'"$img"$'\t'"$ref")
  done <"$state_file"
  [[ "${#lines[@]}" -gt 0 ]] || { warn "rollback state holds no usable line"; return 2; }
  printf '%s\n' "${lines[@]}"
}

restore_image_names() {
  local state_file="$1" svc img ref entries failed="" id_img id_ref
  entries="$(_rollback_state_lines "$state_file")" || return 2

  while IFS=$'\t' read -r svc img ref; do
    if [[ "$img" == *@* ]]; then
      log "$svc: pinned by digest, not moved"
      continue
    fi
    id_img="$(docker image inspect --format '{{.Id}}' "$img" 2>/dev/null)" || id_img=""
    id_ref="$(docker image inspect --format '{{.Id}}' "$ref" 2>/dev/null)" || id_ref=""
    if [[ -n "$id_img" && "$id_img" == "$id_ref" ]]; then
      log "$svc: image name unchanged by the pull"
      continue
    fi
    if docker tag "$ref" "$img" >/dev/null 2>&1; then
      log "$svc: put $img back on the previous image"
    else
      failed="${failed}${failed:+, }$svc"
    fi
  done <<<"$entries"
  if [[ -n "$failed" ]]; then
    warn "could not put the previous image names back for: $failed"
    return 1
  fi
  return 0
}
