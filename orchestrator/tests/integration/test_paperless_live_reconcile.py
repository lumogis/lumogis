# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Deletion in a real paperless reaches real Postgres and real Qdrant (LUM-733).

The unit tests decide what the sweep does with each answer. This module checks that a
real server gives those answers: what a deleted, a trashed and a no-longer-visible
document look like, and that ``id__in`` filters.

Gate: ``make compose-test-paperless``. Isolation rules are those of
``test_paperless_live_pipeline.py``, whose fixtures this module reuses.
"""

from __future__ import annotations

import uuid

import httpx
import pytest
from adapters.paperless_source import PaperlessExistenceReader
from services.paperless_credentials import PaperlessConnection
from tests.integration._paperless_live_stores import DOCUMENTS
from tests.integration._paperless_seed import mint_token
from tests.integration.test_paperless_live_pipeline import _rows_for
from tests.integration.test_paperless_live_pipeline import _source
from tests.integration.test_paperless_live_pipeline import fixture_user  # noqa: F401
from tests.integration.test_paperless_live_pipeline import paperless_api  # noqa: F401
from tests.integration.test_paperless_live_pipeline import paperless_env  # noqa: F401
from tests.integration.test_paperless_live_pipeline import seeded_poll  # noqa: F401
from tests.integration.test_paperless_live_pipeline import tag  # noqa: F401

from services import paperless_reconcile

pytestmark = [pytest.mark.paperless_live]


@pytest.fixture(autouse=True)
def _always_due(monkeypatch):
    """The poll in ``seeded_poll`` has just swept, so nothing would be due for a while."""
    monkeypatch.setenv("PAPERLESS_RECONCILE_INTERVAL_S", "0")


def _auth(token):
    return {"Authorization": f"Token {token}"}


def _delete(base, token, doc_id):
    httpx.delete(
        f"{base}/api/documents/{doc_id}/", headers=_auth(token), timeout=30
    ).raise_for_status()


def _empty_trash(base, token, doc_id):
    httpx.post(
        f"{base}/api/trash/",
        headers=_auth(token),
        json={"documents": [doc_id], "action": "empty"},
        timeout=30,
    ).raise_for_status()


def _limited_token(base, token):
    """A token for a new user who may view documents but owns none."""
    name = f"lum733-{uuid.uuid4().hex[:8]}"
    password = uuid.uuid4().hex
    httpx.post(
        f"{base}/api/users/",
        headers=_auth(token),
        json={
            "username": name,
            "password": password,
            "is_active": True,
            "user_permissions": ["view_document"],
        },
        timeout=30,
    ).raise_for_status()
    return mint_token(base, name, password)


def _give_owner(base, token, doc_id):
    """Owned by the admin, so a user without a grant can no longer see it."""
    users = httpx.get(f"{base}/api/users/", headers=_auth(token), timeout=30).json()["results"]
    admin = next(u["id"] for u in users if u["is_superuser"])
    httpx.patch(
        f"{base}/api/documents/{doc_id}/",
        headers=_auth(token),
        json={"owner": admin},
        timeout=30,
    ).raise_for_status()


@pytest.mark.parametrize("emptied", [False, True], ids=["in-trash", "trash-emptied"])
def test_a_deleted_document_leaves_every_store(
    seeded_poll,  # noqa: F811
    fixture_user,  # noqa: F811
    paperless_env,  # noqa: F811
    monkeypatch,
    emptied,
):
    ms, vs, source_id, rows = seeded_poll
    base, token = paperless_env
    gone, kept = rows[0], {str(r["id"]) for r in rows[1:]}
    gone_path = f"paperless://{source_id}/documents/{gone['id']}"

    def _paths():
        return {
            p["payload"]["file_path"] for p in vs.scroll_collection(DOCUMENTS, user_id=fixture_user)
        }

    assert gone_path in _paths()
    _delete(base, token, gone["id"])
    if emptied:
        _empty_trash(base, token, gone["id"])

    def _sweep():
        return paperless_reconcile.sweep_source(
            _source(source_id, base, fixture_user, None), PaperlessConnection(base, token)
        )

    result = _sweep()
    if emptied:
        assert result.removed == [], "no trash evidence, so it waits for a later check"
        assert _sweep().removed == [], "the same day is too early"
        ms.execute(
            "UPDATE external_documents SET missing_since = missing_since - INTERVAL '25 hours' "
            "WHERE source_id = %s::uuid",
            (source_id,),
        )
        result = _sweep()

    assert result.removed == [gone["title"]]
    # The removed document's row stays, marked, so that it can come back from the trash.
    ledger = ms.fetch_all(
        "SELECT external_id, purged_at IS NOT NULL AS purged, "
        "removed_upstream_at IS NOT NULL AS removed_upstream "
        "FROM external_documents WHERE source_id = %s::uuid",
        (source_id,),
    )
    assert {r["external_id"]: (r["purged"], r["removed_upstream"]) for r in ledger} == {
        str(gone["id"]): (True, True),
        **{i: (False, False) for i in kept},
    }
    assert _paths() == {f"paperless://{source_id}/documents/{i}" for i in kept}
    listed = ms.fetch_all("SELECT file_path FROM file_index WHERE user_id = %s", (fixture_user,))
    assert {r["file_path"] for r in listed} == _paths()
    audit = ms.fetch_one(
        "SELECT result_summary FROM audit_log WHERE user_id = %s AND action_name = %s",
        (fixture_user, paperless_reconcile.ACTION_REMOVED),
    )
    assert gone["title"] in audit["result_summary"]

    monkeypatch.setenv("PAPERLESS_RECONCILE_INTERVAL_S", "1800")
    again = _sweep()
    assert again.checked == 0, "documents just checked are not due yet"


def test_a_document_hidden_from_the_token_is_not_taken_for_deleted(
    seeded_poll,  # noqa: F811
    fixture_user,  # noqa: F811
    paperless_env,  # noqa: F811
):
    ms, _vs, source_id, rows = seeded_poll
    base, token = paperless_env
    limited = _limited_token(base, token)
    _give_owner(base, token, rows[0]["id"])

    reader = PaperlessExistenceReader(PaperlessConnection(base, limited))
    assert rows[0]["id"] not in reader.present([r["id"] for r in rows]), "precondition: hidden"

    result = paperless_reconcile.sweep_source(
        _source(source_id, base, fixture_user, None), PaperlessConnection(base, limited)
    )

    assert (result.checked, result.removed, result.aborted) == (3, [], None)
    assert len(_rows_for(ms, source_id)) == 3


def test_a_refused_token_removes_nothing(
    seeded_poll,  # noqa: F811
    fixture_user,  # noqa: F811
    paperless_env,  # noqa: F811
):
    ms, _vs, source_id, rows = seeded_poll
    base, token = paperless_env
    _delete(base, token, rows[0]["id"])

    result = paperless_reconcile.sweep_source(
        _source(source_id, base, fixture_user, None), PaperlessConnection(base, "not-a-token")
    )

    assert result.aborted == "auth"
    assert len(_rows_for(ms, source_id)) == 3
