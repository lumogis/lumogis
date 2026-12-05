# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Regression: :class:`adapters.qdrant_store.QdrantStore` must honour ``should`` filters.

Default :func:`visibility.visible_qdrant_filter` emits a top-level ``should`` (household
union). Ignoring it previously produced ``Filter(must=[])``, which is not a restrictive
filter in Qdrant — a cross-tenant isolation failure for semantic search / CONTEXT_BUILDING.
"""

from __future__ import annotations

import pytest

# Heavy runtime adapter: qdrant-client is not in requirements-test.txt (it is a
# requirements-core dep). Skip cleanly when absent instead of breaking collection
# for the whole suite; runs normally where qdrant-client is installed (CI/core).
pytest.importorskip("qdrant_client")

from adapters.qdrant_store import QdrantStore  # noqa: E402
from auth import UserContext  # noqa: E402
from qdrant_client.models import FieldCondition  # noqa: E402
from qdrant_client.models import Filter  # noqa: E402
from qdrant_client.models import MatchAny  # noqa: E402
from qdrant_client.models import MatchValue  # noqa: E402
from visibility import visible_qdrant_filter  # noqa: E402


def test_build_filter_default_visibility_uses_should_or_union() -> None:
    d = visible_qdrant_filter(UserContext(user_id="alice"))
    flt = QdrantStore._build_filter(d)
    assert flt.should is not None
    assert len(flt.should) == 2
    assert flt.must is None
    # Branch 1: personal + user_id
    b0 = flt.should[0]
    assert isinstance(b0, Filter)
    assert b0.must is not None and len(b0.must) == 2
    assert b0.must[0] == FieldCondition(key="scope", match=MatchValue(value="personal"))
    assert b0.must[1] == FieldCondition(key="user_id", match=MatchValue(value="alice"))
    # Branch 2: shared or system
    b1 = flt.should[1]
    assert isinstance(b1, Filter)
    assert b1.must is not None and len(b1.must) == 1
    assert b1.must[0] == FieldCondition(key="scope", match=MatchAny(any=["shared", "system"]))


def test_build_filter_personal_scope_top_level_must() -> None:
    d = visible_qdrant_filter(UserContext(user_id="bob"), scope_filter="personal")
    flt = QdrantStore._build_filter(d)
    assert flt.should is None
    assert flt.must is not None and len(flt.must) == 2


def test_build_filter_entity_merge_style_must() -> None:
    flt = QdrantStore._build_filter({"must": [{"key": "entity_id", "match": {"value": "e-1"}}]})
    assert flt.must is not None and len(flt.must) == 1
    assert flt.must[0] == FieldCondition(key="entity_id", match=MatchValue(value="e-1"))


def test_build_filter_visibility_and_file_path_and_merge() -> None:
    from services.auto_rag import _merge_file_path_filter

    base = visible_qdrant_filter(UserContext(user_id="alice"))
    merged = _merge_file_path_filter(base, "/pinned.pdf")
    flt = QdrantStore._build_filter(merged)
    assert flt.must is not None and len(flt.must) == 2
    nested = flt.must[0]
    assert isinstance(nested, Filter)
    assert nested.should is not None
    assert flt.must[1] == FieldCondition(key="file_path", match=MatchValue(value="/pinned.pdf"))
