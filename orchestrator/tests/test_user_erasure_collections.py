# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Every Qdrant collection the product names is one that member erasure clears (LUM-188)."""

from __future__ import annotations

import ast
from pathlib import Path

from services.embedding_readiness import _EMBED_COLLECTIONS
from services.sharing_registry import SHAREABLE_RESOURCES

ROOT = Path(__file__).resolve().parents[1]
_SKIP = {"tests", "benchmarks"}


def _named_collections() -> dict[str, str]:
    """``collection name -> file`` for every literal the code writes a collection by.

    Read from the source: ``collection=`` / ``qdrant_collection=`` arguments, the first
    argument of ``upsert`` and ``create_collection``, and ``COLLECTION = "..."`` constants.
    """
    found = {cfg["collection"]: "sharing_registry" for cfg in SHAREABLE_RESOURCES.values()}
    for path in ROOT.rglob("*.py"):
        if _SKIP & set(path.relative_to(ROOT).parts):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            values: list = []
            if isinstance(node, ast.Call):
                values = [
                    k.value for k in node.keywords if k.arg in ("collection", "qdrant_collection")
                ]
                if getattr(node.func, "attr", "") in ("upsert", "create_collection"):
                    values += node.args[:1]
            elif isinstance(node, ast.Assign):
                names = [getattr(t, "id", "") for t in node.targets]
                if any(n.lstrip("_") == "COLLECTION" for n in names):
                    values = [node.value]
            for value in values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    found[value.value] = str(path.relative_to(ROOT))
    return found


def test_every_collection_written_to_is_one_erasure_clears(monkeypatch):
    from tests._fakes import MockVectorStore

    import config
    from services import user_erasure

    named = _named_collections()
    assert "memories" in named  # negative control: the scan sees a constant's writer

    vs = MockVectorStore()
    for coll in named:
        vs.upsert(coll, "p", [0.0], {"user_id": "gone"})
    monkeypatch.setattr(config, "get_vector_store", lambda: vs)
    monkeypatch.setattr(config, "get_metadata_store", lambda: _NoKeptItems())

    user_erasure._erase_vectors("gone", [], user_erasure._StoreResult())

    left = {c: named[c] for c in named if vs.count(c)}
    assert left == {}, "add the collection to embedding_readiness._EMBED_COLLECTIONS"
    assert set(named) <= set(_EMBED_COLLECTIONS)


class _NoKeptItems:
    def fetch_all(self, *_a, **_k):
        return []
