#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Backup sidecar entrypoint — supercronic scheduler or one-shot exec (LUM-185).
set -euo pipefail

CRON_FILE="${BACKUP_CRON_FILE:-/etc/cron.d/lumogis-backup}"
SCRIPTS="/scripts/backup"

DEFAULT_SCHEDULE="0 3 * * *"

# The schedule to use. A value that also holds the backup command (a stopgap some
# households put in .env) is cut down to its schedule, or the backup would run twice.
resolve_schedule() {
  local schedule="${BACKUP_SCHEDULE_CRON:-$DEFAULT_SCHEDULE}"
  if [[ "$schedule" == *"${SCRIPTS}/backup.sh"* ]]; then
    schedule="${schedule%%"${SCRIPTS}/backup.sh"*}"
    schedule="${schedule%"${schedule##*[![:space:]]}"}"
    # An old crontab line pasted into .env also carries the user field.
    schedule="${schedule%[[:space:]]root}"
    schedule="${schedule%"${schedule##*[![:space:]]}"}"
    schedule="${schedule:-$DEFAULT_SCHEDULE}"
    echo "[backup] WARN: BACKUP_SCHEDULE_CRON holds a command; only the schedule \"${schedule}\" is used. Remove the command from .env." >&2
  fi
  printf '%s' "$schedule"
}

# Supercronic uses UTC for a time zone it does not know, without saying so.
log_scheduled() {
  local schedule="$1" zone="${TZ:-UTC}"
  if [[ "$zone" != "UTC" && ! -f "/usr/share/zoneinfo/${zone}" ]]; then
    echo "[backup] WARN: unknown time zone TZ=${zone}, using UTC. Names look like Australia/Brisbane." >&2
    zone="UTC"
  fi
  echo "[backup] nightly backup scheduled: ${schedule} (time zone ${zone}, $(TZ="$zone" date +%z))" >&2
}

# BACKUP_ENABLED in the words the app reads as off (backups_enabled in
# orchestrator/services/backup_status.py); backup.sh has the same list.
backups_switched_off() {
  local value="${BACKUP_ENABLED:-true}"
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  case "${value,,}" in
    0 | false | no | off) return 0 ;;
    *) return 1 ;;
  esac
}

render_crontab() {
  local schedule
  if backups_switched_off; then
    echo "# BACKUP_ENABLED=false — no scheduled backups" >"$CRON_FILE"
    echo "[backup] BACKUP_ENABLED=false: no scheduled backups" >&2
  else
    schedule="$(resolve_schedule)"
    # No user field: supercronic would run it as part of the command.
    {
      echo "SHELL=/bin/bash"
      echo "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
      echo "${schedule} ${SCRIPTS}/backup.sh scheduled"
    } >"$CRON_FILE"
    log_scheduled "$schedule"
  fi
  chmod 0644 "$CRON_FILE"
}

if [[ $# -gt 0 ]]; then
  exec "$@"
fi

render_crontab
exec supercronic -passthrough-logs "$CRON_FILE"
