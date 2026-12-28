# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""update-manifest.json, the Release asset behind "Update now" (in-app update).

``scripts/release/update-manifest.yml`` is the maintainer-edited source;
``scripts/release/build_release_compose.py`` checks it and writes the JSON next to
the compose file with the same fingerprint function. These tests pin the contract
Core reads (schema 1) and the places the release workflow must agree with it.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parent.parent.parent
_SCRIPT = _ROOT / "scripts" / "release" / "build_release_compose.py"
_SOURCE = _ROOT / "scripts" / "release" / "update-manifest.yml"
_UPDATER = _ROOT / "scripts" / "update" / "release-update.sh"
_WORKFLOW = _ROOT / ".github" / "workflows" / "release-assets.yml"

_spec = importlib.util.spec_from_file_location("build_release_compose", _SCRIPT)
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)

_DOC = "https://github.com/lumogis/lumogis/blob/v0.18.0/docs/deployment/upgrading.md#x"


def _step(**over) -> dict:
    step = {"id": "stt-env-keys", "introduced_in": "0.18.0", "text": "Add two keys.", "doc": _DOC}
    step.update(over)
    return step


def _src(**over) -> dict:
    src = {"min_in_app_from": "0.17.0", "manual_steps": []}
    src.update(over)
    return src


@pytest.fixture(autouse=True)
def _overlays_beside_compose(tmp_path):
    for name in (*gen.GRAPH_OVERLAYS, gen.STT_OVERLAY):
        shutil.copyfile(_ROOT / name, tmp_path / name)


def _build(tmp_path: Path, src: dict | None = None, version: str = "0.18.0", *extra: str) -> int:
    source = tmp_path / "manifest-source.yml"
    source.write_text(yaml.safe_dump(src if src is not None else _src()), encoding="utf-8")
    return gen.main(
        ["--version", version, "--out", str(tmp_path / "out"), "--update-manifest", str(source)]
        + list(extra)
    )


def test_manifest_written_with_fingerprint_of_compose_body(tmp_path):
    assert _build(tmp_path, None, "0.18.0", "--check") == 0
    out = tmp_path / "out"
    manifest = json.loads((out / "update-manifest.json").read_text(encoding="utf-8"))
    compose = (out / "docker-compose.yml").read_text(encoding="utf-8")
    header_fp = re.search(r"^# lumogis-compose: (\w+)$", compose, re.M).group(1)
    assert manifest == {
        "schema": 1,
        "version": "0.18.0",
        "compose_fingerprint": header_fp,
        "min_in_app_from": "0.17.0",
        "health_timeout_sec": 600,
        "manual_steps": [],
    }
    assert re.fullmatch(r"[0-9a-f]{16}", manifest["compose_fingerprint"])


def test_manifest_carries_steps_and_timeout(tmp_path):
    assert _build(tmp_path, _src(health_timeout_sec=900, manual_steps=[_step()])) == 0
    manifest = json.loads((tmp_path / "out" / "update-manifest.json").read_text(encoding="utf-8"))
    assert manifest["health_timeout_sec"] == 900
    assert manifest["manual_steps"] == [_step()]


def test_manifest_deterministic(tmp_path):
    assert _build(tmp_path, _src(manual_steps=[_step()])) == 0
    first = (tmp_path / "out" / "update-manifest.json").read_bytes()
    assert _build(tmp_path, _src(manual_steps=[_step()])) == 0
    assert (tmp_path / "out" / "update-manifest.json").read_bytes() == first
    assert first.endswith(b"}\n")


@pytest.mark.parametrize(
    ("src", "needle"),
    [
        (_src(surprise=1), "unknown key 'surprise'"),
        (_src(min_in_app_from="0.17"), "min_in_app_from '0.17' is not X.Y.Z"),
        (_src(min_in_app_from="01.2.3"), "is not X.Y.Z"),
        (_src(min_in_app_from="0.19.0"), "is newer than the release"),
        (_src(manual_steps=[_step(introduced_in="0.19.0")]), "introduced_in 0.19.0 is newer"),
        (_src(manual_steps=[_step(introduced_in="v0.17.0")]), "is not X.Y.Z"),
        (_src(manual_steps=[_step(), _step()]), "duplicate manual step id"),
        (_src(manual_steps=[_step(id="Bad_Id")]), "id 'Bad_Id'"),
        (_src(manual_steps=[_step(doc="https://example.com/lumogis/lumogis/x")]), "doc is not"),
        (_src(manual_steps=[_step(doc="http://github.com/lumogis/lumogis/x")]), "doc is not"),
        (_src(manual_steps=[_step(doc="https://github.com/other/repo/x")]), "doc is not"),
        (_src(manual_steps=[_step(text="x" * 401)]), "text must be 1-400"),
        (_src(manual_steps=[_step(text="")]), "text must be 1-400"),
        (_src(manual_steps=[_step(text="two\nlines")]), "text must be 1-400"),
        (_src(manual_steps=[_step(extra="x")]), "unknown key 'extra'"),
        (_src(health_timeout_sec=60), "health_timeout_sec 60"),
        (_src(health_timeout_sec=4000), "health_timeout_sec 4000"),
        (_src(health_timeout_sec=True), "health_timeout_sec True"),
        (_src(manual_steps="nope"), "manual_steps is not a list"),
    ],
)
def test_check_rejects(tmp_path, capsys, src, needle):
    assert _build(tmp_path, src, "0.18.0", "--check") == 1
    err = capsys.readouterr().err
    assert needle in err, err
    assert not (tmp_path / "out" / "update-manifest.json").exists()


def test_check_accepts_equal_versions(tmp_path):
    src = _src(min_in_app_from="0.18.0", manual_steps=[_step()])
    assert _build(tmp_path, src, "0.18.0", "--check") == 0


def test_missing_source_is_io_error(tmp_path, capsys):
    rc = gen.main(
        [
            "--version",
            "0.18.0",
            "--out",
            str(tmp_path / "out"),
            "--update-manifest",
            str(tmp_path / "nope.yml"),
        ]
    )
    assert rc == 2
    assert "cannot read" in capsys.readouterr().err


def test_fingerprint_only_does_not_need_the_manifest(tmp_path, capsys):
    assert gen.main(["--fingerprint-only", "--update-manifest", str(tmp_path / "nope.yml")]) == 0
    assert re.fullmatch(r"[0-9a-f]{16}", capsys.readouterr().out.strip())


def test_source_file_in_repo_is_valid():
    """The CI gate on every dev push: a broken source is caught here, not at release time."""
    src = gen.load_update_manifest_source(_SOURCE)
    assert gen.check_update_manifest(src, "dev") == []
    version = (_ROOT / "orchestrator" / "__version__.py").read_text(encoding="utf-8")
    current = re.search(r'"(\d+\.\d+\.\d+)"', version).group(1)
    assert gen.check_update_manifest(src, current) == []


def test_source_file_has_no_tracker_ids():
    assert not re.search(r"LUM-\d+", _SOURCE.read_text(encoding="utf-8"))


def test_updater_service_list_matches_release_images():
    """The script, Core's ``image_pinned`` scan and the release builder name one set."""
    if not _UPDATER.exists():
        pytest.fail(f"{_UPDATER} does not exist yet")
    m = re.search(r'^LUMOGIS_SERVICES="([^"]+)"', _UPDATER.read_text(encoding="utf-8"), re.M)
    assert m, "release-update.sh has no LUMOGIS_SERVICES constant"
    assert set(m.group(1).split()) == set(gen.IMAGES)
    try:
        from services import app_update
    except ImportError:  # Core side not built yet
        return
    names = getattr(app_update, "LUMOGIS_SERVICES", None)
    if names is not None:
        assert set(names) == set(gen.IMAGES)


def _workflow() -> dict:
    return yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))


def test_publish_checks_manifest_sha():
    publish = _workflow()["jobs"]["publish"]["steps"]
    smoked = next(s for s in publish if s.get("name") == "The files are the ones that were smoked")
    assert "sha256sum -c update-manifest.sha256" in smoked["run"]
    upload = next(s for s in publish if s.get("name") == "Upload the files to the Release")
    assert "dist/release/update-manifest.json" in upload["run"]
    assert "update-manifest.sha256" not in upload["run"]
    assert "SHA256SUMS" in upload["run"]


def test_stage_attests_and_stages_the_manifest():
    stage = _workflow()["jobs"]["stage"]["steps"]
    attest = next(s for s in stage if str(s.get("uses", "")).startswith("actions/attest-build"))
    assert "dist/release/update-manifest.json" in attest["with"]["subject-path"]
    artifact = next(
        s for s in stage if str(s.get("uses", "")).startswith("actions/upload-artifact")
    )
    assert "dist/release/update-manifest.json" in artifact["with"]["path"]
    assert "dist/release/update-manifest.sha256" in artifact["with"]["path"]
    assert any(
        "update-manifest.json" in str(s.get("run", "")) and "jq -e" in s["run"] for s in stage
    )
