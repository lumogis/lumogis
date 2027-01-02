# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The files a household installs Lumogis from (LUM-980).

``scripts/release/build_release_compose.py`` turns the repo's docker-compose.yml
(which builds) into the release docker-compose.yml (which only pulls), and ships
``docker/release/example.env`` and the graphics card file beside it. These tests pin
that contract: nothing built, nothing read from a checkout, stack-control told where
the install folder is, and an example.env that agrees with .env.example and the entrypoint.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parent.parent.parent
_SCRIPT = _ROOT / "scripts" / "release" / "build_release_compose.py"
_EXAMPLE_ENV = _ROOT / "docker" / "release" / "example.env"
_ENV_EXAMPLE = _ROOT / ".env.example"
_ENTRYPOINT = _ROOT / "orchestrator" / "docker-entrypoint.sh"
_SETUP = _ROOT / "scripts" / "install" / "install.ps1"
_WORKFLOWS = _ROOT / ".github" / "workflows"
_HOST_DIR = "${LUMOGIS_HOST_DIR:-${PWD}}"
_SETUP_LINE = "irm https://github.com/lumogis/lumogis/releases/latest/download/install.ps1 | iex"

_spec = importlib.util.spec_from_file_location("build_release_compose", _SCRIPT)
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)

_IMAGES = {
    "orchestrator": "lumogis-orchestrator",
    "lumogis-web": "lumogis-web",
    "stack-control": "lumogis-stack-control",
    "backup": "lumogis-backup",
    "caddy": "lumogis-caddy",
}
# LUM-989: the Release file also carries these two, under the ``graph`` profile
# (test_release_compose_graph.py). A checkout still builds them from the overlays.
_GRAPH_SERVICES = {"falkordb", "lumogis-graph"}
# LUM-995: and this one, under the ``stt`` profile (test_release_compose_stt.py).
_STT_SERVICES = {"lumogis-stt"}
# LUM-56: and this one, under the ``websearch`` profile (test_release_compose_websearch.py).
_WEBSEARCH_SERVICES = {"searxng"}
# Release example.env values that differ from the first entry of the same key in
# .env.example (which is empty or commented). Each key must still appear there.
_RELEASE_ONLY_VALUES = {
    "LUMOGIS_VERSION": "release",
    "COMPOSE_PROFILES": "stt",
    "STT_BACKEND": "whisper_sidecar",
}
_BAKED = {"./postgres/init.sql", "./docker/caddy/Caddyfile", "./docker/caddy/preflight.sh"}


@pytest.fixture(autouse=True)
def _overlays_beside_compose(tmp_path):
    """The builder reads the graph overlays (LUM-989), the speech-to-text overlay
    (LUM-995) and the graphics card file next to ``--compose``."""
    for name in (
        *gen.GRAPH_OVERLAYS,
        gen.STT_OVERLAY,
        gen.WEBSEARCH_OVERLAY,
        gen.CLEANER_OVERLAY,
        gen.GPU_OVERLAY,
    ):
        shutil.copyfile(_ROOT / name, tmp_path / name)


@pytest.fixture(scope="module")
def generated(tmp_path_factory) -> tuple[Path, dict, str]:
    out = tmp_path_factory.mktemp("release")
    assert gen.main(["--version", "9.9.9", "--check", "--out", str(out)]) == 0
    text = (out / "docker-compose.yml").read_text(encoding="utf-8")
    return out, yaml.safe_load(text), text


def _bind_sources(svc: dict) -> list[str]:
    return [gen._source_and_target(v)[0] for v in svc.get("volumes") or []]


def _repo_services() -> dict:
    return yaml.safe_load((_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]


def test_release_compose_has_no_build_or_repo_mounts(generated):
    _, doc, _ = generated
    for name, svc in doc["services"].items():
        assert "build" not in svc and "pull_policy" not in svc, name
        if name in _IMAGES:
            assert svc["image"] == f"ghcr.io/lumogis/{_IMAGES[name]}:${{LUMOGIS_VERSION:-release}}"
        for source in _bind_sources(svc):
            allowed = (
                source in (".", "/var/run/docker.sock", _HOST_DIR)
                or re.fullmatch(
                    r"\$\{(WORKSPACE_HOST_DIR|FILESYSTEM_ROOT|BACKUP_HOST_DIR)(:-[^}]*)?\}", source
                )
                or "/" not in source  # named volume
            )
            assert allowed, f"{name}: unexpected bind source {source!r}"


def test_release_compose_drops_only_baked_mounts(generated):
    _, doc, _ = generated
    for name, repo_svc in _repo_services().items():
        if repo_svc.get("profiles"):
            continue
        repo_sources = _bind_sources(repo_svc)
        expected = [s for s in repo_sources if s not in _BAKED]
        if name == "stack-control":
            expected = expected + [_HOST_DIR]
        if name == "backup":
            expected = expected + ["falkordb_data"]  # LUM-989: the graph's data volume
        assert _bind_sources(doc["services"][name]) == expected, name


def test_release_compose_services_match_repo(generated):
    _, doc, _ = generated
    repo = _repo_services()
    kept = {n for n, s in repo.items() if not s.get("profiles")}
    optional = _GRAPH_SERVICES | _STT_SERVICES | _WEBSEARCH_SERVICES | {"lumogis-cleaner"}
    assert set(doc["services"]) == kept | optional
    for name, svc in doc["services"].items():
        deps = svc.get("depends_on") or {}
        assert set(deps) <= kept | optional, f"{name} depends on a dropped service"


def test_release_compose_stack_control_gets_host_dir(generated):
    _, doc, _ = generated
    sc = doc["services"]["stack-control"]
    assert sc["environment"]["HOST_PROJECT_DIR"] == _HOST_DIR
    assert sc["environment"]["COMPOSE_PROJECT_NAME"] == "${COMPOSE_PROJECT_NAME:-lumogis}"
    assert {
        "type": "bind",
        "source": _HOST_DIR,
        "target": _HOST_DIR,
        "read_only": True,
        "bind": {"create_host_path": False},
    } in sc["volumes"]


def test_release_compose_keeps_the_secure_address_volume(generated):
    """LUM-331: a two-file install gets the caddy-home volume and Core's settings."""
    _, doc, _ = generated
    assert "caddy-home" in doc["volumes"]
    orch = doc["services"]["orchestrator"]
    assert "caddy-home:/caddy-home" in orch["volumes"]
    for key in ("CADDY_HOME_DIR", "LUMOGIS_HOME_DNS_URL", "LUMOGIS_SECURE_ADDRESS_PORT"):
        assert key in orch["environment"]
    assert {
        "type": "volume",
        "source": "caddy-home",
        "target": "/etc/caddy/home.d",
        "read_only": True,
        "volume": {"nocopy": True},
    } in doc["services"]["caddy"]["volumes"]


def test_release_compose_is_deterministic_and_fingerprinted(generated, tmp_path, capsys):
    out, _, text = generated
    assert gen.main(["--version", "9.9.9", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "docker-compose.yml").read_text(encoding="utf-8") == text
    assert "# lumogis-release: 9.9.9" in text
    capsys.readouterr()
    assert gen.main(["--fingerprint-only"]) == 0
    printed = capsys.readouterr().out.strip()
    assert f"# lumogis-compose: {printed}" in text
    assert (out / "example.env").read_bytes() == _EXAMPLE_ENV.read_bytes()
    assert sorted(p.name for p in out.iterdir()) == [
        "docker-compose.gpu.yml",
        "docker-compose.yml",
        "example.env",
        "install.ps1",
        "update-manifest.json",
    ]


def test_sha256sums_lists_only_install_files():
    """The smoke downloads four files and checks SHA256SUMS against them; a fifth
    name (the update manifest) would fail every release after the one that adds it."""
    text = (_ROOT / ".github" / "workflows" / "release-assets.yml").read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if "> SHA256SUMS" in ln]
    assert len(lines) == 1, lines
    m = re.search(r"sha256sum (.+?) > SHA256SUMS", lines[0])
    assert m and m.group(1).split() == [
        "docker-compose.yml",
        "example.env",
        "docker-compose.gpu.yml",
        "image-digests.txt",
    ]


def test_card_file_is_attested_staged_and_published():
    """A listed file that is not attested, staged and uploaded never reaches a household."""
    jobs = yaml.safe_load(
        (_ROOT / ".github" / "workflows" / "release-assets.yml").read_text(encoding="utf-8")
    )["jobs"]
    path = "dist/release/docker-compose.gpu.yml"
    stage = {s.get("name", s.get("uses", "")): s for s in jobs["stage"]["steps"]}
    assert path in stage["Attest the install files"]["with"]["subject-path"].split()
    staged = next(s for n, s in stage.items() if "upload-artifact" in str(s.get("uses", n)))
    assert path in staged["with"]["path"].split()
    upload = next(
        s for s in jobs["publish"]["steps"] if s.get("name") == "Upload the files to the Release"
    )
    assert path in upload["run"].split()
    assert "gpu-file" in jobs["smoke"]["with"]["expect"].split(",")


# ---------------------------------------------------------------------------
# docker-compose.gpu.yml
# ---------------------------------------------------------------------------


def test_card_file_is_released_as_written_under_a_header(generated):
    out, _, _ = generated
    released = (out / "docker-compose.gpu.yml").read_text(encoding="utf-8")
    source = (_ROOT / "docker-compose.gpu.yml").read_text(encoding="utf-8")
    assert released == gen.GPU_HEADER + source
    assert gen.GPU_HEADER.count("\n") == 2
    assert all(line.startswith("#") for line in gen.GPU_HEADER.splitlines())


@pytest.mark.parametrize(
    "overlay, reason",
    [
        ({"services": {"ollama": {"image": "x"}}}, "must not set image"),
        ({"services": {"ollama": {"build": "."}}}, "must not set build"),
        ({"services": {"ollama": {"volumes": ["x:/x"]}}}, "must not set volumes"),
        ({"services": {"newthing": {"environment": {}}}}, "not in the release file"),
        ({"services": {}, "volumes": {"x": None}}, "top-level 'volumes'"),
    ],
)
def test_check_rejects_a_card_file_that_brings_something(tmp_path, capsys, overlay, reason):
    shutil.copyfile(_ROOT / "docker-compose.yml", tmp_path / "docker-compose.yml")
    (tmp_path / gen.GPU_OVERLAY).write_text(yaml.safe_dump(overlay), encoding="utf-8")
    argv = ["--compose", str(tmp_path / "docker-compose.yml"), "--out", str(tmp_path / "out")]
    assert gen.main([*argv, "--check"]) == 1
    assert reason in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_a_missing_card_file_stops_the_build(tmp_path, capsys):
    shutil.copyfile(_ROOT / "docker-compose.yml", tmp_path / "docker-compose.yml")
    (tmp_path / gen.GPU_OVERLAY).unlink()
    argv = ["--compose", str(tmp_path / "docker-compose.yml"), "--out", str(tmp_path / "out")]
    assert gen.main(argv) == 2
    assert gen.GPU_OVERLAY in capsys.readouterr().err


_CARD_SETTINGS = {
    "LLAMA_ARG_FIT_TARGET": "1536",
    "OLLAMA_FLASH_ATTENTION": "1",
    "OLLAMA_KV_CACHE_TYPE": "q8_0",
    "OLLAMA_KEEP_ALIVE": "30m",
}


def _config(folder: Path, *args: str) -> dict:
    """``docker compose config`` with only the folder's .env deciding the settings."""
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp")}
    res = subprocess.run(
        ["docker", "compose", *args, "config"],
        cwd=folder,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0 and "unknown command" in (res.stderr or ""):
        pytest.skip("docker compose plugin not available")
    assert res.returncode == 0, res.stderr
    return yaml.safe_load(res.stdout)["services"]


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not available")
def test_release_install_switches_the_card_on_from_env(generated, tmp_path):
    """The documented .env line, through Compose itself."""
    out, _, _ = generated
    for name in ("docker-compose.yml", "docker-compose.gpu.yml"):
        shutil.copyfile(out / name, tmp_path / name)
    env = _EXAMPLE_ENV.read_text(encoding="utf-8")
    line = "# COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml"
    assert line in env.splitlines()
    env = env.replace(line, line[2:])
    (tmp_path / ".env").write_text(env, encoding="utf-8")
    services = _config(tmp_path)
    ollama = services["ollama"]["environment"]
    assert {k: ollama.get(k) for k in _CARD_SETTINGS} == _CARD_SETTINGS
    assert ollama["OLLAMA_NO_CLOUD"] == "1"  # the base file's settings stay
    assert "OLLAMA_MAX_LOADED_MODELS" not in ollama
    assert services["ollama"]["deploy"]["resources"]["reservations"]["devices"]
    assert services["orchestrator"]["environment"]["LUMOGIS_GRAPHICS_CARD"] == "nvidia"
    assert "deploy" not in services["orchestrator"]

    (tmp_path / ".env").write_text(
        env + "\nOLLAMA_CARD_RESERVE_MB=900\nOLLAMA_KEEP_ALIVE=5m\n", encoding="utf-8"
    )
    ollama = _config(tmp_path)["ollama"]["environment"]
    assert ollama["LLAMA_ARG_FIT_TARGET"] == "900"
    assert ollama["OLLAMA_KEEP_ALIVE"] == "5m"


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not available")
def test_without_the_card_file_nothing_says_there_is_a_card(generated, tmp_path):
    out, _, _ = generated
    shutil.copyfile(out / "docker-compose.yml", tmp_path / "docker-compose.yml")
    (tmp_path / ".env").write_text(_EXAMPLE_ENV.read_text(encoding="utf-8"), encoding="utf-8")
    services = _config(tmp_path)
    assert "LUMOGIS_GRAPHICS_CARD" not in services["orchestrator"]["environment"]
    assert not set(_CARD_SETTINGS) & set(services["ollama"]["environment"])


def test_fingerprint_ignores_version_but_tracks_services():
    doc = gen.transform(yaml.safe_load((_ROOT / "docker-compose.yml").read_text(encoding="utf-8")))
    body = gen.render_body(doc)
    assert gen.render(doc, "1.0.0").split("# lumogis-compose: ")[1][:16] == gen.fingerprint(body)
    assert gen.render(doc, "2.0.0").endswith(body)
    doc["services"]["caddy"]["restart"] = "always"
    assert gen.fingerprint(gen.render_body(doc)) != gen.fingerprint(body)


@pytest.mark.parametrize(
    "source, reason",
    [
        ("./config/x.yaml", "points into the source checkout"),
        ("../elsewhere", "points into the source checkout"),
        ("/home/me/lumogis/docs", "absolute host path"),
        ("${CONFIG_DIR:-./config}", "only the data-directory variables"),
        ("${LUMOGIS_HOST_DIR}", "only the data-directory variables"),
    ],
)
def test_release_compose_rejects_repo_paths(tmp_path, capsys, source, reason):
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(
        yaml.safe_dump(
            {"services": {"orchestrator": {"build": ".", "volumes": [f"{source}:/x:ro"]}}}
        ),
        encoding="utf-8",
    )
    assert gen.main(["--compose", str(compose), "--out", str(tmp_path / "out")]) == 1
    assert reason in capsys.readouterr().err


@pytest.mark.parametrize(
    "doc, reason",
    [
        ({"services": {"a": {"image": "x", "env_file": "./config/a.env"}}}, "only .env"),
        ({"services": {"a": {"image": "x", "env_file": [{"path": "x.env"}]}}}, "only .env"),
        ({"services": {"a": {"extends": {"file": "b.yml", "service": "b"}}}}, "extends"),
        ({"services": {"a": {"image": "x"}}, "configs": {"c": {"file": "./c"}}}, "configs"),
        ({"services": {"a": {"image": "x"}}, "include": ["other.yml"]}, "include"),
    ],
)
def test_release_compose_rejects_other_checkout_files(tmp_path, capsys, doc, reason):
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(yaml.safe_dump(doc), encoding="utf-8")
    assert gen.main(["--compose", str(compose), "--out", str(tmp_path / "out")]) == 1
    assert reason in capsys.readouterr().err


def test_release_compose_rejects_built_service_without_image_name(tmp_path, capsys):
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(yaml.safe_dump({"services": {"newthing": {"build": "."}}}), encoding="utf-8")
    assert gen.main(["--compose", str(compose), "--out", str(tmp_path / "out")]) == 1
    assert "no published image name" in capsys.readouterr().err


def test_release_compose_rejects_anchors(tmp_path, capsys):
    compose = tmp_path / "docker-compose.yml"
    compose.write_text("x-common: &c {restart: always}\nservices:\n  a: *c\n", encoding="utf-8")
    assert gen.main(["--compose", str(compose), "--out", str(tmp_path / "out")]) == 1
    assert "AnchorToken" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# example.env
# ---------------------------------------------------------------------------


def _env_pairs(text: str, *, commented: bool) -> dict[str, str]:
    pairs: dict[str, str] = {}
    pattern = r"^#\s?([A-Z][A-Z0-9_]*)=(\S*)" if commented else r"^([A-Z][A-Z0-9_]*)=(\S*)"
    for line in text.splitlines():
        m = re.match(pattern, line)
        if m and m.group(1) not in pairs:
            pairs[m.group(1)] = m.group(2)
    return pairs


def test_example_env_contract():
    example = _env_pairs(_EXAMPLE_ENV.read_text(encoding="utf-8"), commented=False)
    reference_text = _ENV_EXAMPLE.read_text(encoding="utf-8")
    set_ = _env_pairs(reference_text, commented=False)
    commented = _env_pairs(reference_text, commented=True)
    for key, value in example.items():
        if key in _RELEASE_ONLY_VALUES:
            assert key in set_ or key in commented, f"{key} is not in .env.example"
            assert value == _RELEASE_ONLY_VALUES[key]
            continue
        if key in set_:
            assert value == set_[key], f"{key}: {value!r} != .env.example {set_[key]!r}"
        else:
            assert key in commented, f"{key} is not in .env.example (set or commented)"
            assert value == commented[key], f"{key}: {value!r} != .env.example # {commented[key]!r}"


def test_example_env_placeholders_match_entrypoint():
    """The entrypoint rotates exactly these placeholders; a rename would ship a shared secret."""
    entry = _ENTRYPOINT.read_text(encoding="utf-8")
    rotated = dict(re.findall(r'"([A-Z_]+_SECRET)=([^"]+)"', entry))
    example = _env_pairs(_EXAMPLE_ENV.read_text(encoding="utf-8"), commented=False)
    secrets = {k: v for k, v in example.items() if k.endswith("_SECRET")}
    assert secrets, "example.env carries no secret placeholders"
    assert secrets == {k: rotated[k] for k in secrets}, "placeholder not rotated by the entrypoint"


def test_every_unset_compose_variable_has_a_value(generated):
    """Variables the release compose uses without a default must come from example.env."""
    _, _, text = generated
    body = text.split("\nservices:", 1)[1]
    needed = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)\}", body)) - {"PWD"}
    example = _env_pairs(_EXAMPLE_ENV.read_text(encoding="utf-8"), commented=False)
    assert needed <= set(example), f"missing from example.env: {sorted(needed - set(example))}"


# ---------------------------------------------------------------------------
# The pair, through Compose itself
# ---------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not available")
def test_release_pair_resolves(generated, tmp_path):
    out, _, _ = generated
    (out / ".env").write_text(_EXAMPLE_ENV.read_text(encoding="utf-8"), encoding="utf-8")
    res = subprocess.run(
        ["docker", "compose", "config", "-q"], cwd=out, capture_output=True, text=True, check=False
    )
    if res.returncode != 0 and "unknown command" in (res.stderr or ""):
        pytest.skip("docker compose plugin not available")
    assert res.returncode == 0, res.stderr
    assert "not set" not in res.stderr, res.stderr
    policy = subprocess.run(
        [
            "python3",
            str(_ROOT / "scripts" / "check_compose_policy.py"),
            "--project-directory",
            str(out),
            "--core-file",
            str(out / "docker-compose.yml"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert policy.returncode == 0, policy.stdout + policy.stderr


def test_ghcr_overlay_covers_every_lumogis_image():
    """In a checkout the overlay pulls all five images (it uses !reset, so check the text)."""
    text = (_ROOT / "docker-compose.ghcr.yml").read_text(encoding="utf-8")
    for name, image in _IMAGES.items():
        block = (
            f"  {name}:\n"
            f"    image: ghcr.io/lumogis/{image}:${{LUMOGIS_VERSION:-${{IMAGE_TAG:-latest}}}}\n"
            "    build: !reset null\n"
            "    pull_policy: !reset null\n"
        )
        assert block in text, name


def test_release_compose_keeps_ollama_off_its_online_service(generated):
    _, doc, _ = generated
    for name, default in (
        ("OLLAMA_NO_CLOUD", "1"),
        ("LLAMA_ARG_CACHE_RAM", "1024"),
        ("LLAMA_ARG_CTX_CHECKPOINTS", "4"),
    ):
        expected = f"${{{name}:-{default}}}"
        assert doc["services"]["ollama"]["environment"][name] == expected
        assert _repo_services()["ollama"]["environment"][name] == expected
        for path in (_EXAMPLE_ENV, _ENV_EXAMPLE):
            lines = path.read_text(encoding="utf-8").splitlines()
            assert f"# {name}={default}" in lines, path.name


def test_release_compose_sets_ollama_context_length(generated):
    """LUM-974: Ollama's /v1 ignores a per-request context size, so the size is set on the
    service; the Release file carries it and both env templates document it."""
    _, doc, _ = generated
    expected = "${OLLAMA_CONTEXT_LENGTH:-8192}"
    assert doc["services"]["ollama"]["environment"]["OLLAMA_CONTEXT_LENGTH"] == expected
    assert _repo_services()["ollama"]["environment"]["OLLAMA_CONTEXT_LENGTH"] == expected
    for path in (_EXAMPLE_ENV, _ENV_EXAMPLE):
        lines = path.read_text(encoding="utf-8").splitlines()
        assert "# OLLAMA_CONTEXT_LENGTH=8192" in lines, path.name


# ---------------------------------------------------------------------------
# The Windows setup: the folder variable, the script and the line that runs it
# ---------------------------------------------------------------------------


def _stack_control(folder: Path, env_text: str, pwd: str) -> dict:
    (folder / ".env").write_text(env_text, encoding="utf-8")
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), "PWD": pwd}
    res = subprocess.run(
        ["docker", "compose", "config"],
        cwd=folder,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0 and "unknown command" in (res.stderr or ""):
        pytest.skip("docker compose plugin not available")
    assert res.returncode == 0, res.stderr
    return yaml.safe_load(res.stdout)["services"]["stack-control"]


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not available")
@pytest.mark.parametrize(
    "host_dir",
    [
        None,
        "/run/desktop/mnt/host/c/Users/Anna/Lumogis",
        "/run/desktop/mnt/host/c/Users/J\u00f6rg M/Lumogis",
    ],
)
def test_release_pair_uses_the_folder_on_linux(generated, tmp_path, host_dir):
    """Without the variable an install resolves as before; with it, to the given path."""
    out, _, _ = generated
    shutil.copyfile(out / "docker-compose.yml", tmp_path / "docker-compose.yml")
    env_text = _EXAMPLE_ENV.read_text(encoding="utf-8")
    if host_dir:
        env_text += f"\nLUMOGIS_HOST_DIR={host_dir}\n"
    service = _stack_control(tmp_path, env_text, str(tmp_path))
    expected = host_dir or str(tmp_path)
    assert service["environment"]["HOST_PROJECT_DIR"] == expected
    (mount,) = [v for v in service["volumes"] if v["target"] == expected]
    assert mount["source"] == expected and mount["type"] == "bind" and mount["read_only"]
    assert mount["bind"].get("create_host_path", False) is False


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not available")
def test_compose_file_list_with_card_and_separator(generated, tmp_path):
    """The two lines the Windows setup writes for a card, through Compose itself."""
    out, _, _ = generated
    for name in ("docker-compose.yml", "docker-compose.gpu.yml"):
        shutil.copyfile(out / name, tmp_path / name)
    env = _EXAMPLE_ENV.read_text(encoding="utf-8") + (
        "\nCOMPOSE_PATH_SEPARATOR=:\nCOMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml\n"
    )
    (tmp_path / ".env").write_text(env, encoding="utf-8")
    services = _config(tmp_path)
    assert services["orchestrator"]["environment"]["LUMOGIS_GRAPHICS_CARD"] == "nvidia"


def test_setup_script_is_published(generated):
    out, _, _ = generated
    assert (out / "install.ps1").read_bytes() == _SETUP.read_bytes()
    jobs = yaml.safe_load((_WORKFLOWS / "release-assets.yml").read_text(encoding="utf-8"))["jobs"]
    path = "dist/release/install.ps1"
    stage = {s.get("name", s.get("uses", "")): s for s in jobs["stage"]["steps"]}
    assert path in stage["Attest the install files"]["with"]["subject-path"].split()
    staged = next(s for s in jobs["stage"]["steps"] if "upload-artifact" in str(s.get("uses")))
    assert {path, "dist/release/install.sha256"} <= set(staged["with"]["path"].split())
    # Its own checksum, checked before publishing; never a line in SHA256SUMS, which the
    # release smoke holds against exactly the files it downloads.
    assert "sha256sum install.ps1 > install.sha256" in stage["Write checksums"]["run"]
    publish = {s.get("name", s.get("uses", "")): s for s in jobs["publish"]["steps"]}
    checked = publish["The files are the ones that were smoked"]["run"]
    assert "sha256sum -c install.sha256" in checked
    upload = publish["Upload the files to the Release"]["run"].split()
    assert path in upload and "dist/release/install.sha256" not in upload


def test_setup_script_rules():
    """Rules that only show on a household's computer, checked on the text."""
    raw = _SETUP.read_bytes()
    assert b"\r" not in raw, "LF line ends"
    text = raw.decode("ascii")  # Windows PowerShell 5.1 reads it in the local code page
    assert "SPDX-License-Identifier: AGPL-3.0-only" in text
    code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    for banned in (
        r"(?<![\w-])exit(?![\w-])",  # under `irm | iex` it closes the person's window
        r"Set-ExecutionPolicy",
        r"--accept-license",
        r"Invoke-Expression",
        r"(?<![\w-])iex(?![\w-])",
        r"Get-Content",
        r"Set-Content",
        r"Out-File",
        r"down['\s,]+-v",
        r"--volumes",
    ):
        assert not re.search(banned, code, re.I), banned
    assert "#Requires" not in text


@pytest.mark.parametrize("page", ["README.md", "docs/help.md", "docs/deployment/quickstart.md"])
def test_docs_do_not_offer_the_setup_line_yet(page):
    """LUM-1205: not offered until it has run on a real Windows computer."""
    assert _SETUP.name not in (_ROOT / page).read_text(encoding="utf-8"), page
    assert _SETUP_LINE.split(" | ")[0].endswith("/" + _SETUP.name)


def test_setup_script_links_lead_to_headings():
    """The script sends people who are stuck to a section; a renamed heading breaks that."""
    links = re.findall(r"Get-GuideUrl '([^']+)'", _SETUP.read_text(encoding="utf-8"))
    assert len(links) > 5
    for link in links:
        page, _, anchor = link.partition("#")
        text = (_ROOT / "docs" / page).read_text(encoding="utf-8")
        if anchor:
            headings = re.findall(r"^#{1,6} (.+?)\s*$", text, re.M)
            slugs = {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}
            assert anchor in slugs, link


def test_windows_workflow_runs_both_powershells_in_the_public_repository():
    text = (_WORKFLOWS / "windows-install.yml").read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    for each in doc["jobs"].values():
        assert each["if"] == "github.repository == 'lumogis/lumogis'"
    # The whole runs need a stand-in for docker that is a shell script.
    assert doc["jobs"]["whole-runs"]["runs-on"] == "ubuntu-latest"
    assert "Invoke-Pester" in str(doc["jobs"]["whole-runs"]["steps"])
    assert doc["permissions"] == {"contents": "read"}
    job = doc["jobs"]["pester"]
    assert job["runs-on"] == "windows-latest"
    shells = {s.get("shell") for s in job["steps"] if "Invoke-Pester" in s.get("run", "")}
    assert shells == {"powershell", "pwsh"}
