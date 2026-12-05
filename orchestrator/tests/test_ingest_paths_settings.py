# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-397 C1 — ingest_paths settings API and config helpers."""

from __future__ import annotations

import json
import pathlib

import pytest


# Subclass the CONCRETE OS path class (PosixPath/WindowsPath), not the abstract
# ``pathlib.Path``: on Python < 3.12 a direct ``Path`` subclass has no
# ``_flavour`` and raises ``AttributeError`` on instantiation.
class _PathWithoutHostMount(type(pathlib.Path())):
    """Path helper for tests where /host is not mounted in the container."""

    def exists(self, *args, **kwargs):
        if str(self) == "/host":
            return False
        return super().exists(*args, **kwargs)


from tests.test_admin_settings_legacy_keys_disabled import _client  # noqa: E402
from tests.test_admin_settings_legacy_keys_disabled import _mint_admin_jwt  # noqa: E402
from tests.test_admin_settings_legacy_keys_disabled import _seed_admin  # noqa: E402

pytest_plugins = ("tests.test_admin_settings_legacy_keys_disabled",)


@pytest.fixture
def ingest_env(monkeypatch, tmp_path):
    monkeypatch.setenv("FILESYSTEM_ROOT", "/data")
    monkeypatch.setenv("FILESYSTEM_ROOT_HOST", "/host/lumogis-data")
    monkeypatch.setenv("INGEST_PATHS_ALLOWED_PREFIX", "/data,/host")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(
        "config.host_ingest_path_to_container_index0",
        lambda _host: "/data",
    )
    yield data_dir


def test_migrate_filesystem_root_to_ingest_paths(store):
    store.app_settings["filesystem_root"] = "/old/root"
    import config as _config

    _config.migrate_filesystem_root_to_ingest_paths(store)
    assert store.app_settings.get("ingest_paths") == json.dumps(["/old/root"])
    assert store.app_settings.get("filesystem_root") == ""


def test_get_settings_ingest_paths_shape(store, auth_on_env, ingest_env):
    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.get("/settings", headers=hdr)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "filesystem_root" not in body
    assert "pending_filesystem_root" not in body
    assert "ingest_paths" in body
    assert isinstance(body["ingest_paths"], list)
    assert "pending_ingest_paths" in body
    assert "restart_required" in body
    assert isinstance(body["restart_required"], bool)
    assert "paperless_configured" in body
    assert body["paperless_configured"] is False


def test_paperless_configured_true_when_row_exists(store, auth_on_env, ingest_env, monkeypatch):
    admin = _seed_admin(store)
    monkeypatch.setattr(
        "routes.admin.connector_credentials.get_payload",
        lambda user_id, connector: (
            {"url": "http://paperless"} if connector == "paperless" else None
        ),
    )
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.get("/settings", headers=hdr)
    assert resp.status_code == 200
    assert resp.json()["paperless_configured"] is True


def test_put_ingest_paths_rejects_spaces(store, auth_on_env, ingest_env):
    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=hdr,
            json={"ingest_paths": ["/path with spaces"]},
        )
    assert resp.status_code == 400
    assert "spaces" in resp.json()["detail"].lower()


def test_put_first_path_writes_filesystem_root_env(
    store, auth_on_env, ingest_env, monkeypatch, tmp_path
):
    env_file = tmp_path / ".env"
    env_file.write_text("FILESYSTEM_ROOT=/data\n")
    monkeypatch.setattr("routes.admin._PROJECT_ENV_FILE", env_file)

    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=hdr,
            json={"ingest_paths": ["/host/new-data"]},
        )
    assert resp.status_code == 200, resp.text
    content = env_file.read_text()
    assert "FILESYSTEM_ROOT=/host/new-data" in content
    assert "INGEST_PATHS_HOST=" in content
    assert "INGEST_PATHS=" in content
    assert store.app_settings.get("ingest_paths") == json.dumps(["/host/new-data"])


def test_restart_required_when_pending_differs_from_effective(
    store, auth_on_env, ingest_env, monkeypatch
):
    monkeypatch.setenv("INGEST_PATHS_HOST", json.dumps(["/host/current"]))
    store.app_settings["ingest_paths"] = json.dumps(["/host/pending"])
    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.get("/settings", headers=hdr)
    assert resp.status_code == 200
    body = resp.json()
    assert body["restart_required"] is True
    assert body["pending_ingest_paths"] == ["/host/pending"]
    assert body["ingest_paths"] == ["/host/current"]


@pytest.fixture
def multi_ingest_dirs(tmp_path):
    primary = tmp_path / "ingest-primary"
    extra = tmp_path / "ingest-extra"
    primary.mkdir(parents=True, exist_ok=True)
    extra.mkdir(parents=True, exist_ok=True)
    return str(primary), str(extra)


@pytest.fixture
def project_writable(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("COMPOSE_FILE=docker-compose.yml\n")
    override = tmp_path / "docker-compose.override.yml"
    monkeypatch.setattr("routes.admin._PROJECT_ENV_FILE", env_file)
    monkeypatch.setattr("routes.admin.project_env_writable", lambda _f=None: True)
    monkeypatch.setattr("routes.admin.override_path", lambda project_dir=None: override)
    monkeypatch.setattr("compose_ingest_binds.override_path", lambda project_dir=None: override)
    return env_file, override


def test_put_two_host_paths_writes_ingest_paths_env_with_data_n(
    store, auth_on_env, ingest_env, monkeypatch, multi_ingest_dirs, project_writable
):
    primary, extra = multi_ingest_dirs
    env_file, _override = project_writable
    monkeypatch.setenv("INGEST_PATHS_ALLOWED_PREFIX", f"/data,{primary},{extra}")

    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=hdr,
            json={"ingest_paths": [primary, extra]},
        )
    assert resp.status_code == 200, resp.text
    content = env_file.read_text()
    assert '"/data-1"' in content or "/data-1" in content
    body = resp.json()
    assert body["ingest_compose_snippet"]


def test_put_two_paths_returns_snippet_when_env_readonly(
    store, auth_on_env, ingest_env, monkeypatch, multi_ingest_dirs, tmp_path
):
    primary, extra = multi_ingest_dirs
    # Redirect the env file even though the route is supposed to leave it alone:
    # an unredirected _PROJECT_ENV_FILE means this test edits the operator's real
    # /project/.env under `docker compose run` (uid 0, bind-mounted). Observed —
    # FILESYSTEM_ROOT rewritten to a pytest tmpdir that no longer existed.
    env_file = tmp_path / ".env"
    original = "COMPOSE_FILE=docker-compose.yml\nFILESYSTEM_ROOT=./lumogis-data\n"
    env_file.write_text(original)
    monkeypatch.setattr("routes.admin._PROJECT_ENV_FILE", env_file)
    monkeypatch.setenv("INGEST_PATHS_ALLOWED_PREFIX", f"/data,{primary},{extra}")
    monkeypatch.setattr("routes.admin.project_env_writable", lambda _f=None: False)

    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=hdr,
            json={"ingest_paths": [primary, extra]},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ingest_compose_snippet"]
    assert body["ingest_compose_override_written"] is False
    # A read-only project tree means read-only for the env file too. Reporting
    # "override not written" while having rewritten FILESYSTEM_ROOT and the two
    # INGEST_PATHS keys is the response contradicting itself.
    assert env_file.read_text() == original


def test_auto_write_chains_compose_file(
    store, auth_on_env, ingest_env, monkeypatch, multi_ingest_dirs, project_writable
):
    primary, extra = multi_ingest_dirs
    env_file, override = project_writable
    monkeypatch.setenv("INGEST_PATHS_ALLOWED_PREFIX", f"/data,{primary},{extra}")

    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=hdr,
            json={"ingest_paths": [primary, extra]},
        )
    assert resp.status_code == 200, resp.text
    assert "docker-compose.override.yml" in env_file.read_text()
    assert override.is_file()
    assert resp.json()["ingest_compose_override_written"] is True
    assert resp.json()["ingest_compose_validation_ok"] is True


def test_validate_index1_requires_existing_dir(store, auth_on_env, ingest_env, multi_ingest_dirs):
    primary, _extra = multi_ingest_dirs
    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=hdr,
            json={"ingest_paths": [primary, "/no/such/path"]},
        )
    assert resp.status_code == 400


def test_validate_index1_host_prefix_without_mount_message(
    store, auth_on_env, ingest_env, monkeypatch
):
    data_dir = ingest_env
    monkeypatch.setattr("config.Path", _PathWithoutHostMount)
    monkeypatch.setattr(
        "config.host_ingest_allowed_prefixes",
        lambda: ["/data"],
    )
    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=hdr,
            json={"ingest_paths": [str(data_dir), "/host/foo"]},
        )
    assert resp.status_code == 400
    detail = resp.json()["detail"].lower()
    assert "override" in detail or "browse" in detail or "mount" in detail


def test_effective_ingest_paths_includes_data_1_after_put(
    store, auth_on_env, ingest_env, monkeypatch, multi_ingest_dirs, project_writable
):
    primary, extra = multi_ingest_dirs
    env_file, _ = project_writable
    monkeypatch.setenv("INGEST_PATHS_ALLOWED_PREFIX", f"/data,{primary},{extra}")

    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=hdr,
            json={"ingest_paths": [primary, extra]},
        )
    assert resp.status_code == 200
    content = env_file.read_text()
    assert "/data-1" in content


def test_structural_validation_failure_surfaces_validation_ok_false(
    store, auth_on_env, ingest_env, monkeypatch, multi_ingest_dirs, project_writable
):
    primary, extra = multi_ingest_dirs
    monkeypatch.setenv("INGEST_PATHS_ALLOWED_PREFIX", f"/data,{primary},{extra}")
    monkeypatch.setattr(
        "routes.admin.validate_override_structure",
        lambda merged, expected_bind_count: (False, "bad structure"),
    )
    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=hdr,
            json={"ingest_paths": [primary, extra]},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ingest_compose_snippet"]
    assert body["ingest_compose_override_written"] is False
    assert body["ingest_compose_validation_ok"] is False


def test_partial_write_healed_on_second_put(
    store, auth_on_env, ingest_env, monkeypatch, multi_ingest_dirs, project_writable
):
    primary, extra = multi_ingest_dirs
    env_file, override = project_writable
    monkeypatch.setenv("INGEST_PATHS_ALLOWED_PREFIX", f"/data,{primary},{extra}")
    chain_calls = {"n": 0}
    real_chain = __import__(
        "compose_ingest_binds", fromlist=["chain_compose_file_in_env"]
    ).chain_compose_file_in_env

    def chain_flaky(content: str):
        chain_calls["n"] += 1
        if chain_calls["n"] == 1:
            raise OSError("simulated chain failure")
        return real_chain(content)

    monkeypatch.setattr("routes.admin.chain_compose_file_in_env", chain_flaky)

    admin = _seed_admin(store)
    hdr = {"Authorization": f"Bearer {_mint_admin_jwt(admin)}"}
    with _client() as client:
        first = client.put(
            "/settings",
            headers=hdr,
            json={"ingest_paths": [primary, extra]},
        )
        assert first.status_code == 200, first.text
        assert override.is_file()
        assert "docker-compose.override.yml" not in env_file.read_text()

        second = client.put(
            "/settings",
            headers=hdr,
            json={"ingest_paths": [primary, extra]},
        )
    assert second.status_code == 200, second.text
    assert "docker-compose.override.yml" in env_file.read_text()
    assert second.json()["ingest_compose_override_written"] is True


# ------------------------------------------------- .env value injection (LUM-1019)

import compose_ingest_binds  # noqa: E402

import config  # noqa: E402
from services import host_env  # noqa: E402

_CONTROL = [
    "\n",
    "\r",
    "\x0b",
    "\x0c",
    "\x1c",
    "\x1d",
    "\x1e",
    "\x85",
    "\u2028",
    "\u2029",
    "\x00",
    "\t",
    "\x7f",
    "\x9b",
    "\ud800",
]


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("ch", _CONTROL, ids=repr)
def test_validator_refuses_control_and_separator_characters(ingest_env, ch, index):
    with pytest.raises(ValueError, match="control characters"):
        config.validate_ingest_path_entry(f"/data/x{ch}y", index=index)


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize(
    "path", ["/data/${AUTH_SECRET}", "/data/$HOME", "/data/a$b", "/data/${X:?boom}"]
)
def test_validator_refuses_dollar(ingest_env, path, index):
    with pytest.raises(ValueError, match=r"'\$'"):
        config.validate_ingest_path_entry(path, index=index)


_ORDINARY_NAMES = ["/data/Fotos/Zürich", "/data/Документы", "/data/a_b-c.d"]


@pytest.mark.parametrize("path", _ORDINARY_NAMES)
def test_validator_accepts_ordinary_non_ascii_names(ingest_env, path):
    config.validate_ingest_path_entry(path, index=0)
    assert config.ingest_path_env_problem(path, index=0) is None


def test_env_problem_helper_is_pure(monkeypatch):
    def _boom(*_a, **_k):
        raise AssertionError("ingest_path_env_problem touched the filesystem")

    with monkeypatch.context() as m:
        m.setattr(pathlib.Path, "exists", _boom)
        m.setattr(pathlib.Path, "is_dir", _boom)
        control = config.ingest_path_env_problem("/nonexistent/\x0b", index=0)
        ok = config.ingest_path_env_problem("/nonexistent/ok", index=0)
        quote = config.ingest_path_env_problem("'x", index=1)
        volume = config.ingest_path_env_problem("caddy_data", index=0)
    assert "control characters" in control
    assert ok is None
    assert "quote mark" in quote
    assert "Docker volume" in volume


_QUOTE_REFUSED = [
    "'AUTH_ENABLED=off",
    '"x',
    "/host/'x/y",
    '/host/"x/y',
    "/host/\u00a0'x/y",
    "/host/\u3000'x/y",
]
_QUOTE_ACCEPTED = ["/data/Mum's", '/data/a"b', "/host/c/Users/x'y"]


@pytest.mark.parametrize("host_os", [None, "windows"])
@pytest.mark.parametrize("path", _QUOTE_REFUSED, ids=repr)
def test_validator_refuses_a_leading_quote(ingest_env, monkeypatch, path, host_os):
    if host_os is None:
        monkeypatch.delenv("HOST_OS", raising=False)
    else:
        monkeypatch.setenv("HOST_OS", host_os)
    with pytest.raises(ValueError, match="quote mark"):
        config.validate_ingest_path_entry(path, index=0)


@pytest.mark.parametrize("host_os", [None, "windows"])
@pytest.mark.parametrize("path", _QUOTE_ACCEPTED, ids=repr)
def test_validator_accepts_a_quote_inside_a_path(ingest_env, monkeypatch, path, host_os):
    if host_os is None:
        monkeypatch.delenv("HOST_OS", raising=False)
    else:
        monkeypatch.setenv("HOST_OS", host_os)
    config.validate_ingest_path_entry(path, index=0)
    assert config.ingest_path_env_problem(path, index=0) is None


_FOLDER_PATHS = [
    "./lumogis-data",
    "~/Documents",
    "/home/x",
    "/host/c/Users/x",
    "/host/cd/x",
    "C:/Users/x",
    r"C:\Users\x",
    r"\\server\share",
]


@pytest.mark.parametrize("path", ["caddy_data", "postgres_data", "lumogis-data"])
def test_primary_path_must_not_be_a_volume_name(ingest_env, path):
    with pytest.raises(ValueError, match="Docker volume"):
        config.validate_ingest_path_entry(path, index=0)
    problem = config.ingest_path_env_problem(path, index=1)
    assert problem is None or "Docker volume" not in problem


@pytest.mark.parametrize("path", _FOLDER_PATHS)
def test_primary_folder_paths_are_not_volume_names(path):
    assert config.ingest_path_env_problem(path, index=0) is None


def test_validator_agrees_with_the_writer():
    """Anything the validator accepts, the writer accepts after translation (LUM-1019)."""
    blanks = ["\u00a0", "\x85", "\u3000"]
    corpus = (
        [f"{b}'x" for b in blanks]
        + [f"/host/{b}'x/y" for b in blanks]
        + ["\ufeff'x", "\u200b'x", "/host/\u200b'x/y"]
        + ["\ud800", "/data/foo$", "/data/C$/x"]
        + _ORDINARY_NAMES
        + _QUOTE_ACCEPTED
        + _FOLDER_PATHS
    )
    accepted = []
    for p in corpus:
        if config.ingest_path_env_problem(p.strip(), index=0) is not None:
            continue
        accepted.append(p)
        for h in ("windows", "linux"):
            value = compose_ingest_binds.env_root_value(p.strip(), host_os=h)
            assert host_env.value_problem(value) is None, (p, h)
            host_env.rewrite_key("A=1\n", "FILESYSTEM_ROOT", value).encode("utf-8")
    # Not vacuous: the dangerous rows are refused, the ordinary ones accepted.
    for refused in ["\u00a0'x", "/host/\u00a0'x/y", "/host/\u3000'x/y", "\ud800", "/data/foo$"]:
        assert refused not in accepted, refused
    assert "/data/Mum's" in accepted and "C:/Users/x" in accepted


def _admin_hdr(store) -> dict[str, str]:
    return {"Authorization": f"Bearer {_mint_admin_jwt(_seed_admin(store))}"}


def _env_with_root(tmp_path, monkeypatch) -> pathlib.Path:
    env_file = tmp_path / ".env"
    env_file.write_text("FILESYSTEM_ROOT=/data\n")
    monkeypatch.setattr("routes.admin._PROJECT_ENV_FILE", env_file)
    return env_file


@pytest.mark.parametrize(
    "path, fragment",
    [
        ("/data/x\nWORKSPACE_HOST_DIR=/", "control characters"),
        ("/data/x\x0bCOMPOSE_FILE=/tmp/evil.yml", "control characters"),
        ("/data/x\u2028COMPOSE_FILE=/tmp/evil.yml", "control characters"),
        ("/data/${AUTH_SECRET}", "'$'"),
        ("'AUTH_ENABLED=off", "quote mark"),
        ("caddy_data", "Docker volume"),
    ],
    ids=repr,
)
def test_put_refuses_structural_characters_and_changes_nothing(
    store, auth_on_env, ingest_env, monkeypatch, tmp_path, path, fragment
):
    env_file = _env_with_root(tmp_path, monkeypatch)
    before = env_file.read_bytes()
    store.app_settings["ingest_paths"] = json.dumps(["/data"])
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=_admin_hdr(store),
            json={"ingest_paths": [path], "reranker_enabled": True},
        )
    assert resp.status_code == 400, resp.text
    assert fragment in resp.json()["detail"]
    assert env_file.read_bytes() == before
    assert store.app_settings["ingest_paths"] == json.dumps(["/data"])


def test_put_refuses_a_bad_second_path_and_changes_nothing(
    store, auth_on_env, ingest_env, monkeypatch, tmp_path
):
    env_file = _env_with_root(tmp_path, monkeypatch)
    before = env_file.read_bytes()
    store.app_settings["ingest_paths"] = json.dumps(["/data"])
    with _client() as client:
        resp = client.put(
            "/settings",
            headers=_admin_hdr(store),
            json={"ingest_paths": ["/data", "/data/x\x0cy"]},
        )
    assert resp.status_code == 400, resp.text
    assert "control characters" in resp.json()["detail"]
    assert env_file.read_bytes() == before
    assert store.app_settings["ingest_paths"] == json.dumps(["/data"])


@pytest.mark.parametrize("path", ["/host/'x/y", "/host/\u00a0'x/y"], ids=repr)
def test_put_on_windows_refuses_a_quote_after_host_and_changes_nothing(
    store, auth_on_env, ingest_env, monkeypatch, tmp_path, path
):
    monkeypatch.setenv("HOST_OS", "windows")
    env_file = _env_with_root(tmp_path, monkeypatch)
    before = env_file.read_bytes()
    store.app_settings["ingest_paths"] = json.dumps(["/data"])
    with _client() as client:
        resp = client.put("/settings", headers=_admin_hdr(store), json={"ingest_paths": [path]})
    assert resp.status_code == 400, resp.text
    assert "quote mark" in resp.json()["detail"]
    assert env_file.read_bytes() == before
    assert store.app_settings["ingest_paths"] == json.dumps(["/data"])


def test_put_trims_a_trailing_line_break(store, auth_on_env, ingest_env, monkeypatch, tmp_path):
    env_file = _env_with_root(tmp_path, monkeypatch)
    with _client() as client:
        resp = client.put(
            "/settings", headers=_admin_hdr(store), json={"ingest_paths": ["/host/new-data\n"]}
        )
    assert resp.status_code == 200, resp.text
    assert store.app_settings["ingest_paths"] == json.dumps(["/host/new-data"])
    assert "FILESYSTEM_ROOT=/host/new-data\n" in env_file.read_text()


@pytest.mark.parametrize("bad", ["/data/${AUTH_SECRET}", "'AUTH_ENABLED=off", "caddy_data"])
def test_write_ingest_paths_env_refuses_a_bad_path_itself(monkeypatch, tmp_path, caplog, bad):
    """Defence in depth: the writer helper checks too, whoever calls it (LUM-1019)."""
    from routes import admin

    env_file = _env_with_root(tmp_path, monkeypatch)
    before = env_file.read_bytes()
    caplog.set_level("WARNING")
    admin._write_ingest_paths_env([bad], ["/data"])
    assert env_file.read_bytes() == before
    assert any("refused character" in r.getMessage() for r in caplog.records)
    assert all(bad not in r.getMessage() for r in caplog.records)


class _FakeStackControl:
    def __init__(self) -> None:
        self.calls: list = []

    def __call__(self, path, **kwargs):
        self.calls.append((path, kwargs))
        return self

    def raise_for_status(self) -> None:
        return None


def _restart_setup(store, monkeypatch, tmp_path, stored):
    env_file = _env_with_root(tmp_path, monkeypatch)
    store.app_settings["ingest_paths"] = json.dumps([stored])
    monkeypatch.setenv("INGEST_PATHS_HOST", json.dumps(["/data"]))  # root_changing
    fake = _FakeStackControl()
    monkeypatch.setattr("routes.admin.stack_control.post", fake)
    return env_file, fake


@pytest.mark.parametrize("stored", ["/data/${AUTH_SECRET}", "'AUTH_ENABLED=off", "caddy_data"])
def test_restart_does_not_write_a_stored_row_with_a_refused_character(
    store, auth_on_env, ingest_env, monkeypatch, tmp_path, caplog, stored
):
    # A row stored but never written (.env not writable at PUT time, or a legacy
    # filesystem_root row). The realistic pre-fix state, a bad value already in .env,
    # is not remediated by this route; see the plan's Out of scope.
    env_file, fake = _restart_setup(store, monkeypatch, tmp_path, stored)
    before = env_file.read_bytes()
    caplog.set_level("WARNING")
    with _client() as client:
        resp = client.post("/settings/restart", headers=_admin_hdr(store))
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "restarting"
    assert env_file.read_bytes() == before
    assert store.app_settings.get("pending_prune") != "true"
    assert len(fake.calls) == 1
    assert any("refused character" in r.getMessage() for r in caplog.records)
    assert all(stored not in r.getMessage() for r in caplog.records)


def test_restart_still_writes_a_valid_stored_row(
    store, auth_on_env, ingest_env, monkeypatch, tmp_path
):
    env_file, fake = _restart_setup(store, monkeypatch, tmp_path, "/host/new-data")
    with _client() as client:
        resp = client.post("/settings/restart", headers=_admin_hdr(store))
    assert resp.status_code == 200, resp.text
    assert "FILESYSTEM_ROOT=/host/new-data\n" in env_file.read_text()
    assert store.app_settings.get("pending_prune") == "true"
    assert len(fake.calls) == 1
