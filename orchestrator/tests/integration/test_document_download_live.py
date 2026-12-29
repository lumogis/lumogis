# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Download original on a real Postgres: who gets another member's file.

Only Postgres can prove the visibility rule, so the route runs as it ships, with three
signed-in members: Anna owns the document, Ben has Family access, Cleo has not.

Skips when Postgres is unreachable; ``LUMOGIS_REQUIRE_INTEGRATION_DB=1`` makes that fatal.
"""
# ruff: noqa: F811 - pytest fixtures are imported by name and requested by name

from __future__ import annotations

import pytest
from tests.integration.test_account_state_cascade_live import _app
from tests.integration.test_account_state_cascade_live import _connect
from tests.integration.test_account_state_cascade_live import _h
from tests.integration.test_account_state_cascade_live import _login
from tests.integration.test_account_state_cascade_live import auth_env  # noqa: F401
from tests.integration.test_account_state_cascade_live import cast  # noqa: F401
from tests.integration.test_account_state_cascade_live import live_postgres  # noqa: F401

_BYTES = b"%PDF-1.4 Anna's lease"
_STORED = "0123456789abcdef0123456789abcdef_"


@pytest.fixture
def anna_document(cast, live_postgres, monkeypatch, tmp_path):
    """Anna's uploaded file and its row, with the members who may ask for it."""
    ms = live_postgres
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(tmp_path))
    members = {name: cast.user(name) for name in ("anna", "ben", "cleo")}
    anna = members["anna"][0]
    ms.execute("UPDATE users SET allows_shared = FALSE WHERE id = %s", (members["cleo"][0],))
    folder = tmp_path / anna
    folder.mkdir()
    path = folder / f"{_STORED}lease.pdf"
    path.write_bytes(_BYTES)
    row = ms.fetch_one(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope) "
        "VALUES (%s, 'h', '.pdf', 1, %s, 'personal') RETURNING id",
        (str(path), anna),
    )
    yield ms, members, int(row["id"]), str(path)
    # The app closed the store it was given. The shared copy goes with its original.
    _connect().execute("DELETE FROM file_index WHERE user_id = %s", (anna,))


def _share(ms, owner: str, document_id: int, path: str) -> int:
    row = ms.fetch_one(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope, "
        "published_from) VALUES (%s, 'h', '.pdf', 1, %s, 'shared', %s) RETURNING id",
        (path, owner, document_id),
    )
    return int(row["id"])


def _download(client, token: str, document_id: int):
    return client.get(f"/api/v1/documents/{document_id}/download", headers=_h(token))


def _assert_file(resp) -> None:
    assert resp.status_code == 200, resp.text
    assert resp.content == _BYTES
    assert resp.headers["content-disposition"] == 'attachment; filename="lease.pdf"'


def _assert_not_found(resp) -> None:
    assert resp.status_code == 404, resp.text
    assert resp.json() == {"detail": {"error": "document_not_found"}}


def test_a_private_document_is_only_the_owners(anna_document):
    _ms, members, document_id, _path = anna_document
    with _app() as client:
        anna, ben = (_login(client, members[n][1]) for n in ("anna", "ben"))
        _assert_file(_download(client, anna, document_id))
        _assert_not_found(_download(client, ben, document_id))


def test_a_shared_document_is_for_members_with_family_access(anna_document):
    ms, members, document_id, path = anna_document
    shared_id = _share(ms, members["anna"][0], document_id, path)
    with _app() as client:
        ben, cleo = (_login(client, members[n][1]) for n in ("ben", "cleo"))
        _assert_file(_download(client, ben, shared_id))
        _assert_not_found(_download(client, ben, document_id))
        _assert_not_found(_download(client, cleo, shared_id))
        _assert_not_found(_download(client, cleo, document_id))

        ms.execute("DELETE FROM file_index WHERE id = %s", (shared_id,))
        _assert_not_found(_download(client, ben, shared_id))
