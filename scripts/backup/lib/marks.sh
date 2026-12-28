#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Data folder marker rule for the backup container (LUM-1058, amends ADR 285).
# Sourced after lib/common.sh and lib/files.sh by backup.sh (and by tests).
#
# Core refuses to start when a data folder is not the one it was using (a lost
# mount, a restored database). The backup must not copy such a folder, and must
# not prune good snapshots after copying it. This is the shell mirror of the
# branches of orchestrator/services/data_folders.py::_evaluate that apply here.
# _evaluate stays the source of truth: a changed branch there needs a case in
# tests/unit/fixtures/marker_rule_cases.json, which runs through both copies.
#
# Not mirrored: `looks_lost` (needs file_index rows), `unwritable` / `oserror`
# (the backup reads as root; an unreadable marker is "damaged" here).
#
# Compose assumption: Core's backups folder (/workspace/backups) and this
# container's $(backup_root_dir) (/backups) are the same host folder, because both
# services bind ${BACKUP_HOST_DIR:-./ai-workspace/backups} (docker-compose.yml, the
# orchestrator and backup services). Likewise WORKSPACE_HOST_DIR for /workspace. A
# compose change that splits either pair must change this file.
#
# Where the guarantee stops: with no marks AND no markers the check backs up as
# before. That is a fresh install, and it is also what a lost database together
# with a lost workspace (one wiped disk) looks like; Core cannot tell either.
#
# DEFAULT-DENY. bash ignores `set -e` inside a function called from an `||` list
# (`marks_check_data_folders || rc=$?`), so nothing here relies on errexit: every
# command whose result matters is tested by hand, answers are matched positively,
# and every unexpected state is an explicit `return 2`. There is no path where a
# failed step reaches `return 0`.
#
# marks_check_data_folders returns 0 (back up), 1 (refuse: Core would refuse a
# folder), 2 (cannot check). Logs go to stderr; stdout carries return values only.

_MARKS_UUID_RE='^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
_MARKS_LOWER_UUID_RE='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'

# One psql call; the password and timeouts are set for this command only, so
# nothing stays exported afterwards. A half-up Postgres ends within ~20 s as rc != 0.
_marks_psql() {
  PGPASSWORD=$POSTGRES_PASSWORD PGCONNECT_TIMEOUT=10 PGOPTIONS="-c statement_timeout=10000" \
    psql -h "$POSTGRES_HOST" -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    -X -A -t -q -v ON_ERROR_STOP=1 -F $'\t' -c "$1"
}

# Prints `absent`, `damaged`, or `valid<TAB><folder><TAB><mark_id lower-case>`.
# Core's uuid.UUID also takes braces and URN forms; Core writes only the canonical
# form, so only that is accepted here (a hand-edited marker is "damaged" here and
# the backup refuses safely; a known, harmless divergence).
_marks_read_marker() {
  local file="$1/.lumogis-folder" raw out folder mid
  if [[ ! -e "$file" ]]; then
    printf 'absent\n'
    return 0
  fi
  if ! raw="$(cat -- "$file" 2>/dev/null)"; then
    printf 'damaged\n'
    return 0
  fi
  if ! out="$(printf '%s' "$raw" | jq -er \
    'if type=="object" and (.folder|type)=="string" then [.folder, (.mark_id|tostring)]|@tsv else error end' \
    2>/dev/null)"; then
    printf 'damaged\n'
    return 0
  fi
  [[ "$out" == *$'\t'* ]] || { printf 'damaged\n'; return 0; }
  folder="${out%%$'\t'*}"
  mid="${out#*$'\t'}"
  if ! [[ "$mid" =~ $_MARKS_UUID_RE ]]; then
    printf 'damaged\n'
    return 0
  fi
  printf 'valid\t%s\t%s\n' "$folder" "${mid,,}"
  return 0
}

# Prints yes|no. Mirrors _backups_hold_snapshots: a manifest.json in any direct
# child directory of snapshots/. A find failure is "cannot check", never "no".
_marks_holds_snapshots() {
  local dir="$1" out
  if [[ ! -d "$dir/snapshots" ]]; then
    printf 'no\n'
    return 0
  fi
  if ! out="$(find "$dir/snapshots" -mindepth 2 -maxdepth 2 -name manifest.json -type f -print -quit)"; then
    return 2
  fi
  if [[ -n "$out" ]]; then
    printf 'yes\n'
  else
    printf 'no\n'
  fi
  return 0
}

# _marks_evaluate <folder_id> <dir> <mark_id-or-empty>
# Prints ok|missing|foreign|damaged; returns 2 (printing nothing) when a helper failed.
_marks_evaluate() {
  local fid="$1" dir="$2" mark="${3:-}" rd state mfolder mid holds
  if ! rd="$(_marks_read_marker "$dir")"; then
    return 2
  fi
  state="${rd%%$'\t'*}"
  mfolder=""
  mid=""
  case "$state" in
    absent | damaged) ;;
    valid)
      local rest="${rd#*$'\t'}"
      mfolder="${rest%%$'\t'*}"
      mid="${rest#*$'\t'}"
      ;;
    *) return 2 ;;
  esac

  if [[ "$state" == "damaged" ]]; then
    printf 'damaged\n'
    return 0
  fi

  if [[ -n "$mark" && "$state" == "valid" ]]; then
    if [[ "$mfolder" == "$fid" && "$mid" == "$mark" ]]; then
      printf 'ok\n'
    elif [[ "$fid" == "backups" && "$mfolder" == "backups" ]]; then
      printf 'ok\n' # Core adopts the marker after a restore
    else
      printf 'foreign\n'
    fi
    return 0
  fi

  if [[ -n "$mark" && "$state" == "absent" ]]; then
    if [[ "$fid" == "backups" ]]; then
      if ! holds="$(_marks_holds_snapshots "$dir")"; then
        return 2
      fi
      if [[ "$holds" == "yes" ]]; then
        printf 'ok\n' # Core re-marks a backups folder that holds snapshots
        return 0
      elif [[ "$holds" != "no" ]]; then
        return 2
      fi
    fi
    printf 'missing\n'
    return 0
  fi

  if [[ -z "$mark" && "$state" == "valid" ]]; then
    if [[ "$fid" == "backups" && "$mfolder" == "backups" ]]; then
      printf 'ok\n'
    else
      printf 'foreign\n'
    fi
    return 0
  fi

  # No mark row and no marker: a first mark is Core's call.
  if [[ -z "$mark" && "$state" == "absent" ]]; then
    printf 'ok\n'
    return 0
  fi
  return 2
}

_marks_reason() {
  case "$1" in
    missing) printf 'its marker file .lumogis-folder is gone; it is not the folder Lumogis was using' ;;
    foreign) printf 'its marker belongs to a different Lumogis database' ;;
    damaged) printf 'its marker file .lumogis-folder is damaged' ;;
  esac
}

# Body runs in a subshell so no variable, cd or `set` leaks into backup.sh.
marks_check_data_folders() (
  set +e
  local refused=0 missing_tool="" v

  for t in psql jq find; do
    command -v "$t" >/dev/null 2>&1 || missing_tool="${missing_tool} ${t}"
  done
  for v in POSTGRES_HOST POSTGRES_USER POSTGRES_DB POSTGRES_PASSWORD; do
    [[ -n "${!v:-}" ]] || missing_tool="${missing_tool} ${v}"
  done
  if [[ -n "$missing_tool" ]]; then
    log_error "the backup cannot check the data folders (missing:${missing_tool}) — not backing up"
    return 2
  fi

  local table
  if ! table="$(_marks_psql "SELECT to_regclass('public.data_folder_marks') IS NOT NULL")"; then
    log_error "could not read the data folder marks from Postgres — not backing up"
    return 2
  fi
  table="${table%$'\r'}"
  if [[ "$table" == "f" ]]; then
    log_info "no data_folder_marks table yet — backing up as before"
    return 0
  fi
  if [[ "$table" != "t" ]]; then
    log_error "could not read the data folder marks from Postgres (unexpected answer) — not backing up"
    return 2
  fi

  local rows
  if ! rows="$(_marks_psql "SELECT folder_id, mark_id::text, CASE WHEN path ~ '[[:cntrl:]]' THEN '' ELSE path END FROM data_folder_marks ORDER BY folder_id")"; then
    log_error "could not read the data folder marks from Postgres — not backing up"
    return 2
  fi

  declare -A row_mark=() row_path=()
  local line fid mid path rest tabs known
  if [[ -n "$rows" ]]; then
    while IFS= read -r line; do
      line="${line%$'\r'}"
      tabs="${line//[^$'\t']/}"
      if (( ${#tabs} != 2 )); then
        log_error "a data folder mark row is malformed — not backing up"
        return 2
      fi
      fid="${line%%$'\t'*}"
      rest="${line#*$'\t'}"
      mid="${rest%%$'\t'*}"
      path="${rest#*$'\t'}"
      case "$fid" in
        workspace | backups | uploads | inbox | captures) known=1 ;;
        *) known=0 ;;
      esac
      if (( ! known )) \
        || ! [[ "$mid" =~ $_MARKS_LOWER_UUID_RE ]] \
        || [[ -z "$path" || "$path" != /* ]]; then
        log_error "a data folder mark row is malformed — not backing up"
        return 2
      fi
      while [[ "${#path}" -gt 1 && "$path" == */ ]]; do path="${path%/}"; done
      row_mark["$fid"]="$mid"
      row_path["$fid"]="$path"
    done <<<"$rows"
  fi

  local ws_root bk_root w="${row_path[workspace]:-/workspace}"
  ws_root="$(files_workspace_root)"
  bk_root="$(backup_root_dir)"

  local -a ids=() dirs=()
  ids+=(workspace)
  dirs+=("$ws_root")
  ids+=(backups)
  dirs+=("$bk_root")

  local f p rel
  for f in uploads captures; do
    [[ -n "${row_mark[$f]:-}" ]] || continue
    p="${row_path[$f]}"
    if [[ "$p" == "$w" ]]; then
      log_info "${f} mark row names the workspace itself — the workspace check covers it"
      continue
    fi
    if [[ "$p" != "$w"/* ]]; then
      log_info "${f} folder (${p}) is outside the workspace — not part of this backup, not checked"
      continue
    fi
    rel="${p#"$w"/}"
    case "/$rel/" in
      */../* | */./* | *//*)
        log_warn "${f} mark row path (${p}) has a dot or empty segment — not checked"
        continue
        ;;
    esac
    ids+=("$f")
    dirs+=("${ws_root}/${rel}")
  done

  local i status
  for i in "${!ids[@]}"; do
    if ! status="$(_marks_evaluate "${ids[$i]}" "${dirs[$i]}" "${row_mark[${ids[$i]}]:-}")"; then
      log_error "could not check the ${ids[$i]} folder marker (${dirs[$i]}) — not backing up"
      return 2
    fi
    case "$status" in
      ok) ;;
      missing | foreign | damaged)
        refused=1
        log_error "backup refused: ${ids[$i]} folder (${dirs[$i]}): $(_marks_reason "$status"). Nothing was backed up or pruned. See docs/guides/troubleshooting.md#lumogis-did-not-start-a-data-folder-does-not-look-right"
        ;;
      *)
        log_error "could not check the ${ids[$i]} folder marker (unexpected result) — not backing up"
        return 2
        ;;
    esac
  done

  if (( refused )); then
    log_error "Lumogis itself refuses to start in this state; fix the folder, start Lumogis, and backups resume."
    return 1
  fi
  return 0
)
