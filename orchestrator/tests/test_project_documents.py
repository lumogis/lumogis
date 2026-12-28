# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Which documents belong to a project for a reader (LUM-173). The SQL that limits the
chat half to the reader's own chats runs in ``tests/integration/test_document_search_live.py``."""

# ruff: noqa: F811  (fixtures imported by name)

from __future__ import annotations

import pytest
from auth import UserContext
from tests._document_search_fakes import ME
from tests._document_search_fakes import PROJECT
from tests._document_search_fakes import install

from services import projects

USER = UserContext(user_id=ME, allows_shared=True)


@pytest.fixture
def store(monkeypatch):
    return install(monkeypatch)[0]


def test_project_files_uploads_and_picked_files_all_count(store):
    filed = store.add("letter.pdf")
    uploaded = store.add("CV.pdf")
    picked = store.add("refs.pdf", owner="ben", scope="shared", published_from=90)
    store.add("outside.pdf")
    store.project_files = [filed["id"]]
    store.chat_rows = [
        {"source": "upload", "document_id": None, "stored_path": uploaded["file_path"]},
        {"source": "upload", "document_id": None, "stored_path": None},
        {"source": "library", "document_id": 90, "stored_path": None},  # by its source id
    ]
    assert projects.document_ids(USER, PROJECT) == {filed["id"], uploaded["id"], picked["id"]}


def test_an_unknown_project_is_not_found(store):
    with pytest.raises(projects.ProjectNotFound):
        projects.document_ids(USER, "22222222-2222-4222-9222-222222222222")


def test_a_shared_copy_is_labelled_through_its_source_id(store):
    copy = store.add("refs.pdf", owner="ben", scope="shared", published_from=90)
    store.labels = [{"document_id": 90, "project_id": PROJECT, "name": "Job hunt"}]
    doc = projects.readable_copies(USER, [copy["id"]])[copy["id"]]
    (ref,) = projects.projects_of_documents(USER, [doc])[copy["id"]]
    assert (ref.project_id, ref.name) == (PROJECT, "Job hunt")
