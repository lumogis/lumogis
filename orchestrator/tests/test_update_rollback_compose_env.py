# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-990 MS-1 fixes (2026-11-18): two failures only the live run showed.

1. ``make rollback`` exported ``COMPOSE_FILE=docker-compose.yml:<override>`` when the
   shell had no ``COMPOSE_FILE``, which overrides the one in ``.env`` and drops every
   overlay a household set there. ``compose_with_rollback_override`` now carries the
   ``.env`` value over, read the way Compose reads it.
2. ``make backup`` ran ``docker compose run``, which rebuilds the backup image on a
   checkout; on the containerd image store that deletes the image the running backup
   container came from, and ``make update`` then refused. It now ``exec``s into the
   running container and only falls back to ``run`` when none is running.

Both are F-tests: real shell and make, fake ``docker`` on ``PATH``. The live proof is
the MS-1 run recorded on LUM-990.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_COMMON_SH = _ROOT / "scripts" / "update" / "common.sh"
_MAKEFILE = _ROOT / "Makefile"
_PRINT_COMPOSE_FILE = (
    f'source "{_COMMON_SH}"; compose_with_rollback_override "$1"; printf %s "$COMPOSE_FILE"'
)


def _compose_file(tmp_path: Path, dotenv: str | None, env: dict[str, str] | None = None) -> str:
    if dotenv is not None:
        (tmp_path / ".env").write_text(dotenv)
    override = tmp_path / "override.yml"
    override.write_text("services: {}\n")
    clean = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    clean.update(env or {})
    out = subprocess.run(
        ["bash", "-c", _PRINT_COMPOSE_FILE, "_", str(override)],
        cwd=tmp_path,
        env=clean,
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.removesuffix(f":{override}").removesuffix(f";{override}")


@pytest.mark.parametrize(
    ("dotenv", "expected"),
    [
        (None, "docker-compose.yml"),
        ("POSTGRES_USER=lumogis\n", "docker-compose.yml"),
        (
            "COMPOSE_FILE=docker-compose.yml:docker-compose.ghcr.yml\n",
            "docker-compose.yml:docker-compose.ghcr.yml",
        ),
        (
            'COMPOSE_FILE="docker-compose.yml:docker-compose.gpu.yml"\n',
            "docker-compose.yml:docker-compose.gpu.yml",
        ),
        ("COMPOSE_FILE='a.yml:b.yml'\n", "a.yml:b.yml"),
        ("export COMPOSE_FILE=a.yml:b.yml\n", "a.yml:b.yml"),
        ("COMPOSE_FILE=a.yml:b.yml   # overlays\n", "a.yml:b.yml"),
        ("# COMPOSE_FILE=old.yml\nCOMPOSE_FILE=a.yml\nCOMPOSE_FILE=a.yml:b.yml\n", "a.yml:b.yml"),
    ],
)
def test_rollback_keeps_the_overlays_set_in_dotenv(tmp_path, dotenv, expected):
    assert _compose_file(tmp_path, dotenv) == expected


def test_shell_compose_file_still_wins_over_dotenv(tmp_path):
    got = _compose_file(
        tmp_path, "COMPOSE_FILE=from-dotenv.yml\n", {"COMPOSE_FILE": "from-shell.yml"}
    )
    assert got == "from-shell.yml"


def test_path_separator_from_dotenv_is_used(tmp_path):
    override = tmp_path / "override.yml"
    _compose_file(tmp_path, "COMPOSE_PATH_SEPARATOR=;\nCOMPOSE_FILE=a.yml;b.yml\n")
    out = subprocess.run(
        ["bash", "-c", _PRINT_COMPOSE_FILE, "_", str(override)],
        cwd=tmp_path,
        env={k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")},
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout == f"a.yml;b.yml;{override}"


def _make_backup(tmp_path: Path, running: bool) -> list[str]:
    if shutil.which("make") is None:
        pytest.skip("make not installed")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "docker.log"
    (bindir / "docker").write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        f'if [ "$2" = ps ]; then {"echo abc123" if running else "true"}; fi\n'
    )
    (bindir / "docker").chmod(0o755)
    subprocess.run(
        ["make", "-s", "-f", str(_MAKEFILE), "backup"],
        cwd=tmp_path,
        env={**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=True,
    )
    return log.read_text().splitlines()


def test_make_backup_execs_into_the_running_backup_container(tmp_path):
    calls = _make_backup(tmp_path, running=True)
    assert calls[-1] == "compose exec -T backup /scripts/backup/backup.sh run"
    assert not any(c.startswith("compose run") for c in calls)


def test_make_backup_falls_back_to_run_when_no_backup_container_runs(tmp_path):
    calls = _make_backup(tmp_path, running=False)
    assert calls[-1] == "compose run --rm backup /scripts/backup/backup.sh run"


# --- LUM-1069: the graph overlay rename in .env -------------------------------
# `make update` rewrites docker-compose.premium.yml to docker-compose.graph.yml.

_OLD = "docker-compose.premium.yml"
_NEW = "docker-compose.graph.yml"
_UPDATE_SH = _ROOT / "scripts" / "update" / "update.sh"
_MIGRATE = (
    f'set -euo pipefail; source "{_COMMON_SH}"; migrate_graph_overlay_name; '
    'printf "backup=%s\\n" "$MIGRATED_ENV_BACKUP"'
)


def _migrate(tmp_path: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    clean.update(env or {})
    return subprocess.run(
        ["bash", "-c", _MIGRATE], cwd=tmp_path, env=clean, capture_output=True, text=True
    )


def _write_env(tmp_path: Path, content: str) -> Path:
    path = tmp_path / ".env"
    path.write_bytes(content.encode())
    os.utime(path, (1_000_000_000, 1_000_000_000))  # a rewrite would move the mtime
    return path


def _backups(tmp_path: Path) -> list[Path]:
    return sorted(tmp_path.glob(".env.bak-*"))


def _assert_untouched(tmp_path: Path, content: str) -> None:
    assert (tmp_path / ".env").read_bytes() == content.encode()
    assert (tmp_path / ".env").stat().st_mtime == 1_000_000_000
    assert _backups(tmp_path) == []
    assert list(tmp_path.glob(".env.migrate.*")) == []


def test_migrate_rewrites_premium_entry(tmp_path):
    before = (
        "POSTGRES_USER=lumogis\n"
        f"COMPOSE_FILE=docker-compose.yml:docker-compose.falkordb.yml:{_OLD}\n"
        "GRAPH_MODE=service\n"
    )
    _write_env(tmp_path, before)
    run = _migrate(tmp_path)
    assert run.returncode == 0, run.stderr
    assert (tmp_path / ".env").read_text() == before.replace(_OLD, _NEW)
    [backup] = _backups(tmp_path)
    assert backup.read_text() == before
    assert backup.stat().st_mode & 0o777 == 0o600
    logged = f"==> renamed {_OLD} to {_NEW} in .env COMPOSE_FILE (backup: {backup.name})"
    assert logged in run.stdout
    assert f"backup={backup.name}" in run.stdout
    assert list(tmp_path.glob(".env.migrate.*")) == []


@pytest.mark.parametrize(
    "content",
    [
        f'export COMPOSE_FILE="a.yml:{_OLD}"\n',
        f"COMPOSE_PATH_SEPARATOR=;\nCOMPOSE_FILE=a.yml;./{_OLD}\n",
        f"COMPOSE_FILE=a.yml:{_OLD} # overlays\n",
        f"COMPOSE_FILE = a.yml:{_OLD}\n",
        f"COMPOSE_FILE: a.yml:{_OLD}\n",
        f"COMPOSE_FILE=/abs/path/{_OLD}:a.yml\n",
        f"COMPOSE_FILE=a.yml:../x/{_OLD}\n",
        f"COMPOSE_FILE=a.yml:{_OLD}\r\nOTHER=1\r\n",
        f"COMPOSE_FILE='{_OLD}'\n",
        f"COMPOSE_FILE={_OLD}:{_OLD}\n",
        f"OTHER=1\nCOMPOSE_FILE=a.yml:{_OLD}",  # no final newline
    ],
)
def test_migrate_handles_key_and_path_forms(tmp_path, content):
    _write_env(tmp_path, content)
    run = _migrate(tmp_path)
    assert run.returncode == 0, run.stderr
    assert (tmp_path / ".env").read_bytes() == content.replace(_OLD, _NEW).encode()
    assert len(_backups(tmp_path)) == 1


@pytest.mark.parametrize(
    "content",
    [
        f"COMPOSE_FILE=a.yml:my-{_OLD}\n",
        f"COMPOSE_FILE=a.yml # was {_OLD}.bak\n",
    ],
)
def test_migrate_no_false_positive(tmp_path, content):
    _write_env(tmp_path, content)
    run = _migrate(tmp_path)
    assert run.returncode == 0, run.stderr
    assert "==>" not in run.stdout
    _assert_untouched(tmp_path, content)


def test_migrate_does_not_block_a_dotenv_without_the_old_name(tmp_path):
    # The line-by-line copy drops a NUL byte. With nothing to rename, that must
    # not stop the update.
    content = "COMPOSE_FILE=docker-compose.yml\nZ=1\n\0\n"
    _write_env(tmp_path, content)
    run = _migrate(tmp_path)
    assert run.returncode == 0, run.stderr
    _assert_untouched(tmp_path, content)


def test_migrate_is_idempotent_and_silent_when_absent(tmp_path):
    assert _migrate(tmp_path).returncode == 0  # no .env at all
    assert not (tmp_path / ".env").exists()

    content = "COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml\n"
    _write_env(tmp_path, content)
    run = _migrate(tmp_path)
    assert run.returncode == 0, run.stderr
    assert run.stdout == "backup=\n"
    _assert_untouched(tmp_path, content)

    _write_env(tmp_path, f"COMPOSE_FILE=a.yml:{_OLD}\n")
    assert _migrate(tmp_path).returncode == 0
    first_backups = _backups(tmp_path)
    os.utime(tmp_path / ".env", (1_000_000_000, 1_000_000_000))
    again = _migrate(tmp_path)
    assert again.returncode == 0, again.stderr
    assert again.stdout == "backup=\n"
    assert (tmp_path / ".env").stat().st_mtime == 1_000_000_000
    assert _backups(tmp_path) == first_backups


def test_migrate_leaves_comments_and_other_keys(tmp_path):
    content = (
        f"# COMPOSE_FILE=a.yml:{_OLD}\n"
        f"OTHER={_OLD}\n"
        f"MY_COMPOSE_FILE={_OLD}\n"
        f"COMPOSE_FILE=a.yml:{_OLD}\n"
    )
    _write_env(tmp_path, content)
    run = _migrate(tmp_path)
    assert run.returncode == 0, run.stderr
    assert (tmp_path / ".env").read_text() == content.replace(
        f"\nCOMPOSE_FILE=a.yml:{_OLD}", f"\nCOMPOSE_FILE=a.yml:{_NEW}"
    ).replace(f"# COMPOSE_FILE=a.yml:{_NEW}", f"# COMPOSE_FILE=a.yml:{_OLD}")


def test_migrate_keeps_inode_and_mode(tmp_path):
    path = _write_env(tmp_path, f"COMPOSE_FILE=a.yml:{_OLD}\n")
    path.chmod(0o640)
    inode = path.stat().st_ino
    assert _migrate(tmp_path).returncode == 0
    assert path.stat().st_ino == inode
    assert path.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize(
    "dotenv",
    [f"COMPOSE_FILE=a.yml:{_OLD}\n", "COMPOSE_FILE=a.yml\n", None],
    ids=["shell-and-dotenv", "shell-only", "no-dotenv"],
)
def test_migrate_dies_when_shell_names_old_file(tmp_path, dotenv):
    if dotenv is not None:
        _write_env(tmp_path, dotenv)
    run = _migrate(tmp_path, {"COMPOSE_FILE": f"docker-compose.yml:{_OLD}"})
    assert run.returncode != 0
    assert _NEW in run.stderr
    if dotenv is None:
        assert not (tmp_path / ".env").exists()
        assert _backups(tmp_path) == []
    else:
        _assert_untouched(tmp_path, dotenv)


def test_update_checks_config_before_capture():
    lines = [
        ln.strip()
        for ln in _UPDATE_SH.read_text(encoding="utf-8").splitlines()
        if not ln.lstrip().startswith("#")
    ]
    migrate = lines.index("migrate_graph_overlay_name")
    config = next(i for i, ln in enumerate(lines) if ln.startswith("docker compose config -q"))
    capture = next(i for i, ln in enumerate(lines) if ln.startswith("capture_rollback_state "))
    assert "|| die" in " ".join(lines[config : config + 2])
    assert migrate < config < capture
