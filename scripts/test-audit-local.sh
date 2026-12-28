#!/usr/bin/env bash
# LUM-873 — contract tests for audit_local.sh (stub npm + pip-audit on PATH, no network).
#
# The case that matters is red npm + red pip: before LUM-873 the script exited on the
# first failing half under set -e, so a red pip half went unseen for three months.
# Every case checks the exit code and that each half's result is reported.
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
PASSED=0

fail() {
  printf 'test-audit-local: FAIL: %s\n' "$*" >&2
  exit 1
}

# Builds a synthetic repo around a copy of audit_local.sh and runs it.
#   $1 expected exit code
#   $2 label
# Env knobs consumed by the stubs:
#   NPM_RED=1  — stub `npm audit --json` reports a non-allowlisted advisory (real allowlist gates it)
#   PIP_JSON   — the report the stub pip-audit writes for `-f json -o` on a red file (default: none)
#   PIP_JSON_RC — the exit code of that second, JSON run (default: 1)
#   PIP_RED    — space-separated requirements basenames the stub pip-audit fails on
# Remaining args are passed to audit_local.sh's environment as NAME=VALUE, except:
#   HERMETIC=1 — read here, not passed on. No stub pip-audit is written and the run's PATH holds
#                only the stub npm, the few tools the scripts use and a py310 stub (which reports
#                Python 3.10), so audit_local.sh takes its bootstrap branch with PYTHON=py310.
#                Sets $BOOTSTRAP_LEFT_VENV to 1 when the run left a .venv-audit behind.
# Leaves the combined output in $OUT.
run_case() {
  local expect="$1" label="$2"
  shift 2
  local tmp got hermetic=0 arg path_value
  local envargs=()
  for arg in "$@"; do
    if [[ "$arg" == "HERMETIC=1" ]]; then hermetic=1; else envargs+=("$arg"); fi
  done
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' RETURN

  mkdir -p "$tmp/repo/scripts" "$tmp/repo/clients/lumogis-web" "$tmp/repo/svc" "$tmp/repo/orchestrator" "$tmp/bin"
  cp "$SRC/audit_local.sh" "$SRC/npm_audit_allowlist.py" "$SRC/pip_audit_allowlist.py" "$SRC/ensure_audit_venv.sh" "$tmp/repo/scripts/"
  echo 'example==1.0' >"$tmp/repo/scripts/requirements-security-audit.txt"
  echo '{"name":"stub","version":"0.0.0"}' >"$tmp/repo/clients/lumogis-web/package.json"
  echo '{"lockfileVersion":3,"packages":{}}' >"$tmp/repo/clients/lumogis-web/package-lock.json"
  echo 'example==1.0' >"$tmp/repo/requirements-a.txt"
  echo 'example==1.0' >"$tmp/repo/svc/requirements-b.txt"
  echo 'example==1.0' >"$tmp/repo/orchestrator/requirements.txt"

  cat >"$tmp/bin/npm" <<'EOF'
#!/usr/bin/env bash
[[ "$1" == "audit" ]] || { echo "stub npm: unexpected args $*" >&2; exit 2; }
if [[ "${2:-}" == "--json" ]]; then
  if [[ "${NPM_RED:-}" == "1" ]]; then
    echo '{"auditReportVersion":2,"vulnerabilities":{"evil":{"name":"evil","via":[{"source":1,"name":"evil","dependency":"evil","title":"t","url":"https://github.com/advisories/GHSA-xxxx-yyyy-zzzz","severity":"high"}]}}}'
    exit 1
  fi
  echo '{"auditReportVersion":2,"vulnerabilities":{}}'
  exit 0
fi
echo "stub npm audit report"
[[ "${NPM_RED:-}" == "1" ]] && exit 1
exit 0
EOF

  if [[ "$hermetic" -eq 0 ]]; then
  cat >"$tmp/bin/pip-audit" <<'EOF'
#!/usr/bin/env bash
if [[ "${1:-}" == "--version" ]]; then echo "pip-audit 0.0.0-stub"; exit 0; fi
req="" out=""
while [[ $# -gt 0 ]]; do
  [[ "$1" == "-r" ]] && req="$2"
  [[ "$1" == "-o" ]] && out="$2"
  shift
done
name="$(basename "$req")"
echo "stub pip-audit: $name"
for red in ${PIP_RED:-}; do
  if [[ "$red" == "$name" ]]; then
    echo "stub pip-audit: vulnerability found in $name"
    [[ -n "$out" && -n "${PIP_JSON:-}" ]] && printf '%s' "$PIP_JSON" >"$out"
    [[ -n "$out" ]] && exit "${PIP_JSON_RC:-1}"
    exit 1
  fi
done
echo "No known vulnerabilities found"
EOF
  chmod +x "$tmp/bin/pip-audit"
  fi
  chmod +x "$tmp/bin/npm"

  path_value="$tmp/bin:$PATH"
  if [[ "$hermetic" -eq 1 ]]; then
    local tool
    mkdir -p "$tmp/hbin"
    cp "$tmp/bin/npm" "$tmp/hbin/npm"
    for tool in bash env cat cut dirname find mkdir mktemp rm sha256sum sed grep tr; do
      ln -s "$(command -v "$tool")" "$tmp/hbin/$tool"
    done
    printf '#!/usr/bin/env bash\necho 3.10\n' >"$tmp/hbin/py310"
    chmod +x "$tmp/hbin/py310"
    path_value="$tmp/hbin"
    # A host pip-audit on the hermetic PATH would make the bootstrap case vacuous.
    ! PATH="$path_value" command -v pip-audit >/dev/null 2>&1 || fail "$label: pip-audit is visible on the hermetic PATH"
    envargs+=("PYTHON=$tmp/hbin/py310")
  fi

  set +e
  OUT="$(env PATH="$path_value" "${envargs[@]}" bash "$tmp/repo/scripts/audit_local.sh" 2>&1)"
  got=$?
  set -e
  BOOTSTRAP_LEFT_VENV=0
  [[ -e "$tmp/repo/.venv-audit" ]] && BOOTSTRAP_LEFT_VENV=1

  [[ "$got" -eq "$expect" ]] || fail "$label: expected exit $expect, got $got. Output:
$OUT"
  PASSED=$((PASSED + 1))
  printf 'test-audit-local: ok — %s (exit %s)\n' "$label" "$got"
}

# Runs ensure_audit_venv.sh directly, in its own temp scripts/ dir with a dummy lock.
#   $1 expected exit code  $2 label  $3 PYTHON value (a path under the temp dir, or "nope")
#   $4 setup mode: none | good-stamp | bad-stamp (a pre-built venv with stub tools)
# Leaves stdout+stderr in $OUT and the venv path's existence in $ENSURE_VENV_EXISTS.
run_ensure() {
  local expect="$1" label="$2" pyname="$3" mode="$4"
  local tmp got venv="" py
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' RETURN
  mkdir -p "$tmp/scripts" "$tmp/bin"
  cp "$SRC/ensure_audit_venv.sh" "$tmp/scripts/"
  echo 'example==1.0' >"$tmp/scripts/requirements-security-audit.txt"
  printf '#!/usr/bin/env bash\necho 3.10\n' >"$tmp/bin/py310"
  chmod +x "$tmp/bin/py310"
  py="$tmp/bin/$pyname"
  venv="$tmp/venv"
  if [[ "$mode" != none ]]; then
    mkdir -p "$venv/bin"
    printf '#!/usr/bin/env bash\nexit 0\n' >"$venv/bin/pip-audit"
    cp "$venv/bin/pip-audit" "$venv/bin/bandit"
    chmod +x "$venv/bin/pip-audit" "$venv/bin/bandit"
    if [[ "$mode" == good-stamp ]]; then
      sha256sum "$tmp/scripts/requirements-security-audit.txt" | cut -d' ' -f1 >"$venv/.lock-sha256"
    else
      echo 'stale' >"$venv/.lock-sha256"
    fi
  fi
  set +e
  OUT="$(env PYTHON="$py" bash "$tmp/scripts/ensure_audit_venv.sh" "$venv" 2>&1)"
  got=$?
  set -e
  ENSURE_VENV_EXISTS=0
  [[ -e "$venv" ]] && ENSURE_VENV_EXISTS=1
  [[ "$got" -eq "$expect" ]] || fail "$label: expected exit $expect, got $got. Output:
$OUT"
  PASSED=$((PASSED + 1))
  printf 'test-audit-local: ok — %s (exit %s)\n' "$label" "$got"
}

expect_line() {
  local label="$1" pattern="$2"
  grep -qE "$pattern" <<<"$OUT" || fail "$label: output lacks /$pattern/. Output:
$OUT"
}

run_case 0 "green npm + green pip"
expect_line "green/green" '^npm audit: OK$'
expect_line "green/green" '^pip-audit: OK$'
expect_line "green/green" 'audit_local: OK \(no failures\)'

run_case 1 "red npm + green pip" NPM_RED=1
expect_line "red/green" '^npm audit: FAIL'
expect_line "red/green" '^pip-audit: OK$'
expect_line "red/green" 'stub pip-audit: requirements-a.txt'
expect_line "red/green" 'audit_local: FAILED'

run_case 1 "green npm + red pip" PIP_RED=requirements-a.txt
expect_line "green/red" '^npm audit: OK$'
expect_line "green/red" '^pip-audit: FAIL'
expect_line "green/red" 'audit_local: FAILED'

# The LUM-873 regression: both halves red, both reported.
run_case 1 "red npm + red pip" NPM_RED=1 PIP_RED=requirements-a.txt
expect_line "red/red" 'still reports vulnerabilities after allowlist: evil'
expect_line "red/red" '=== pip-audit: requirements-a.txt ==='
expect_line "red/red" 'stub pip-audit: vulnerability found in requirements-a.txt'
expect_line "red/red" '^npm audit: FAIL'
expect_line "red/red" '^pip-audit: FAIL'
expect_line "red/red" 'audit_local: FAILED'

# A red requirements file does not stop the next one from being audited.
run_case 1 "red pip file still audits the rest" PIP_RED="requirements-a.txt requirements-b.txt"
expect_line "pip/all-files" '=== pip-audit: svc/requirements-b.txt ==='
expect_line "pip/all-files" 'pip-audit failed for: .*requirements-a.txt.*'
expect_line "pip/all-files" 'pip-audit failed for: .*requirements-b.txt'

run_case 0 "skipped npm + green pip" AUDIT_SKIP_NPM=1
expect_line "skip-npm" '^npm audit: SKIPPED$'
expect_line "skip-npm" '^pip-audit: OK$'

run_case 1 "skipped npm + red pip" AUDIT_SKIP_NPM=1 PIP_RED=requirements-b.txt
expect_line "skip-npm/red-pip" '^pip-audit: FAIL'

run_case 1 "red npm + skipped pip" NPM_RED=1 AUDIT_SKIP_PIP=1
expect_line "red-npm/skip-pip" '^npm audit: FAIL'
expect_line "red-npm/skip-pip" '^pip-audit: SKIPPED$'

# --- pip_audit_allowlist.py wiring (LUM-1129). The rules themselves are unit-tested in
# orchestrator/tests/test_pip_audit_allowlist_script.py; no allowlist entry is assumed here.

run_case 1 "red pip file with another advisory stays red" PIP_RED=requirements.txt \
  PIP_JSON='{"dependencies":[{"name":"evil","version":"1.0.0","vulns":[{"id":"CVE-1","aliases":[],"fix_versions":[]}]}]}'
expect_line "pip-json/other" 'still reports after allowlist: evil 1\.0\.0 CVE-1'
expect_line "pip-json/other" 'pip-audit failed for: orchestrator/requirements\.txt$'

run_case 1 "red pip file without a report stays red" PIP_RED=requirements.txt
expect_line "pip-json/none" 'could not check the pip-audit report \(fail closed\)'
expect_line "pip-json/none" 'pip-audit failed for: orchestrator/requirements\.txt$'

run_case 1 "a failed audit whose report has no findings stays red" PIP_RED=requirements.txt \
  PIP_JSON='{"dependencies":[{"name":"fine","version":"1.0.0","vulns":[]}]}'
expect_line "pip-json/clean" '^pip-audit: FAIL'

run_case 1 "an unknown pip-audit exit code stays red" PIP_RED=requirements.txt PIP_JSON_RC=2
expect_line "pip-json/rc2" '^pip-audit: FAIL'

# A complete second audit without findings: the first failure was transient (network, for example).
run_case 0 "a clean second audit turns the file green" PIP_RED=requirements.txt PIP_JSON_RC=0
expect_line "pip-json/rc0" '^pip-audit: OK$'

# --- ensure_audit_venv.sh (LUM-1076): the Python 3.11 floor and the stamp rule -----------------

# E1: an interpreter older than 3.11 is refused before any venv is created.
run_ensure 3 "E1 guard refuses Python 3.10" py310 none
expect_line "E1" 'need Python 3\.11 or later'
expect_line "E1" ' is 3\.10'
[[ "$ENSURE_VENV_EXISTS" -eq 0 ]] || fail "E1: the venv was created"

# E2: a missing interpreter gets the same refusal.
run_ensure 3 "E2 guard refuses a missing interpreter" nope none
expect_line "E2" 'not found'
[[ "$ENSURE_VENV_EXISTS" -eq 0 ]] || fail "E2: the venv was created"

# E3: a good, current venv is left alone whatever the interpreter says.
run_ensure 0 "E3 a current venv skips the guard" py310 good-stamp
[[ -z "$OUT" ]] || fail "E3: expected no output. Output:
$OUT"

# E4: a stale stamp means a rebuild, and the rebuild is guarded.
run_ensure 3 "E4 a stale stamp reaches the guard" py310 bad-stamp

# E5: audit_local.sh with no pip-audit on PATH and an old Python refuses cleanly.
run_case 1 "E5 bootstrap refuses an old Python" HERMETIC=1 AUDIT_SKIP_NPM=1
expect_line "E5" '^pip-audit: FAIL'
expect_line "E5" 'need Python 3\.11 or later'
[[ "$BOOTSTRAP_LEFT_VENV" -eq 0 ]] || fail "E5: .venv-audit was created"

printf 'test-audit-local: OK (%s cases)\n' "$PASSED"
