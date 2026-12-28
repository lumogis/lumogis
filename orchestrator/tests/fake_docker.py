# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# ruff: noqa: E501
"""Fake ``docker`` / ``curl`` on PATH for the update-script tests (LUM-984, LUM-1088).

Not a test module. Two fakes live here:

* ``Fake`` — the small file-driven bash fake the rollback-tag tests (LUM-984) use.
* ``StrictFake`` — a python ``docker`` for the in-app updater (LUM-1088). It is
  **strict**: every call must match one of an explicit list of argv patterns (the exact
  flags ``release-update.sh`` and the ``common.sh`` helpers use), else it exits 99 and
  the test fails. It keeps a name -> image-ID table that ``pull``, ``tag`` and
  ``image inspect`` read and write, so "re-tag only moved names" is observable, and its
  ``docker tag`` refuses a target containing ``@`` exactly as the real CLI does.
  Answers are sequence-driven per call kind from ``script.json`` (e.g. ``schema_count``:
  ``[5, 6]``; ``health``: ``["starting", "healthy"]``; ``pull``: ``{"sleep": 30}``).

Known gap (vacuous-test principle): a fake proves script logic only. The calls that
carry the updater's design against a real daemon (the Docker health probe,
``ps --status running``, the ``docker run`` argv with ``--network none`` and the nested
mount, the digest-tag refusal) are proven on a real Docker in the live proof, not here.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_UPDATE_DIR = _ROOT / "scripts" / "update"
# Step 1 of the LUM-984 plan runs D1 against the pre-change script (git show HEAD:...).
_COMMON_SH = Path(os.environ.get("LUM984_COMMON_SH", str(_UPDATE_DIR / "common.sh")))
_ROLLBACK_SH = _UPDATE_DIR / "rollback.sh"
_UPDATER_SH = _UPDATE_DIR / "release-update.sh"


def _run(args, timeout=120, **kw):
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    return subprocess.run(args, timeout=timeout, **kw)


# ----------------------------------------------------------------------------
# Fake docker on PATH (script logic only; never image-store behaviour)
# ----------------------------------------------------------------------------

_FAKE_DOCKER = r"""#!/usr/bin/env bash
d="$FAKE_DIR"
echo "$*" >>"$d/log"
case "$1 $2" in
  "compose version") exit 0 ;;
  "compose config") cat "$d/services" 2>/dev/null; exit 0 ;;
  "compose ps") cat "$d/ps_$4" 2>/dev/null; exit 0 ;;
  "compose port") exit 0 ;;
  "compose exec") echo "database is up to date"; exit 0 ;;
  "compose logs") exit 0 ;;
  "compose run") cat "$d/run_out" 2>/dev/null; exit 0 ;;
  "compose up")
    echo "COMPOSE_FILE=$COMPOSE_FILE" >>"$d/log"
    exit "$(cat "$d/up_rc" 2>/dev/null || echo 0)" ;;
esac
case "$1" in
  inspect)
    if [[ -f "$d/inspect_fail" && "${@: -1}" == "$(cat "$d/inspect_fail")" ]]; then
      echo "Error response from daemon: No such object: ${@: -1}" >&2; exit 1
    fi
    cat "$d/inspect_${@: -1}"; exit 0 ;;
  tag)
    n=$(( $(cat "$d/tag_n" 2>/dev/null || echo 0) + 1 )); echo "$n" >"$d/tag_n"
    if [[ -f "$d/tag_fail_at" && "$n" == "$(cat "$d/tag_fail_at")" ]]; then
      cat "$d/tag_err" >&2; exit 1
    fi
    exit 0 ;;
  image)
    case "$2" in
      inspect) [[ -f "$d/image_inspect_fail" ]] && exit 1; exit 0 ;;
      ls) cat "$d/image_ls" 2>/dev/null; exit 0 ;;
    esac ;;
  pull) exit 0 ;;
  rmi) [[ -f "$d/rmi_fail" ]] && exit 1; exit 0 ;;
esac
echo "unexpected docker call: $*" >&2
exit 99
"""

_FAKE_CURL = '#!/usr/bin/env bash\nexit "$(cat "$FAKE_DIR/curl_rc" 2>/dev/null || echo 0)"\n'


class Fake:
    """A fake `docker` + `curl` on PATH, driven by files in one directory."""

    def __init__(self, tmp_path: Path):
        self.dir = tmp_path / "fake"
        self.dir.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for name, body in (("docker", _FAKE_DOCKER), ("curl", _FAKE_CURL)):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        self.state_dir = tmp_path / "state"
        self.state_dir.mkdir()
        self.state = self.state_dir / "previous-images.txt"
        self.override = self.state_dir / "rollback-compose.override.yml"
        self.marker = self.state_dir / "update-in-progress"
        self.home = tmp_path

    def set(self, name: str, text: str = "") -> None:
        (self.dir / name).write_text(text)

    def services(self, *names: str) -> None:
        self.set("services", "".join(f"{n}\n" for n in names))

    def running(self, svc, image="ghcr.io/x/y:dev", image_id=None, project="lumogis") -> None:
        cid = f"cid-{svc}"
        self.set(f"ps_{svc}", cid + "\n")
        self.set(f"inspect_{cid}", f"{image}\t{image_id or 'sha256:' + svc}\t{project}\n")

    def log(self) -> list[str]:
        f = self.dir / "log"
        return f.read_text().splitlines() if f.exists() else []

    def env(self, **extra) -> dict[str, str]:
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "FAKE_DIR": str(self.dir),
            "HOME": str(self.home),
            "LUMOGIS_HEALTH_URL": "http://127.0.0.1:9/healthz",
            "ROOT": str(self.home),
        }
        # CI's setup-python python3 needs its libpython from LD_LIBRARY_PATH;
        # without it rollback.sh's python3 call fails on the self-hosted runner.
        if "LD_LIBRARY_PATH" in os.environ:
            env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
        env.update(extra)
        return env

    def bash(self, script: str, *args, flags="set -euo pipefail", **env):
        return _run(
            ["bash", "-c", f'{flags}\nsource "{_COMMON_SH}"\n{script}', "_", *args],
            env=self.env(**env),
            cwd=self.home,
            timeout=60,
        )

    def capture(self, **env):
        return self.bash(
            'capture_rollback_state "$1" "$2"; echo "kept=${ROLLBACK_KEPT_FROM:-}"',
            str(self.state),
            str(self.override),
            **env,
        )

    def rollback(self, **env):
        return _run(
            ["bash", str(_ROLLBACK_SH)],
            env=self.env(
                LUMOGIS_ASSUME_YES="1",
                LUMOGIS_UPDATE_STATE_DIR=str(self.state_dir),
                LUMOGIS_BACKUP_MAX_AGE_HOURS="1",
                **env,
            ),
            cwd=self.home,
            timeout=60,
        )


# ----------------------------------------------------------------------------
# StrictFake — the in-app updater's docker (LUM-1088)
# ----------------------------------------------------------------------------

_STRICT_DOCKER = r'''#!/usr/bin/env python3
import json, os, signal, sys, time

D = os.environ["FAKE_DIR"]
argv = sys.argv[1:]


def jload(name, default):
    try:
        with open(os.path.join(D, name)) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def jsave(name, obj):
    tmp = os.path.join(D, "." + name + ".tmp%d" % os.getpid())
    with open(tmp, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, os.path.join(D, name))


with open(os.path.join(D, "log"), "a") as f:
    f.write(" ".join(argv) + "\n")
with open(os.path.join(D, "pwd.log"), "a") as f:
    f.write(os.environ.get("PWD", "<unset>") + "\n")
with open(os.path.join(D, "pids.log"), "a") as f:
    f.write(str(os.getpid()) + " " + " ".join(argv[:3]) + "\n")
_sd = os.environ.get("LUMOGIS_UPDATE_STATE_DIR")
if _sd:
    try:
        with open(os.path.join(_sd, "update-status.json")) as f:
            _ph = json.load(f).get("phase", "?")
    except Exception:
        _ph = "-"
    with open(os.path.join(D, "phases.log"), "a") as f:
        f.write(_ph + "\n")


def die99():
    sys.stderr.write("unexpected docker call: " + " ".join(argv) + "\n")
    sys.exit(99)


def nxt(kind):
    script = jload("script.json", {})
    if kind not in script:
        return None
    pos = jload("pos.json", {})
    i = pos.get(kind, 0)
    pos[kind] = i + 1
    jsave("pos.json", pos)
    seq = script[kind]
    if not isinstance(seq, list):
        seq = [seq]
    return seq[min(i, len(seq) - 1)]


def finish(kind, default_out="", default_rc=0, ok_effect=None):
    """Answer a long call: optional sleep, output, exit code; effects only on rc 0."""
    ans = nxt(kind)
    rc, out, err, sl = default_rc, default_out, "", 0
    anyway = False
    if isinstance(ans, dict):
        rc, out, err, sl = ans.get("rc", rc), ans.get("out", out), ans.get("err", ""), ans.get("sleep", 0)
        anyway = ans.get("effect_anyway", False)
        if ans.get("drop_rollback_tags"):
            for n in [n for n in images if n.startswith("lumogis-rollback/")]:
                del images[n]
            save()
    elif isinstance(ans, int):
        rc = ans
    if sl:
        if kind in ("restore", "safety"):
            def handler(signum, frame):
                with open(os.path.join(D, "signals.log"), "a") as f:
                    f.write("TERM " + kind + "\n")
            signal.signal(signal.SIGTERM, handler)
        time.sleep(sl)
        with open(os.path.join(D, "finished_" + kind), "w") as f:
            f.write("done\n")
    sys.stdout.write(out)
    sys.stderr.write(err)
    sys.stdout.flush()
    if isinstance(ans, dict):
        # Containers a failing call leaves behind: in a restart loop, or down.
        for n in ans.get("restarting", []):
            svcs[n]["running"], svcs[n]["restarting"] = False, True
        for n in ans.get("leaves_down", []):
            svcs[n]["running"], svcs[n]["restarting"] = False, False
        if "restarting" in ans or "leaves_down" in ans:
            save()
    if (rc == 0 or anyway) and ok_effect:
        ok_effect()
    sys.exit(rc)


def falkordb_down():
    """A backup with the graph on needs a FalkorDB that answers."""
    return "falkordb" in svcs and not svcs["falkordb"]["running"]


def backup_needs_falkordb():
    if falkordb_down():
        sys.stderr.write("[backup] ERROR: falkordb LASTSAVE unavailable\n")
        sys.exit(1)


W = jload("world.json", {})
svcs = W.get("services", {})
images = W.get("images", {})
idenv = W.get("idenv", {})


def save():
    jsave("world.json", W)


def resolve(name):
    if name in images:
        return images[name]
    if name.startswith("sha256:") and (name in idenv or name in images.values()):
        return name
    return None


def svc_by_cid(cid):
    for n, s in svcs.items():
        if s["cid"] == cid:
            return n, s
    return None, None


a = argv
if not a:
    die99()

if a[0] == "compose":
    r = a[1:]
    if r == ["version"]:
        sys.exit(0)
    if r == ["config", "-q"]:
        finish("config_q")
    if r == ["config", "--images"]:
        for img in dict.fromkeys(s["image"] for s in svcs.values()):
            print(img)
        sys.exit(0)
    if r == ["config", "--services"]:
        if nxt("config_services"):
            sys.stderr.write("yaml: config failed\n")
            sys.exit(1)
        for n in svcs:
            print(n)
        sys.exit(0)
    if r == ["config", "--format", "json"]:
        print(json.dumps({"services": {n: {"image": s["image"], "environment": {"RESTART_SECRET": "s3cr3t-do-not-log"}} for n, s in svcs.items()}}))
        sys.exit(0)
    if r == ["port", "orchestrator", "8000"]:
        print("127.0.0.1:8000")
        sys.exit(0)
    if len(r) == 3 and r[:2] == ["ps", "-q"] and not r[2].startswith("-"):
        s = svcs.get(r[2])
        ans = nxt("ps_q")
        if ans is not None:
            if ans:
                print(ans)
            sys.exit(0)
        if s and s["running"]:
            print(s["cid"])
        sys.exit(0)
    if r == ["ps", "--services", "--status", "running"]:
        for n, s in svcs.items():
            if s["running"]:
                print(n)
        sys.exit(0)
    if r == ["ps", "-a", "--services"]:
        for n in svcs:
            print(n)
        sys.exit(0)
    if r == ["ps", "-q", "--status", "running", "backup"]:
        s = svcs.get("backup")
        if s and s["running"]:
            print(s["cid"])
        sys.exit(0)
    if r == ["pull"]:
        def moved():
            for n, nid in W.get("pull_moves", {}).items():
                images[n] = nid
            idenv.update(W.get("new_env", {}))
            save()
        finish("pull", ok_effect=moved)
    if r in (["up", "-d", "--pull", "never"], ["up", "-d", "--no-deps", "--pull", "never", "postgres"]):
        only = ["postgres"] if r[-1] == "postgres" else list(svcs)
        def recreate():
            for n in only:
                s = svcs[n]
                s["running"], s["restarting"] = True, False
                s["run_id"] = images.get(s["image"], s["run_id"])
                s["restarts"] = 0
            save()
        finish("up_postgres" if r[-1] == "postgres" else "up", ok_effect=recreate)
    if r == ["up", "-d", "--no-deps", "--pull", "never", "--wait", "--wait-timeout", "120", "falkordb"] and "falkordb" in svcs:
        def start_falkordb():
            svcs["falkordb"]["running"] = True
            save()
        finish("up_falkordb", ok_effect=start_falkordb)
    if r[:1] == ["stop"] and len(r) > 1 and all(x in svcs for x in r[1:]):
        def stop():
            for n in r[1:]:
                svcs[n]["running"], svcs[n]["restarting"] = False, False
            save()
        finish("stop", ok_effect=stop)
    if r[:3] == ["exec", "-T", "postgres"] and len(r) == 6 and r[3:5] == ["sh", "-c"]:
        ans = nxt("schema_count")
        if ans is None:
            ans = 5
        if ans == "err":
            sys.stderr.write("psql: error\n")
            sys.exit(1)
        print(ans)
        sys.exit(0)
    if r == ["exec", "-T", "backup", "/scripts/backup/backup.sh", "run"]:
        backup_needs_falkordb()
        finish("backup", default_out="backup complete: 20261216-214500 (3s)\n")
    if r == ["exec", "-T", "orchestrator", "python3", "/app/db_migrations.py", "--dry-run"]:
        finish("migrations", default_out="database is up to date\n")
    if r == ["logs", "orchestrator"]:
        finish("logs")
    if r[:4] == ["run", "--rm", "--no-deps", "-T"]:
        rest = r[4:]
        name, labels = None, []
        while rest and rest[0] in ("--name", "--label"):
            if rest[0] == "--name":
                name = rest[1]
            else:
                labels.append(rest[1])
            rest = rest[2:]
        if name is not None:
            if sorted(labels) != sorted(["lumogis.updater=1", "lumogis.updater.project=" + W["project"]]):
                die99()
            if name not in (W["project"] + "-lumogis-updater-safety", W["project"] + "-lumogis-updater-restore"):
                die99()
        elif labels:
            die99()
        if rest == ["backup", "/scripts/backup/backup.sh", "run"]:
            backup_needs_falkordb()
            if name and name.endswith("-safety"):
                finish("safety", default_out="backup complete: 20261216-215000 (3s)\n")
            if name:
                die99()
            finish("backup", default_out="backup complete: 20261216-214500 (3s)\n")
        if len(rest) == 3 and rest[:2] == ["backup", "/scripts/backup/verify.sh"] and not name:
            finish("verify")
        if len(rest) == 5 and rest[:2] == ["backup", "/scripts/backup/restore.sh"] and rest[3:] == ["--reset-schema", "--yes"] and name and name.endswith("-restore"):
            core = svcs["orchestrator"]
            if core["running"] or core.get("restarting"):
                sys.stderr.write("[backup] ERROR: fake: Core is up during a restore\n")
                sys.exit(2)
            if "falkordb" in svcs and svcs["falkordb"]["running"]:
                sys.stderr.write("[backup] ERROR: stop falkordb before restore\n")
                sys.exit(2)
            finish("restore")
    die99()

if a[0] == "inspect" and len(a) == 4 and a[1] == "--format":
    fmt, cid = a[2], a[3]
    n, s = svc_by_cid(cid)
    if s is None:
        sys.stderr.write("Error: No such object: " + cid + "\n")
        sys.exit(1)
    if "Config.Image" in fmt:
        # "running_image": the name the container was started with, when .env changed since.
        print(s.get("running_image", s["image"]) + "\t" + s["run_id"] + "\t" + W["project"])
        sys.exit(0)
    if "State.Status" in fmt and n == "orchestrator":
        ans = nxt("health")
        if ans is None:
            ans = "healthy"
        if ans == "err":
            sys.exit(1)
        print(ans if " " in ans else "running 0 " + ans)
        sys.exit(0)
    if "Config.Env" in fmt:
        for k, v in idenv.get(s["run_id"], {}).items():
            print(k + "=" + v)
        sys.exit(0)
    die99()

if a[:2] == ["image", "inspect"]:
    if len(a) == 3:
        if resolve(a[2]) is None:
            sys.stderr.write("Error: No such image: " + a[2] + "\n")
            sys.exit(1)
        sys.exit(0)
    if len(a) == 5 and a[2] == "--format":
        iid = resolve(a[4])
        if iid is None:
            sys.stderr.write("Error: No such image: " + a[4] + "\n")
            sys.exit(1)
        if a[3] == "{{.Id}}":
            print(iid)
            sys.exit(0)
        if "Config.Env" in a[3]:
            for k, v in idenv.get(iid, {}).items():
                print(k + "=" + v)
            sys.exit(0)
    die99()

if a == ["image", "ls", "--format", "{{.Repository}}:{{.Tag}}"]:
    for n in images:
        if "@" not in n:
            print(n)
    sys.exit(0)

if a[0] == "rmi" and len(a) == 2:
    if a[1] not in images:
        sys.exit(1)
    del images[a[1]]
    save()
    sys.exit(0)

if a[0] == "tag" and len(a) == 3:
    src, dst = a[1], a[2]
    if "@" in dst:
        sys.stderr.write("Error response from daemon: refusing to create a tag with a digest reference\n")
        sys.exit(1)
    if any(t in dst for t in W.get("tag_fail_targets", [])):
        sys.stderr.write("Error response from daemon: tag failed\n")
        sys.exit(1)
    iid = resolve(src)
    if iid is None:
        sys.stderr.write("Error response from daemon: No such image: " + src + "\n")
        sys.exit(1)
    images[dst] = iid
    save()
    sys.exit(0)

die99()
'''

SLEEP_SHIM = '#!/bin/bash\nexec /bin/sleep "$(awk "BEGIN{print $1/300}")"\n'
# Divides only the 7200 s step limit (the backup step), so one test can see a timeout.
TIMEOUT_SHIM = (
    '#!/bin/bash\nsecs="$1"; shift\n'
    '[[ "$secs" == 7200 ]] && secs=1\n'
    'exec /usr/bin/timeout "$secs" "$@"\n'
)

LUMOGIS_SERVICES = (
    "orchestrator",
    "lumogis-web",
    "stack-control",
    "backup",
    "caddy",
    "lumogis-graph",
)
FP = "33ae3a55bc1e824c"
FROM_V = "0.17.0"
TARGET_V = "0.18.0"
STT_IMAGE = "ghcr.io/speaches-ai/speaches:0.8.3-cpu@sha256:" + "ab" * 32


def _sha(seed: str) -> str:
    return "sha256:" + hashlib.sha256(seed.encode()).hexdigest()


class StrictFake:
    """A real-shape default Release install behind the strict python ``docker``.

    Six Lumogis services (graph on unless ``graph=False``), postgres, qdrant, ollama,
    a running ``lumogis-stt`` whose image name is digest-pinned, and ``falkordb`` when
    the graph is on. A backup fails while FalkorDB is down; a restore is refused while
    FalkorDB runs or Core runs or restarts. ``pull`` moves the
    Lumogis names and ``ollama`` (floating tag) onto new images of ``TARGET_V``;
    postgres, qdrant and the STT name do not move.
    """

    def __init__(self, tmp_path: Path, *, graph: bool = True, registry: str = "ghcr.io/lumogis"):
        self.registry = registry
        self.tmp = tmp_path
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.dir = tmp_path / "fake"
        self.dir.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.install = tmp_path / "install folder"  # a space on purpose
        self.install.mkdir()
        self.state_dir = self.install / ".lumogis-state"
        self.state_dir.mkdir()
        self.run_id = "9f2c4e1a7b3d5f60"
        self.target = TARGET_V
        for name, body in (
            ("docker", _STRICT_DOCKER),
            ("sleep", SLEEP_SHIM),
        ):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        (self.install / "docker-compose.yml").write_text(
            f"# lumogis-release: {TARGET_V}\n# lumogis-compose: {FP}\nservices: {{}}\n"
        )
        (self.install / ".env").write_text(
            "RESTART_SECRET=s3cr3t-do-not-log\nLUMOGIS_VERSION=release\n"
        )
        self._build_world(graph)

    # -- world ---------------------------------------------------------------
    def _build_world(self, graph: bool) -> None:
        lumogis = [s for s in LUMOGIS_SERVICES if graph or s != "lumogis-graph"]
        services, images, idenv, moves, new_env = {}, {}, {}, {}, {}
        names = {
            s: f"{self.registry}/{s if s.startswith('lumogis') else 'lumogis-' + s}:release"
            for s in lumogis
        }
        others = {
            "postgres": "postgres:16.8",
            "qdrant": "qdrant/qdrant:v1.15.0",
            "ollama": "ollama/ollama:latest",
            "lumogis-stt": STT_IMAGE,
        }
        if graph:
            others["falkordb"] = "falkordb/falkordb:v4.2.2"
        for svc, img in {**names, **others}.items():
            old = _sha(img + "-old")
            images[img] = old
            env = {}
            if svc in lumogis:
                env["LUMOGIS_IMAGE_VERSION"] = FROM_V
                if svc == "orchestrator":
                    env["LUMOGIS_COMPOSE_FINGERPRINT"] = FP
            idenv[old] = env
            services[svc] = {
                "image": img,
                "running": True,
                "cid": f"cid-{svc}",
                "run_id": old,
                "restarts": 0,
            }
            if svc in lumogis or svc == "ollama":
                new = _sha(img + "-new")
                moves[img] = new
                new_env[new] = (
                    {
                        "LUMOGIS_IMAGE_VERSION": TARGET_V,
                        **({"LUMOGIS_COMPOSE_FINGERPRINT": FP} if svc == "orchestrator" else {}),
                    }
                    if svc in lumogis
                    else {}
                )
        self.world = {
            "project": "lumogis",
            "services": services,
            "images": images,
            "idenv": idenv,
            "pull_moves": moves,
            "new_env": new_env,
            "tag_fail_targets": [],
        }
        self.save_world()

    def save_world(self) -> None:
        (self.dir / "world.json").write_text(json.dumps(self.world))

    def load_world(self) -> dict:
        self.world = json.loads((self.dir / "world.json").read_text())
        return self.world

    def image_name(self, svc: str) -> str:
        return self.world["services"][svc]["image"]

    def image_id(self, name: str) -> str | None:
        return self.load_world()["images"].get(name)

    def new_id(self, svc: str) -> str:
        return self.world["pull_moves"][self.image_name(svc)]

    def set_pulled_version(
        self, svc: str, version: str | None = None, fp: str | None = None
    ) -> None:
        self.load_world()
        env = self.world["new_env"][self.new_id(svc)]
        if version is not None:
            env["LUMOGIS_IMAGE_VERSION"] = version
        if fp is not None:
            env["LUMOGIS_COMPOSE_FINGERPRINT"] = fp
        self.save_world()

    def script(self, **kinds) -> None:
        cur = {}
        f = self.dir / "script.json"
        if f.exists():
            cur = json.loads(f.read_text())
        cur.update(kinds)
        f.write_text(json.dumps(cur))

    def tag_fails_for(self, *needles: str) -> None:
        self.load_world()
        self.world["tag_fail_targets"] = list(needles)
        self.save_world()

    # -- observing -----------------------------------------------------------
    def log(self) -> list[str]:
        f = self.dir / "log"
        return f.read_text().splitlines() if f.exists() else []

    def calls(self, prefix: str) -> list[str]:
        return [ln for ln in self.log() if ln.startswith(prefix)]

    def status(self) -> dict:
        return json.loads((self.state_dir / "update-status.json").read_text())

    def updater_log(self) -> str:
        return (self.state_dir / f"update-{self.run_id}.log").read_text()

    # -- running -------------------------------------------------------------
    def env(self, **extra) -> dict[str, str]:
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "FAKE_DIR": str(self.dir),
            "HOME": str(self.tmp),
            "COMPOSE_PROJECT_NAME": "lumogis",
            "LUMOGIS_UPDATE_TARGET": self.target,
            "LUMOGIS_UPDATE_RUN_ID": self.run_id,
            "LUMOGIS_UPDATE_STATE_DIR": str(self.state_dir),
            "LUMOGIS_HEALTH_RETRIES": "3",
        }
        if "LD_LIBRARY_PATH" in os.environ:
            env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
        env.update(extra)
        return env

    def with_timeout_shim(self) -> None:
        (self.bin / "timeout").write_text(TIMEOUT_SHIM)
        (self.bin / "timeout").chmod(0o755)

    def run(self, timeout: int = 60, **env):
        return _run(
            ["bash", str(_UPDATER_SH)], env=self.env(**env), cwd=self.install, timeout=timeout
        )

    def start(self, **env) -> subprocess.Popen:
        return subprocess.Popen(
            ["bash", str(_UPDATER_SH)],
            env=self.env(**env),
            cwd=self.install,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def bash(self, script: str, *args, **env):
        """Source common.sh in the install folder (docker-mode probe, restore_image_names)."""
        return _run(
            ["bash", "-c", f'set -euo pipefail\nsource "{_COMMON_SH}"\n{script}', "_", *args],
            env=self.env(**env),
            cwd=self.install,
            timeout=60,
        )

    def capture_state(self) -> None:
        """Run the real capture so previous-images.txt and the rollback tags exist."""
        res = self.bash(
            'capture_rollback_state "$1" "$2"',
            str(self.state_dir / "previous-images.txt"),
            str(self.state_dir / "rollback-compose.override.yml"),
        )
        assert res.returncode == 0, res.stderr

    def pull(self) -> None:
        res = _run(["docker", "compose", "pull"], env=self.env())
        assert res.returncode == 0, res.stderr
