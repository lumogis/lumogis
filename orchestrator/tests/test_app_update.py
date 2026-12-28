# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``services/app_update.py`` — eligibility, manifest, run record, audit (LUM-1088).

The collaborators are real where they are Core's own (``graph_toggle.install_kind``,
``host_env``, ``backup_status.backups_enabled``, the ``app_settings`` helpers over an
in-memory store) and faked only at the process boundary: GitHub (the release
payload and the manifest download) and stack-control's HTTP answer. The fake
``stack_control.post`` fails the way the real client does: ``httpx.ConnectError``
when nothing is listening, ``httpx.ReadTimeout`` when the answer is lost, and a
``httpx.Response`` otherwise.

Gap (see the plan's testing strategy): nothing here proves the updater itself; the
shell tests and the live proof do.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path

import httpx
import pytest
from tests.test_graph_toggle import FakeSettingsStore

import config
from services import app_update
from services import backup_status
from services import graph_toggle
from services import host_env
from services import stack_control
from services import update_check

FP = "0123456789abcdef"
SECRET = "SENTINEL-restart-secret-0123456789"
TAG_URL = "https://github.com/lumogis/lumogis/releases/download/v0.18.0/update-manifest.json"


def good_manifest(**over) -> dict:
    m = {
        "schema": 1,
        "version": "0.18.0",
        "compose_fingerprint": FP,
        "min_in_app_from": "0.17.0",
        "health_timeout_sec": 600,
        "manual_steps": [],
    }
    m.update(over)
    return m


def release_payload(**over) -> dict:
    p = {
        "tag_name": "v0.18.0",
        "html_url": "https://github.com/lumogis/lumogis/releases/tag/v0.18.0",
        "body": "Notes line\n\nRelease checks: ci green",
        "assets": [{"name": "update-manifest.json", "browser_download_url": TAG_URL}],
    }
    p.update(over)
    return p


class Env:
    """A release install in a temp folder with GitHub and stack-control faked."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.mp = monkeypatch
        self.project = tmp_path
        self.state = tmp_path / ".lumogis-state"
        self.store = FakeSettingsStore()
        self.audits: list = []
        self.payload: dict | None = release_payload()
        self.manifest: dict = good_manifest()
        self.manifest_fetches: list[str] = []
        self.manifest_error: Exception | None = None
        self.posts: list[dict] = []
        self.post_effect = lambda body: httpx.Response(
            200, json={"ok": True, "code": "started", "run_id": body["run_id"]}
        )
        self.order: list[str] = []
        (tmp_path / "docker-compose.yml").write_text(
            f"# lumogis-compose: {FP}\nservices:\n  orchestrator:\n    image: x\n"
            "  lumogis-stt:\n    image: ghcr.io/speaches-ai/speaches:1@sha256:" + "a" * 64 + "\n",
            encoding="utf-8",
        )
        (tmp_path / ".env").write_text(f"RESTART_SECRET={SECRET}\n", encoding="utf-8")
        monkeypatch.setattr(app_update, "PROJECT", tmp_path)
        monkeypatch.setattr(app_update, "CORE_VERSION", "0.17.0")
        monkeypatch.setattr(host_env, "ENV_PATH", tmp_path / ".env")
        monkeypatch.setenv("AUTH_ENABLED", "true")
        monkeypatch.setenv("BACKUP_ENABLED", "true")
        monkeypatch.setitem(config._instances, "metadata_store", self.store)
        graph_toggle._reset_caches_for_tests()
        app_update._clear_caches_for_tests()
        monkeypatch.setattr(graph_toggle, "stack_control_reachable", lambda: True)
        monkeypatch.setattr(update_check, "latest_release_payload", lambda: self.payload)
        monkeypatch.setattr(app_update, "fetch_manifest", self._fetch)
        monkeypatch.setattr(stack_control, "post", self._post)
        monkeypatch.setattr("actions.audit.write_audit", self._write_audit)

    # -- fakes
    def _fetch(self, url: str) -> dict:
        self.manifest_fetches.append(url)
        if self.manifest_error is not None:
            raise self.manifest_error
        return self.manifest

    def _post(self, path, *, json=None, timeout):
        # Order proof: by the time stack-control is called, the record and the
        # ``started`` audit row exist, and so does the state folder.
        self.order.append(
            "post:"
            + ("record" if self.store.data.get(app_update.KEY_RUN_ID) == json["run_id"] else "NO")
            + (":audit" if self.audit_names() == ["lumogis_update.started"] else ":NOAUDIT")
            + (":dir" if self.state.is_dir() else ":NODIR")
        )
        self.posts.append({"path": path, "json": json, "timeout": timeout})
        return self.post_effect(json)

    def _write_audit(self, entry, reverse_token=None):
        self.audits.append(entry)

    # -- helpers
    def audit_names(self) -> list[str]:
        return [a.action_name for a in self.audits]

    def write_override(self, text: str) -> None:
        (self.project / "docker-compose.override.yml").write_text(text, encoding="utf-8")

    def write_env(self, text: str) -> None:
        (self.project / ".env").write_text(f"RESTART_SECRET={SECRET}\n{text}", encoding="utf-8")

    def record(self, run_id: str, *, age_sec: float = 5, target: str = "0.18.0") -> None:
        started = datetime.now(timezone.utc) - timedelta(seconds=age_sec)
        self.store.data.update(
            {
                app_update.KEY_RUN_ID: run_id,
                app_update.KEY_STARTED: started.isoformat(),
                app_update.KEY_TARGET: target,
            }
        )

    def status(self, run_id: str, **over) -> None:
        self.state.mkdir(exist_ok=True)
        data = {
            "schema": 1,
            "run_id": run_id,
            "from_version": "0.17.0",
            "target_version": "0.18.0",
            "phase": "downloading",
            "result": None,
            "code": None,
            "snapshot_id": None,
            "safety_snapshot_id": None,
            "restored": False,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "finished_at": None,
            "health_timeout_sec": 600,
            "log_file": f"update-{run_id}.log",
        }
        data.update(over)
        (self.state / app_update.STATUS_FILE_NAME).write_text(json.dumps(data), encoding="utf-8")

    def heartbeat(self, age_sec: float = 0) -> None:
        self.state.mkdir(exist_ok=True)
        path = self.state / app_update.HEARTBEAT_FILE_NAME
        path.write_text("x", encoding="utf-8")
        t = time.time() - age_sec
        os.utime(path, (t, t))


@pytest.fixture
def env(tmp_path, monkeypatch) -> Env:
    return Env(tmp_path, monkeypatch)


RID = "0123456789abcdef"


# ------------------------------------------------------------------ eligibility


def test_eligible_release_install_can_update(env) -> None:
    st = app_update.build_state()
    assert st.can_update is True
    assert st.refusal is None
    assert st.latest_version == "0.18.0"
    assert st.current_version == "0.17.0"


def test_v_prefixed_tag_normalised(env) -> None:
    st = app_update.build_state()
    assert st.latest_version == "0.18.0"  # tag was "v0.18.0"
    assert st.can_update is True


def test_check_off_or_no_update_gives_no_refusal_and_no_manifest_fetch(env) -> None:
    env.payload = None  # check disabled / lookup failed
    st = app_update.build_state()
    assert (st.can_update, st.refusal, st.latest_version) == (False, None, None)
    env.payload = release_payload(tag_name="v0.17.0")  # up to date
    st = app_update.build_state()
    assert (st.can_update, st.refusal) == (False, None)
    assert env.manifest_fetches == []


def test_notes_strip_release_checks_line(env) -> None:
    st = app_update.build_state()
    assert st.notes_markdown == "Notes line"
    assert st.notes_truncated is False


def test_notes_truncated_at_cap(env) -> None:
    env.payload = release_payload(body="x" * (app_update.NOTES_MAX_CHARS + 50))
    st = app_update.build_state()
    assert st.notes_truncated is True
    assert len(st.notes_markdown) == app_update.NOTES_MAX_CHARS


def _refusal(env) -> str | None:
    st = app_update.build_state()
    assert st.can_update is False or st.refusal is None
    return st.refusal.code if st.refusal else None


def test_checkout_refuses(env) -> None:
    (env.project / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    assert _refusal(env) == "checkout"


def test_install_unknown_refuses(env) -> None:
    (env.project / "docker-compose.yml").unlink()
    assert _refusal(env) == "install_unknown"


def test_auth_off_refuses(env, monkeypatch) -> None:
    monkeypatch.setenv("AUTH_ENABLED", "false")
    assert _refusal(env) == "auth_off"


@pytest.mark.parametrize("value", ["0.17.0", "dev", "0.17"])
def test_pinned_version_refuses(env, value) -> None:
    env.write_env(f"LUMOGIS_VERSION={value}\n")
    assert _refusal(env) == "version_pinned"


@pytest.mark.parametrize("env_text", ["", "LUMOGIS_VERSION=release\n", "LUMOGIS_VERSION=\n"])
def test_release_version_or_absent_is_fine(env, env_text) -> None:
    env.write_env(env_text)
    assert _refusal(env) is None


@pytest.mark.parametrize(
    "image",
    ["ghcr.io/lumogis/lumogis-web:0.16.0", "ghcr.io/lumogis/lumogis-web@sha256:" + "b" * 64],
)
def test_image_pin_in_override_refuses(env, image) -> None:
    env.write_override(f"services:\n  lumogis-web:\n    image: {image}\n")
    assert _refusal(env) == "image_pinned"


def test_release_compose_stt_digest_does_not_refuse(env) -> None:
    # The base file has a digest-pinned STT image and no override.
    assert _refusal(env) is None
    env.write_env("COMPOSE_FILE=docker-compose.yml\n")
    assert _refusal(env) is None


def test_override_of_non_lumogis_image_does_not_refuse(env) -> None:
    env.write_override("services:\n  postgres:\n    image: postgres:16.8\n")
    assert _refusal(env) is None


def test_compose_file_entry_outside_project_ignored(env, tmp_path_factory) -> None:
    outside = tmp_path_factory.mktemp("elsewhere") / "pin.yml"
    outside.write_text("services:\n  orchestrator:\n    image: pinned\n", encoding="utf-8")
    env.write_env(f"COMPOSE_FILE=docker-compose.yml:{outside}\n")
    assert _refusal(env) is None
    # Inside the folder, the same entry refuses.
    (env.project / "extra.yml").write_text(outside.read_text(), encoding="utf-8")
    env.write_env("COMPOSE_FILE=docker-compose.yml:extra.yml\n")
    assert _refusal(env) == "image_pinned"


def test_override_include_or_extends_refuses(env) -> None:
    env.write_override("include:\n  - other.yml\n")
    assert _refusal(env) == "image_pinned"
    env.write_override("services:\n  orchestrator:\n    extends:\n      file: x.yml\n")
    assert _refusal(env) == "image_pinned"
    env.write_override("services:\n  mine:\n    extends:\n      file: x.yml\n")
    assert _refusal(env) is None


def test_backups_off_uses_backup_status_helper(env, monkeypatch) -> None:
    monkeypatch.setenv("BACKUP_ENABLED", "off")
    assert backup_status.backups_enabled() is False
    assert _refusal(env) == "backups_off"


def test_graph_busy_refuses_inside_the_window(env) -> None:
    env.store.data.update(
        {
            graph_toggle.KEY_OP: "start",
            graph_toggle.KEY_STARTED: datetime.now(timezone.utc).isoformat(),
        }
    )
    assert _refusal(env) == "graph_busy"


@pytest.mark.parametrize("op", ["start", "stop"])
def test_a_finished_graph_switch_does_not_refuse(env, monkeypatch, op) -> None:
    """Core's own recreate ends the switch; the rest of the window is no reason to wait."""
    started = datetime.now(timezone.utc) - timedelta(minutes=2)
    env.store.data.update({graph_toggle.KEY_OP: op, graph_toggle.KEY_STARTED: started.isoformat()})
    monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", started - timedelta(hours=1))
    assert _refusal(env) == "graph_busy"
    monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", started + timedelta(minutes=1))
    assert _refusal(env) is None


@pytest.mark.parametrize("part", ["web_search", "text_cleaner"])
def test_another_part_changing_refuses_with_its_own_code(env, part) -> None:
    env.store.data.update(
        {
            f"{part}_toggle_op": "start",
            f"{part}_toggle_started_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    assert _refusal(env) == "part_busy"


def test_no_stack_control_refuses(env, monkeypatch) -> None:
    monkeypatch.setattr(graph_toggle, "stack_control_reachable", lambda: False)
    assert _refusal(env) == "no_stack_control"


def test_no_manifest_refuses(env) -> None:
    env.payload = release_payload(assets=[])
    assert _refusal(env) == "no_manifest"


def test_manifest_asset_on_the_wrong_host_is_invalid(env) -> None:
    bad = "https://evil.example/lumogis/lumogis/releases/download/v0.18.0/update-manifest.json"
    env.payload = release_payload(
        assets=[{"name": "update-manifest.json", "browser_download_url": bad}]
    )
    assert _refusal(env) == "manifest_invalid"
    assert env.manifest_fetches == []


def test_manifest_asset_over_http_is_invalid(env) -> None:
    env.payload = release_payload(
        assets=[
            {
                "name": "update-manifest.json",
                "browser_download_url": TAG_URL.replace("https:", "http:"),
            }
        ]
    )
    assert _refusal(env) == "manifest_invalid"


def test_manifest_fetch_timeout_is_unavailable_and_cached(env) -> None:
    env.manifest_error = httpx.ReadTimeout("slow")
    assert _refusal(env) == "manifest_unavailable"
    assert _refusal(env) == "manifest_unavailable"
    assert len(env.manifest_fetches) == 1  # failure cached for 5 minutes


def test_manifest_success_is_cached(env) -> None:
    _refusal(env)
    _refusal(env)
    assert len(env.manifest_fetches) == 1


def test_manifest_fetch_single_flight(env) -> None:
    gate = threading.Event()
    real = env._fetch

    def slow(url):
        gate.wait(2)
        return real(url)

    env.mp.setattr(app_update, "fetch_manifest", slow)
    results: list = []
    threads = [
        threading.Thread(target=lambda: results.append(app_update.build_state().can_update))
        for _ in range(2)
    ]
    for t in threads:
        t.start()
    time.sleep(0.1)
    gate.set()
    for t in threads:
        t.join(5)
    assert results == [True, True]
    assert len(env.manifest_fetches) == 1


@pytest.mark.parametrize(
    "manifest",
    [
        good_manifest(schema=2),
        good_manifest(extra=1),
        good_manifest(version="0.18.1"),  # does not equal the release tag
        good_manifest(compose_fingerprint="XYZ"),
        good_manifest(min_in_app_from="0.19.0"),
        good_manifest(min_in_app_from="v0.17.0"),
        good_manifest(health_timeout_sec=60),
        good_manifest(health_timeout_sec=True),
        good_manifest(manual_steps=[{"id": "a"}]),
        good_manifest(manual_steps="no"),
        [],
    ],
)
def test_malformed_manifest_is_invalid(env, manifest) -> None:
    env.manifest = manifest
    assert _refusal(env) == "manifest_invalid"


def _step(**over) -> dict:
    s = {
        "id": "stt-env-keys",
        "introduced_in": "0.18.0",
        "text": "Add the two new STT keys to .env.",
        "doc": "https://github.com/lumogis/lumogis/blob/v0.18.0/docs/deployment/upgrading.md#x",
    }
    s.update(over)
    return s


@pytest.mark.parametrize(
    "step",
    [
        _step(doc="https://evil.example/lumogis/lumogis/x"),
        _step(doc="http://github.com/lumogis/lumogis/x"),
        _step(doc="https://github.com/other/repo/x"),
        _step(introduced_in="0.19.0"),
        _step(text=""),
        _step(text="x" * 401),
        _step(id="Bad Id"),
    ],
)
def test_manifest_step_rules_are_revalidated(env, step) -> None:
    env.manifest = good_manifest(manual_steps=[step])
    assert _refusal(env) == "manifest_invalid"


def test_duplicate_step_ids_are_invalid(env) -> None:
    env.manifest = good_manifest(manual_steps=[_step(), _step()])
    assert _refusal(env) == "manifest_invalid"


def test_manifest_too_large_or_not_json_is_invalid(env) -> None:
    env.manifest_error = ValueError("manifest too large")
    assert _refusal(env) == "manifest_invalid"


def test_too_old_refuses_with_min_version(env) -> None:
    env.manifest = good_manifest(min_in_app_from="0.18.0")
    st = app_update.build_state()
    assert st.refusal.code == "too_old"
    assert st.refusal.min_version == "0.18.0"


def test_manual_steps_applied_by_introduced_in_window(env) -> None:
    env.payload = release_payload(
        tag_name="v0.20.0",
        assets=[
            {
                "name": "update-manifest.json",
                "browser_download_url": TAG_URL.replace("v0.18.0", "v0.20.0"),
            }
        ],
    )
    env.manifest = good_manifest(
        version="0.20.0",
        manual_steps=[
            _step(id="old", introduced_in="0.17.0"),  # current is 0.17.0: already there
            _step(id="mid", introduced_in="0.19.0"),
            _step(id="future", introduced_in="0.20.0"),  # == target: applies
        ],
    )
    st = app_update.build_state()
    assert st.refusal.code == "manual_steps"
    assert [s.id for s in st.refusal.manual_steps] == ["mid", "future"]
    env.manifest = good_manifest(
        version="0.20.0", manual_steps=[_step(id="old", introduced_in="0.17.0")]
    )
    app_update._clear_caches_for_tests()
    assert app_update.build_state().refusal is None


def test_compose_changed_refuses(env) -> None:
    env.manifest = good_manifest(compose_fingerprint="f" * 16)
    assert _refusal(env) == "compose_changed"


def test_refusals_come_in_the_documented_order(env, monkeypatch) -> None:
    # Everything is wrong at once; peel one cause at a time, in order.
    env.payload = release_payload(assets=[])
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("BACKUP_ENABLED", "false")
    env.write_env("LUMOGIS_VERSION=0.17.0\n")
    env.write_override("services:\n  orchestrator:\n    image: x\n")
    monkeypatch.setattr(graph_toggle, "stack_control_reachable", lambda: False)
    (env.project / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    seen = [_refusal(env)]
    (env.project / "docker-compose.yml").write_text(f"# lumogis-compose: {FP}\n", encoding="utf-8")
    seen.append(_refusal(env))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    seen.append(_refusal(env))
    env.write_env("")
    seen.append(_refusal(env))
    env.write_override("")
    seen.append(_refusal(env))
    monkeypatch.setenv("BACKUP_ENABLED", "true")
    seen.append(_refusal(env))
    monkeypatch.setattr(graph_toggle, "stack_control_reachable", lambda: True)
    seen.append(_refusal(env))
    assert seen == [
        "checkout",
        "auth_off",
        "version_pinned",
        "image_pinned",
        "backups_off",
        "no_stack_control",
        "no_manifest",
    ]


def test_manifest_not_fetched_without_update_or_after_a_local_refusal(env, monkeypatch) -> None:
    monkeypatch.setenv("AUTH_ENABLED", "false")
    app_update.build_state()
    assert env.manifest_fetches == []


# ------------------------------------------------------------------- read_run


def test_no_record_means_no_run(env) -> None:
    assert app_update.read_run() is None


def test_fresh_record_without_file_is_starting(env) -> None:
    env.record(RID, age_sec=5)
    run = app_update.read_run()
    assert (run.phase, run.result, run.derived) == ("starting", None, False)
    assert app_update.run_in_progress() is True


def test_old_record_without_file_is_launch_failed(env) -> None:
    env.record(RID, age_sec=200)
    run = app_update.read_run()
    assert (run.code, run.result, run.derived) == ("launch_failed", "failed", True)
    assert app_update.run_in_progress() is False


def test_file_of_another_run_follows_the_same_rule(env) -> None:
    env.record(RID, age_sec=200)
    env.status("ffffffffffffffff")
    assert app_update.read_run().code == "launch_failed"


def test_late_status_file_replaces_derived_launch_failed(env) -> None:
    env.record(RID, age_sec=200)
    assert app_update.read_run().derived is True
    env.status(RID, phase="downloading")
    env.heartbeat()
    run = app_update.read_run()
    assert (run.phase, run.derived, run.code) == ("downloading", False, None)


def test_running_with_a_fresh_heartbeat_passes_through(env) -> None:
    env.record(RID)
    env.status(RID, phase="backing_up", snapshot_id="20261216-214500")
    env.heartbeat(10)
    run = app_update.read_run()
    assert (run.phase, run.snapshot_id, run.code) == ("backing_up", "20261216-214500", None)


def test_running_with_a_stale_heartbeat_is_interrupted(env) -> None:
    env.record(RID)
    env.status(RID, phase="restarting")
    env.heartbeat(300)
    run = app_update.read_run()
    assert (run.code, run.phase, run.derived, run.result) == (
        "interrupted",
        "restarting",
        True,
        None,
    )
    assert app_update.run_in_progress() is False


def test_terminal_passes_through(env) -> None:
    env.record(RID)
    env.status(RID, phase="done", result="rolled_back", code="health_failed", restored=True)
    run = app_update.read_run()
    assert (run.result, run.code, run.restored) == ("rolled_back", "health_failed", True)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(phase="exploding"),
        lambda d: d.update(result="great"),
        lambda d: d.update(code="made_up_code"),
        lambda d: d.update(schema=2),
        lambda d: d.update(surprise=1),
    ],
)
def test_invalid_status_file_is_treated_as_missing(env, mutate) -> None:
    env.record(RID, age_sec=5)
    env.status(RID)
    path = env.state / app_update.STATUS_FILE_NAME
    data = json.loads(path.read_text())
    mutate(data)
    path.write_text(json.dumps(data))
    assert app_update.read_run().phase == "starting"


def test_garbage_oversized_or_unreadable_status_file_is_missing(env) -> None:
    env.record(RID, age_sec=5)
    env.state.mkdir()
    path = env.state / app_update.STATUS_FILE_NAME
    path.write_text("{not json")
    assert app_update.read_run().phase == "starting"
    path.write_text(json.dumps({"schema": 1, "pad": "x" * 20000}))
    assert app_update.read_run().phase == "starting"
    env.status(RID, phase="downloading")
    path.chmod(0o000)  # a file written 0600 by root reads as an OSError for Core
    try:
        if os.geteuid() != 0:
            assert app_update.read_run().phase == "starting"
    finally:
        path.chmod(0o644)


def test_run_display_rule(env) -> None:
    env.record(RID)
    old = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
    env.status(RID, phase="done", result="succeeded", finished_at=old)
    assert app_update.build_state().run is None
    assert app_update.read_run().result == "succeeded"  # /run always returns it
    env.status(RID, phase="done", result="rollback_failed", code="restore_failed", finished_at=old)
    assert app_update.build_state().run.result == "rollback_failed"
    env.status(RID, phase="done", result="rolled_back", code="up_failed", finished_at=old)
    assert app_update.build_state().run is None
    fresh = datetime.now(timezone.utc).isoformat()
    env.status(RID, phase="done", result="failed", code="pull_failed", finished_at=fresh)
    assert app_update.build_state().run.result == "failed"


# ---------------------------------------------------------------- unresolved run


def test_previous_run_unresolved_refuses_until_the_marker_is_removed(env) -> None:
    env.record(RID)
    env.status(RID, phase="done", result="rollback_failed", code="restore_failed")
    env.state.joinpath(app_update.MARKER_FILE_NAME).write_text("x")
    assert _refusal(env) == "previous_run_unresolved"
    env.state.joinpath(app_update.MARKER_FILE_NAME).unlink()
    assert _refusal(env) is None


def test_interrupted_after_preflight_with_marker_refuses_but_preflight_does_not(env) -> None:
    env.record(RID)
    env.heartbeat(300)
    marker = env.state / app_update.MARKER_FILE_NAME
    marker.write_text("x")
    env.status(RID, phase="restarting")
    assert _refusal(env) == "previous_run_unresolved"
    env.status(RID, phase="preflight")
    assert _refusal(env) is None


# --------------------------------------------------------------------------- start


def test_start_records_audits_and_returns_run_id(env) -> None:
    run_id = app_update.start("0.18.0", actor="admin-1")
    assert len(run_id) == 16
    assert env.order == ["post:record:audit:dir"]  # all three existed before the call
    body = env.posts[0]["json"]
    assert env.posts[0]["path"] == "/update/start"
    assert body == {"target_version": "0.18.0", "run_id": run_id, "health_timeout_sec": 600}
    assert env.store.data[app_update.KEY_RUN_ID] == run_id
    assert env.store.data[app_update.KEY_TARGET] == "0.18.0"
    assert env.audit_names() == ["lumogis_update.started"]
    assert (env.audits[0].user_id, json.loads(env.audits[0].input_summary)) == (
        "admin-1",
        {"run_id": run_id, "from": "0.17.0", "to": "0.18.0"},
    )


def test_start_passes_the_manifest_health_window(env) -> None:
    env.manifest = good_manifest(health_timeout_sec=1800)
    app_update.start("0.18.0", actor="a")
    assert env.posts[0]["json"]["health_timeout_sec"] == 1800


def test_start_creates_state_folder_with_mode_0755(env) -> None:
    app_update.start("0.18.0", actor="a")
    assert env.state.is_dir()
    assert (env.state.stat().st_mode & 0o777) == 0o755


def test_start_target_changed(env) -> None:
    with pytest.raises(app_update.TargetChanged) as exc:
        app_update.start("0.17.5", actor="a")
    assert exc.value.latest_version == "0.18.0"
    assert env.posts == []


def test_start_refused_never_calls_stack_control(env, monkeypatch) -> None:
    monkeypatch.setenv("AUTH_ENABLED", "false")
    with pytest.raises(app_update.Refused) as exc:
        app_update.start("0.18.0", actor="a")
    assert exc.value.code == "auth_off"
    assert env.posts == [] and env.audits == []


def test_start_in_progress(env) -> None:
    env.record(RID, age_sec=5)
    with pytest.raises(app_update.InProgress):
        app_update.start("0.18.0", actor="a")
    assert env.posts == []


def test_start_stack_control_busy_is_in_progress(env) -> None:
    env.post_effect = lambda body: httpx.Response(200, json={"ok": False, "code": "busy"})
    with pytest.raises(app_update.InProgress):
        app_update.start("0.18.0", actor="a")
    assert app_update.KEY_RUN_ID in env.store.data and env.store.data[app_update.KEY_RUN_ID] == ""
    assert env.audit_names() == ["lumogis_update.started", "lumogis_update.finished"]


def _raise(exc):
    def effect(body):
        raise exc

    return effect


def test_start_connect_error_restores_record(env) -> None:
    env.record("aaaaaaaaaaaaaaaa", age_sec=90000)  # an older, finished run
    env.post_effect = _raise(httpx.ConnectError("refused"))
    with pytest.raises(app_update.LaunchFailed) as exc:
        app_update.start("0.18.0", actor="a")
    assert exc.value.code == "no_stack_control"
    assert env.store.data[app_update.KEY_RUN_ID] == "aaaaaaaaaaaaaaaa"
    names = env.audit_names()
    assert names == ["lumogis_update.started", "lumogis_update.finished"]
    summary = json.loads(env.audits[1].input_summary)
    assert (summary["result"], summary["code"]) == ("failed", "no_stack_control")
    app_update.read_run()
    assert env.audit_names() == names  # a later read writes no second row


@pytest.mark.parametrize(
    ("response", "detail"),
    [
        (httpx.Response(200, json={"ok": False, "code": "image_missing"}), "image_missing"),
        (httpx.Response(500, text="boom"), None),
        (httpx.Response(404), "stack_control_outdated"),
        (httpx.Response(405), "stack_control_outdated"),
        (httpx.Response(200, text="not json"), None),
    ],
)
def test_start_launch_failed_restores_record(env, response, detail) -> None:
    env.post_effect = lambda body: response
    with pytest.raises(app_update.LaunchFailed) as exc:
        app_update.start("0.18.0", actor="a")
    assert (exc.value.code, exc.value.detail_code) == ("launch_failed", detail)
    assert env.store.data[app_update.KEY_RUN_ID] == ""
    assert env.audit_names() == ["lumogis_update.started", "lumogis_update.finished"]
    app_update.read_run()
    assert len(env.audits) == 2


def test_start_read_timeout_keeps_record(env) -> None:
    env.post_effect = _raise(httpx.ReadTimeout("lost"))
    run_id = app_update.start("0.18.0", actor="a")
    assert env.store.data[app_update.KEY_RUN_ID] == run_id
    assert env.audit_names() == ["lumogis_update.started"]  # no finished row
    assert app_update.read_run().phase == "starting"
    env.status(run_id, phase="downloading")
    env.heartbeat()
    assert app_update.read_run().phase == "downloading"


def test_double_start_second_is_in_progress(env) -> None:
    app_update.start("0.18.0", actor="a")
    with pytest.raises(app_update.InProgress):
        app_update.start("0.18.0", actor="a")
    assert len(env.posts) == 1


def test_start_state_folder_failure_writes_nothing(env) -> None:
    (env.project / ".lumogis-state").write_text("a file, not a folder")
    with pytest.raises(app_update.LaunchFailed):
        app_update.start("0.18.0", actor="a")
    assert env.store.data.get(app_update.KEY_RUN_ID, "") == ""
    assert env.audits == [] and env.posts == []


# --------------------------------------------------------------------------- audit


def test_finished_run_audited_once(env) -> None:
    env.record(RID)
    env.status(RID, phase="done", result="succeeded")
    app_update.read_run()
    app_update.read_run()
    assert env.audit_names() == ["lumogis_update.finished"]
    assert json.loads(env.audits[0].input_summary)["result"] == "succeeded"


def test_finished_run_audited_once_under_concurrent_reads(env) -> None:
    env.record(RID)
    env.status(RID, phase="done", result="succeeded")

    def slow_audit(entry, reverse_token=None):
        time.sleep(0.05)  # widens the check-then-write window the lock must close
        env.audits.append(entry)

    env.mp.setattr("actions.audit.write_audit", slow_audit)
    threads = [threading.Thread(target=app_update.read_run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert env.audit_names() == ["lumogis_update.finished"]


def test_interrupted_is_never_audited_but_a_late_success_is(env) -> None:
    env.record(RID)
    env.status(RID, phase="restarting")
    env.heartbeat(300)
    assert app_update.read_run().code == "interrupted"
    assert env.audits == []
    env.status(RID, phase="done", result="succeeded")
    app_update.read_run()
    assert env.audit_names() == ["lumogis_update.finished"]


def test_derived_launch_failed_is_never_audited(env) -> None:
    env.record(RID, age_sec=500)
    assert app_update.read_run().code == "launch_failed"
    assert env.audits == []


def test_startup_audits_finished_run_and_never_raises(env, monkeypatch) -> None:
    env.record(RID)
    env.status(RID, phase="done", result="rolled_back", code="health_failed", restored=True)
    app_update.audit_finished_run()
    assert env.audit_names() == ["lumogis_update.finished"]

    def boom(*_a, **_k):
        raise RuntimeError("store down")

    monkeypatch.setattr(config, "get_metadata_store", boom)
    # The hook in main.py wraps this in try/except; the module itself reads a dead
    # store as "no run", so it does not raise either.
    app_update.audit_finished_run()


def test_run_finished_while_core_was_down_is_audited_after_a_restore(env) -> None:
    """A rollback with restore puts the store back as it was at the snapshot, taken
    after the record and the started row were written: the run is still there."""
    run_id = app_update.start("0.18.0", actor="a")
    env.status(run_id, phase="done", result="rolled_back", code="health_failed", restored=True)
    app_update.read_run()
    assert env.audit_names() == ["lumogis_update.started", "lumogis_update.finished"]
    assert json.loads(env.audits[1].input_summary)["run_id"] == run_id


def test_audit_rows_hold_no_env_values(env) -> None:
    run_id = app_update.start("0.18.0", actor="a")
    env.status(run_id, phase="done", result="succeeded")
    app_update.read_run()
    for entry in env.audits:
        assert SECRET not in entry.input_summary + entry.result_summary
    assert set(json.loads(env.audits[0].input_summary)) == {"run_id", "from", "to"}
    assert set(json.loads(env.audits[1].input_summary)) == {
        "run_id",
        "result",
        "code",
        "from",
        "to",
        "snapshot_id",
        "restored",
    }


# --------------------------------------------------------------- neighbours


def test_is_outdated_is_the_404_405_rule() -> None:
    assert stack_control.is_outdated(httpx.Response(404)) is True
    assert stack_control.is_outdated(httpx.Response(405)) is True
    assert stack_control.is_outdated(httpx.Response(200)) is False
    assert stack_control.is_outdated(httpx.Response(500)) is False
    assert stack_control.is_outdated(httpx.Response(409)) is False


def test_home_dns_sidecar_outdated_unchanged(monkeypatch) -> None:
    from services.home_dns import service

    monkeypatch.setattr(stack_control, "get", lambda path, timeout: httpx.Response(404))
    with pytest.raises(service._Outdated):
        service._sidecar("GET", "/host-lan-address", 1.0)
    monkeypatch.setattr(stack_control, "post", lambda path, timeout: httpx.Response(405))
    with pytest.raises(service._Outdated):
        service._sidecar("POST", "/caddy/reload", 1.0)
    ok = httpx.Response(200, json={"ok": True}, request=httpx.Request("GET", "http://x"))
    monkeypatch.setattr(stack_control, "get", lambda path, timeout: ok)
    assert service._sidecar("GET", "/host-lan-address", 1.0) == {"ok": True}
    bad = httpx.Response(500, request=httpx.Request("GET", "http://x"))
    monkeypatch.setattr(stack_control, "get", lambda path, timeout: bad)
    with pytest.raises(httpx.HTTPStatusError):
        service._sidecar("GET", "/host-lan-address", 1.0)


def test_lumogis_service_set_matches_the_release_builder() -> None:
    import importlib.util

    root = Path(__file__).resolve().parents[2]
    builder = root / "scripts" / "release" / "build_release_compose.py"
    if not builder.is_file():
        pytest.skip("release builder not in this tree")
    spec = importlib.util.spec_from_file_location("_brc", builder)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert app_update.LUMOGIS_SERVICES == frozenset(mod.IMAGES)


def test_no_sql_built_with_fstrings() -> None:
    import re

    here = Path(app_update.__file__)
    route = here.parents[1] / "routes" / "api_v1" / "admin_update.py"
    pattern = re.compile(r'f".*(SELECT|INSERT|UPDATE|DELETE)')
    for path in (here, route):
        assert not pattern.search(path.read_text(encoding="utf-8")), path
