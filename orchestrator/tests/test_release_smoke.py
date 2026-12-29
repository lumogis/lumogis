# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""scripts/release/smoke/release_smoke.py against fakes (LUM-997).

The script is a client of Core's household API and of ``docker compose``. Core is a
threaded stdlib server answering the real response shapes; ``docker``, ``sudo``,
``iptables``, ``openssl``, ``dig`` and ``ip`` are one recording fake on ``PATH``.
A fake never fails the way we imagine: each failure below is the shape the real
collaborator produces (a 404 route, an empty list, a dropped connection).
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
from email.parser import BytesParser
from email.policy import HTTP
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
_SCRIPT = _ROOT / "scripts" / "release" / "smoke" / "release_smoke.py"
_FAKES = Path(__file__).with_name("_release_smoke_fakes.py")
_STANDIN = _SCRIPT.with_name("standin_ollama.py")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


smoke = _load("release_smoke", _SCRIPT)
fakes = _load("_release_smoke_fakes", _FAKES)

VERSION = "0.14.0"
DIGEST = "sha256:" + "a" * 64
SERVICES = [
    "orchestrator",
    "qdrant",
    "postgres",
    "stack-control",
    "lumogis-web",
    "caddy",
    "ollama",
    "backup",
    "lumogis-stt",
]
IMAGES = {
    "lumogis-orchestrator": "orchestrator",
    "lumogis-web": "lumogis-web",
    "lumogis-stack-control": "stack-control",
    "lumogis-backup": "backup",
    "lumogis-caddy": "caddy",
    "lumogis-graph": "lumogis-graph",
}


class FakeTime:
    def __init__(self) -> None:
        self.now = 1000.0

    def clock(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.now += s


@pytest.fixture(autouse=True)
def fake_time(monkeypatch):
    t = FakeTime()
    monkeypatch.setattr(smoke, "_clock", t.clock)
    monkeypatch.setattr(smoke, "_sleep", t.sleep)
    return t


class ProbeStub:
    """Replaces the name-service network probe (LUM-1012): no test may reach the network."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.answers: list = [(0, "accepted")]

    def __call__(self, value: str, url: str):
        self.calls.append((value, url))
        ans = self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]
        if isinstance(ans, Exception):
            raise ans
        return ans


@pytest.fixture(autouse=True)
def probe(monkeypatch):
    stub = ProbeStub()
    monkeypatch.setattr(smoke, "_probe_name_service", stub)
    # The smoke reads the runner's LUMOGIS_HOME_DNS_URL before the install's .env (Compose's
    # order). Inside the orchestrator container that variable is set (docker-compose.yml), so a
    # test that puts the URL only in .env would reach the real name service. Tests that need it
    # set it themselves.
    monkeypatch.delenv("LUMOGIS_HOME_DNS_URL", raising=False)
    return stub


class World:
    """One install: files on disk, a fake Core, and the fake tools' scenario."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch,
        *,
        auth_on: bool = True,
        version: str = VERSION,
        example_version: str = "release",
        profiles: str = "stt",
    ):
        self.tmp = tmp_path
        self.monkeypatch = monkeypatch
        self.version = version
        self.files = tmp_path / "files"
        self.files.mkdir()
        self.work = tmp_path / "work"
        self.out = tmp_path / "out" / "install-amd64.json"
        self.core = fakes.FakeCore()
        self.claimed = False
        self.auth_on = auth_on
        self.password = ""
        self.entities = 3
        self.search_empty = False
        self.voice_text = "The quick brown fox jumps over the lazy dog."
        self.speak_text = "the freezer list has peas and bread"
        self.tts_backend = "speaches"
        self.tts_state = "ready"
        self.speak_status = 200
        self.jobs = ["queued", "embedding", "done"]
        self.job_stage_failed = False
        self.chat_model = "gemma-standard"
        # A runner has no card: what setup says before the first account.
        self.no_local_model = "no_card"
        self.expired: set[str] = set()
        self.scenario: dict = {
            "services": list(SERVICES),
            "image_version": version,
            "volumes": [],
            "recreate_on_up": {"2": ["orchestrator", "stack-control", "backup"]},
            "env_append_on_up": {
                "1": "AUTH_SECRET=generatedsecret123\nLUMOGIS_CREDENTIAL_KEY=credentialkey456"
            },
            "repo_digests": {},
            "rules": [
                {
                    "cmd": "docker",
                    "has": ["exec", "stack-control", "{{.Client.APIVersion}}"],
                    "stdout": "1.45\n",
                },
                {
                    "cmd": "docker",
                    "has": ["exec", "stack-control", "{{.Server.Version}}"],
                    "stdout": "27.0\n",
                },
                {
                    "cmd": "docker",
                    "has": ["exec", "stack-control", "compose", "--short"],
                    "stdout": "2.29.0\n",
                },
                {
                    "cmd": "docker",
                    "has": ["exec", "orchestrator", "python"],
                    "rc": 1,
                    "stderr": "blocked",
                },
                {
                    "cmd": "docker",
                    "has": ["run", "backup", "/scripts/backup/backup.sh"],
                    # One new snapshot per backup: the pre-update one, then the fresh
                    # backup Going back takes first (LUM-1021).
                    "touch_seq": [
                        ["ai-workspace/backups/snapshots/20261120-100000/falkordb/dump.rdb"],
                        ["ai-workspace/backups/snapshots/20261120-110000/falkordb/dump.rdb"],
                    ],
                },
            ],
        }
        digest_lines = []
        for image, svc in IMAGES.items():
            repo = f"ghcr.io/lumogis/{image}"
            digest_lines.append(f"{repo} {version} {DIGEST}")
            self.scenario["repo_digests"][svc] = [f"{repo}@{DIGEST}"]
        (self.files / "docker-compose.yml").write_text("services: {}\n")
        env = [
            f"LUMOGIS_VERSION={example_version}",
            "COMPOSE_PROJECT_NAME=lumogis",
            f"AUTH_ENABLED={'true' if auth_on else 'false'}",
            f"COMPOSE_PROFILES={profiles}",
        ]
        (self.files / "example.env").write_text("\n".join(env) + "\n")
        (self.files / "image-digests.txt").write_text("\n".join(digest_lines) + "\n")
        (self.files / "docker-compose.gpu.yml").write_text("services: {}\n")
        self.write_sums()
        self.bin = tmp_path / "bin"
        fakes.install_fake_tools(self.bin)
        self.log = tmp_path / "calls.jsonl"
        self.flag = tmp_path / "restart.flag"
        monkeypatch.setenv("PATH", f"{self.bin}:{__import__('os').environ['PATH']}")
        monkeypatch.setenv("FAKE_LOG", str(self.log))
        monkeypatch.setenv("FAKE_STATE", str(tmp_path / "state.json"))
        monkeypatch.setenv("FAKE_RESTART_FLAG", str(self.flag))
        monkeypatch.setenv("LUMOGIS_SMOKE_CORE_URL", self.core.url)
        monkeypatch.setenv("LUMOGIS_SMOKE_WEB_URL", self.core.url)
        monkeypatch.setenv("LUMOGIS_SMOKE_PORTS", "1")
        self.monkeypatch = monkeypatch
        self.write_scenario()
        self.install_routes()

    def write_sums(self) -> None:
        lines = []
        for name in (
            "docker-compose.yml",
            "example.env",
            "docker-compose.gpu.yml",
            "image-digests.txt",
        ):
            if not (self.files / name).exists():
                continue
            lines.append(f"{hashlib.sha256((self.files / name).read_bytes()).hexdigest()}  {name}")
        (self.files / "SHA256SUMS").write_text("\n".join(lines) + "\n")

    def write_scenario(self) -> None:
        path = self.tmp / "scenario.json"
        path.write_text(json.dumps(self.scenario))
        self.monkeypatch.setenv("FAKE_SCENARIO", str(path))

    def calls(self) -> list[dict]:
        return fakes.read_log(self.log)

    def argvs(self, cmd: str = "docker") -> list[list[str]]:
        return [c["argv"] for c in self.calls() if c["cmd"] == cmd]

    def stood_in(self) -> bool:
        return (self.work / "docker-compose.override.yml").exists()

    def auth_ok(self, req) -> bool:
        tok = req["auth"].replace("Bearer ", "")
        return tok not in self.expired

    def install_routes(self) -> None:
        r = self.core.routes

        def authed(fn):
            def wrapped(req):
                if not self.auth_ok(req):
                    return 401, {"detail": "expired"}
                return fn(req)

            return wrapped

        r[("GET", "/api/v1/setup/status")] = lambda q: (
            200,
            {
                "needs_setup": not self.claimed,
                "no_local_model": None if self.claimed else self.no_local_model,
            },
        )

        def claim(q):
            body = json.loads(q["body"])
            self.password = body["password"]
            self.claimed = True
            return 200, {
                "access_token": "tok1",
                "token_type": "bearer",
                "expires_in": 900,
                "user": {},
            }

        r[("POST", "/api/v1/setup/claim")] = claim

        def login(q):
            return 200, {"access_token": "tok2", "token_type": "bearer", "expires_in": 900}

        r[("POST", "/api/v1/auth/login")] = login

        def health(q):
            # Like Core: /health needs a token when sign-in is on; /healthz never does.
            if (self.auth_on or self.claimed) and not q["auth"]:
                return 401, {"detail": "not authenticated"}
            return 200, {
                "status": "ok",
                "qdrant_doc_count": 1,
                "total_chunks_indexed": 3,
                "entity_count": self.entities,
            }

        r[("GET", "/health")] = authed(health)
        r[("GET", "/healthz")] = lambda q: (200, {"status": "ok"})
        r[("GET", "/")] = lambda q: (200, "<html><body>Lumogis</body></html>")
        r[("POST", "/api/v1/ingest/upload")] = authed(
            lambda q: (202, {"status": "queued", "file_id": "f", "job_id": 7})
        )

        def job(q):
            stage = self.jobs.pop(0) if len(self.jobs) > 1 else self.jobs[0]
            return 200, {
                "job_id": 7,
                "status": "failed" if stage == "failed" else "running",
                "stage": stage,
                "error": "boom" if stage == "failed" else None,
            }

        r[("GET", "/api/v1/ingest/jobs/7")] = authed(job)
        r[("GET", "/search")] = authed(
            lambda q: (
                200,
                []
                if self.search_empty
                else [
                    {
                        # Core's real stored name: <file_id>_<basename> (LUM-997 rehearsal).
                        "file_path": "/workspace/uploads/default/45ef52b4_smoke-document.txt",
                        "score": 0.9,
                        "chunk_text": "x",
                        "metadata": {},
                    }
                ],
            )
        )
        r[("GET", "/api/v1/admin/diagnostics")] = authed(
            lambda q: (
                200,
                {
                    "status": "ok",
                    "speech_to_text": {"model_state": "ready", "backend": "whisper_sidecar"},
                    "text_to_speech": {"model_state": self.tts_state, "backend": self.tts_backend},
                },
            )
        )
        r[("GET", "/api/v1/admin/diagnostics/stack-status")] = authed(lambda q: (200, {}))
        r[("GET", "/api/v1/admin/diagnostics/backup-status")] = authed(lambda q: (200, {}))
        r[("GET", "/api/v1/admin/diagnostics/update-status")] = authed(
            lambda q: (200, {"current_version": smoke.version_base(self.version)})
        )
        r[("GET", "/api/v1/me/privacy-mode")] = authed(
            lambda q: (200, {"privacy_effective": "local_only"})
        )

        def models(q):
            gemma = {
                "id": "gemma-standard",
                "is_local": True,
                "enabled": True,
                "provider": "ollama",
            }
            auto = {"id": "auto", "is_local": False, "enabled": False, "provider": "lumogis"}
            if self.stood_in():
                return 200, {"models": [gemma], "model_notice": None}
            return 200, {"models": [auto], "model_notice": "none"}

        r[("GET", "/api/v1/models")] = authed(models)

        def chat(q):
            # Core's Auto with no local model and no online one (routes/api_v1/chat.py).
            if json.loads(q["body"])["model"] == "auto" and not self.stood_in():
                return 503, {"detail": {"error": "no_local_model"}}
            answer = {"role": "assistant", "content": "ready"}
            return 200, {"id": "c", "model": self.chat_model, "message": answer}

        r[("POST", "/api/v1/chat/completions")] = authed(chat)

        def transcribe(q):
            body = q["body"]
            body = body.decode("latin-1") if isinstance(body, bytes) else body
            text = self.speak_text if "lumogis-speak" in body else self.voice_text
            return 200, {"text": text, "provider": "speaches", "model": "base.en"}

        r[("POST", "/api/v1/voice/transcribe")] = authed(transcribe)

        def speak(q):
            if self.speak_status != 200:
                return self.speak_status, {"detail": {"code": "tts_processing_error"}}
            return 200, b"ID3" + b"\x00" * 4096

        r[("POST", "/api/v1/voice/speak")] = authed(speak)
        r[("GET", "/api/v1/auth/me")] = authed(lambda q: (200, {"email": "smoke@example.com"}))

        def restart(q):
            self.flag.write_text("1")
            return "drop"

        r[("POST", "/settings/restart")] = authed(restart)

    def ctx(
        self,
        suite: str = "install",
        expect: str = "stt,signin,graph-switch,gpu-file,no-small-model",
        **kw,
    ):
        return smoke.Ctx(
            suite=suite,
            arch="amd64",
            version=self.version,
            out=self.out,
            files_dir=self.files,
            work=self.work,
            expect={e for e in expect.split(",") if e},
            **kw,
        )

    def close(self) -> None:
        self.core.close()


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    yield w
    w.close()


def results(w: World) -> dict[str, dict]:
    doc = json.loads(w.out.read_text())
    return {c["id"]: c for c in doc["checks"]}


# ---------------------------------------------------------------- scaffolding


def test_encode_multipart_round_trips():
    body, ctype = smoke.encode_multipart({"k": "v"}, {"file": ("a.txt", "text/plain", b"hello\n")})
    msg = BytesParser(policy=HTTP).parsebytes(
        b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body
    )
    parts = {p.get_param("name", header="content-disposition"): p for p in msg.iter_parts()}
    assert parts["k"].get_content().strip() == "v"
    f = parts["file"]
    assert f.get_filename() == "a.txt" and f.get_content_type() == "text/plain"
    assert f.get_payload(decode=True) == b"hello\r\n".replace(b"\r\n", b"\n") or f.get_payload(
        decode=True
    ).startswith(b"hello")


def test_files_check_passes_on_matching_sums(world):
    assert "4 files" in smoke.verify_files(world.files)


def test_files_check_fails_on_checksum_mismatch(world):
    p = world.files / "example.env"
    p.write_bytes(p.read_bytes() + b"x")
    with pytest.raises(smoke.CheckFailed, match="example.env"):
        smoke.verify_files(world.files)


def test_files_check_requires_the_card_file_when_expected(world):
    (world.files / "docker-compose.gpu.yml").unlink()
    world.write_sums()
    with pytest.raises(smoke.CheckFailed, match="docker-compose.gpu.yml not listed"):
        smoke.verify_files(world.files, {"gpu-file"})
    # A release from before the card file is smoked without that feature.
    assert "3 files" in smoke.verify_files(world.files, {"stt"})


def test_files_check_covers_the_card_file(world):
    assert "4 files" in smoke.verify_files(world.files, {"gpu-file"})
    (world.files / "docker-compose.gpu.yml").write_text("services: {ollama: {}}\n")
    with pytest.raises(smoke.CheckFailed, match="docker-compose.gpu.yml differs"):
        smoke.verify_files(world.files, {"gpu-file"})


def test_the_suite_passes_its_expected_features_to_the_files_check(world):
    (world.files / "docker-compose.gpu.yml").unlink()
    world.write_sums()
    ctx = world.ctx()
    smoke.suite_install(ctx)
    res = json.loads(ctx.out.read_text())
    files = next(c for c in res["checks"] if c["id"] == "FILES-001")
    assert files["result"] == "fail" and "docker-compose.gpu.yml" in files["detail"]


def test_script_is_stdlib_only():
    tree = ast.parse(_SCRIPT.read_text())
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            roots.add((node.module or "").split(".")[0])
    assert roots <= set(sys.stdlib_module_names), roots - set(sys.stdlib_module_names)


def test_redact_removes_secret_values_from_detail():
    assert (
        smoke._redact("token abcdefgh and zzzzzzzz", {"abcdefgh", "zzzzzzzz", ""})
        == "token *** and ***"
    )


def test_compose_sets_pwd_to_work_dir(world, monkeypatch):
    monkeypatch.setenv("PWD", "/somewhere/else")
    world.work.mkdir()
    smoke.Compose(world.work).ps_json()
    smoke.Compose(world.work).up()
    pwds = {c["pwd"] for c in world.calls()}
    assert pwds == {str(world.work)}


def test_ps_json_reads_both_shapes(world):
    world.work.mkdir()
    a = smoke.Compose(world.work).ps_json()
    world.scenario["ps_array"] = False
    world.write_scenario()
    b = smoke.Compose(world.work).ps_json()
    assert len(a) == len(b) == len(SERVICES)


def test_stable_example_env_is_pinned_before_first_up(world):
    ctx = world.ctx()
    smoke.prepare_install(ctx, world.files, VERSION)
    assert smoke.read_env(world.work / ".env")["LUMOGIS_VERSION"] == VERSION
    # An rc example.env already says the version and is left as it is.
    (world.files / "example.env").write_text("LUMOGIS_VERSION=0.14.0-rc.1\n")
    smoke.prepare_install(world.ctx(), world.files, "0.14.0-rc.1")
    assert smoke.read_env(world.work / ".env")["LUMOGIS_VERSION"] == "0.14.0-rc.1"


def test_loopback_sets_caddy_host_ports(world):
    smoke.prepare_install(world.ctx(loopback=True), world.files, VERSION)
    env = smoke.read_env(world.work / ".env")
    assert env["CADDY_HTTP_HOST_PORT"] == "127.0.0.1:80"
    assert env["CADDY_HTTPS_HOST_PORT"] == "127.0.0.1:443"


def test_busy_port_fails_before_up(world, monkeypatch):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    monkeypatch.setenv("LUMOGIS_SMOKE_PORTS", str(s.getsockname()[1]))
    ctx = world.ctx()
    smoke.prepare_install(ctx, world.files, VERSION)
    ctx.start()
    ctx.run("MS-001", lambda: smoke.fresh_install(ctx))
    s.close()
    assert (
        results(world)["MS-001"]["result"] == "fail"
        and "busy" in results(world)["MS-001"]["detail"]
    )
    assert not any(a[:2] == ["compose", "up"] for a in world.argvs())


# ---------------------------------------------------------------- the install suite end to end


def run_install(world: World) -> dict[str, dict]:
    smoke.suite_install(world.ctx())
    return results(world)


def test_install_suite_passes_every_check_against_fakes(world):
    res = run_install(world)
    bad = {k: v["detail"] for k, v in res.items() if v["result"] != "pass"}
    assert not bad, bad
    assert res["MS-001"]["detail"].count("pinned") == 1


def test_claim_flow_against_fake_core(world):
    res = run_install(world)
    assert res["SETUP-CLAIM"]["result"] == "pass"
    claim = next(r for r in world.core.requests if r["path"] == "/api/v1/setup/claim")
    body = json.loads(claim["body"])
    assert body["email"] == "smoke@example.com" and len(body["password"]) >= 12
    assert claim["auth"] == ""
    later = [r for r in world.core.requests if r["path"] == "/search"]
    assert later and all(r["auth"] == "Bearer tok1" for r in later)
    assert body["password"] not in world.out.read_text()


def test_claim_is_first_api_call_after_healthy(world):
    run_install(world)
    api_paths = [p for p in world.core.paths() if p.startswith("/api/")]
    assert api_paths[:2] == ["/api/v1/setup/status", "/api/v1/setup/claim"]


def test_dependent_check_marked_failed_not_passed(world):
    world.claimed = True  # setup is not open: the claim cannot work
    res = run_install(world)
    assert res["SETUP-CLAIM"]["result"] == "fail"
    for cid in ("MS-004", "MS-005", "MS-011", "MS-010"):
        assert res[cid]["result"] == "fail" and "skipped because" in res[cid]["detail"], cid


def test_results_written_after_each_check(world):
    ctx = world.ctx()
    ctx.start()
    on_disk = json.loads(world.out.read_text())["checks"]
    assert all(c["result"] == "fail" and c["detail"] == "not run" for c in on_disk)
    ctx.run("FILES-001", lambda: "ok")
    mid = {c["id"]: c for c in json.loads(world.out.read_text())["checks"]}
    assert mid["FILES-001"]["result"] == "pass" and mid["MS-001"]["detail"] == "not run"
    ctx.run("MS-001", lambda: "ok")
    assert not list(world.out.parent.glob("*.tmp"))


def test_suite_deadline_marks_unrun_checks(world, fake_time):
    ctx = world.ctx(deadline_min=1)
    ctx.start()
    ctx.run("FILES-001", lambda: fake_time.sleep(120))
    ctx.run("MS-001", lambda: "never")
    ctx.finish_unrun()
    res = results(world)
    assert res["MS-001"]["result"] == "fail" and "deadline" in res["MS-001"]["detail"]
    assert "deadline" in res["MS-003"]["detail"]


def test_second_up_may_recreate_only_the_three_env_readers(world):
    ok = run_install(world)
    assert ok["MS-001"]["result"] == "pass"
    world.scenario["recreate_on_up"] = {"2": ["qdrant"]}
    world.write_scenario()
    world.work.rename(world.tmp / "w1")
    (world.tmp / "state.json").unlink()
    ctx = world.ctx()
    ctx.start()
    smoke.prepare_install(ctx, world.files, VERSION)
    ctx.run("MS-001", lambda: smoke.fresh_install(ctx))
    assert results(world)["MS-001"]["result"] == "fail"
    assert "qdrant" in results(world)["MS-001"]["detail"]


def test_building_in_up_output_fails_ms001(world):
    world.scenario["up_stdout"] = " Container x  Building\n"
    world.write_scenario()
    res = run_install(world)
    assert res["MS-001"]["result"] == "fail" and "built an image" in res["MS-001"]["detail"]


def test_buildx_warning_is_not_a_build(world):
    world.scenario["up_stderr"] = "WARN buildx is not installed, build is skipped\n"
    world.write_scenario()
    assert run_install(world)["MS-001"]["result"] == "pass"


def test_steady_state_detects_recreated_container(world):
    world.scenario["recreate_on_up"] = {"2": list(smoke.ENV_READERS), "3": ["caddy"]}
    world.write_scenario()
    res = run_install(world)
    assert res["MS-001-STEADY"]["result"] == "fail" and "caddy" in res["MS-001-STEADY"]["detail"]


def test_digest_check_matches_repo_digests(world):
    world.scenario["repo_digests"]["caddy"] = ["ghcr.io/lumogis/lumogis-caddy@sha256:" + "b" * 64]
    world.write_scenario()
    res = run_install(world)
    assert (
        res["MS-001-DIGESTS"]["result"] == "fail"
        and "lumogis-caddy" in res["MS-001-DIGESTS"]["detail"]
    )


def test_digest_check_skips_profile_services_not_running(world):
    # image-digests.txt lists lumogis-graph, but no graph container runs in `install`.
    res = run_install(world)
    assert res["MS-001-DIGESTS"]["result"] == "pass"
    assert "lumogis-graph" not in res["MS-001-DIGESTS"]["detail"]


def test_search_without_fixture_hit_fails(world):
    world.search_empty = True
    assert run_install(world)["MS-004"]["result"] == "fail"


def test_ingest_failed_stage_fails_with_error(world):
    world.jobs = ["queued", "failed"]
    res = run_install(world)
    assert res["MS-004"]["result"] == "fail" and "boom" in res["MS-004"]["detail"]


def test_ingest_polls_until_done_then_searches(world):
    res = run_install(world)
    assert res["MS-004"]["result"] == "pass"
    paths = world.core.paths()
    assert (
        paths.index("/api/v1/ingest/upload")
        < paths.index("/api/v1/ingest/jobs/7")
        < paths.index("/search")
    )


def test_voice_waits_for_model_ready_and_checks_words(world):
    world.voice_text = "the quick brown fox jumps over a lazy dog"
    assert run_install(world)["VOICE"]["result"] == "pass"


def test_voice_speak_round_trips_lumogis_own_voice(world):
    res = run_install(world)
    assert res["VOICE-SPEAK"]["result"] == "pass"
    assert "freezer" in res["VOICE-SPEAK"]["detail"]


def test_voice_speak_not_applicable_when_off_in_example_env(world):
    world.tts_backend = "none"
    res = run_install(world)
    assert res["VOICE-SPEAK"]["result"] == "na"
    assert "off in example.env" in res["VOICE-SPEAK"]["detail"]


def test_voice_speak_fails_when_the_round_trip_loses_the_words(world):
    world.speak_text = "something else entirely"
    res = run_install(world)
    assert res["VOICE-SPEAK"]["result"] == "fail"
    assert "round trip did not contain 'freezer'" in res["VOICE-SPEAK"]["detail"]


def test_voice_speak_names_the_status_and_code_of_a_failed_synthesis(world):
    world.speak_status = 503
    res = run_install(world)
    assert res["VOICE-SPEAK"]["result"] == "fail"
    assert "speech synthesis failed: HTTP 503 tts_processing_error" in res["VOICE-SPEAK"]["detail"]


def test_voice_speak_waiting_names_the_voice_download(world, monkeypatch):
    world.tts_state = "installing"
    ctx = world.ctx()
    monkeypatch.setattr(ctx, "wait", lambda *a, **k: (_ for _ in ()).throw(smoke.WaitTimeout("x")))
    ctx.status["VOICE-PROFILE"] = "pass"
    with pytest.raises(smoke.CheckFailed) as ei:
        smoke.voice_speak(ctx)
    assert "voice model download did not finish" in str(ei.value)


def test_voice_wrong_text_fails_with_text_in_detail(world):
    world.voice_text = "hello world"
    res = run_install(world)
    assert res["VOICE"]["result"] == "fail" and "hello world" in res["VOICE"]["detail"]


def test_voice_na_without_stt_when_not_expected(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, profiles="")
    try:
        smoke.suite_install(w.ctx(expect="signin"))
        res = results(w)
        assert res["VOICE-PROFILE"]["result"] == "na" and res["VOICE"]["result"] == "na"
        assert res["VOICE-SPEAK"]["result"] == "na"
    finally:
        w.close()


def test_voice_profile_fails_when_expected_but_missing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, profiles="")
    try:
        smoke.suite_install(w.ctx(expect="stt,signin"))
        assert results(w)["VOICE-PROFILE"]["result"] == "fail"
    finally:
        w.close()


def test_restart_tolerates_dropped_response(world):
    res = run_install(world)
    assert res["MS-011"]["result"] == "pass"
    assert ["exec", "-T", "stack-control", "docker", "compose", "version", "--short"] in [
        a[1:] for a in world.argvs()
    ]


def test_auth_off_install_runs_without_token(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, auth_on=False)
    try:
        smoke.suite_install(w.ctx(expect=""))
        res = results(w)
        assert res["SETUP-CLAIM"]["result"] == "na"
        assert res["MS-004"]["result"] == "pass"
        assert all(r["auth"] == "" for r in w.core.requests)
    finally:
        w.close()


def test_auth_off_install_fails_when_signin_expected(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, auth_on=False)
    try:
        smoke.suite_install(w.ctx(expect="signin"))
        assert results(w)["SETUP-CLAIM"]["result"] == "fail"
    finally:
        w.close()


# ---------------------------------------------------------------- egress (MS-005)


def test_egress_check_requires_negative_control(world):
    world.scenario["egress_counts"] = [[0], [0]]
    world.write_scenario()
    res = run_install(world)
    assert res["MS-005"]["result"] == "fail" and "proves nothing" in res["MS-005"]["detail"]


def test_egress_control_that_connects_proves_nothing(world):
    world.scenario["rules"] = [
        r for r in world.scenario["rules"] if "python" not in r.get("has", [])
    ]
    world.write_scenario()
    assert "proves nothing" in run_install(world)["MS-005"]["detail"]


def test_egress_check_fails_on_counted_connection_during_chat(world):
    world.scenario["egress_counts"] = [[2], [1]]
    world.write_scenario()
    res = run_install(world)
    assert res["MS-005"]["result"] == "fail" and "outbound" in res["MS-005"]["detail"]


def test_egress_check_passes_without_a_model_and_zero_counter(world):
    res = run_install(world)
    assert res["MS-005"]["result"] == "pass"
    paths = world.core.paths()
    i = paths.index("/api/v1/chat/completions")
    # The window holds the chat call and nothing else (no update-check trigger).
    iptables_calls = [c for c in world.calls() if c["cmd"] == "iptables"]
    assert iptables_calls
    assert paths[i - 1] != "/api/v1/admin/diagnostics/update-status"


def test_egress_counter_sums_reject_rules_over_networks(world):
    world.scenario["egress_counts"] = [[0, 2]]
    world.write_scenario()
    assert smoke.egress_rules_count() == 2


def test_egress_rule_list_returns_private_before_reject():
    rules = smoke.egress_rules(["172.20.0.5", "172.21.0.5"])
    per_ip = len(rules) // 2
    assert per_ip == 6
    first = rules[:per_ip]
    assert [r[r.index("-j") + 1] for r in first] == ["RETURN"] * 4 + ["LOG", "REJECT"]
    assert [r[3] for r in first[:4]] == list(smoke.PRIVATE_RANGES)


def test_egress_rules_removed_even_when_chat_raises(world):
    world.core.routes[("POST", "/api/v1/chat/completions")] = lambda q: "drop"
    res = run_install(world)
    assert res["MS-005"]["result"] == "fail"
    ipt = [c["argv"] for c in world.calls() if c["cmd"] == "iptables"]
    assert (
        ipt[-3:]
        == [
            ["-D", "DOCKER-USER", "-j", "LUMOGIS_SMOKE_EGRESS"],
            ["-F", "LUMOGIS_SMOKE_EGRESS"],
            ["-X", "LUMOGIS_SMOKE_EGRESS"],
        ]
        or ["-X", "LUMOGIS_SMOKE_EGRESS"] in ipt[-2:]
    )


def test_egress_chat_timeout_fails_with_elapsed(world):
    world.core.routes[("POST", "/api/v1/chat/completions")] = lambda q: "drop"
    detail = run_install(world)["MS-005"]["detail"]
    assert "did not answer" in detail and "elapsed" in detail


def test_missing_docker_user_chain_is_fail_not_na(world):
    world.scenario["docker_user_rc"] = 1
    world.write_scenario()
    res = run_install(world)
    assert res["MS-005"]["result"] == "fail" and "DOCKER-USER" in res["MS-005"]["detail"]


def test_stale_egress_chain_removed_at_start(world):
    run_install(world)
    argv = [(c["cmd"], c["argv"]) for c in world.calls()]
    first_up = next(
        i for i, (c, a) in enumerate(argv) if c == "docker" and a[:2] == ["compose", "up"]
    )
    sweep = [a for c, a in argv[:first_up] if c == "iptables"]
    assert ["-D", "DOCKER-USER", "-j", "LUMOGIS_SMOKE_EGRESS"] in sweep
    assert ["-F", "LUMOGIS_SMOKE_EGRESS"] in sweep and ["-X", "LUMOGIS_SMOKE_EGRESS"] in sweep


def test_egress_window_relogs_before_not_during(world, fake_time):
    ctx = world.ctx()
    smoke.prepare_install(ctx, world.files, VERSION)
    ctx.start()
    ctx.run("MS-001", lambda: smoke.fresh_install(ctx))
    ctx.run("SETUP-CLAIM", lambda: smoke.claim_admin(ctx))
    fake_time.sleep(660)  # the token is now older than 10 minutes
    ctx.run("MS-005", lambda: smoke.no_model_chat(ctx))
    assert results(world)["MS-005"]["result"] == "pass"
    paths = world.core.paths()
    assert paths.index("/api/v1/auth/login") < paths.index("/api/v1/chat/completions")
    assert paths.count("/api/v1/auth/login") == 1
    # Nothing else is called between the sign-in and the chat: the window holds the chat only.
    assert paths[paths.index("/api/v1/chat/completions") - 1] == "/api/v1/auth/login"


def test_api_relogs_once_on_401(world):
    api = smoke.Api(world.core.url, "token")
    api.set_session("smoke@example.com", "pw-pw-pw-pw-pw", "old")
    world.expired.add("old")
    status, _ = api.get("/search?q=x")
    assert status == 200 and api.token == "tok2"
    assert world.core.paths().count("/api/v1/auth/login") == 1
    # A second 401 is returned to the check, and login is not called a third time.
    world.expired.add("tok2")
    status, _ = api.get("/search?q=x")
    assert status == 401
    assert world.core.paths().count("/api/v1/auth/login") == 2


# ---------------------------------------------------------------- redaction


def test_redaction_covers_generated_env_secrets(world):
    world.scenario["rules"].append(
        {
            "cmd": "docker",
            "has": ["logs"],
            "stdout": "boot AUTH_SECRET=generatedsecret123 key credentialkey456\n",
        }
    )
    world.write_scenario()
    smoke.suite_install(world.ctx())
    text = world.out.read_text() + (world.out.parent / "logs" / "install-amd64.log").read_text()
    assert "generatedsecret123" not in text and "credentialkey456" not in text
    assert "***" in (world.out.parent / "logs" / "install-amd64.log").read_text()


def test_written_compose_logs_are_redacted(world, monkeypatch):
    monkeypatch.setenv("SMOKE_HOME_DNS_CI_VALUE", "ci-value-ci-value")
    world.scenario["rules"].append(
        {"cmd": "docker", "has": ["logs"], "stdout": "got ci-value-ci-value\n"}
    )
    world.write_scenario()
    ctx = world.ctx()
    ctx.secret_values.add("ci-value-ci-value")
    world.work.mkdir()
    smoke.Compose(world.work, ctx.redact).write_logs(world.tmp / "l.log")
    assert (world.tmp / "l.log").read_text().strip().endswith("got ***")


def test_ms011_checks_compose_inside_stack_control(world):
    run_install(world)
    assert any(
        a[1:] == ["exec", "-T", "stack-control", "docker", "compose", "version", "--short"]
        for a in world.argvs()
    )


# ---------------------------------------------------------------- expect (version skew)


def test_expect_missing_feature_is_fail_and_unexpected_is_na(tmp_path, monkeypatch):
    # stt: not in COMPOSE_PROFILES
    w = World(tmp_path, monkeypatch, profiles="")
    try:
        ctx = w.ctx(expect="stt")
        smoke.prepare_install(ctx, w.files, VERSION)
        with pytest.raises(smoke.CheckFailed):
            smoke.voice_profile(ctx)
        ctx.expect = set()
        with pytest.raises(smoke.NotApplicable):
            smoke.voice_profile(ctx)
        # signin: sign-in off in .env
        (w.work / ".env").write_text("AUTH_ENABLED=false\n")
        ctx.expect = {"signin"}
        with pytest.raises(smoke.CheckFailed):
            smoke.claim_admin(ctx)
        ctx.expect = set()
        with pytest.raises(smoke.NotApplicable):
            smoke.claim_admin(ctx)
    finally:
        w.close()


# ---------------------------------------------------------------- summary / previous


def _result_file(d: Path, suite: str, arch: str, checks: list[dict], schema: int = 1) -> None:
    rows = [
        {
            "id": c[0],
            "suite": suite,
            "arch": arch,
            "result": c[1],
            "required": c[2] if len(c) > 2 else True,
            "seconds": 1.0,
            "detail": c[3] if len(c) > 3 else "",
        }
        for c in checks
    ]
    (d / f"{suite}-{arch}.json").write_text(
        json.dumps(
            {
                "schema": schema,
                "version": "1",
                "arch": arch,
                "suite": suite,
                "started": "x",
                "checks": rows,
            }
        )
    )


def _summary(
    tmp_path, suites=("install",), arches=("amd64", "arm64"), reason=""
) -> tuple[int, str, str]:
    md = tmp_path / "s.md"
    out = tmp_path / "gh_out"
    rc = smoke.summary(tmp_path / "res", md, list(suites), list(arches), reason, out)
    return rc, md.read_text(), out.read_text() if out.exists() else ""


def test_summary_fails_on_required_failure_only(tmp_path):
    d = tmp_path / "res"
    d.mkdir()
    for arch in ("amd64", "arm64"):
        _result_file(
            d, "install", arch, [("MS-001", "pass"), ("MS-006", "fail", False), ("VOICE", "na")]
        )
    rc, md, out = _summary(tmp_path)
    assert rc == 0 and "verdict=passed" in out
    _result_file(d, "install", "arm64", [("MS-001", "fail")])
    rc, md, out = _summary(tmp_path)
    assert rc == 1 and "verdict=failed" in out


def test_summary_reports_missing_suite(tmp_path):
    d = tmp_path / "res"
    d.mkdir()
    _result_file(d, "install", "amd64", [("MS-001", "pass")])
    rc, md, _ = _summary(tmp_path)
    assert rc == 1 and "SUITE-MISSING" in md


def test_summary_rejects_unknown_schema_or_result(tmp_path):
    d = tmp_path / "res"
    d.mkdir()
    _result_file(d, "install", "amd64", [("MS-001", "pass")], schema=2)
    _result_file(d, "install", "arm64", [("MS-001", "maybe")])
    rc, md, _ = _summary(tmp_path)
    assert rc == 1 and md.count("RESULTS-INVALID") >= 1


def test_summary_markdown_has_one_row_per_check_with_both_arches(tmp_path):
    d = tmp_path / "res"
    d.mkdir()
    for arch in ("amd64", "arm64"):
        _result_file(d, "install", arch, [("MS-001", "pass"), ("MS-003", "pass")])
    _, md, _ = _summary(tmp_path)
    row = next(line for line in md.splitlines() if line.startswith("| MS-001"))
    assert row.count("pass") == 2
    assert sum(1 for line in md.splitlines() if line.startswith("| MS-00")) == 2


def test_summary_table_keeps_a_row_per_suite_for_a_shared_check_id(tmp_path):
    # MS-001 runs in several suites; a failure in graph must not be hidden by install's pass.
    d = tmp_path / "res"
    d.mkdir()
    _result_file(d, "graph", "amd64", [("MS-001", "fail", True, "port busy")])
    _result_file(d, "install", "amd64", [("MS-001", "pass")])
    rc, md, _ = _summary(tmp_path, suites=("graph", "install"), arches=("amd64",))
    rows = [line for line in md.splitlines() if line.startswith("| MS-001")]
    assert rc == 1 and len(rows) == 2
    assert any("graph" in r and "fail" in r for r in rows)
    assert any("install" in r and "pass" in r and "fail" not in r for r in rows)


def test_summary_with_no_expected_suites_is_a_failure(tmp_path):
    (tmp_path / "res").mkdir()
    rc, md, out = _summary(tmp_path, suites=())
    assert rc == 1 and "SUITE-MISSING" in md and "verdict=failed" in out


def test_files_check_fails_when_sums_omit_an_install_file(tmp_path):
    for n in ("docker-compose.yml", "example.env", "image-digests.txt"):
        (tmp_path / n).write_text(n)
    import hashlib

    (tmp_path / "SHA256SUMS").write_text(
        hashlib.sha256(b"example.env").hexdigest() + "  example.env\n"
    )
    with pytest.raises(smoke.CheckFailed, match="docker-compose.yml not listed"):
        smoke.verify_files(tmp_path)
    (tmp_path / "SHA256SUMS").write_text("")
    with pytest.raises(smoke.CheckFailed, match="not listed"):
        smoke.verify_files(tmp_path)


def test_summary_duplicate_results_fail(tmp_path):
    d = tmp_path / "res"
    d.mkdir()
    _result_file(d, "install", "amd64", [("MS-001", "pass")])
    (d / "again.json").write_text((d / "install-amd64.json").read_text())
    rc, md, _ = _summary(tmp_path, arches=("amd64",))
    assert rc == 1 and "RESULTS-DUPLICATE" in md


def test_summary_footprint_is_evidence_not_check(tmp_path):
    d = tmp_path / "res"
    d.mkdir()
    for arch in ("amd64", "arm64"):
        _result_file(
            d, "install", arch, [("MS-001", "pass"), ("RUNNER-FOOTPRINT", "fail", False, "9 GiB")]
        )
    rc, md, _ = _summary(tmp_path)
    assert rc == 0 and "### Evidence" in md and "9 GiB" in md
    assert not any(line.startswith("| RUNNER-FOOTPRINT") for line in md.splitlines())


def test_summary_skipped_reason_writes_verdict_skipped_and_exits_0(tmp_path):
    (tmp_path / "res").mkdir()
    rc, md, out = _summary(tmp_path, reason="LUM-123 registry outage")
    assert rc == 0 and "SKIPPED" in md and "verdict=skipped" in out


def test_previous_picks_newest_stable_below_base():
    rel = [
        {"tagName": "v0.13.0"},
        {"tagName": "v0.13.1"},
        {"tagName": "v0.14.0-rc.1", "isPrerelease": True},
        {"tagName": "v0.14.0", "isDraft": True},
    ]
    assert smoke.previous_version("0.14.0-rc.2", rel) == "0.13.1"
    assert smoke.previous_version("0.13.1", rel) == "0.13.0"
    assert smoke.previous_version("0.13.0", rel) == ""


# ---------------------------------------------------------------- graph


def graph_routes(w: World, *, enable=(202, {"state": "starting"}), states=("starting", "on")):
    seq = list(states)
    w.core.routes[("GET", "/api/v1/admin/knowledge-graph")] = lambda q: (
        200,
        {"state": seq.pop(0) if len(seq) > 1 else seq[0], "failed_code": None},
    )
    w.core.routes[("POST", "/api/v1/admin/knowledge-graph/enable")] = lambda q: enable
    w.core.routes[("POST", "/api/v1/admin/knowledge-graph/disable")] = lambda q: (
        202,
        {"state": "stopping"},
    )


def graph_world(tmp_path, monkeypatch, **kw) -> World:
    w = World(tmp_path, monkeypatch, **kw)
    w.scenario["services"] += ["falkordb", "lumogis-graph"]
    w.scenario["volumes"] = ["postgres_data", "qdrant_data", "falkordb_data", "caddy_data"]
    w.scenario["rules"] += [
        {
            "cmd": "docker",
            "has": ["exec", "falkordb", "redis-cli"],
            "stdout": "1) 1\n2) 1\n3) 1\n\n7\n",
            "stdout_wiped": "1) 1\n2) 1\n3) 1\n\n0\n",
        },
    ]
    w.write_scenario()
    return w


def started_graph_ctx(w: World):
    ctx = w.ctx("graph")
    ctx.start()
    smoke.prepare_install(ctx, w.files, VERSION)
    smoke.fresh_install(ctx)
    smoke.claim_admin(ctx)
    return ctx


def test_graph_enable_without_confirmation_on_large_runner(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        graph_routes(w)
        ctx = started_graph_ctx(w)
        (w.work / ".env").open("a").write(
            "COMPOSE_PROFILES=stt,graph\n"
        )  # what stack-control writes
        assert smoke.graph_on(ctx).startswith("digests match")
        enable = next(r for r in w.core.requests if r["path"].endswith("/enable"))
        assert json.loads(enable["body"]) == {"confirm_low_memory": False}
    finally:
        w.close()


def test_graph_enable_409_needs_confirmation_fails(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        graph_routes(w, enable=(409, {"detail": "needs_confirmation"}))
        ctx = started_graph_ctx(w)
        with pytest.raises(smoke.CheckFailed, match="needs_confirmation"):
            smoke.graph_on(ctx)
    finally:
        w.close()


def test_graph_enable_refusal_names_the_block(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        graph_routes(w, enable=(409, {"detail": "blocked", "block": "env_unwritable"}))
        ctx = started_graph_ctx(w)
        with pytest.raises(smoke.CheckFailed, match="env_unwritable"):
            smoke.graph_on(ctx)
    finally:
        w.close()


def test_graph_backup_reads_the_graph_the_service_writes(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        ctx = started_graph_ctx(w)
        smoke.graph_backup(ctx)
        queried = {a[a.index("GRAPH.QUERY") + 1] for a in w.argvs() if "GRAPH.QUERY" in a}
        assert queried == {"personal"}
    finally:
        w.close()


def test_graph_off_keeps_stt_profile(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        graph_routes(w, states=("off",))
        ctx = started_graph_ctx(w)
        (w.work / ".env").open("a").write("COMPOSE_PROFILES=\n")
        with pytest.raises(smoke.CheckFailed, match="stt"):
            smoke.graph_off(ctx)
    finally:
        w.close()


def test_graph_suite_na_without_graph_switch_when_not_expected(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, auth_on=False)
    try:
        smoke.suite_graph(w.ctx("graph", expect=""))
        res = results(w)
        assert res["GRAPH-ON"]["result"] == "na" and res["GRAPH-OFF"]["result"] == "na"
    finally:
        w.close()


def test_graph_suite_fails_when_switch_expected_but_missing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, auth_on=False)
    try:
        smoke.suite_graph(w.ctx("graph", expect="graph-switch"))
        assert results(w)["GRAPH-ON"]["result"] == "fail"
    finally:
        w.close()


def test_graph_restore_wipes_then_restores_in_roundtrip_order(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        ctx = started_graph_ctx(w)
        smoke.graph_backup(ctx)
        smoke.graph_restore(ctx)
        argv = [a for a in w.argvs() if a]
        names = []
        for a in argv:
            if a[:2] == ["compose", "down"] and len(a) == 2:
                names.append("stop-all")
            elif a[:2] == ["volume", "rm"]:
                names.append("rm")
            elif a[:3] == ["compose", "up", "-d"] and "--wait" in a:
                names.append("up-wait")
            elif a[:3] == ["compose", "stop", "falkordb"]:
                names.append("stop-falkor")
            elif "/scripts/backup/restore.sh" in a:
                names.append("restore")
        tail = names[names.index("stop-all") :]
        assert tail[:7] == ["stop-all", "rm", "rm", "rm", "up-wait", "stop-falkor", "restore"], tail
        restore = next(a for a in argv if "/scripts/backup/restore.sh" in a)
        assert restore[:5] == ["compose", "run", "--rm", "-T", "-e"] or "-T" in restore
        assert "--no-deps" in restore and "-it" not in restore
        # `down`, not `stop`: Docker refuses `volume rm` while a stopped container uses it.
        assert not any(a[:2] == ["compose", "stop"] and len(a) == 2 for a in argv)
        # The restore must see the entity count come back; a lower count fails.
        w.entities = 1
        with pytest.raises(smoke.CheckFailed, match="counts differ"):
            smoke.graph_restore(ctx)
    finally:
        w.close()


def test_graph_restore_fails_when_a_volume_cannot_be_wiped(tmp_path, monkeypatch):
    # A silently kept volume would let restore "succeed" over the old data.
    w = graph_world(tmp_path, monkeypatch)
    try:
        w.scenario["volume_rm_rc"] = 1
        w.scenario["volume_rm_stderr"] = "volume is in use"
        w.write_scenario()
        ctx = started_graph_ctx(w)
        smoke.graph_backup(ctx)
        with pytest.raises(smoke.CheckFailed, match="could not wipe volume"):
            smoke.graph_restore(ctx)
    finally:
        w.close()


def test_graph_restore_fails_when_wipe_leaves_graph_nodes(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        for r in w.scenario["rules"]:
            r.pop("stdout_wiped", None)  # the fake graph keeps its 7 nodes after the "wipe"
        w.write_scenario()
        ctx = started_graph_ctx(w)
        smoke.graph_backup(ctx)
        with pytest.raises(smoke.CheckFailed, match="wipe did not empty FalkorDB"):
            smoke.graph_restore(ctx)
    finally:
        w.close()


def test_restore_uses_tty_less_run(world):
    world.work.mkdir()
    smoke.restore_stamp(smoke.Compose(world.work), "20261120-100000")
    restore = next(a for a in world.argvs() if "/scripts/backup/restore.sh" in a)
    assert {"run", "--rm", "-T", "--no-deps"} <= set(restore) and "-it" not in restore


def test_restore_stamp_reset_flag(world):
    world.work.mkdir()
    compose = smoke.Compose(world.work)
    smoke.restore_stamp(compose, "20261120-100000", reset_schema=True)
    smoke.restore_stamp(compose, "20261120-100000")
    flagged, plain = [a for a in world.argvs() if "/scripts/backup/restore.sh" in a]
    assert flagged[-3:] == ["20261120-100000", "--reset-schema", "--yes"]
    assert smoke.RESTORE_RESET_FLAG not in plain


def test_snapshot_stamp_validated(world):
    world.work.mkdir()
    with pytest.raises(smoke.CheckFailed, match="stamp"):
        smoke.restore_stamp(smoke.Compose(world.work), "../x")
    assert world.argvs() == []


# ---------------------------------------------------------------- upgrade


def upgrade_world(tmp_path, monkeypatch) -> World:
    """Previous release 0.13.1 ships sign-in off and has no setup route; 0.14.0 has both."""
    w = World(tmp_path, monkeypatch, auth_on=True, version="0.14.0")
    prev = tmp_path / "prev"
    prev.mkdir()
    (prev / "docker-compose.yml").write_text("services: {}\n")
    (prev / "example.env").write_text(
        "LUMOGIS_VERSION=release\nCOMPOSE_PROJECT_NAME=lumogis\nAUTH_ENABLED=false\n"
    )
    (prev / "image-digests.txt").write_text(
        "".join(f"ghcr.io/lumogis/{i} 0.13.1 sha256:{'c' * 64}\n" for i in IMAGES)
    )
    lines = [
        f"{hashlib.sha256((prev / n).read_bytes()).hexdigest()}  {n}"
        for n in ("docker-compose.yml", "example.env", "image-digests.txt")
    ]
    (prev / "SHA256SUMS").write_text("\n".join(lines) + "\n")
    w.prev = prev
    w.scenario["image_version"] = "0.13.1"
    w.scenario["services"] = [s for s in SERVICES if s != "lumogis-stt"]
    w.scenario["repo_digests"] = {
        s: [f"ghcr.io/lumogis/{i}@sha256:{'c' * 64}"] for i, s in IMAGES.items()
    }
    w.scenario["env_append_on_up"] = {"1": "AUTH_SECRET=generatedsecret123"}
    w.scenario["recreate_on_up"] = {}
    w.write_scenario()

    def setup_status(q):
        env = smoke.read_env(w.work / ".env")
        if env.get("LUMOGIS_VERSION") == "0.13.1":
            return 404, {"detail": "not found"}  # 0.13.1 has no setup route
        return 200, {"needs_setup": not w.claimed}  # whatever AUTH_ENABLED says (LUM-31)

    w.core.routes[("GET", "/api/v1/auth/me")] = lambda q: (200, {}) if q["auth"] else (401, {})
    w.core.routes[("GET", "/api/v1/setup/status")] = setup_status
    return w


def run_upgrade(w: World, expect: str = "signin"):
    ctx = w.ctx("upgrade", expect=expect, previous_dir=w.prev, previous_version="0.13.1")
    smoke.suite_upgrade(ctx)
    return ctx, results(w)


def test_upgrade_na_without_previous(world):
    smoke.suite_upgrade(world.ctx("upgrade"))
    res = results(world)
    assert all(
        res[c]["result"] == "na"
        for c in ("UPGRADE-PREV", "UPGRADE-PULL", "UPGRADE-SIGNIN", "UPGRADE-BACK")
    )


def test_upgrade_from_auth_off_runs_the_whole_path(tmp_path, monkeypatch):
    w = upgrade_world(tmp_path, monkeypatch)
    try:
        ctx, res = run_upgrade(w)
        for cid in ("UPGRADE-PREV", "UPGRADE-PULL", "UPGRADE-SIGNIN", "UPGRADE-BACK"):
            assert res[cid]["result"] == "pass", (cid, res[cid]["detail"])
        calls = [c for c in w.calls() if c["cmd"] == "docker"]
        argv = [c["argv"] for c in calls]
        # upgrading.md § Going back, in order (LUM-1021). Anchor on the second backup:
        # the first is UPGRADE-PREV's, and UPGRADE-SIGNIN also calls `up`.
        backups = [i for i, a in enumerate(argv) if "/scripts/backup/backup.sh" in a and "run" in a]
        assert len(backups) == 2
        stop_line = ["compose", "stop", "orchestrator", "lumogis-web", "falkordb", "lumogis-graph"]
        i_stop = next(i for i in range(backups[1], len(argv)) if argv[i] == stop_line)
        i_restore = next(
            i for i in range(i_stop, len(argv)) if "/scripts/backup/restore.sh" in argv[i]
        )
        i_pull = next(i for i in range(i_restore, len(argv)) if argv[i][:2] == ["compose", "pull"])
        i_up = next(i for i in range(i_pull, len(argv)) if argv[i][:3] == ["compose", "up", "-d"])
        restore = argv[i_restore]
        assert {"--no-deps", "-T", "--rm"} <= set(restore) and "-it" not in restore
        assert "--reset-schema" in restore and "20261120-100000" in restore
        assert "20261120-110000" not in restore
        # No manual schema reset any more: restore.sh does it after its checks.
        assert not any(a[:4] == ["compose", "exec", "-T", "postgres"] for a in argv)
        # The restore runs with the newer release's backup image; the switch comes after.
        assert "LUMOGIS_VERSION=0.14.0" in calls[i_restore]["env"]
        assert "LUMOGIS_VERSION=0.13.1" in calls[i_up]["env"]
        # Going back restores the kept .env copy: previous version pinned, sign-in off.
        env = smoke.read_env(w.work / ".env")
        assert env["LUMOGIS_VERSION"] == "0.13.1" and env["AUTH_ENABLED"] == "false"
        assert "UPGRADE-BACK" in res and "previous digests" in res["UPGRADE-BACK"]["detail"]
        assert "fresh backup 20261120-110000" in res["UPGRADE-BACK"]["detail"]
    finally:
        w.close()


def test_going_back_fails_when_the_fresh_backup_makes_no_snapshot(tmp_path, monkeypatch):
    w = upgrade_world(tmp_path, monkeypatch)
    try:
        rule = next(r for r in w.scenario["rules"] if "touch_seq" in r)
        rule["touch"] = rule.pop("touch_seq")[0]  # every backup "makes" the same stamp
        w.write_scenario()
        _, res = run_upgrade(w)
        assert res["UPGRADE-BACK"]["result"] == "fail"
        assert "backup made no new snapshot directory" in res["UPGRADE-BACK"]["detail"]
        argv = w.argvs()
        backups = [i for i, a in enumerate(argv) if "/scripts/backup/backup.sh" in a and "run" in a]
        assert len(backups) == 2
        after = argv[backups[1] + 1 :]
        assert not any("/scripts/backup/restore.sh" in a for a in after)
        assert not any(a[:2] == ["compose", "stop"] and "lumogis-graph" in a for a in after)
    finally:
        w.close()


def test_going_back_restore_failure_stops_before_version_switch(tmp_path, monkeypatch):
    w = upgrade_world(tmp_path, monkeypatch)
    try:
        w.scenario["rules"].insert(
            0, {"cmd": "docker", "has": ["/scripts/backup/restore.sh"], "rc": 1, "stderr": "boom"}
        )
        w.write_scenario()
        _, res = run_upgrade(w)
        assert res["UPGRADE-BACK"]["result"] == "fail"
        assert "restore.sh failed" in res["UPGRADE-BACK"]["detail"]
        assert smoke.read_env(w.work / ".env")["LUMOGIS_VERSION"] == "0.14.0"
        argv = w.argvs()
        i_restore = max(i for i, a in enumerate(argv) if "/scripts/backup/restore.sh" in a)
        assert not any(a[:2] == ["compose", "pull"] for a in argv[i_restore:])
    finally:
        w.close()


def test_upgrade_pull_from_sign_in_off_opens_setup_and_keeps_env(tmp_path, monkeypatch):
    w = upgrade_world(tmp_path, monkeypatch)
    try:
        ctx = w.ctx("upgrade", expect="signin", previous_dir=w.prev, previous_version="0.13.1")
        ctx.start()
        ctx.run("UPGRADE-PREV", lambda: "x")  # placeholder so `after` has a status
        # Drive the real steps: previous install, then the update.
        smoke.suite_upgrade(
            w.ctx("upgrade", expect="signin", previous_dir=w.prev, previous_version="0.13.1")
        )
        res = results(w)
        assert "setup open for the first account" in res["UPGRADE-PULL"]["detail"]
        assert "without touching .env" in res["UPGRADE-SIGNIN"]["detail"]
        pulls = [a for a in w.argvs() if a[:2] == ["compose", "pull"]]
        assert pulls
    finally:
        w.close()


@pytest.mark.parametrize(
    ("path", "answer", "message"),
    [
        ("/api/v1/auth/me", (200, {}), "without sign-in"),
        ("/api/v1/setup/status", (200, {"needs_setup": False}), "setup is not open"),
    ],
)
def test_upgrade_from_sign_in_off_fails_when_open_or_unclaimable(
    tmp_path, monkeypatch, path, answer, message
):
    w = upgrade_world(tmp_path, monkeypatch)
    try:
        w.core.routes[("GET", path)] = lambda q: answer
        _, res = run_upgrade(w)
        assert res["UPGRADE-PULL"]["result"] == "fail"
        assert message in res["UPGRADE-PULL"]["detail"]
    finally:
        w.close()


def test_upgrade_does_not_turn_stt_on(tmp_path, monkeypatch):
    w = upgrade_world(tmp_path, monkeypatch)
    try:
        # After the update a Speaches service is running although the previous .env had no stt.
        w.scenario["services"] = SERVICES
        w.write_scenario()
        _, res = run_upgrade(w)
        assert res["UPGRADE-PULL"]["result"] == "fail" and "speech" in res["UPGRADE-PULL"]["detail"]
    finally:
        w.close()


def test_upgrade_signin_na_when_previous_had_sign_in_on(tmp_path, monkeypatch):
    w = upgrade_world(tmp_path, monkeypatch)
    try:
        (w.prev / "example.env").write_text(
            "LUMOGIS_VERSION=release\nCOMPOSE_PROJECT_NAME=lumogis\nAUTH_ENABLED=true\n"
        )
        lines = [
            f"{hashlib.sha256((w.prev / n).read_bytes()).hexdigest()}  {n}"
            for n in ("docker-compose.yml", "example.env", "image-digests.txt")
        ]
        (w.prev / "SHA256SUMS").write_text("\n".join(lines) + "\n")
        w.core.routes[("GET", "/api/v1/setup/status")] = lambda q: (
            200,
            {"needs_setup": not w.claimed},
        )
        _, res = run_upgrade(w)
        assert res["UPGRADE-SIGNIN"]["result"] == "na"
    finally:
        w.close()


def test_upgrade_keeps_generated_secrets_in_the_kept_env_copy(tmp_path, monkeypatch):
    w = upgrade_world(tmp_path, monkeypatch)
    try:
        run_upgrade(w)
        kept = (w.work / ".env.before-update").read_text()
        assert "AUTH_SECRET=generatedsecret123" in kept and "LUMOGIS_VERSION=0.13.1" in kept
    finally:
        w.close()


def test_upgrade_current_version_is_base(world):
    world.version = "0.14.0-rc.1"
    world.core.routes[("GET", "/api/v1/admin/diagnostics/update-status")] = lambda q: (
        200,
        {"current_version": "0.14.0"},
    )
    ctx = world.ctx()
    assert "0.14.0" in smoke.update_status_check(ctx)
    world.core.routes[("GET", "/api/v1/admin/diagnostics/update-status")] = lambda q: (
        200,
        {"current_version": "0.14.0-rc.1"},
    )
    with pytest.raises(smoke.CheckFailed):
        smoke.update_status_check(ctx)


# ---------------------------------------------------------------- secure address (Pass 4)

STAGING_CERT = (
    "issuer=C=US, O=(STAGING) Let's Encrypt, CN=(STAGING) Ersatz\n"
    "X509v3 Subject Alternative Name:\n"
    "    DNS:abc.homes.lumogis.app\n"
)


def secure_routes(w: World, states=("registering", "ready"), extra: dict | None = None):
    seq = list(states)
    after = {"disabled": False}

    def state(q):
        if after["disabled"]:
            return 200, {"state": "off"}
        st = seq.pop(0) if len(seq) > 1 else seq[0]
        return 200, {"state": st, "name": "abc.homes.lumogis.app", **(extra or {})}

    def disable(q):
        after["disabled"] = True
        return 200, {"state": "off"}

    w.core.routes[("GET", "/api/v1/admin/secure-address")] = state
    w.core.routes[("POST", "/api/v1/admin/secure-address/enable")] = lambda q: (202, {})
    w.core.routes[("POST", "/api/v1/admin/secure-address/disable")] = disable
    w.scenario["openssl_out"] = STAGING_CERT
    w.write_scenario()


def run_secure(w: World, monkeypatch, *, value="ci-registration-value", required=True):
    if value:
        monkeypatch.setenv("SMOKE_HOME_DNS_CI_VALUE", value)
    else:
        monkeypatch.delenv("SMOKE_HOME_DNS_CI_VALUE", raising=False)
    smoke.suite_secure_address(w.ctx("secure-address", required_secure=required))
    return results(w)["SECURE-ADDRESS"]


def test_secure_address_na_without_required_even_with_value(world, monkeypatch):
    secure_routes(world)
    row = run_secure(world, monkeypatch, required=False)
    assert row["result"] == "na" and row["required"] is False
    assert not any(a[:2] == ["compose", "up"] for a in world.argvs())
    assert not any("secure-address" in p for p in world.core.paths())


def test_secure_address_fail_without_value_when_required(world, monkeypatch):
    secure_routes(world)
    row = run_secure(world, monkeypatch, value="", required=True)
    assert row["result"] == "fail" and "not configured" in row["detail"]


def test_secure_address_sets_env_before_first_up(world, monkeypatch):
    secure_routes(world)
    assert run_secure(world, monkeypatch)["result"] == "pass"
    first_up = next(
        c for c in world.calls() if c["cmd"] == "docker" and c["argv"][:2] == ["compose", "up"]
    )
    assert "LUMOGIS_HOME_DNS_REGISTRATION_SECRET=ci-registration-value" in first_up["env"]
    assert "LUMOGIS_HOME_DNS_ACME_STAGING=true" in first_up["env"]
    assert "ci-registration-value" not in world.out.read_text()


def test_production_issuer_fails(world, monkeypatch):
    secure_routes(world)
    world.scenario["openssl_out"] = (
        "issuer=C=US, O=Let's Encrypt, CN=R11\nDNS:abc.homes.lumogis.app\n"
    )
    world.write_scenario()
    row = run_secure(world, monkeypatch)
    assert row["result"] == "fail" and "production certificate" in row["detail"]
    # finally: a failed run still turns the secure address off again
    assert ("POST", "/api/v1/admin/secure-address/disable") in [
        (r["method"], r["path"]) for r in world.core.requests
    ]


def test_secure_address_rejects_public_runner_address(world, monkeypatch):
    secure_routes(world)
    world.scenario["ip_out"] = "1.1.1.1 via 1.2.3.4 dev eth0 src 8.8.8.8 uid 0\n"
    world.write_scenario()
    row = run_secure(world, monkeypatch)
    assert row["result"] == "fail" and "private address" in row["detail"]


def test_secure_address_disables_in_finally_after_failure(world, monkeypatch):
    secure_routes(world, states=("registering", "error"))
    row = run_secure(world, monkeypatch)
    assert row["result"] == "fail"
    paths = [(r["method"], r["path"]) for r in world.core.requests]
    assert ("POST", "/api/v1/admin/secure-address/disable") in paths


def test_secure_address_waits_for_the_name_to_stop_resolving(world, monkeypatch):
    # The state flips to off at once; the Worker record goes later (after_disable).
    secure_routes(world)
    world.scenario["dig_seq"] = ["10.0.0.7\n", "10.0.0.7\n", ""]
    world.write_scenario()
    row = run_secure(world, monkeypatch)
    assert row["result"] == "pass", row
    assert len([c for c in world.calls() if c["cmd"] == "dig"]) == 3


def test_secure_address_fails_if_name_still_resolves(world, monkeypatch):
    secure_routes(world)
    world.scenario["dig_out"] = "10.0.0.7\n"
    world.write_scenario()
    row = run_secure(world, monkeypatch)
    assert row["result"] == "fail" and "still resolves" in row["detail"]
    assert len([c for c in world.calls() if c["cmd"] == "dig"]) > 5  # polled, not asked once


# ---------------------------------------------------------------- cloud LLM (MS-006)


def test_cloud_llm_na_without_key_and_not_required(world, monkeypatch):
    monkeypatch.delenv("SMOKE_CLOUD_LLM_KEY", raising=False)
    smoke.suite_cloud_llm(world.ctx("cloud-llm"))
    res = results(world)
    assert all(c["result"] == "na" for c in res.values())
    assert res["MS-006"]["required"] is False


def _cloud_world(world, monkeypatch, completion_status=200):
    monkeypatch.setenv("SMOKE_CLOUD_LLM_KEY", "sk-cloud-secret-key")
    puts = []
    keys = []

    def put(q):
        puts.append(json.loads(q["body"]))
        return 200, {}

    world.core.routes[("PUT", "/settings")] = put

    def put_key(q):
        keys.append(json.loads(q["body"]))
        return 200, {}

    world.core.routes[("PUT", "/api/v1/me/connector-credentials/llm_anthropic")] = put_key
    world.core.routes[("GET", "/api/v1/models")] = lambda q: (
        200,
        [{"id": "claude", "enabled": True}],
    )
    world.core.routes[("POST", "/api/v1/chat/completions")] = lambda q: (
        completion_status,
        {"model": "claude-x", "message": {"content": "ready"}},
    )
    world.cloud_keys = keys
    return puts


def test_cloud_llm_switches_privacy_and_restores(world, monkeypatch):
    puts = _cloud_world(world, monkeypatch)
    smoke.suite_cloud_llm(world.ctx("cloud-llm"))
    assert results(world)["MS-006"]["result"] == "pass"
    modes = [p["privacy_mode"] for p in puts if "privacy_mode" in p]
    assert modes == ["allow_cloud", "local_only"]
    # The key goes to the per-user route; PUT /settings api_keys is a 422 with sign-in on.
    assert world.cloud_keys == [{"payload": {"api_key": "sk-cloud-secret-key"}}]
    assert not any("api_keys" in p for p in puts)
    assert "sk-cloud-secret-key" not in world.out.read_text()


def test_cloud_llm_restores_local_only_when_completion_fails(world, monkeypatch):
    puts = _cloud_world(world, monkeypatch, completion_status=500)
    smoke.suite_cloud_llm(world.ctx("cloud-llm"))
    res = results(world)["MS-006"]
    assert res["result"] == "fail" and res["required"] is False
    assert [p["privacy_mode"] for p in puts if "privacy_mode" in p][-1] == "local_only"


def test_fixture_path_matches_core_upload_name():
    assert smoke.is_fixture_path("/workspace/uploads/default/45ef52b4_smoke-document.txt")
    assert smoke.is_fixture_path("/data/smoke-document.txt")
    assert not smoke.is_fixture_path("/workspace/uploads/default/45ef52b4_other.txt")
    assert not smoke.is_fixture_path("/workspace/uploads/default/xsmoke-document.txt")


def test_going_back_doc_matches_the_smoke_steps():
    """upgrading.md § Going back runs the steps back() runs, in the same order (LUM-1021)."""
    doc = (_ROOT / "docs/deployment/upgrading.md").read_text()
    start = doc.index("## Going back\n")
    end = doc.find("\n## ", start + 1)
    section = doc[start : end if end != -1 else len(doc)]
    # First occurrences, not a subsequence: a `LUMOGIS_VERSION=` anywhere before the
    # restore is the order that runs the older restore.sh, even if step 5 still has one.
    firsts = [section.find(fragment) for fragment in smoke.GOING_BACK_STEPS]
    for fragment, hit in zip(smoke.GOING_BACK_STEPS, firsts):
        assert hit != -1, f"{fragment!r} missing from § Going back"
    assert all(a < b for a, b in zip(firsts, firsts[1:])), (
        f"§ Going back steps out of order: {list(zip(smoke.GOING_BACK_STEPS, firsts))}"
    )
    # The manual reset is gone: restore.sh does it after its checks.
    assert "DROP SCHEMA" not in doc
    assert smoke.RESTORE_RESET_FLAG in smoke.GOING_BACK_STEPS[2]
    for sentence in (
        smoke.PRE_FLAG_USAGE,  # what a backup image without the flag answers
        "older than this procedure",  # ... also when leaving a release older than this doc
        "cannot be undone",  # step 1 failing
        "backup saved databases only",
        "lumogis_version",
        "do not interrupt",
        "/scripts/backup/verify.sh",
    ):
        assert sentence in section, sentence


def test_graph_suite_stands_in_for_the_model_and_waits_for_it(tmp_path, monkeypatch):
    """Entity extraction calls the chat model (0.14.0-rc.2 smoke: Ollama 404, no entities)."""
    w = graph_world(tmp_path, monkeypatch)
    try:
        ctx = started_graph_ctx(w)
        env = smoke.read_env(w.work / ".env")
        assert env["OLLAMA_URL"] == "http://standin-ollama:11434"
        assert env["OLLAMA_EXTRA_MODELS"] == "gemma4:12b-it-qat"
        assert (w.work / "standin_ollama.py").read_bytes() == _STANDIN.read_bytes()
        smoke.graph_entities(ctx)
        assert "/api/v1/models" in w.core.paths()
    finally:
        w.close()


def test_standin_override_is_merged_by_compose_without_a_compose_file_line(tmp_path):
    """The graph switch must keep it: stack-control reads ``docker-compose.override.yml``
    only while ``.env`` names no other ``COMPOSE_FILE``, which the release file does not."""
    import yaml

    doc = yaml.safe_load(smoke.standin_override("img:1"))
    service = doc["services"]["standin-ollama"]
    assert service["image"] == "img:1"
    assert service["entrypoint"] == ["python", "/standin_ollama.py"]
    assert service["volumes"] == ["./standin_ollama.py:/standin_ollama.py:ro"]
    assert service["healthcheck"]["test"][:2] == ["CMD", "python"]
    assert "ports" not in service
    assert "standin-ollama" in doc["services"]["orchestrator"]["depends_on"]
    example = (_ROOT / "docker/release/example.env").read_text().splitlines()
    assert not [ln for ln in example if ln.startswith("COMPOSE_FILE=")]


def test_no_shipped_compose_file_has_the_standin():
    for path in [*_ROOT.glob("docker-compose*"), *(_ROOT / "docker").rglob("*.yml")]:
        assert "standin" not in path.read_text(encoding="utf-8").lower(), path.name


def test_graph_suite_checks_egress_on_the_standard_model(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        smoke.suite_graph(w.ctx("graph"))
        res = results(w)
        assert res["MS-005"]["result"] == "pass", res["MS-005"]["detail"]
        assert "gemma-standard" in res["MS-005"]["detail"]
        chat = next(r for r in w.core.requests if r["path"] == "/api/v1/chat/completions")
        assert json.loads(chat["body"])["model"] == "gemma-standard"
    finally:
        w.close()


def test_graph_egress_check_refuses_another_model(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        w.chat_model = "claude"
        smoke.suite_graph(w.ctx("graph"))
        assert "not the local model" in results(w)["MS-005"]["detail"]
    finally:
        w.close()


def test_setup_must_say_why_before_the_first_account(world):
    world.no_local_model = None  # Core's real shape when a model was chosen
    res = run_install(world)
    assert res["SETUP-CLAIM"]["result"] == "fail"
    assert "no_local_model=None" in res["SETUP-CLAIM"]["detail"]
    assert ("POST", "/api/v1/setup/claim") not in [
        (r["method"], r["path"]) for r in world.core.requests
    ]


@pytest.mark.parametrize(
    "path, answer, says",
    [
        # Auto answered although there is no local model: it went online.
        (
            ("POST", "/api/v1/chat/completions"),
            (200, {"model": "claude", "message": {"content": "ready"}}),
            "not 503 no_local_model",
        ),
        (
            ("POST", "/api/v1/chat/completions"),
            (503, {"detail": {"error": "local_ai_unreachable"}}),
            "not 503 no_local_model",
        ),
        (
            ("GET", "/api/v1/models"),
            (200, {"models": [{"id": "auto", "enabled": True}], "model_notice": "none"}),
            "offers auto",
        ),
        (
            ("GET", "/api/v1/models"),
            (200, {"models": [], "model_notice": None}),
            "model_notice",
        ),
    ],
)
def test_install_without_a_model_must_say_so(world, path, answer, says):
    world.core.routes[path] = lambda q: answer
    res = run_install(world)
    assert res["MS-005"]["result"] == "fail" and says in res["MS-005"]["detail"]


# --- wait_models_ready (LUM-1009) -------------------------------------------------


class _ApiSeq:
    """``ctx.api.get`` answering a scripted sequence for the setup status route."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0

    def get(self, path):
        assert path == "/api/v1/setup/status"
        self.calls += 1
        return self.answers[min(self.calls - 1, len(self.answers) - 1)]


class _WaitCtx:
    def __init__(self, answers):
        self.api = _ApiSeq(answers)
        self.deadline = None

    def wait(self, predicate, timeout_s, interval_s, desc):
        ok, _secs, last = smoke.poll(predicate, timeout_s, interval_s, desc, self.deadline)
        if not ok:
            raise smoke.CheckFailed(f"timed out waiting for {desc}")
        return last


def test_wait_models_ready_missing_key_returns():
    ctx = _WaitCtx([(200, {"needs_setup": False})])
    smoke.wait_models_ready(ctx)
    assert ctx.api.calls == 1


def test_wait_models_ready_null_returns():
    ctx = _WaitCtx([(200, {"needs_setup": False, "models": None})])
    smoke.wait_models_ready(ctx)
    assert ctx.api.calls == 1


def test_wait_models_ready_ready_returns():
    ctx = _WaitCtx([(200, {"models": {"state": "ready", "items": []}})])
    smoke.wait_models_ready(ctx)


def test_wait_models_ready_failed_raises():
    ctx = _WaitCtx([(200, {"models": {"state": "failed", "items": []}})])
    with pytest.raises(smoke.CheckFailed, match="model download failed"):
        smoke.wait_models_ready(ctx)


def test_wait_models_ready_downloading_then_ready():
    ctx = _WaitCtx(
        [
            (200, {"models": {"state": "downloading", "items": []}}),
            (200, {"models": {"state": "ready", "items": []}}),
        ]
    )
    smoke.wait_models_ready(ctx)
    assert ctx.api.calls == 2


# ---------------------------------------------------------------- LUM-1012: say why

import inspect  # noqa: E402
import threading  # noqa: E402
import urllib.request  # noqa: E402
from http.server import BaseHTTPRequestHandler  # noqa: E402
from http.server import HTTPServer  # noqa: E402


def _failing_summary(tmp_path, capsys, files: dict[tuple[str, str], list], **kw):
    d = tmp_path / "res"
    d.mkdir(exist_ok=True)
    suites = []
    for (suite, arch), checks in files.items():
        _result_file(d, suite, arch, checks)
        if suite not in suites:
            suites.append(suite)
    capsys.readouterr()
    rc, md, out = _summary(
        tmp_path, suites=kw.get("suites", suites), arches=kw.get("arches", ("amd64", "arm64"))
    )
    return rc, capsys.readouterr().out


def test_summary_prints_failed_rows_and_verdict_to_stdout(tmp_path, capsys):
    rc, text = _failing_summary(
        tmp_path,
        capsys,
        {
            ("install", "amd64"): [
                ("MS-001", "fail", True, "port 80 busy"),
                ("EMPTY", "fail", True, ""),
            ],
            ("install", "arm64"): [
                ("MS-001", "pass"),
                ("RUNNER-FOOTPRINT", "fail", False, "9 GiB"),
            ],
            ("cloud-llm", "amd64"): [("MS-006", "fail", False, "no key")],
        },
        suites=("install", "cloud-llm@amd64"),
    )
    lines = text.splitlines()
    assert rc == 1
    assert "FAIL MS-001 [install/amd64]: port 80 busy" in lines
    assert "FAIL EMPTY [install/amd64]: failed" in lines
    assert "note: MS-006 [cloud-llm/amd64] failed (not required): no key" in lines
    assert lines[-1] == "Verdict: failed (2 required check(s) failed)"
    assert not any("[install/arm64]" in ln for ln in lines)
    assert "RUNNER-FOOTPRINT" not in text


def test_summary_emits_one_error_annotation_per_failed_required_check(tmp_path, capsys):
    rc, text = _failing_summary(
        tmp_path,
        capsys,
        {
            ("install", "amd64"): [("MS-001", "fail", True, "a"), ("MS-003", "fail", True, "b")],
            ("install", "arm64"): [("MS-001", "pass")],
            ("cloud-llm", "amd64"): [("MS-006", "fail", False, "no key")],
        },
        suites=("install", "cloud-llm@amd64"),
    )
    errors = [ln for ln in text.splitlines() if ln.startswith("::error ")]
    assert len(errors) == 2
    assert "title=Release smoke MS-001 (install/amd64)::a" in errors[0]
    assert not any("MS-006" in e for e in errors)


def test_gh_escape_rules():
    assert smoke._gh_escape_data("50% a\r\nb") == "50%25 a%0D%0Ab"
    assert smoke._gh_escape_prop("x: y, z\n") == "x%3A y%2C z%0A"
    assert smoke._gh_escape_data("x: y, z") == "x: y, z"


def test_summary_annotation_detail_is_escaped(tmp_path, capsys):
    _, text = _failing_summary(
        tmp_path,
        capsys,
        {("install", "amd64"): [("MS-001", "fail", True, "50% done\nnext, line: x")]},
        arches=("amd64",),
    )
    lines = text.splitlines()
    assert any(
        ln.endswith("::50%25 done%0Anext, line: x") for ln in lines if ln.startswith("::error")
    )
    assert "FAIL MS-001 [install/amd64]: 50% done | next, line: x" in lines


@pytest.mark.parametrize("n,more", [(8, 0), (9, 1), (12, 4)])
def test_summary_caps_annotations_at_eight_plus_more_line(tmp_path, capsys, n, more):
    checks = [(f"CHK-{i:02d}", "fail", True, f"bad {i}") for i in range(n)]
    _, text = _failing_summary(tmp_path, capsys, {("install", "amd64"): checks}, arches=("amd64",))
    lines = text.splitlines()
    assert len([ln for ln in lines if ln.startswith("FAIL ")]) == n
    errors = [ln for ln in lines if ln.startswith("::error ")]
    assert len(errors) == min(n, 8) + (1 if more else 0)
    if more:
        assert f"and {more} more failed required check(s)" in errors[-1]


def test_summary_passed_prints_only_the_verdict(tmp_path, capsys):
    rc, text = _failing_summary(
        tmp_path,
        capsys,
        {("install", "amd64"): [("MS-001", "pass")], ("install", "arm64"): [("MS-001", "pass")]},
    )
    assert rc == 0 and text == "Verdict: passed\n"


def test_summary_skipped_prints_reason_and_verdict(tmp_path, capsys):
    (tmp_path / "res").mkdir()
    capsys.readouterr()
    rc, _, _ = _summary(tmp_path, reason="LUM-123 outage")
    out = capsys.readouterr().out
    assert rc == 0
    assert "Release smoke SKIPPED: LUM-123 outage" in out and "Verdict: skipped" in out


def test_summary_stdout_includes_synthesised_rows(tmp_path, capsys):
    _, text = _failing_summary(
        tmp_path, capsys, {("install", "amd64"): [("MS-001", "pass")]}, suites=("install",)
    )
    assert "FAIL SUITE-MISSING [install/arm64]: install on arm64" in text.splitlines()
    assert any(
        ln.startswith("::error title=Release smoke SUITE-MISSING (install/arm64)::")
        for ln in text.splitlines()
    )


# ---- waits


def test_pending_is_falsy_and_says_why():
    p = smoke.Pending("x")
    assert not p and str(p) == "x" and repr(p) == "Pending('x')"


def test_wait_timeout_reports_last_pending(world):
    ctx = world.ctx()
    ctx.start()
    with pytest.raises(smoke.WaitTimeout) as exc:
        ctx.wait(
            lambda: smoke.Pending("state=registering error_code=worker_unreachable"), 30, 10, "x"
        )
    assert "last seen: state=registering error_code=worker_unreachable" in str(exc.value)
    assert "last=" not in str(exc.value)


def test_wait_timeout_is_checkfailed_not_deadline():
    assert issubclass(smoke.WaitTimeout, smoke.CheckFailed)
    assert not issubclass(smoke.WaitTimeout, smoke.DeadlineReached)


def test_wait_returns_the_truthy_value(world):
    ctx = world.ctx()
    ctx.start()
    assert ctx.wait(lambda: {"ok": 1}, 30, 10, "x") == {"ok": 1}


def _wait_predicates() -> list[tuple[str, ast.FunctionDef]]:
    tree = ast.parse(_SCRIPT.read_text())
    found: list[tuple[str, ast.FunctionDef]] = []
    for top in tree.body:
        if not isinstance(top, ast.FunctionDef):
            continue
        for node in ast.walk(top):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "wait"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "ctx"
            ):
                first = node.args[0]
                assert not isinstance(first, ast.Lambda), f"{top.name}: wait on a lambda"
                assert isinstance(first, ast.Name), top.name
                inner = [
                    n
                    for n in ast.walk(top)
                    if isinstance(n, ast.FunctionDef) and n.name == first.id and n is not top
                ]
                assert len(inner) == 1, (top.name, first.id)
                found.append((f"{top.name}.{first.id}", inner[0]))
    return found


def _own_returns(fn: ast.FunctionDef) -> list[ast.Return]:
    out: list[ast.Return] = []

    def walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                continue
            if isinstance(child, ast.Return):
                out.append(child)
            walk(child)

    walk(fn)
    return out


def test_every_ctx_wait_predicate_explains_itself():
    preds = _wait_predicates()
    assert len(preds) == 17  # graph_backup's wait for nodes is one of them
    for name, fn in preds:
        returns = _own_returns(fn)
        for r in returns:
            v = r.value
            assert v is not None, f"{name}: bare return"
            bad = (
                (isinstance(v, ast.Constant) and v.value in (False, None))
                or isinstance(v, (ast.Compare, ast.BoolOp))
                or (isinstance(v, ast.UnaryOp) and isinstance(v.op, ast.Not))
            )
            assert not bad, f"{name} line {r.lineno}: returns a bare falsy/boolean expression"
        assert any(
            isinstance(r.value, ast.Call)
            and isinstance(r.value.func, ast.Name)
            and r.value.func.id == "Pending"
            for r in returns
        ), f"{name}: never returns Pending(...)"
        assert isinstance(fn.body[-1], (ast.Return, ast.Raise)), f"{name}: falls off the end"
    src = inspect.getsource(smoke.Ctx.wait)
    assert "last seen: {last}" in src and "!r}" not in src


def test_secure_address_timeout_names_state_and_error_code(world, monkeypatch):
    secure_routes(
        world, states=("issuing",), extra={"error_code": None, "retry_after_seconds": None}
    )
    row = run_secure(world, monkeypatch)
    assert row["result"] == "fail"
    assert "last seen: state=issuing" in row["detail"] and "resolver=" in row["detail"]
    assert "NAME-SERVICE" not in results(world)


def test_ingest_timeout_names_stage(world):
    world.jobs = ["embedding"]
    row = run_install(world)["MS-004"]
    assert row["result"] == "fail"
    assert "last seen: stage=embedding status=running" in row["detail"]


def test_graph_on_timeout_names_state_and_failed_code(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        graph_routes(w, states=("starting",))
        ctx = started_graph_ctx(w)
        with pytest.raises(smoke.WaitTimeout, match="last seen: state=starting"):
            smoke.graph_on(ctx)
    finally:
        w.close()


# ---- name service


@pytest.mark.parametrize("code", sorted(smoke.NAME_SERVICE_ERROR_CODES))
def test_classify_unavailable(code):
    out = smoke.classify_secure_timeout(
        {"state": "registering", "error_code": code},
        (2, "HTTP 503 from the name service: try again later"),
    )
    assert out.startswith("name service unavailable: HTTP 503") and "outside Lumogis" in out


@pytest.mark.parametrize(
    "last", [{}, {"state": "issuing"}, {"state": "registering", "error_code": "x"}]
)
def test_classify_refused_ci_value(last):
    assert "refuses the CI registration value" in smoke.classify_secure_timeout(last, (1, "no"))


def test_classify_budget_inference():
    out = smoke.classify_secure_timeout(
        {"state": "registering", "error_code": "worker_unreachable"}, (0, "accepted")
    )
    assert "most likely" in out and "CI budget" in out and "inferred" in out
    assert "not a Lumogis bug" not in out
    assert not any(ch.isdigit() for ch in out)
    low = out.lower()
    assert not any(w in low for w in ("runbook", "operator", "lumogis-cloud"))


def test_classify_lumogis_problem_returns_none():
    ok = (0, "accepted")
    assert smoke.classify_secure_timeout({"state": "issuing"}, ok) is None
    assert (
        smoke.classify_secure_timeout({"state": "registering", "error_code": "clock_skew"}, ok)
        is None
    )
    assert smoke.classify_secure_timeout({}, ok) is None


@pytest.mark.parametrize(
    "last",
    [
        {"state": "issuing", "error_code": "caddy_reload_failed"},
        {"state": "issuing", "error_code": "certificate_pending"},
        {"state": "issuing"},
        {},
    ],
)
def test_classify_unavailable_does_not_hide_a_lumogis_state(last):
    assert smoke.classify_secure_timeout(last, (2, "HTTP 503 from the name service")) is None


def test_classify_budget_exhausted_is_name_service():
    last = {"state": "issuing", "error_code": "budget_exhausted"}
    out = smoke.classify_secure_timeout(last, (0, "accepted"))
    assert "no certificate budget" in out and "not a Lumogis bug" in out
    assert not any(ch.isdigit() for ch in out)
    assert smoke.classify_secure_timeout(last, (2, "HTTP 503 x")).startswith(
        "name service unavailable"
    )
    assert (
        smoke.classify_secure_timeout(
            {"state": "issuing", "error_code": "caddy_reload_failed"}, (0, "accepted")
        )
        is None
    )


def test_secure_address_budget_exhausted_reports_name_service(world, monkeypatch, probe):
    secure_routes(world, states=("issuing",), extra={"error_code": "budget_exhausted"})
    row = run_secure(world, monkeypatch)
    res = results(world)
    assert row["result"] == "na"
    assert (
        res["NAME-SERVICE"]["result"] == "fail"
        and "no certificate budget" in res["NAME-SERVICE"]["detail"]
    )


UNAVAILABLE = (2, "HTTP 503 from the name service: try again later")


def _registering(world, **extra):
    secure_routes(
        world,
        states=("registering",),
        extra={"error_code": "worker_unreachable", "retry_after_seconds": 40, **extra},
    )


def test_secure_address_name_service_unavailable_is_its_own_result(
    world, monkeypatch, probe, fake_time
):
    _registering(world)
    probe.answers = [UNAVAILABLE]
    sleeps: list[float] = []
    orig = fake_time.sleep
    monkeypatch.setattr(smoke, "_sleep", lambda s: (sleeps.append(s), orig(s))[1])
    row = run_secure(world, monkeypatch)
    res = results(world)
    ns = res["NAME-SERVICE"]
    assert row["result"] == "na"
    assert row["detail"] == "not checked: name-service problem, see NAME-SERVICE"
    assert ns["result"] == "fail" and ns["required"] is True and "HTTP 503" in ns["detail"]
    assert (
        " | last seen: state=registering error_code=worker_unreachable retry_after=40s"
        in ns["detail"]
    )
    assert ("POST", "/api/v1/admin/secure-address/disable") in [
        (r["method"], r["path"]) for r in world.core.requests
    ]
    assert len(probe.calls) == 2 and sleeps.count(5) == 1
    doc = json.loads(world.out.read_text())
    assert any(c["result"] == "fail" and c["required"] for c in doc["checks"])


def test_secure_address_probe_retry_recovers(world, monkeypatch, probe):
    _registering(world)
    probe.answers = [UNAVAILABLE, (0, "accepted")]
    run_secure(world, monkeypatch)
    assert "CI budget" in results(world)["NAME-SERVICE"]["detail"]
    assert len(probe.calls) == 2


def test_secure_address_unavailable_with_lumogis_state_stays_secure_address(
    world, monkeypatch, probe
):
    secure_routes(world, states=("issuing",), extra={"error_code": "caddy_reload_failed"})
    probe.answers = [UNAVAILABLE]
    row = run_secure(world, monkeypatch)
    assert row["result"] == "fail"
    assert "last seen: state=issuing error_code=caddy_reload_failed" in row["detail"]
    assert "NAME-SERVICE" not in results(world)


def test_secure_address_budget_inference_when_probe_accepts(world, monkeypatch, probe):
    _registering(world)
    run_secure(world, monkeypatch)
    ns = results(world)["NAME-SERVICE"]
    assert "CI budget" in ns["detail"] and "inferred" in ns["detail"]
    assert len(probe.calls) == 1


def test_secure_address_sticky_error_does_not_probe(world, monkeypatch, probe):
    secure_routes(world, states=("registering", "error"))
    assert run_secure(world, monkeypatch)["result"] == "fail"
    assert probe.calls == [] and "NAME-SERVICE" not in results(world)


def test_secure_address_run_requires_ci_value(world, monkeypatch, probe):
    param = inspect.signature(smoke.secure_address_run).parameters["ci_value"]
    assert param.default is inspect.Parameter.empty
    _registering(world)
    ctx = world.ctx("secure-address", required_secure=True)
    ctx.start()
    smoke.prepare_install(ctx, world.files, VERSION)
    smoke.fresh_install(ctx)
    smoke.claim_admin(ctx)
    with pytest.raises(smoke.WaitTimeout):
        smoke.secure_address_run(ctx, "")
    assert probe.calls == []


def test_name_service_probe_gets_the_ci_value_and_never_leaks_it(world, monkeypatch, probe, capsys):
    _registering(world)
    probe.answers = [UNAVAILABLE]
    capsys.readouterr()
    run_secure(world, monkeypatch)
    assert probe.calls[0] == ("ci-registration-value", "https://dns.homes.lumogis.app")
    cap = capsys.readouterr()
    assert "ci-registration-value" not in world.out.read_text()
    assert "ci-registration-value" not in cap.out + cap.err


def _set_core_env(world, line: str) -> None:
    with open(world.files / "example.env", "a") as fh:
        fh.write(line + "\n")
    world.write_sums()


def test_real_check_never_leaks_the_value(world, monkeypatch, capsys):
    seen: list[bytes] = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            seen.append(body)
            reply = json.dumps({"error": "x", "message": body.decode()}).encode()
            self.send_response(503)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *a):  # silence
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(smoke, "_probe_name_service", None)
        _set_core_env(world, f"LUMOGIS_HOME_DNS_URL=http://127.0.0.1:{srv.server_port}")
        _registering(world)
        capsys.readouterr()
        run_secure(world, monkeypatch)
    finally:
        srv.shutdown()
    cap = capsys.readouterr()
    assert seen and b"ci-registration-value" in seen[0]  # the real request was made
    ns = results(world)["NAME-SERVICE"]
    assert "HTTP 503" in ns["detail"]
    assert "ci-registration-value" not in world.out.read_text()
    assert "ci-registration-value" not in cap.out + cap.err


def test_name_service_probe_crash_keeps_a_secure_address_failure(world, monkeypatch, probe):
    _registering(world)
    probe.answers = [RuntimeError("boom")]
    row = run_secure(world, monkeypatch)
    assert row["result"] == "fail" and "name-service probe failed (RuntimeError)" in row["detail"]
    assert "NAME-SERVICE" not in results(world)


def test_name_service_check_loads_by_path_without_network(monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("loading must not open a request")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    mod = smoke._load_name_service_check()
    assert mod.DEFAULT_URL == "https://dns.homes.lumogis.app" and callable(mod.check)
    assert mod.classify(400, b'{"error":"bad_input"}')[0] == 0


def test_name_service_probe_url_precedence(world, monkeypatch, probe):
    monkeypatch.setenv("LUMOGIS_HOME_DNS_URL", "http://127.0.0.1:9")
    smoke.probe_name_service("v", "https://core.example")
    smoke.probe_name_service("v", "")
    monkeypatch.delenv("LUMOGIS_HOME_DNS_URL")
    smoke.probe_name_service("v", "")
    assert [u for _, u in probe.calls] == [
        "https://core.example",
        "http://127.0.0.1:9",
        "https://dns.homes.lumogis.app",
    ]
    probe.calls.clear()
    _set_core_env(world, "LUMOGIS_HOME_DNS_URL=https://core.example")
    _registering(world)
    run_secure(world, monkeypatch)
    assert probe.calls[0][1] == "https://core.example"


def test_secure_flow_probe_url_follows_compose_precedence(world, monkeypatch, probe):
    # VERIFY-PLAN: the implementation reads the runner's env before the install's .env, because
    # docker-compose.yml interpolates ${LUMOGIS_HOME_DNS_URL} from the shell first; pin that order.
    _set_core_env(world, "LUMOGIS_HOME_DNS_URL=https://core.example")
    monkeypatch.setenv("LUMOGIS_HOME_DNS_URL", "https://runner.example")
    _registering(world)
    run_secure(world, monkeypatch)
    assert probe.calls[0][1] == "https://runner.example"


# ---- web search (LUM-56) -----------------------------------------------------------


def websearch_routes(
    w: World, *, enable=(202, {"state": "starting"}), states=("starting", "on"), config_written=True
):
    seq = list(states)

    def status(_q):
        state = seq.pop(0) if len(seq) > 1 else seq[0]
        return 200, {"state": state, "failed_code": None, "config_written": config_written}

    w.core.routes[("GET", "/api/v1/admin/web-search")] = status
    w.core.routes[("POST", "/api/v1/admin/web-search/enable")] = lambda q: enable
    w.core.routes[("POST", "/api/v1/admin/web-search/disable")] = lambda q: (
        202,
        {"state": "stopping"},
    )


def _with_searxng(w: World) -> None:
    compose = w.files / "docker-compose.yml"
    compose.write_text(compose.read_text() + "\n  searxng:\n    image: x\n", encoding="utf-8")


# ---- text cleaner (LUM-1128) ---------------------------------------------------------


def cleaner_routes(w: World, states, *, block=None):
    seq = list(states)

    def status(_q):
        state = seq.pop(0) if len(seq) > 1 else seq[0]
        return 200, {
            "state": state,
            "failed_code": None,
            "turn_on": {"available": block is None, "block": block},
        }

    path = "/api/v1/admin/text-cleaner"
    w.core.routes[("GET", path)] = status
    w.core.routes[("POST", path + "/enable")] = lambda q: (202, {"state": "starting"})
    w.core.routes[("POST", path + "/disable")] = lambda q: (202, {"state": "stopping"})


@pytest.mark.parametrize("said,passes", [("FOUND\n", True), ("MISSED\n", False), ("", False)])
def test_cleaner_on_wants_the_made_up_name_found(tmp_path, monkeypatch, said, passes):
    w = graph_world(tmp_path, monkeypatch)
    try:
        cleaner_routes(w, ["off", "starting", "on"])
        ctx = started_graph_ctx(w)
        asked = []

        def fake_exec(service, *argv, timeout=120):
            asked.append((service, argv[:2]))
            return subprocess.CompletedProcess(argv, 0, said, "")

        monkeypatch.setattr(ctx.compose, "exec", fake_exec)
        if passes:
            assert smoke.cleaner_on(ctx).startswith("text cleaner on")
        else:
            with pytest.raises(smoke.CheckFailed, match="made-up name"):
                smoke.cleaner_on(ctx)
        assert asked == [("orchestrator", ("python", "-c"))]
    finally:
        w.close()


def test_cleaner_probe_speaks_the_real_interface(monkeypatch, capsys):
    from ports.text_cleaner import CleanItem

    import config

    class Cleaner:
        def find(self, text, *, names=(), terms=(), language="auto"):
            start = text.index("Marta Lindqvist")
            return (CleanItem(start, start + 15, "PERSON", False),)

    monkeypatch.setattr(config, "get_text_cleaner", Cleaner)
    exec(smoke._CLEANER_PROBE, {})
    assert capsys.readouterr().out == "FOUND\n"


def test_cleaner_failure_and_too_little_memory(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        ctx = started_graph_ctx(w)
        cleaner_routes(w, ["off", "start_failed"])
        with pytest.raises(smoke.CheckFailed, match="start_failed"):
            smoke.cleaner_on(ctx)
        cleaner_routes(w, ["off"], block="low_memory")
        with pytest.raises(smoke.NotApplicable, match="14 GB"):
            smoke.cleaner_on(ctx)
        cleaner_routes(w, ["stopping", "off"])
        assert smoke.cleaner_off(ctx).startswith("text cleaner off")
    finally:
        w.close()


def test_cleaner_ids_are_planned_and_not_required():
    assert {"CLEANER-ON", "CLEANER-OFF"} <= set(smoke.PLANNED["graph"])
    assert {"CLEANER-ON", "CLEANER-OFF"} <= smoke.NOT_REQUIRED


def test_websearch_ids_are_planned_and_not_required():
    assert {"WEBSEARCH-ON", "WEBSEARCH-OFF"} <= set(smoke.PLANNED["graph"])
    assert {"WEBSEARCH-ON", "WEBSEARCH-OFF"} <= smoke.NOT_REQUIRED


def test_websearch_on_posts_confirm_and_waits_for_the_settings_file(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        _with_searxng(w)
        websearch_routes(w)
        ctx = started_graph_ctx(w)
        (w.work / ".env").open("a").write("COMPOSE_PROFILES=stt,websearch\n")
        assert smoke.websearch_on(ctx).startswith("web search on")
        enable = next(r for r in w.core.requests if r["path"].endswith("/web-search/enable"))
        assert json.loads(enable["body"]) == {"confirm": True}
    finally:
        w.close()


def test_websearch_on_fails_when_the_settings_file_is_never_written(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        _with_searxng(w)
        websearch_routes(w, config_written=False)
        ctx = started_graph_ctx(w)
        with pytest.raises(Exception):  # the wait runs out (fake time): never "on"
            smoke.websearch_on(ctx)
    finally:
        w.close()


def test_websearch_on_refusal_is_a_failure(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        _with_searxng(w)
        websearch_routes(w, enable=(409, {"detail": "busy"}))
        ctx = started_graph_ctx(w)
        with pytest.raises(smoke.CheckFailed, match="answered 409"):
            smoke.websearch_on(ctx)
    finally:
        w.close()


def test_websearch_na_without_searxng_in_the_staged_compose(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        ctx = started_graph_ctx(w)
        with pytest.raises(smoke.NotApplicable):
            smoke.websearch_on(ctx)
    finally:
        w.close()


def test_websearch_off_waits_for_off(tmp_path, monkeypatch):
    w = graph_world(tmp_path, monkeypatch)
    try:
        websearch_routes(w, states=("stopping", "off"))
        ctx = started_graph_ctx(w)
        assert smoke.websearch_off(ctx) == "web search off; services healthy"
    finally:
        w.close()


# ---- the stand-in for Ollama (standin_ollama.py), run as the process it is

standin = _load("standin_ollama", _STANDIN)


class _Upstream:
    """The real Ollama's shapes for what the stand-in passes on."""

    def __init__(self) -> None:
        self.core = fakes.FakeCore()
        embed = {"model": "nomic-embed-text:latest", "embeddings": [[0.5, 0.25]]}
        llama = {"name": "qwen3:8b", "model": "qwen3:8b"}
        routes = self.core.routes
        routes[("GET", "/api/version")] = lambda q: (200, {"version": "0.40.25"})
        routes[("GET", "/api/tags")] = lambda q: (200, {"models": [llama]})
        routes[("GET", "/api/ps")] = lambda q: (200, {"models": []})
        routes[("POST", "/api/embed")] = lambda q: (200, embed)
        # Ollama 404s a model it does not have; Gemma must never reach this.
        routes[("POST", "/api/show")] = lambda q: (404, {"error": "model not found"})

    def bodies(self, path: str) -> list[dict]:
        return [json.loads(r["body"]) for r in self.core.requests if r["path"] == path]


@pytest.fixture
def standin_url(monkeypatch):
    import ollama_client

    upstream = _Upstream()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    # Keep the runner's environment: a CI-installed Python needs LD_LIBRARY_PATH to start.
    env = {**os.environ, "STANDIN_PORT": str(port), "STANDIN_UPSTREAM": upstream.core.url}
    proc = subprocess.Popen([sys.executable, str(_STANDIN)], env=env)
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(200):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            assert proc.poll() is None, "the stand-in did not start"
            time.sleep(0.05)
        monkeypatch.setattr(ollama_client, "_OLLAMA_URL", url)
        ollama_client.clear_capabilities_cache()
        yield url, upstream
    finally:
        proc.terminate()
        proc.wait(10)
        upstream.core.close()
        ollama_client.clear_capabilities_cache()


def test_the_standins_tag_is_the_standard_models():
    import yaml

    models = yaml.safe_load((_ROOT / "config/models.yaml").read_text())["models"]
    assert models[smoke.STANDIN_MODEL]["model"] == standin.GEMMA_TAG
    assert smoke.STANDIN_ENV["OLLAMA_EXTRA_MODELS"] == standin.GEMMA_TAG


def test_standin_lists_shows_pulls_and_warms_gemma_for_core(standin_url):
    import ollama_client

    url, upstream = standin_url
    names = [m["name"] for m in ollama_client.installed_models()]
    assert names == ["qwen3:8b", standin.GEMMA_TAG]
    assert ollama_client.model_present(standin.GEMMA_TAG) is True
    assert ollama_client.show_capabilities(standin.GEMMA_TAG) >= {"completion", "tools"}
    ollama_client.pull_model(standin.GEMMA_TAG)
    steps = list(ollama_client.iter_pull_progress(standin.GEMMA_TAG))
    assert [s["status"] for s in steps] == ["success"]
    ollama_client.warm_up(standin.GEMMA_TAG, f"{url}/v1")
    assert ollama_client.loaded_vram_bytes(standin.GEMMA_TAG) > 4 << 30
    assert ollama_client.is_loaded(standin.GEMMA_TAG, f"{url}/v1")
    # None of the Gemma calls reached Ollama: a passed-on show would start the download.
    assert upstream.bodies("/api/show") == []
    assert "/api/pull" not in upstream.core.paths() and "/api/chat" not in upstream.core.paths()


def test_standin_passes_everything_else_on(standin_url):
    import httpx
    import ollama_client

    url, upstream = standin_url
    body = {"model": "nomic-embed-text", "input": ["a"]}
    r = httpx.post(f"{url}/api/embed", json=body)
    assert r.json()["embeddings"] == [[0.5, 0.25]]
    assert upstream.bodies("/api/embed") == [body]
    assert ollama_client.model_present("qwen3:8b") is False  # Ollama's own 404
    assert httpx.get(f"{url}/api/version").json() == {"version": "0.40.25"}


def test_standin_says_so_when_ollama_is_away(standin_url):
    import httpx
    import ollama_client

    url, upstream = standin_url
    upstream.core.close()
    with pytest.raises(httpx.HTTPStatusError):
        ollama_client.installed_models()
    assert httpx.post(f"{url}/api/embed", json={"model": "x"}).status_code == 502


def test_standin_answers_the_real_openai_adapter(standin_url):
    from adapters.openai_llm import OpenAILLM

    url, _ = standin_url
    llm = OpenAILLM(model=standin.GEMMA_TAG, base_url=f"{url}/v1", is_ollama=True)
    ask = [{"role": "user", "content": "Reply with the single word: ready " * 200}]
    reply = llm.chat(ask)
    assert (reply.text, reply.stop_reason, reply.tool_calls) == ("ready", "stop", [])
    events = list(llm.chat_stream(ask))
    assert "".join(e.content for e in events if e.type == "text") == "ready"
    assert events[-1].type == "end"


def test_standin_gives_core_the_entities_of_the_fixture(standin_url, monkeypatch):
    """Core's own extraction and quality gate, so GRAPH-ENTITIES has something to store."""
    from adapters.openai_llm import OpenAILLM

    import config
    from services import entities
    from services import entity_quality

    url, _ = standin_url
    llm = OpenAILLM(model=standin.GEMMA_TAG, base_url=f"{url}/v1", is_ollama=True)
    monkeypatch.setattr(entities, "entity_extraction_model", lambda user_id: "gemma-standard")
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **k: llm)
    text = (_SCRIPT.parent / "fixtures" / "smoke-document.txt").read_text()
    found = entities.extract_entities(text, user_id="default", strict=True)
    assert [e.name for e in found] == [e["name"] for e in standin.ENTITIES]
    assert all(e.name in text for e in found)
    kept, discarded = entity_quality.score_and_filter_entities(found, "default")
    assert (len(kept), discarded) == (len(found), 0)


def test_a_release_with_the_small_model_can_still_be_rehearsed(world):
    """A published 0.18.x has a chat model on a runner: neither check applies to it."""
    world.no_local_model = None
    smoke.suite_install(world.ctx(expect="signin"))
    res = results(world)
    assert res["SETUP-CLAIM"]["result"] == "pass", res["SETUP-CLAIM"]["detail"]
    assert res["MS-005"]["result"] == "na", res["MS-005"]["detail"]


def test_the_release_workflows_expect_no_small_model():
    root = _SCRIPT.parents[3] / ".github" / "workflows"
    for name, times in (("release-assets.yml", 1), ("release-smoke.yml", 2)):
        text = (root / name).read_text(encoding="utf-8")
        assert text.count("stt,signin,graph-switch,gpu-file,no-small-model") == times, name
    assert (
        "no-small-model"
        in smoke.build_parser()
        .parse_args(
            ["install", "--files-dir", "f", "--version", "1.0.0", "--arch", "amd64", "--out", "o"]
        )
        .expect
    )
