# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# ruff: noqa: E501
"""LUM-1088 — scripts/update/release-update.sh (the in-app updater) against a strict fake ``docker``.

F-tests: the real script and the real ``common.sh`` run against ``StrictFake``
(``tests/fake_docker.py``), a real-shape default Release install: the six Lumogis
services, postgres, qdrant, ollama and a running digest-pinned ``lumogis-stt``. The
fake refuses what the Docker CLI refuses (a ``docker tag`` target containing ``@``) and
exits 99 on any call the script is not supposed to make. Every test asserts the final
``update-status.json`` and the docker call log.

Known gaps (vacuous-test principle): a fake proves script logic, not Docker. The calls
that carry the design against a real daemon (Docker health status, ``ps --status
running``, ``--network none`` with the nested mount, the digest-tag refusal itself, the
detached container outliving a recreate of stack-control) are proven in the live proof
(``scripts/update/live-proof-app-update.sh``), not here. macOS / Docker Desktop is not
exercised: the updater relies on same-path bind mounts like stack-control does.

Schema-count sequences read: preflight check, ``schema_before`` (after the backup),
``schema_after`` (rollback). So ``[5, 5, 6]`` is "a migration ran".
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path

import pytest
from tests.fake_docker import _UPDATER_SH
from tests.fake_docker import FROM_V
from tests.fake_docker import TARGET_V
from tests.fake_docker import StrictFake

pytestmark = pytest.mark.skipif(
    not Path("/bin/sleep").exists() or not Path("/usr/bin/timeout").exists(),
    reason="the updater runs in the Linux stack-control image (GNU coreutils)",
)

ALL_UP_PULL_NEVER = "compose up -d --pull never"
UP_FALKORDB = "compose up -d --no-deps --pull never --wait --wait-timeout 120 falkordb"
STOP_FALKORDB = "compose stop falkordb"


@pytest.fixture
def fx(tmp_path):
    return StrictFake(tmp_path)


def _wait_for(pred, timeout=15.0, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def _sigterm_when(fx, proc, needle, timeout=20.0):
    _wait_for(lambda: any(needle in ln for ln in fx.log()), timeout, f"docker call {needle!r}")
    proc.send_signal(signal.SIGTERM)


def _finish(proc, timeout=10):
    out, err = proc.communicate(timeout=timeout)
    return proc.returncode, out, err


def _tags_back(fx):
    """Every moved name is back on the image its rollback ref holds."""
    w = fx.load_world()
    state = (fx.state_dir / "previous-images.txt").read_text().splitlines()
    assert state
    for ln in state:
        _svc, img, ref = ln.split("\t")
        if "@" in img:
            continue
        assert w["images"][img] == w["images"][ref], f"{img} not back on {ref}"


def _restore_tag_calls(fx):
    return [ln for ln in fx.log() if ln.startswith("tag lumogis-rollback/")]


def _up_calls(fx):
    """Stack starts; the rollback's start of FalkorDB alone is not one."""
    return [ln for ln in fx.log() if ln.startswith("compose up ") and ln != UP_FALKORDB]


def _result(fx):
    st = fx.status()
    return st["phase"], st["result"], st["code"]


# ----------------------------------------------------------------------------
# Success
# ----------------------------------------------------------------------------


def test_success_runs_steps_in_order(fx):
    res = fx.run()
    assert res.returncode == 0, res.stderr + fx.updater_log()
    st = fx.status()
    assert (st["phase"], st["result"], st["code"]) == ("done", "succeeded", None)
    assert st["from_version"] == FROM_V and st["target_version"] == TARGET_V
    assert st["snapshot_id"] == "20261216-214500" and st["restored"] is False
    assert st["log_file"] == f"update-{fx.run_id}.log"
    assert st["health_timeout_sec"] == 9
    assert (fx.state_dir / "update-status.json").stat().st_mode & 0o777 == 0o644
    assert not (fx.state_dir / "update-in-progress").exists(), "marker removed"

    log = fx.log()

    def first(prefix, start=0):
        for i in range(start, len(log)):
            if log[i].startswith(prefix):
                return i
        raise AssertionError(f"{prefix!r} not in {log}")

    i_cfg = first("compose config -q")
    i_tag = first("tag ")
    i_pull = first("compose pull")
    i_insp = first("image inspect --format", i_pull)
    i_backup = first("compose exec -T backup /scripts/backup/backup.sh run")
    i_verify = first("compose run --rm --no-deps -T backup /scripts/backup/verify.sh")
    i_up = first("compose up")
    i_mig = first("compose exec -T orchestrator python3 /app/db_migrations.py --dry-run")
    assert i_cfg < i_tag < i_pull < i_insp < i_backup < i_verify < i_up < i_mig
    assert "/backups/snapshots/20261216-214500" in log[i_verify]
    assert "--rewrite-manifest" not in log[i_verify]
    # one tag per running service at capture (11 incl. FalkorDB and the digest-pinned STT image)
    assert len([ln for ln in log if ln.startswith("tag sha256:")]) == 11
    # verify.sh runs inside backing_up
    phases = []
    for ph in (fx.dir / "phases.log").read_text().split():
        if ph != "-" and (not phases or phases[-1] != ph):
            phases.append(ph)
    assert phases == ["preflight", "downloading", "backing_up", "restarting", "checking"]


def test_up_uses_pull_never(fx):
    fx.script(up=[{"rc": 1}, {}])  # first up fails -> rollback up
    fx.run()
    ups = _up_calls(fx)
    assert len(ups) == 2
    assert all("--pull never" in ln for ln in ups), ups
    assert _result(fx) == ("done", "rolled_back", "up_failed")


# ----------------------------------------------------------------------------
# Image names: restore_image_names inside the updater
# ----------------------------------------------------------------------------


def test_restore_names_skips_digest_pinned_stt(fx):
    # A pull that failed half way: it moved the names, then died.
    fx.script(pull={"rc": 1, "effect_anyway": True})
    fx.run()
    assert _result(fx) == ("done", "failed", "pull_failed")  # not tags_not_restored
    assert not any(ln.startswith("tag ") and "@" in ln.split()[-1] for ln in fx.log())
    assert "lumogis-stt: pinned by digest, not moved" in fx.updater_log()
    _tags_back(fx)
    assert not _up_calls(fx)
    # the same for a failed backup, and for the last step of a rollback
    fx2 = StrictFake(fx.tmp / "b")  # fresh world
    fx2.script(backup={"rc": 1, "out": "boom\n"})
    fx2.run()
    assert _result(fx2) == ("done", "failed", "backup_failed")
    assert "lumogis-stt: pinned by digest, not moved" in fx2.updater_log()
    fx3 = StrictFake(fx.tmp / "c")
    fx3.script(health="starting", schema_count=[5, 5, 5])
    fx3.script(health=["starting", "starting", "starting", "healthy"])
    fx3.run()
    assert _result(fx3) == ("done", "rolled_back", "health_failed")
    assert "lumogis-stt: pinned by digest, not moved" in fx3.updater_log()


def test_restore_names_only_retags_moved_names(fx):
    fx.script(backup={"rc": 1, "out": "boom\n"})
    fx.run()
    calls = _restore_tag_calls(fx)
    # the six Lumogis names and ollama (floating tag) moved; postgres, qdrant, stt did not
    assert len(calls) == 7, calls
    w = fx.load_world()
    state = {
        ln.split("\t")[0]: ln.split("\t")
        for ln in (fx.state_dir / "previous-images.txt").read_text().splitlines()
    }
    moved = {
        state[s][1]
        for s in (
            *[s for s in state if s.startswith("lumogis-") and s != "lumogis-stt"],
            "orchestrator",
            "backup",
            "caddy",
            "stack-control",
            "ollama",
        )
    }
    assert {c.split()[2] for c in calls} == moved
    for c in calls:
        _tag, ref, img = c.split()
        assert ref.startswith("lumogis-rollback/")
        assert w["images"][img] == w["images"][ref]


def test_lumogis_service_set_from_config_json(tmp_path):
    fx = StrictFake(tmp_path, registry="registry.example/mirror")
    res = fx.run()
    assert res.returncode == 0, fx.updater_log()
    checked = {
        ln.split()[-1]
        for ln in fx.log()
        if ln.startswith("image inspect --format {{range .Config.Env}}")
    }
    expected = {
        fx.image_name(s)
        for s in (
            "orchestrator",
            "lumogis-web",
            "stack-control",
            "backup",
            "caddy",
            "lumogis-graph",
        )
    }
    assert expected <= checked
    assert all(n.startswith("registry.example/mirror/") for n in expected)
    for other in ("postgres", "qdrant", "lumogis-stt", "ollama"):
        assert fx.image_name(other) not in checked


def test_restore_image_names_refuses_bad_lines(fx):
    fx.capture_state()
    state = fx.state_dir / "previous-images.txt"
    good = state.read_text()
    for bad in (
        good
        + "orchestrator\tnot.in/compose:images\tlumogis-rollback/lumogis/orchestrator:20261101T101500Z\n",
        good + "orchestrator\t" + fx.image_name("orchestrator") + "\tnot-a-rollback-ref\n",
        good
        + "Bad Svc\t"
        + fx.image_name("orchestrator")
        + "\tlumogis-rollback/lumogis/orchestrator:20261101T101500Z\n",
    ):
        state.write_text(bad)
        before = len(fx.calls("tag lumogis-rollback/"))
        res = fx.bash('restore_image_names "$1" || echo rc=$?', str(state))
        assert "rc=2" in res.stdout, (res.stdout, res.stderr)
        assert len(fx.calls("tag lumogis-rollback/")) == before, "nothing tagged"


# ----------------------------------------------------------------------------
# Signals and exits
# ----------------------------------------------------------------------------


def test_signal_after_pull_restores_names(fx):
    fx.script(backup={"sleep": 30})
    p = fx.start()
    _sigterm_when(fx, p, "compose exec -T backup /scripts/backup/backup.sh run")
    rc, _o, _e = _finish(p)
    assert rc != 0
    assert _result(fx) == ("done", "failed", "stopped")
    _tags_back(fx)
    assert not (fx.state_dir / "update-in-progress").exists()
    assert not _up_calls(fx)


def test_signal_after_pull_with_failing_retag_is_tags_not_restored(tmp_path):
    fx = StrictFake(tmp_path)
    fx.script(backup={"sleep": 30})
    fx.tag_fails_for(fx.image_name("lumogis-web"))
    p = fx.start()
    _sigterm_when(fx, p, "compose exec -T backup /scripts/backup/backup.sh run")
    _finish(p)
    assert _result(fx) == ("done", "rollback_failed", "tags_not_restored")
    assert (fx.state_dir / "update-in-progress").exists(), "still unfinished"


def test_unexpected_exit_after_pull_restores_names(fx):
    # No seam in the script: the harness redefines a function after sourcing it.
    harness = f'source "{_UPDATER_SH}"; pulled_version() {{ exit 3; }}; main'
    res = subprocess.run(
        ["bash", "-c", harness],
        env=fx.env(),
        cwd=fx.install,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode != 0
    assert _result(fx) == ("done", "failed", "stopped")
    _tags_back(fx)
    assert not _up_calls(fx)


@pytest.mark.parametrize("kind,name", [("restore", "restore"), ("safety", "safety")])
def test_signal_during_destructive_step_does_not_signal_child(fx, kind, name):
    fx.script(up={"rc": 1}, schema_count=[5, 5, 6])
    fx.script(**{kind: {"sleep": 3}})
    p = fx.start()
    _sigterm_when(fx, p, f"--name lumogis-lumogis-updater-{name}")
    rc, _o, _e = _finish(p, timeout=10)
    assert rc != 0
    assert _result(fx) == ("done", "rollback_failed", "stopped")
    argv = [ln for ln in fx.log() if f"--name lumogis-lumogis-updater-{name}" in ln][0]
    assert "--label lumogis.updater=1" in argv and "--label lumogis.updater.project=lumogis" in argv
    # the labelled container runs to its end: nobody signalled it
    _wait_for(lambda: (fx.dir / f"finished_{kind}").exists(), 15, f"finished_{kind}")
    assert not (fx.dir / "signals.log").exists()


def test_signal_during_backup_exec_is_stopped_at_backing_up(fx):
    fx.script(backup={"sleep": 30})
    p = fx.start()
    _sigterm_when(fx, p, "compose exec -T backup /scripts/backup/backup.sh run")
    _finish(p)
    assert _result(fx) == ("done", "failed", "stopped")
    seen = [x for x in (fx.dir / "phases.log").read_text().split() if x != "-"]
    assert seen[-1] == "backing_up", "the Web copy keys on the phase the update stopped in"


def test_killed_script_leaves_terminal_status(fx):
    fx.script(pull={"sleep": 30})
    p = fx.start()
    _sigterm_when(fx, p, "compose pull")
    t0 = time.time()
    _finish(p)
    assert time.time() - t0 < 10
    assert _result(fx) == ("done", "failed", "stopped")
    # the child pull is dead and the heartbeat loop is gone
    pull_pid = [
        ln.split()[0]
        for ln in (fx.dir / "pids.log").read_text().splitlines()
        if ln.endswith("compose pull")
    ][0]
    assert not Path(f"/proc/{pull_pid}").exists()
    hb = fx.state_dir / "update-heartbeat"
    m1 = hb.stat().st_mtime_ns
    time.sleep(0.4)
    assert hb.stat().st_mtime_ns == m1, "heartbeat still being written"
    # the same during a blocking up -> rollback_failed/stopped
    fy = StrictFake(fx.tmp / "up")
    fy.script(up={"sleep": 30})
    p = fy.start()
    _sigterm_when(fy, p, "compose up -d --pull never")
    _finish(p)
    assert _result(fy) == ("done", "rollback_failed", "stopped")


# ----------------------------------------------------------------------------
# Failures before `up`
# ----------------------------------------------------------------------------


def test_no_up_after_failed_restore_names(fx):
    fx.script(health="starting", schema_count=[5, 5, 5])
    fx.tag_fails_for(fx.image_name("lumogis-web"))
    fx.run()
    assert _result(fx) == ("done", "rollback_failed", "tags_not_restored")
    assert len(_up_calls(fx)) == 1, "no second up after the names could not be put back"


def test_backup_skipped_restores_names_and_never_ups(fx):
    fx.script(backup={"rc": 0, "out": "BACKUP_ENABLED=false — skipping run\n"})
    fx.run()
    assert _result(fx) == ("done", "failed", "backup_skipped")
    assert len(_restore_tag_calls(fx)) == 7
    assert not _up_calls(fx)
    assert not (fx.state_dir / "update-in-progress").exists()


def test_verify_warning_with_skipping_is_not_a_skipped_backup(fx):
    # backup.sh runs verify.sh, whose 'skipping falkordb RDB envelope check' warning lands in the
    # captured output of a good backup; only backup.sh's own skip lines mean a skipped run.
    fx.script(
        backup={
            "rc": 0,
            "out": "redis-check-rdb-v13 toolchain could not run; skipping falkordb RDB envelope check\n"
            "backup complete: 20261216-214500 (3s)\n",
        }
    )
    res = fx.run()
    assert res.returncode == 0, res.stderr + fx.updater_log()
    assert _result(fx) == ("done", "succeeded", None)


def test_backup_partial_is_failure(fx):
    fx.script(
        backup={
            "rc": 1,
            "out": "backup complete: 20261216-214500 (3s)\nbackup saved databases only; the file copy failed\n",
        }
    )
    fx.run()
    assert _result(fx) == ("done", "failed", "backup_partial")
    assert _restore_tag_calls(fx) and not _up_calls(fx)


def test_backup_failed(fx):
    fx.script(backup={"rc": 1, "out": "boom\n"})
    fx.run()
    assert _result(fx) == ("done", "failed", "backup_failed")
    assert _restore_tag_calls(fx) and not _up_calls(fx)


def test_backup_uses_run_when_service_not_running(fx):
    fx.load_world()["services"]["backup"]["running"] = False
    fx.save_world()
    res = fx.run()
    assert res.returncode == 0, fx.updater_log()
    assert any(
        ln == "compose run --rm --no-deps -T backup /scripts/backup/backup.sh run"
        for ln in fx.log()
    )
    assert not any("exec -T backup" in ln for ln in fx.log())


def test_verify_failure_is_backup_failed(fx):
    fx.script(verify={"rc": 1, "out": "verify: bad\n"})
    fx.run()
    assert _result(fx) == ("done", "failed", "backup_failed")
    assert _restore_tag_calls(fx) and not _up_calls(fx)


def test_step_timeout_is_reported(fx):
    fx.with_timeout_shim()
    fx.script(backup={"sleep": 5})
    fx.run()
    assert _result(fx) == ("done", "failed", "backup_failed")
    assert "timed out" in fx.updater_log()


def test_capture_failed_when_nothing_recorded(fx):
    # preflight sees the orchestrator; capture finds nothing running
    fx.script(ps_q=["cid-orchestrator", ""])
    fx.run()
    assert _result(fx) == ("done", "failed", "capture_failed")
    assert not fx.calls("compose pull")


def test_capture_failed_when_running_image_name_left_the_compose_config(fx):
    # .env moved to another version and Lumogis was not restarted
    web = fx.load_world()["services"]["lumogis-web"]
    web["running_image"] = web["image"].replace(":release", f":{FROM_V}")
    fx.world["images"][web["running_image"]] = web["run_id"]
    fx.save_world()
    fx.run()
    assert _result(fx) == ("done", "failed", "capture_failed")
    assert not fx.calls("compose pull")
    assert not any("backup.sh" in ln for ln in fx.log())
    assert not fx.calls("compose stop") and not _up_calls(fx)
    assert ".env or a compose file changed since Lumogis was last started" in fx.updater_log()
    assert "docker compose up -d" in fx.updater_log()
    assert not (fx.state_dir / "update-in-progress").exists()


def test_capture_failed_when_earlier_state_kept(fx):
    ref = "lumogis-rollback/lumogis/orchestrator:20261101T101500Z"
    (fx.state_dir / "previous-images.txt").write_text(
        f"orchestrator\t{fx.image_name('orchestrator')}\t{ref}\n"
    )
    (fx.state_dir / "update-in-progress").write_text("")
    fx.script(health="starting")
    fx.run()
    assert _result(fx) == ("done", "failed", "capture_failed")
    assert not fx.calls("compose pull")
    # read from the file the capture wrote, never from the log
    assert (fx.state_dir / ".capture-kept-from").read_text() == "20261101T101500Z"
    assert not fx.calls("tag ")


def test_unreadable_schema_before_is_preflight_failed(fx):
    fx.script(schema_count="err")
    fx.run()
    assert _result(fx) == ("done", "failed", "preflight_failed")
    assert not fx.calls("tag ") and not fx.calls("compose pull")


def test_pull_failure_restores_names_and_never_ups(fx):
    fx.script(pull={"rc": 1, "effect_anyway": True})
    fx.run()
    assert _result(fx) == ("done", "failed", "pull_failed")
    assert len(_restore_tag_calls(fx)) == 7 and not _up_calls(fx)
    _tags_back(fx)


def test_version_mismatch_restores_names_and_never_ups(fx):
    fx.set_pulled_version("orchestrator", version="0.17.9")
    fx.run()
    assert _result(fx) == ("done", "failed", "version_mismatch")
    assert _restore_tag_calls(fx) and not _up_calls(fx)
    _tags_back(fx)


def test_version_mismatch_on_non_orchestrator_image(fx):
    fx.set_pulled_version("lumogis-web", version=FROM_V)
    fx.run()
    assert _result(fx) == ("done", "failed", "version_mismatch")
    assert "lumogis-web: the pulled image is version" in fx.updater_log()
    assert not _up_calls(fx)


def test_compose_fingerprint_mismatch_never_ups(fx):
    fx.set_pulled_version("orchestrator", fp="0" * 16)
    fx.run()
    assert _result(fx) == ("done", "failed", "compose_mismatch")
    assert not _up_calls(fx)


def test_schema_before_read_after_backup(fx):
    fx.run()
    log = fx.log()
    schema = [i for i, ln in enumerate(log) if ln.startswith("compose exec -T postgres")]
    i_verify = next(i for i, ln in enumerate(log) if "verify.sh" in ln)
    i_up = next(i for i, ln in enumerate(log) if ln.startswith("compose up"))
    assert len(schema) == 2
    assert schema[0] < next(i for i, ln in enumerate(log) if "backup.sh run" in ln)
    assert i_verify < schema[1] < i_up, "schema_before describes the same moment as the snapshot"


# ----------------------------------------------------------------------------
# Rollback
# ----------------------------------------------------------------------------


def test_up_failure_rolls_back(fx):
    fx.script(up=[{"rc": 1}, {}])
    fx.run()
    assert _result(fx) == ("done", "rolled_back", "up_failed")
    assert fx.status()["restored"] is False


def test_health_failure_without_new_migrations_rolls_back_without_restore(fx):
    fx.script(health=["starting"] * 3 + ["healthy"], schema_count=[5, 5, 5])
    fx.run()
    st = fx.status()
    assert (st["result"], st["code"], st["restored"]) == ("rolled_back", "health_failed", False)
    assert not any("restore.sh" in ln for ln in fx.log())
    assert len(_up_calls(fx)) == 2
    _tags_back(fx)
    assert not (fx.state_dir / "update-in-progress").exists()


def test_migration_check_failure_is_migrations_failed(fx):
    fx.script(
        migrations=[{"out": "2 pending migration(s) would be applied\n"}, {}],
        schema_count=[5, 5, 5],
    )
    fx.run()
    assert _result(fx) == ("done", "rolled_back", "migrations_failed")  # by function, not by text


def test_rollback_stops_writers_by_name(tmp_path):
    for graph, stop in (
        (False, "compose stop orchestrator lumogis-web"),
        (True, "compose stop orchestrator lumogis-web lumogis-graph"),
    ):
        fx = StrictFake(tmp_path / str(graph), graph=graph)
        fx.script(health=["starting"] * 3 + ["healthy"], schema_count=[5, 5, 5])
        fx.run()
        assert fx.calls("compose stop ") == [stop]


def test_rollback_with_graph_takes_the_safety_snapshot_before_stopping_falkordb(fx):
    fx.script(up=[{"rc": 1}, {}], schema_count=[5, 5, 6])
    fx.run()
    assert _result(fx) == ("done", "rolled_back", "up_failed")
    assert fx.status()["restored"] is True
    log = fx.log()
    i_stop = next(i for i, ln in enumerate(log) if ln.startswith("compose stop"))
    assert "falkordb" not in log[i_stop]
    i_safe = next(i for i, ln in enumerate(log) if "updater-safety" in ln)
    i_falkor = log.index(STOP_FALKORDB)
    i_rest = next(i for i, ln in enumerate(log) if "restore.sh" in ln)
    i_tag = next(
        i for i, ln in enumerate(log) if i > i_rest and ln.startswith("tag lumogis-rollback/")
    )
    i_up2 = [i for i, ln in enumerate(log) if ln in _up_calls(fx)][1]
    assert i_stop < i_safe < i_falkor < i_rest < i_tag < i_up2


def test_rollback_starts_falkordb_when_the_update_left_it_down(fx):
    fx.script(up=[{"rc": 1, "leaves_down": ["falkordb"]}, {}], schema_count=[5, 5, 6])
    fx.run()
    assert _result(fx) == ("done", "rolled_back", "up_failed")
    log = fx.log()
    i_safe = next(i for i, ln in enumerate(log) if "updater-safety" in ln)
    assert log.index(UP_FALKORDB) < i_safe


def test_rollback_without_graph_never_names_falkordb(tmp_path):
    fx = StrictFake(tmp_path, graph=False)
    fx.script(up=[{"rc": 1}, {}], schema_count=[5, 5, 6])
    fx.run()
    assert _result(fx) == ("done", "rolled_back", "up_failed")
    assert not [ln for ln in fx.log() if "falkordb" in ln]


def test_failed_safety_snapshot_leaves_falkordb_stopped(fx):
    fx.script(up={"rc": 1}, schema_count=[5, 5, 6], safety={"rc": 1, "out": "boom\n"})
    fx.run()
    assert _result(fx) == ("done", "rollback_failed", "safety_backup_failed")
    assert fx.load_world()["services"]["falkordb"]["running"] is False
    assert not any("restore.sh" in ln for ln in fx.log())


def test_falkordb_that_does_not_stop_blocks_the_restore(fx):
    fx.script(up={"rc": 1}, schema_count=[5, 5, 6], stop=[{}, {"rc": 1}])
    fx.run()
    assert _result(fx) == ("done", "rollback_failed", "rollback_up_failed")
    assert fx.calls("compose stop ")[1] == STOP_FALKORDB
    assert not any("restore.sh" in ln for ln in fx.log())


def test_a_crash_looping_core_is_stopped_before_the_restore(fx):
    fx.script(up=[{"rc": 1, "restarting": ["orchestrator"]}, {}], schema_count=[5, 5, 6])
    fx.run()
    assert _result(fx) == ("done", "rolled_back", "up_failed")
    assert "orchestrator" in fx.calls("compose stop ")[0].split()


def test_rollback_lists_services_even_when_compose_config_fails(fx):
    # the first call is the capture's; the second is the rollback's
    fx.script(up=[{"rc": 1}, {}], schema_count=[5, 5, 6], config_services=[0, 1])
    fx.run()
    assert _result(fx) == ("done", "rolled_back", "up_failed")
    assert {"orchestrator", "lumogis-web"} <= set(fx.calls("compose stop ")[0].split())
    assert "compose ps -a --services" in fx.log()


def test_health_failure_with_new_migrations_restores_first(fx):
    fx.script(health=["starting"] * 3 + ["healthy"], schema_count=[5, 5, 6])
    fx.run()
    st = fx.status()
    assert (st["result"], st["code"], st["restored"]) == ("rolled_back", "health_failed", True)
    assert st["snapshot_id"] == "20261216-214500" and st["safety_snapshot_id"] == "20261216-215000"
    log = fx.log()
    i_stop = next(i for i, ln in enumerate(log) if ln.startswith("compose stop"))
    i_safe = next(i for i, ln in enumerate(log) if "updater-safety" in ln)
    i_rest = next(i for i, ln in enumerate(log) if "restore.sh" in ln)
    i_tag = next(
        i for i, ln in enumerate(log) if i > i_rest and ln.startswith("tag lumogis-rollback/")
    )
    i_up2 = [i for i, ln in enumerate(log) if ln in _up_calls(fx)][1]
    assert i_stop < i_safe < i_rest < i_tag < i_up2
    assert "restore.sh 20261216-214500 --reset-schema --yes" in log[i_rest]
    assert "--name lumogis-lumogis-updater-restore" in log[i_rest]


def test_equal_schema_count_never_restores(fx):
    fx.script(up={"rc": 1}, schema_count=[5, 5, 5])
    fx.script(up=[{"rc": 1}, {}])
    fx.run()
    assert not any("updater-safety" in ln or "restore.sh" in ln for ln in fx.log())
    assert not any("falkordb" in ln for ln in fx.calls("compose stop "))


def test_lower_schema_count_restores(fx):
    fx.script(up=[{"rc": 1}, {}], schema_count=[6, 6, 5])
    fx.run()
    assert any("restore.sh" in ln for ln in fx.log())
    assert fx.status()["restored"] is True


def test_unreadable_schema_count_after_failure_starts_postgres_then_restores(fx):
    fx.script(up=[{"rc": 1}, {}], schema_count=[5, 5, "err", 6])
    fx.run()
    log = fx.log()
    assert "compose up -d --no-deps --pull never postgres" in log
    assert any("restore.sh" in ln for ln in log)
    fz = StrictFake(fx.tmp / "z")
    fz.script(up=[{"rc": 1}, {}], schema_count=[5, 5, "err", "err"])
    fz.run()
    assert any("updater-safety" in ln for ln in fz.log()), "unknown count takes the safe side"
    assert any("restore.sh" in ln for ln in fz.log())


def test_safety_backup_failure_stops_before_reset(fx):
    fx.script(up={"rc": 1}, schema_count=[5, 5, 6], safety={"rc": 1, "out": "boom\n"})
    fx.run()
    assert _result(fx) == ("done", "rollback_failed", "safety_backup_failed")
    assert not any("restore.sh" in ln for ln in fx.log())
    assert len(_up_calls(fx)) == 1, "no second up; Core stays stopped, data untouched"
    assert len(_restore_tag_calls(fx)) == 0


def test_safety_backup_partial_is_accepted(fx):
    fx.script(
        up=[{"rc": 1}, {}],
        schema_count=[5, 5, 6],
        safety={
            "rc": 1,
            "out": "backup complete: 20261216-215000 (3s)\nbackup saved databases only\n",
        },
    )
    fx.run()
    assert any("restore.sh" in ln for ln in fx.log())
    assert fx.status()["safety_snapshot_id"] == "20261216-215000"


def test_rollback_images_missing_is_tags_not_restored(fx):
    fx.script(up={"rc": 1, "drop_rollback_tags": True})
    fx.run()
    assert _result(fx) == ("done", "rollback_failed", "tags_not_restored")
    assert not fx.calls("compose stop")


def test_restore_image_names_failure_before_up_is_tags_not_restored(fx):
    fx.script(backup={"rc": 1, "out": "boom\n"})
    fx.tag_fails_for(fx.image_name("lumogis-web"))
    fx.run()
    assert _result(fx) == ("done", "rollback_failed", "tags_not_restored")
    assert not _up_calls(fx)


def test_restore_failure_is_rollback_failed_and_does_not_up(fx):
    fx.script(up={"rc": 1}, schema_count=[5, 5, 6], restore={"rc": 1})
    fx.run()
    assert _result(fx) == ("done", "rollback_failed", "restore_failed")
    assert len(_up_calls(fx)) == 1
    assert fx.status()["safety_snapshot_id"] == "20261216-215000"


def test_rollback_health_failure_is_rollback_failed(fx):
    fx.script(health="starting", schema_count=[5, 5, 5])
    fx.run()
    assert _result(fx) == ("done", "rollback_failed", "rollback_health_failed")


@pytest.mark.parametrize(
    "seq,attempts", [(["restarting 1", "restarting 4", "healthy"], 2), (["exited 0", "healthy"], 1)]
)
def test_crash_loop_short_circuits_health(tmp_path, seq, attempts):
    fx = StrictFake(tmp_path)
    fx.script(health=seq, schema_count=[5, 5, 5])
    fx.run(LUMOGIS_HEALTH_RETRIES="50")
    assert _result(fx) == ("done", "rolled_back", "health_failed")
    probes = [ln for ln in fx.log() if ln.startswith("inspect --format {{.State.Status}}")]
    assert len(probes) == attempts + 1, probes  # the checking attempts plus the rollback's one


# ----------------------------------------------------------------------------
# The status file, the log and the state folder
# ----------------------------------------------------------------------------


def test_status_file_has_no_secrets(fx):
    secret = "s3cr3t-do-not-log"
    fx.run()
    assert secret not in (fx.state_dir / "update-status.json").read_text()
    fy = StrictFake(fx.tmp / "y")
    fy.script(up=[{"rc": 1, "err": f"error: RESTART_SECRET={secret}\n"}, {}])
    fy.run()
    text = (fy.state_dir / "update-status.json").read_text()
    assert secret not in text
    assert (fy.state_dir / "update-status.json").stat().st_mode & 0o777 == 0o644
    # config --format json (which holds env values) is never printed to the log
    assert secret not in fy.updater_log().replace(f"RESTART_SECRET={secret}", "")


def test_status_write_is_atomic(fx):
    harness = (
        f'source "{_UPDATER_SH}"; STATE="{fx.state_dir}"; RUN_ID={fx.run_id}; TARGET={TARGET_V}; '
        f"STARTED_AT=2026-12-16T00:00:00Z; HEALTH_TIMEOUT=9; LOG_NAME=x.log; "
        "for i in $(seq 200); do status_write checking; done"
    )
    stop = threading.Event()
    bad = []
    target = fx.state_dir / "update-status.json"

    def reader():
        n = 0
        while not stop.is_set():
            try:
                text = target.read_text()
            except FileNotFoundError:
                continue
            n += 1
            try:
                json.loads(text)
            except ValueError:
                bad.append(text)
        bad.append(n) if n == 0 else None

    t = threading.Thread(target=reader)
    t.start()
    res = subprocess.run(
        ["bash", "-c", harness],
        env=fx.env(),
        cwd=fx.install,
        capture_output=True,
        text=True,
        timeout=120,
    )
    stop.set()
    t.join()
    assert res.returncode == 0, res.stderr
    assert bad == [], "a reader saw a half-written status file"


def test_state_folder_links_are_not_followed(fx):
    victim = fx.tmp / "victim.txt"
    victim.write_text("untouched")
    (fx.state_dir / f"update-{fx.run_id}.log").symlink_to(victim)
    res = fx.run()
    assert res.returncode == 2
    assert victim.read_text() == "untouched"
    assert not fx.log(), "no docker call before the refusal"
    (fx.state_dir / f"update-{fx.run_id}.log").unlink()
    # a dangling link counts too
    (fx.state_dir / f"update-{fx.run_id}.log").symlink_to(fx.tmp / "nowhere.txt")
    assert fx.run().returncode == 2
    assert not (fx.tmp / "nowhere.txt").exists()
    (fx.state_dir / f"update-{fx.run_id}.log").unlink()
    # status and heartbeat links are replaced by regular files
    (fx.state_dir / "update-status.json").symlink_to(victim)
    (fx.state_dir / "update-heartbeat").symlink_to(victim)
    res = fx.run()
    assert res.returncode == 0, fx.updater_log()
    assert victim.read_text() == "untouched"
    assert not (fx.state_dir / "update-status.json").is_symlink()
    assert not (fx.state_dir / "update-heartbeat").is_symlink()


def test_exports_pwd_before_compose(fx):
    fx.run()  # the subprocess environment holds no PWD at all
    pwds = (fx.dir / "pwd.log").read_text().splitlines()
    assert pwds and set(pwds) == {str(fx.install)}


def test_logs_pruned_to_five(fx):
    for i in range(7):
        p = fx.state_dir / f"update-{i:016x}.log"
        p.write_text("old")
        os.utime(p, (1_000_000 + i, 1_000_000 + i))
    (fx.state_dir / "update-notes.txt").write_text("not a log")
    fx.run()
    logs = sorted(p.name for p in fx.state_dir.glob("update-*.log"))
    assert len(logs) == 5 and f"update-{fx.run_id}.log" in logs
    assert (fx.state_dir / "update-notes.txt").exists()
    assert oct((fx.state_dir / f"update-{fx.run_id}.log").stat().st_mode & 0o777) == "0o640"


@pytest.mark.parametrize(
    "env",
    [
        {"LUMOGIS_UPDATE_TARGET": "latest"},
        {"LUMOGIS_UPDATE_TARGET": "01.2.3"},
        {"LUMOGIS_UPDATE_RUN_ID": "ABCDEF0123456789"},
        {"LUMOGIS_UPDATE_RUN_ID": "0123"},
        {"LUMOGIS_UPDATE_STATE_DIR": "relative/.lumogis-state"},
        {"COMPOSE_PROJECT_NAME": "Bad;Name"},
    ],
)
def test_rejects_bad_env(fx, env):
    res = fx.run(**env)
    assert res.returncode == 2
    assert not fx.log(), "no docker call"


def test_updater_has_a_guarded_main_and_the_service_constant():
    text = _UPDATER_SH.read_text()
    assert (
        'LUMOGIS_SERVICES="orchestrator lumogis-web stack-control backup caddy lumogis-graph'
        ' lumogis-cleaner"' in text
    )
    assert re.search(r'if \[\[ "\$\{BASH_SOURCE\[0\]\}" == "\$0" \]\]; then\n  main', text)
    assert os.access(_UPDATER_SH, os.X_OK)
