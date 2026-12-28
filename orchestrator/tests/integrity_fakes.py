# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Shared fakes for the Data check tests (LUM-970).

``FakeVectorStore`` fails the way ``QdrantStore`` fails: ``iter_points`` is a
generator that raises while being consumed (not when called), ``retrieve_payloads``
returns only the ids that still exist, with only the asked-for fields, and ``delete``
of a missing id is silent.
"""

from __future__ import annotations


class FakeVectorStore:
    def __init__(self) -> None:
        self.collections: dict[str, dict[str, dict]] = {"documents": {}, "conversations": {}}
        self.deleted: list[tuple[str, str]] = []
        self.fail_iter: Exception | None = None
        self.iter_calls: list[str] = []
        # Called after a collection has been fully scrolled: models a writer that
        # lands a row in Postgres during the run (ingest upserts points first).
        self.after_scroll: dict[str, object] = {}

    # -- seeding -----------------------------------------------------------
    def add(self, collection: str, point_id: str, payload: dict) -> None:
        self.collections.setdefault(collection, {})[point_id] = dict(payload)

    # -- the surface the data check probes ----------------------------------
    def iter_points(self, name: str, *, payload_fields: list[str], batch_size: int = 256):
        self.iter_calls.append(name)
        if self.fail_iter is not None:
            raise self.fail_iter
        for pid, payload in list(self.collections.get(name, {}).items()):
            yield {"id": pid, "payload": {k: v for k, v in payload.items() if k in payload_fields}}
        hook = self.after_scroll.get(name)
        if hook is not None:
            hook()  # type: ignore[operator]

    def retrieve_payloads(self, name: str, ids: list[str], *, payload_fields: list[str]):
        pts = self.collections.get(name, {})
        return {
            i: {k: v for k, v in pts[i].items() if k in payload_fields} for i in ids if i in pts
        }

    def count_where(self, collection: str, flt: dict) -> int:
        must = {c["key"]: c["match"]["value"] for c in flt.get("must", [])}
        return sum(
            1
            for p in self.collections.get(collection, {}).values()
            if all(p.get(k) == v for k, v in must.items())
        )

    def delete_where(self, collection: str, flt: dict) -> None:
        must = {c["key"]: c["match"]["value"] for c in flt.get("must", [])}
        pts = self.collections.get(collection, {})
        for pid in [i for i, p in pts.items() if all(p.get(k) == v for k, v in must.items())]:
            pts.pop(pid)

    def delete(self, collection: str, id: str) -> None:
        self.deleted.append((collection, id))
        self.collections.get(collection, {}).pop(id, None)

    def ping(self) -> bool:
        return True


class NoIterVectorStore:
    """A store without ``iter_points`` (a non-Qdrant adapter)."""

    def ping(self) -> bool:
        return True
