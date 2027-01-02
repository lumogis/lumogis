#!/usr/bin/env bash
# Local dependency vulnerability audit (npm audit + pip-audit). No paid services.
# Requires: python3 (3.11+ to bootstrap pip-audit; PYTHON selects the interpreter), npm when auditing JS (Node 22.22.2+ or 24.15+ per web client). Network for advisory DBs.
#
# Optional env:
#   AUDIT_SKIP_NPM=1 — pip-audit only.
#   AUDIT_SKIP_PIP=1 — npm audit only.
#   PIP_AUDIT_VENV — override bootstrap venv when pip-audit is not on PATH (default: .venv-audit/).
#
# Both halves always run (LUM-873): a failing npm half does not hide the pip half, and a failing
# requirements file does not hide the next one. Each half's result is printed in a summary, and
# the script exits 1 at the end if any half failed.
#
# pip-audit is bootstrapped from the hashed lock scripts/requirements-security-audit.txt with
# --require-hashes (ADR-097 convention; inputs and the recompile command are in
# scripts/requirements-security-audit.in) by scripts/ensure_audit_venv.sh, which needs Python 3.11+
# (PYTHON selects the interpreter). The venv is rebuilt when the lock changes.
#
# npm allowlist (narrow, fail-closed, expiring): the table lives in scripts/npm_audit_allowlist.py
# (ALLOWLIST). Currently one entry:
#   GHSA-gcqx-w48m-w2h4 — deepmerge <= 4.3.1 (no fixed release exists). Build-time only, dev-only,
#   reached through @rollup/plugin-node-resolve; never imported from clients/lumogis-web/src.
#   review_by 2027-02-04: past that date the gate fails until the entry is re-checked and edited.
#   Remove it once a deepmerge > 4.3.1 is published or the rollup plugin drops deepmerge.
# Every entry must carry review_by; do not add inline gating code to this script.
#
# pip-audit allowlist (same rules, for advisories without a fixed release): scripts/pip_audit_allowlist.py
# (ALLOWLIST). A requirements file with findings is audited a second time as JSON for it. One entry:
#   CVE-2026-137940 — pillow <= 13.0.0, only in Core's requirements files. The crash needs ImageMath,
#   which Core never uses. review_by 2027-01-16; remove it once a Pillow above 13.0.0 is published.
#
# npm overrides in clients/lumogis-web/package.json (JSON cannot hold comments, so the removal
# conditions are recorded here). Each is a scoped caret range; never add a top-level "glob" or
# "minimatch" override (it breaks filelist / glob@7 and empties the PWA precache, workbox#3594).
# When removing one, also drop its stale nested package-lock.json entries and re-check the precache.
#   js-yaml            — keep >= 4.3.3 (fix for GHSA-2xrw-5p2q-h55j); remove when no dependency pins older.
#   workbox-build>glob — keep >= 15.0.14; remove when workbox-build ships with glob >= 15.0.14 (workbox #3599).
#   typescript-estree>minimatch — remove when typescript-estree declares minimatch ^11
#     (typescript-eslint #13145).
#   eslint>minimatch, @eslint/config-array>minimatch — remove when they declare minimatch ^11
#     (ESLint #21463).
# react-router 8 migration needs Node >= 22.22, tracked with the Node-baseline follow-up.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PIP_AUDIT_VENV="${PIP_AUDIT_VENV:-$ROOT/.venv-audit}"

die() {
  printf '%s\n' "$*" >&2
  exit 1
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "audit_local: missing required command: $1"
}

ensure_pip_audit() {
  if command -v pip-audit >/dev/null 2>&1; then
    PIP_AUDIT_BIN=(pip-audit)
  else
    PYTHON="${PYTHON:-python3}" bash "$ROOT/scripts/ensure_audit_venv.sh" "$PIP_AUDIT_VENV" ||
      die "audit_local: could not set up pip-audit (see above)"
    PIP_AUDIT_BIN=("$PIP_AUDIT_VENV/bin/pip-audit")
  fi
  printf 'audit_local: using %s (%s)\n' "${PIP_AUDIT_BIN[0]}" "$("${PIP_AUDIT_BIN[@]}" --version 2>&1)"
}

# Returns 0 if npm audit JSON has no remaining vulnerabilities after the allowlist.
# All gating logic lives in scripts/npm_audit_allowlist.py (notes go to stderr).
apply_npm_audit_allowlist() {
  local dir="$1"
  local json_file="$2"
  require_cmd python3
  python3 "$ROOT/scripts/npm_audit_allowlist.py" "$dir" "$json_file"
}

run_npm_audit() {
  local dir="$1"
  local label="$2"
  local json_file audit_rc
  [[ -f "$dir/package.json" ]] || return 0
  if [[ ! -f "$dir/package-lock.json" ]]; then
    printf 'audit_local: skip npm (%s): no package-lock.json\n' "$label" >&2
    return 0
  fi
  printf '\n=== npm audit: %s ===\n' "$label"
  json_file="$(mktemp)"
  # shellcheck disable=SC2064
  trap "rm -f '$json_file'" RETURN

  set +e
  (cd "$dir" && npm audit --json >"$json_file")
  audit_rc=$?
  # Human-readable report for operators/CI logs (not the gate).
  (cd "$dir" && npm audit)
  set -e

  if [[ "$audit_rc" -eq 0 ]]; then
    return 0
  fi

  apply_npm_audit_allowlist "$dir" "$json_file"
}

# Returns 0 if the findings pip-audit reported for one requirements file are all allowlisted.
# All gating logic lives in scripts/pip_audit_allowlist.py (notes go to stderr). Callers use this in a
# condition, where errexit is off, so every step returns its own failure.
apply_pip_audit_allowlist() {
  local req="$1" rel="$2" report rc
  command -v python3 >/dev/null 2>&1 || return 1
  report="$(mktemp)" || return 1
  "${PIP_AUDIT_BIN[@]}" --progress-spinner off -f json -o "$report" -r "$req" >/dev/null 2>&1
  rc=$?
  # 0: a complete audit without findings, so the first run failed on something that has passed.
  # 1: findings, or an error that leaves no readable report. Anything else fails.
  if [[ "$rc" -eq 1 ]]; then
    python3 "$ROOT/scripts/pip_audit_allowlist.py" "$ROOT" "$rel" "$report"
    rc=$?
  fi
  rm -f "$report"
  return "$rc"
}

run_pip_audit_files() {
  ensure_pip_audit
  local files=()
  while IFS= read -r -d '' f; do
    files+=("$f")
  done < <(find "$ROOT" \
    \( -name '.venv-audit' -o -name '.venv' -o -name 'venv' \
       -o -name 'node_modules' -o -name '__pycache__' \) -type d -prune -o \
    -type f -name 'requirements*.txt' -print0)
  if [[ "${#files[@]}" -eq 0 ]]; then
    die 'audit_local: no requirements*.txt files found'
  fi
  local req rel failed=()
  for req in "${files[@]}"; do
    rel="${req#"$ROOT"/}"
    printf '\n=== pip-audit: %s ===\n' "$rel"
    if ! "${PIP_AUDIT_BIN[@]}" --progress-spinner off -r "$req" &&
      ! apply_pip_audit_allowlist "$req" "$rel"; then
      failed+=("$rel")
    fi
  done
  if [[ "${#failed[@]}" -gt 0 ]]; then
    printf 'audit_local: pip-audit failed for: %s\n' "${failed[*]}" >&2
    return 1
  fi
}

npm_half() {
  require_cmd npm
  run_npm_audit "$ROOT/clients/lumogis-web" 'clients/lumogis-web'
}

# Runs one half in a subshell with errexit on, so a failure inside it ends that half only.
# Sets HALF_RESULT to OK, FAIL (exit N) or SKIPPED.
run_half() {
  local name="$1" skip_var="$2" fn="$3" rc
  if [[ "${!skip_var:-}" == "1" ]]; then
    printf 'audit_local: %s=1 — skipping %s\n' "$skip_var" "$name"
    HALF_RESULT=SKIPPED
    return
  fi
  set +e
  (set -e; "$fn")
  rc=$?
  set -e
  if [[ "$rc" -eq 0 ]]; then
    HALF_RESULT=OK
  else
    HALF_RESULT="FAIL (exit $rc)"
  fi
}

main() {
  local npm_result pip_result
  printf 'audit_local: repo root %s\n' "$ROOT"

  run_half 'npm audit' AUDIT_SKIP_NPM npm_half
  npm_result="$HALF_RESULT"
  run_half 'pip-audit' AUDIT_SKIP_PIP run_pip_audit_files
  pip_result="$HALF_RESULT"

  printf '\n=== audit_local summary ===\n'
  printf 'npm audit: %s\n' "$npm_result"
  printf 'pip-audit: %s\n' "$pip_result"

  if [[ "$npm_result" == FAIL* || "$pip_result" == FAIL* ]]; then
    printf '\naudit_local: FAILED\n' >&2
    exit 1
  fi
  printf '\naudit_local: OK (no failures)\n'
}

main "$@"
