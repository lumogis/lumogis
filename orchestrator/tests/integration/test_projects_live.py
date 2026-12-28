# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The project memory boundary on a live Qdrant (LUM-1040).

Only a real Qdrant proves the filter dialect: nested ``should`` under ``must``, ``match any``
and ``must_not`` over the ``session_id`` / ``published_from`` payload keys. The embedder is a
stub with one fixed vector, so every seed scores above the 0.40 threshold; nothing here asserts
relevance. Both directions are asserted in one call each so a pass cannot be an empty result.

Which summaries an answer used is server-computed, so the Playwright spec does not assert it
(vacuous-test principle); this file and ``tests/test_projects_service.py`` are the proof.
"""

from __future__ import annotations

import os
import uuid

import pytest
from services.memory import conversation_payload
from services.projects import RecallBoundary
from tests.integration._pgguard import require_postgres

import config
from services import memory

DIM = 768


class _Embedder:
    vector_size = DIM

    def embed(self, text):
        return [1.0] + [0.0] * (DIM - 1)


@pytest.fixture
def qdrant(monkeypatch):
    from adapters.qdrant_store import QdrantStore

    try:
        vs = QdrantStore(url=os.environ.get("QDRANT_URL", "http://qdrant:6333"))
        vs.create_collection("conversations", DIM)
        vs.ensure_payload_index("conversations", "scope")
        vs.ensure_payload_index("conversations", "user_id")
        vs.ensure_payload_index("conversations", "session_id")
        vs.ensure_payload_index("conversations", "published_from")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Qdrant")
        return None
    monkeypatch.setitem(config._instances, "vector_store", vs)
    monkeypatch.setitem(config._instances, "embedder", _Embedder())
    return vs


def _put(vs, *, item_id, user, scope="personal", **extra):
    vs.upsert(
        collection="conversations",
        id=str(uuid.uuid4()),
        vector=[1.0] + [0.0] * (DIM - 1),
        payload=conversation_payload(
            item_id=item_id, summary=f"summary of {item_id}", user_id=user, scope=scope, **extra
        ),
    )


def _recall(user, boundary):
    hits = memory.retrieve_context("anything", limit=50, user_id=user, boundary=boundary)
    return {h.session_id for h in hits}


def test_project_recall_and_ordinary_recall_are_exclusive(qdrant):
    tag = uuid.uuid4().hex[:8]
    anna = f"anna-{tag}"
    ben = f"ben-{tag}"
    a1, a2, a3, n1, b1 = (str(uuid.uuid4()) for _ in range(5))
    b1_projection = str(uuid.uuid4())
    _put(qdrant, item_id=a1, user=anna)  # a chat in project P
    _put(qdrant, item_id=a2, user=anna)  # a chat in project Q
    _put(qdrant, item_id=a3, user=anna)  # a chat in no project
    _put(qdrant, item_id=n1, user=anna, note_id=n1)  # a note
    # Ben's shared summary of his chat b1 in Anna's shared project P
    _put(qdrant, item_id=b1_projection, user=ben, scope="shared", published_from=b1)

    inside = RecallBoundary("project", (a1, b1))
    assert _recall(anna, inside) == {a1, b1_projection}

    outside = RecallBoundary("outside", (a1, a2, b1))
    assert _recall(anna, outside) == {a3, n1}  # no chat of any project, notes included

    empty = RecallBoundary("outside")  # no chat is in a project: today's filter
    assert _recall(anna, empty) == {a1, a2, a3, n1, b1_projection}
    assert _recall(anna, None) == {a1, a2, a3, n1, b1_projection}  # MCP stays project-blind
    assert _recall(anna, RecallBoundary("closed")) == set()
    assert _recall(anna, RecallBoundary("project")) == set()


def test_another_members_personal_summaries_never_enter_a_boundary(qdrant):
    tag = uuid.uuid4().hex[:8]
    anna, ben = f"anna-{tag}", f"ben-{tag}"
    mine, his = str(uuid.uuid4()), str(uuid.uuid4())
    _put(qdrant, item_id=mine, user=anna)
    _put(qdrant, item_id=his, user=ben)
    got = _recall(anna, RecallBoundary("project", (mine, his)))
    assert got == {mine}  # the chat id list is a filter, not a grant
