#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# LUM-1012 — contract tests for sweep-stale-ci-stacks.sh against a fake `docker` on PATH.
# The fake keeps its state in tab-separated fixture files under $FAKE_DOCKER_DIR, applies every
# removal to them, and exits 99 on a subcommand the sweep is not known to use, so a new docker
# call in the sweep cannot pass this test silently.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
SWEEP="$REPO/.github/scripts/sweep-stale-ci-stacks.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
export FAKE_DOCKER_DIR="$TMP/state"
mkdir -p "$TMP/bin" "$FAKE_DOCKER_DIR"

NOW=1800000000
LABEL="org.lumogis.backup-roundtrip=ci"

fail() {
  printf 'test-sweep-stale-ci-stacks: FAIL: %s\n' "$*" >&2
  if [[ -f "$FAKE_DOCKER_DIR/calls.log" ]]; then sed 's/^/  calls: /' "$FAKE_DOCKER_DIR/calls.log" >&2; fi
  if [[ -f "$TMP/out" ]]; then sed 's/^/  out: /' "$TMP/out" >&2; fi
  exit 1
}

cat >"$TMP/bin/docker" <<'PY'
#!/usr/bin/env python3
import os, sys
d = os.environ["FAKE_DOCKER_DIR"]
args = sys.argv[1:]

def rows(name):
    p = os.path.join(d, name)
    if not os.path.exists(p):
        return []
    return [l.rstrip("\n").split("\t") for l in open(p) if l.strip()]

def write(name, rs):
    with open(os.path.join(d, name), "w") as fh:
        for r in rs:
            fh.write("\t".join(r) + "\n")

def log(name, line):
    with open(os.path.join(d, name), "a") as fh:
        fh.write(line + "\n")

log("all.log", " ".join(args))

def flags(a):
    """(filters, format, quiet, rest) for ps / ls style commands."""
    filters, fmt, quiet, rest, i = [], None, False, [], 0
    while i < len(a):
        x = a[i]
        if x == "--filter":
            filters.append(a[i + 1]); i += 2; continue
        if x == "--format":
            fmt = a[i + 1]; i += 2; continue
        if x in ("-q", "-aq", "-a", "-f", "-v"):
            quiet = quiet or "q" in x; i += 1; continue
        rest.append(x); i += 1
    return filters, fmt, quiet, rest

def container_labels(r):
    labs = {"com.docker.compose.project": r[1]}
    for kv in filter(None, r[2].split(",")):
        k, _, v = kv.partition("=")
        labs[k] = v
    return labs

def label_ok(labs, spec):
    k, _, v = spec.partition("=")
    return k in labs and (not v or labs[k] == v)

def fail_down(p):
    f = os.path.join(d, "fail-down.txt")
    return os.path.exists(f) and p in open(f).read().split()

cmd, rest = (args[0], args[1:]) if args else ("", [])
if cmd == "ps":
    filters, fmt, quiet, _ = flags(rest)
    out = []
    for r in rows("containers.tsv"):
        labs = container_labels(r)
        ok = True
        for f in filters:
            kind, _, spec = f.partition("=")
            if kind == "label":
                ok = ok and label_ok(labs, spec)
            elif kind == "volume":
                ok = ok and any(v[0] == spec and r[0] in v[3].split(",") for v in rows("volumes.tsv"))
            else:
                sys.exit(99)
        if ok:
            out.append(labs["com.docker.compose.project"] if fmt else r[0])
    print("\n".join(out))
elif cmd == "inspect":
    filters, fmt, quiet, ids = flags(rest)
    if fmt != "{{.Created}}":
        sys.exit(99)
    for r in rows("containers.tsv"):
        if r[0] == ids[0]:
            print(r[3])
elif cmd == "volume" and rest[:1] == ["ls"]:
    filters, fmt, quiet, _ = flags(rest[1:])
    for v in rows("volumes.tsv"):
        labs = {"com.docker.compose.project": v[1]} if v[1] else {}
        if all(label_ok(labs, f.partition("=")[2]) for f in filters):
            print(v[0] if quiet else f"{v[0]} {v[1]}")
elif cmd == "volume" and rest[:1] == ["inspect"]:
    filters, fmt, quiet, names = flags(rest[1:])
    if fmt != "{{.CreatedAt}}":
        sys.exit(99)
    for v in rows("volumes.tsv"):
        if v[0] == names[0]:
            print(v[2])
elif cmd == "volume" and rest[:1] == ["rm"]:
    log("calls.log", "volume rm " + " ".join(rest[1:]))
    gone = set(rest[1:])
    write("volumes.tsv", [v for v in rows("volumes.tsv") if v[0] not in gone])
elif cmd == "network" and rest[:1] == ["ls"]:
    filters, fmt, quiet, _ = flags(rest[1:])
    for n in rows("networks.tsv"):
        labs = {"com.docker.compose.project": n[1]}
        if all(label_ok(labs, f.partition("=")[2]) for f in filters):
            print(n[0] if quiet else f"{n[0]} {n[1]}")
elif cmd == "network" and rest[:1] == ["inspect"]:
    filters, fmt, quiet, ids = flags(rest[1:])
    for n in rows("networks.tsv"):
        if n[0] == ids[0]:
            if fmt == "{{.Created}}":
                print(n[2])
            elif fmt == "{{range .Containers}}x{{end}}":
                print("x" * int(n[3]))
            else:
                sys.exit(99)
elif cmd == "network" and rest[:1] == ["rm"]:
    log("calls.log", "network rm " + " ".join(rest[1:]))
    gone = set(rest[1:])
    write("networks.tsv", [n for n in rows("networks.tsv") if n[0] not in gone])
elif cmd == "image" and rest[:1] == ["ls"]:
    filters, fmt, quiet, _ = flags(rest[1:])
    if fmt != "{{.Repository}}:{{.Tag}}":
        sys.exit(99)
    p = os.path.join(d, "images.txt")
    if os.path.exists(p):
        sys.stdout.write(open(p).read())
elif cmd == "image" and rest[:1] == ["rm"]:
    log("calls.log", "image rm " + " ".join(rest[1:]))
    gone = set(rest[1:])
    p = os.path.join(d, "images.txt")
    keep = [l for l in open(p).read().split("\n") if l and l not in gone] if os.path.exists(p) else []
    open(p, "w").write("".join(l + "\n" for l in keep))
elif cmd == "rm":
    log("calls.log", "rm " + " ".join(rest))
    ids = [x for x in rest if not x.startswith("-")]
    write("containers.tsv", [r for r in rows("containers.tsv") if r[0] not in ids])
elif cmd == "compose" and rest[:1] == ["-p"] and "down" in rest:
    p = rest[1]
    log("calls.log", "compose -p " + " ".join(rest[1:]))
    # Containers stay: the sweep's label-based removal must run whether down worked or not.
    if fail_down(p):
        sys.exit(1)
else:
    sys.stderr.write("fake docker: unsupported: " + " ".join(args) + "\n")
    sys.exit(99)
PY
chmod +x "$TMP/bin/docker"
export PATH="$TMP/bin:$PATH"
unset DOCKER_HOST

ts() { date -u -d "@$(( NOW - $1 * 60 ))" +%Y-%m-%dT%H:%M:%SZ; }   # <age in minutes> -> RFC 3339

reset() {
  rm -rf "$FAKE_DOCKER_DIR"
  mkdir -p "$FAKE_DOCKER_DIR"
  : >"$FAKE_DOCKER_DIR/containers.tsv"
  : >"$FAKE_DOCKER_DIR/volumes.tsv"
  : >"$FAKE_DOCKER_DIR/networks.tsv"
  : >"$FAKE_DOCKER_DIR/images.txt"
}
container() { printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$(ts "$4")" >>"$FAKE_DOCKER_DIR/containers.tsv"; }   # id project labels age
volume() { printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$(ts "$3")" "${4:-}" >>"$FAKE_DOCKER_DIR/volumes.tsv"; }     # name project age used_by
network() { printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$(ts "$3")" "$4" >>"$FAKE_DOCKER_DIR/networks.tsv"; }     # id project age containers
image() { echo "$1" >>"$FAKE_DOCKER_DIR/images.txt"; }

# sweep <args...>: runs the sweep with the fixed clock, output to $TMP/out, status to $RC.
sweep() { set +e; bash "$SWEEP" "$@" >"$TMP/out" 2>&1; RC=$?; set -e; }
sweep_default() { sweep --prefix lumogis-ci-backup- --label "$LABEL" --max-age-min 135 --keep lumogis-ci-backup-9-9 --now-epoch "$NOW"; }
calls() { cat "$FAKE_DOCKER_DIR/calls.log" 2>/dev/null || true; }
has() { calls | grep -Fq -- "$1" || fail "expected a call containing: $1"; }
lacks() { calls | grep -Fq -- "$1" && fail "unexpected call containing: $1"; return 0; }
rc_is() { [[ "$RC" == "$1" ]] || fail "$2: expected exit $1, got $RC"; }
out_has() { grep -Fq -- "$1" "$TMP/out" || fail "expected output containing: $1"; }
no_docker_at_all() { [[ ! -s "$FAKE_DOCKER_DIR/all.log" ]] || fail "$1: docker was invoked"; }

echo "S1 stale CI project is removed (down -v, label-scoped rm)"
reset
container c1 lumogis-ci-backup-1-1 "$LABEL" 200
container c2 lumogis-ci-backup-1-1 "$LABEL" 201
sweep_default; rc_is 0 S1
has "compose -p lumogis-ci-backup-1-1 down -v"
has "rm -f -v c1 c2"

echo "S2 image tag removal is an exact match"
reset
container c1 lumogis-ci-backup-1-1 "$LABEL" 200
image "ghcr.io/lumogis/lumogis-orchestrator:dev-lumogis-ci-backup-1-1"
image "ghcr.io/lumogis/lumogis-orchestrator:dev-lumogis-ci-backup-1-10"
sweep_default; rc_is 0 S2
calls | grep -qx "image rm ghcr.io/lumogis/lumogis-orchestrator:dev-lumogis-ci-backup-1-1" || fail "S2: exact tag not removed"
grep -Fq "dev-lumogis-ci-backup-1-10" "$FAKE_DOCKER_DIR/images.txt" || fail "S2: -10 tag was removed"

echo "S3 a fresh CI project is kept"
reset
container c1 lumogis-ci-backup-2-1 "$LABEL" 30
sweep_default; rc_is 0 S3
lacks "lumogis-ci-backup-2-1"
out_has "sweep: keeping lumogis-ci-backup-2-1"

echo "S4 the caller's own project is untouched even when stale"
reset
container c1 lumogis-ci-backup-9-9 "$LABEL" 500
sweep_default; rc_is 0 S4
[[ -z "$(calls)" ]] || fail "S4: mutating call made"

echo "S5 another lane's stale project is untouched"
reset
container c1 lumogis-ci-web-e2e-9-1 "org.lumogis.web-e2e=ci" 500
sweep --prefix lumogis-ci-backup- --label "$LABEL" --max-age-min 135 --keep lumogis-ci-backup-9-9 --now-epoch "$NOW"; rc_is 0 S5
[[ -z "$(calls)" ]] || fail "S5: mutating call made"

echo "S6 a local-run project (label =local) is untouched"
reset
container c1 lumogis-ci-backup-3-1 "org.lumogis.backup-roundtrip=local" 500
sweep_default; rc_is 0 S6
[[ -z "$(calls)" ]] || fail "S6: mutating call made"

echo "S7 a non-CI project with a stray =ci label is untouched (prefix check)"
reset
container c1 lumogis "$LABEL" 500
sweep_default; rc_is 0 S7
[[ -z "$(calls)" ]] || fail "S7: mutating call made"

echo "S8 orphan volumes: old removed, young kept, other project kept"
reset
volume lumogis-ci-backup-4-1_postgres_data lumogis-ci-backup-4-1 200
volume lumogis-ci-backup-5-1_postgres_data lumogis-ci-backup-5-1 30
volume lumogis_postgres_data lumogis 500
sweep_default; rc_is 0 S8
has "volume rm lumogis-ci-backup-4-1_postgres_data"
lacks "lumogis-ci-backup-5-1_postgres_data"
lacks "volume rm lumogis_postgres_data"

echo "S9 orphan network removed"
reset
network net1 lumogis-ci-backup-6-1 200 0
network net2 lumogis-ci-backup-6-2 200 1
sweep_default; rc_is 0 S9
has "network rm net1"
lacks "network rm net2"

echo "S10 bad arguments exit 2 without touching docker"
for argv in \
  "--prefix lumogis- --label $LABEL --max-age-min 135 --keep lumogis-x" \
  "--prefix lumogis-ci-backup- --label x=local --max-age-min 135 --keep lumogis-ci-backup-9-9" \
  "--prefix lumogis-ci-backup- --label $LABEL --max-age-min 5 --keep lumogis-ci-backup-9-9" \
  "--prefix lumogis-ci-backup- --label $LABEL --max-age-min 135" \
  "--prefix lumogis-ci-backup- --label $LABEL --max-age-min 135 --keep lumogis-ci-backup-9-9 --now-epoch abc" \
  "--prefix lumogis-ci-backup- --label $LABEL --max-age-min 135 --keep other" \
  "--teardown lumogis --label $LABEL" \
  "--teardown lumogis-ci-backup-x --label $LABEL" \
  "--bogus"; do
  reset
  # shellcheck disable=SC2086  # the argument strings are split on purpose
  sweep $argv; rc_is 2 "S10 [$argv]"
  no_docker_at_all "S10 [$argv]"
done

echo "S11 nothing is ever pruned"
reset
container c1 lumogis-ci-backup-1-1 "$LABEL" 200
sweep_default
[[ "$(calls | grep -c prune || true)" == "0" ]] || fail "S11: prune call"
[[ "$(grep -c prune "$SWEEP" || true)" == "0" ]] || fail "S11: the script mentions prune"

echo "S12 DOCKER_HOST must be a local socket"
reset
container c1 lumogis-ci-backup-1-1 "$LABEL" 200
DOCKER_HOST=tcp://10.0.0.1:2375 sweep_default; rc_is 2 S12
no_docker_at_all S12
DOCKER_HOST=unix:///var/run/docker.sock sweep_default; rc_is 0 S12b
has "compose -p lumogis-ci-backup-1-1 down -v"

echo "S13 a failing compose down is reported, the rest still runs, exit 0"
reset
container c1 lumogis-ci-backup-1-1 "$LABEL" 200
image "ghcr.io/lumogis/x:dev-lumogis-ci-backup-1-1"
echo "lumogis-ci-backup-1-1" >"$FAKE_DOCKER_DIR/fail-down.txt"
sweep_default; rc_is 0 S13
out_has "sweep: compose down failed for lumogis-ci-backup-1-1"
has "rm -f -v c1"
has "image rm ghcr.io/lumogis/x:dev-lumogis-ci-backup-1-1"

echo "S14 an old volume held by a container of another project is kept"
reset
container run1 lumogis-ci-other-1-1 "org.lumogis.other=ci" 5
volume lumogis-ci-backup-7-1_postgres_data lumogis-ci-backup-7-1 200 run1
sweep_default; rc_is 0 S14
lacks "volume rm"

echo "S15 --teardown removes one project whatever its age, and nothing else"
reset
container c1 lumogis-ci-backup-7-1 "$LABEL" 5
container c2 lumogis-ci-backup-8-1 "$LABEL" 500
image "ghcr.io/lumogis/x:dev-lumogis-ci-backup-7-1"
image "ghcr.io/lumogis/x:dev-lumogis-ci-backup-7-10"
sweep --teardown lumogis-ci-backup-7-1 --label "$LABEL"; rc_is 0 S15
has "compose -p lumogis-ci-backup-7-1 down -v"
has "rm -f -v c1"
calls | grep -qx "image rm ghcr.io/lumogis/x:dev-lumogis-ci-backup-7-1" || fail "S15: exact tag not removed"
lacks "c2"
lacks "lumogis-ci-backup-8-1"
grep -Fq "7-10" "$FAKE_DOCKER_DIR/images.txt" || fail "S15: the -10 tag was removed"

echo "S16 an image tag with no container is not swept"
reset
image "ghcr.io/lumogis/x:dev-lumogis-ci-backup-3-1"
sweep_default; rc_is 0 S16
lacks "image rm"

echo "S17 a project whose age cannot be read is kept (fail safe)"
reset
printf '%s\t%s\t%s\t%s\n' c1 lumogis-ci-backup-4-1 "$LABEL" "not-a-date" >>"$FAKE_DOCKER_DIR/containers.tsv"
sweep_default; rc_is 0 S17
lacks "lumogis-ci-backup-4-1"
out_has "sweep: keeping lumogis-ci-backup-4-1"

echo "test-sweep-stale-ci-stacks: all cases passed"
