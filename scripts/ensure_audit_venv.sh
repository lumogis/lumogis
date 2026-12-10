#!/usr/bin/env bash
# The one bootstrap for the audit tools' venv (pip-audit, bandit).
#
# Usage: ensure_audit_venv.sh <venv-dir>
#   PYTHON selects the interpreter (default python3); needed only when a build happens.
#
# Callers: scripts/audit_local.sh (.venv-audit), make bandit-check and the doctor security
# check (.venv-bandit-check).
#
# The tools install from the hashed lock scripts/requirements-security-audit.txt with
# --require-hashes (ADR-097 convention). The lock is found next to this script, never through
# the caller's cwd.
#
# Python 3.11 is the floor: no filelock release that installs on 3.10 is free of advisories
# (ADR 330). An older or missing interpreter is refused before the venv is touched.
# The guard runs only when a build is needed, so a good venv keeps working on any Python.
#
# Stamp rule: <venv-dir>/.lock-sha256 holds the lock's sha256 and is written last. The venv is
# reused only when both tools are executable and the stamp matches; otherwise it is rebuilt.
# A half-built venv has no stamp, so the next run rebuilds it.
#
# Exit codes: 0 ready, 3 Python too old or missing (scripts/doctor/checks/security.sh relies on
# this), non-zero otherwise (a failing step's own code passes through; nothing past the guard
# returns 3).
set -euo pipefail

venv="${1:?usage: ensure_audit_venv.sh <venv-dir>}"
py="${PYTHON:-python3}"
lock="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/requirements-security-audit.txt"

if [[ ! -f "$lock" ]]; then
  printf 'ensure_audit_venv: missing %s\n' "$lock" >&2
  exit 1
fi

want="$(sha256sum "$lock" | cut -d' ' -f1)"
if [[ -x "$venv/bin/pip-audit" && -x "$venv/bin/bandit" && "$(cat "$venv/.lock-sha256" 2>/dev/null)" == "$want" ]]; then
  exit 0
fi

ver="$("$py" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)" || ver=""
maj="" min=""
IFS=. read -r maj min <<<"$ver"
if [[ ! "$maj" =~ ^[0-9]+$ || ! "$min" =~ ^[0-9]+$ ]] || ! ((maj > 3 || (maj == 3 && min >= 11))); then
  printf 'ensure_audit_venv: the audit tools (pip-audit, bandit) need Python 3.11 or later; %s is %s. Run with PYTHON=python3.11 (or later), for example: make audit-local PYTHON=python3.12\n' \
    "$py" "${ver:-not found}" >&2
  exit 3
fi

printf 'ensure_audit_venv: bootstrapping the audit tools into %s from the hashed lock\n' "$venv"
rm -rf "$venv"
"$py" -m venv "$venv"
# --require-hashes: every package, transitive ones included, must match the lock.
"$venv/bin/pip" install -q --require-hashes -r "$lock"
printf '%s\n' "$want" >"$venv/.lock-sha256"
