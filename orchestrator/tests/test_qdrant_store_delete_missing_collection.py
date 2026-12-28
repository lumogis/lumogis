# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Deleting from a Qdrant collection that does not exist is not an error.

Collections are created when the embedder first answers, so a stack where no
embedder has run has no ``conversations`` collection, and a delete there has
nothing to delete. :class:`adapters.qdrant_store.QdrantStore` treats Qdrant's
404 as a no-op **only** when ``collection_exists`` confirms the collection is
missing; every other error is raised unchanged.

The stub client below fails the way the real REST client does: a missing
collection is ``UnexpectedResponse`` with status 404, an unreachable server is
``ResponseHandlingException``. U9 uses the real client against a closed port.
"""

from __future__ import annotations

import logging

import pytest

pytest.importorskip("qdrant_client")

import httpx  # noqa: E402
from adapters.qdrant_store import QdrantStore  # noqa: E402
from qdrant_client import QdrantClient  # noqa: E402
from qdrant_client.http.exceptions import ResponseHandlingException  # noqa: E402
from qdrant_client.http.exceptions import UnexpectedResponse  # noqa: E402
from qdrant_client.models import Filter  # noqa: E402

_FILTER = {"must": [{"key": "note_id", "match": {"value": "n-1"}}]}
METHODS = [
    pytest.param("delete", ("conversations", "p-1"), id="delete"),
    pytest.param("delete_where", ("conversations", _FILTER), id="delete_where"),
]


def _404() -> UnexpectedResponse:
    return UnexpectedResponse(
        404,
        "Not Found",
        b'{"status":{"error":"Not found: Collection `conversations` doesn\'t exist!"}}',
        httpx.Headers(),
    )


def _500() -> UnexpectedResponse:
    return UnexpectedResponse(500, "Internal Server Error", b"{}", httpx.Headers())


class _StubClient:
    """Records calls; ``delete`` and ``collection_exists`` behave as each test sets."""

    def __init__(self) -> None:
        self.delete_calls: list[dict] = []
        self.exists_calls: list[dict] = []
        self.delete_raises: BaseException | None = None
        self.exists_result: bool | BaseException = False

    def delete(self, **kwargs) -> None:
        self.delete_calls.append(kwargs)
        if self.delete_raises is not None:
            raise self.delete_raises

    def count(self, **kwargs):
        raise self.delete_raises

    def collection_exists(self, **kwargs) -> bool:
        self.exists_calls.append(kwargs)
        if isinstance(self.exists_result, BaseException):
            raise self.exists_result
        return self.exists_result


@pytest.fixture
def store() -> QdrantStore:
    s = QdrantStore.__new__(QdrantStore)
    s._client = _StubClient()
    return s


@pytest.mark.parametrize(("method", "args"), METHODS)
def test_missing_collection_is_nothing_to_delete(store, method, args, caplog):  # U1
    store._client.delete_raises = _404()
    store._client.exists_result = False

    with caplog.at_level(logging.DEBUG, logger="adapters.qdrant_store"):
        assert getattr(store, method)(*args) is None

    assert store._client.exists_calls == [{"collection_name": "conversations"}]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.parametrize(("method", "args"), METHODS)
def test_success_path_never_asks_whether_the_collection_exists(store, method, args):  # U2
    getattr(store, method)(*args)

    assert store._client.exists_calls == []
    [call] = store._client.delete_calls
    assert call["collection_name"] == "conversations"
    if method == "delete":
        assert call["points_selector"] == ["p-1"]
    else:
        assert isinstance(call["points_selector"], Filter)


@pytest.mark.parametrize(("method", "args"), METHODS)
def test_404_for_an_existing_collection_is_raised(store, method, args):  # U3
    original = _404()
    store._client.delete_raises = original
    store._client.exists_result = True

    with pytest.raises(UnexpectedResponse) as excinfo:
        getattr(store, method)(*args)

    assert excinfo.value is original


@pytest.mark.parametrize(("method", "args"), METHODS)
def test_a_failing_exists_check_raises_the_original_404(store, method, args):  # U4
    original = _404()
    store._client.delete_raises = original
    store._client.exists_result = RuntimeError("boom")

    with pytest.raises(UnexpectedResponse) as excinfo:
        getattr(store, method)(*args)

    assert excinfo.value is original
    assert len(store._client.exists_calls) == 1


@pytest.mark.parametrize(("method", "args"), METHODS)
def test_a_5xx_is_raised_without_an_exists_check(store, method, args):  # U5
    original = _500()
    store._client.delete_raises = original

    with pytest.raises(UnexpectedResponse) as excinfo:
        getattr(store, method)(*args)

    assert excinfo.value is original
    assert store._client.exists_calls == []


@pytest.mark.parametrize(("method", "args"), METHODS)
def test_a_connection_error_is_raised(store, method, args):  # U6
    original = ResponseHandlingException(httpx.ConnectError("refused"))
    store._client.delete_raises = original

    with pytest.raises(ResponseHandlingException) as excinfo:
        getattr(store, method)(*args)

    assert excinfo.value is original
    assert store._client.exists_calls == []


def test_delete_where_bad_filter_raises_before_any_client_call(store):  # U7
    with pytest.raises(ValueError):
        store.delete_where("conversations", {"must_not": [{"key": "a", "match": {"value": "b"}}]})

    assert store._client.delete_calls == []
    assert store._client.exists_calls == []


def test_other_collections_follow_the_same_rule(store):  # U8
    store._client.delete_raises = _404()
    store._client.exists_result = False

    assert store.delete_where("documents", _FILTER) is None

    assert store._client.exists_calls == [{"collection_name": "documents"}]


def test_a_count_in_a_missing_collection_is_zero(store):
    store._client.delete_raises = _404()
    store._client.exists_result = False

    assert store.count_where("conversations", _FILTER) == 0


@pytest.mark.parametrize(
    ("error", "exists"),
    [(_404(), True), (_404(), RuntimeError("boom")), (_500(), False)],
    ids=["404-existing", "exists-check-fails", "500"],
)
def test_a_count_raises_every_other_error(store, error, exists):
    store._client.delete_raises = error
    store._client.exists_result = exists

    with pytest.raises(UnexpectedResponse) as excinfo:
        store.count_where("conversations", _FILTER)

    assert excinfo.value is error


def test_unreachable_qdrant_still_raises():  # U9
    s = QdrantStore.__new__(QdrantStore)
    s._client = QdrantClient(url="http://127.0.0.1:9", check_compatibility=False, timeout=1)

    with pytest.raises(Exception) as excinfo:
        s.delete("conversations", "00000000-0000-0000-0000-000000000001")

    exc = excinfo.value
    assert not isinstance(exc, UnexpectedResponse) or exc.status_code != 404
