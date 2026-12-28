# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Renew the search vectors that the current embedding model behaviour did not make.

Every point carries ``embed_space``, the id of the vector space that made its
vector. A space is recognised by behaviour: three fixed sentences are embedded and
compared with the stored ones, so a new Ollama that splits words differently is
noticed and one that changes nothing is not.

The pass writes vectors in place and never inserts a point, so nothing that was
deleted or un-shared can come back. It keeps no progress of its own: what is left
to do is what carries another mark (``"-<id>"``: no text to renew it from).

Never logs text, names or titles.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
import uuid
from dataclasses import dataclass
from dataclasses import replace
from typing import Any

import httpx
import settings_store
from models.api_v1 import AdminDiagnosticsWarning
from services.ingest import _embed_batch_halving

import config
from services import app_update
from services import embed_text
from services import ollama_model_install

_log = logging.getLogger(__name__)

BATCH = 8
MAX_PAUSE_S = 5.0
MATCH = 0.98
KEEP_SPACES = 5
SETTING = "search_vector_spaces"
#: Payload key the store keeps the space id in.
_MARK = "embed_space"
#: Its value between a renewed vector and the check of its text. Not "", which other
#: writers use: a vector one of them puts there meanwhile must be told apart.
RENEWING = "renewing"
#: The small ones first, so they are right within minutes.
COLLECTIONS = ("memories", "entities", "conversations", "signals", "documents")
LOOK_EVERY_S = 3600.0
_PROBE = "dimension probe"
_PROBES = (
    _PROBE,
    "The Invoice for the Garden Fence",
    "Zahnarzttermin für Jürgen Müller am Dienstag",
)


@dataclass(frozen=True)
class Space:
    id: str
    model: str
    size: int


@dataclass(frozen=True)
class Status:
    state: str = "idle"  # idle, waiting, running, failed_some, wrong_size
    done: int = 0
    total: int = 0
    failed: int = 0
    old_size: int = 0
    new_size: int = 0


class _WrongSize(Exception):
    def __init__(self, old: int, new: int) -> None:
        super().__init__(old, new)
        self.old, self.new = old, new


class _SpaceChanged(Exception):
    pass


_lock = threading.Lock()
_status = Status()
_thread: threading.Thread | None = None
#: ``(collection, point id)`` of texts that can't be embedded, until a restart or another space.
_failed: set[tuple[str, str]] = set()
_failed_space: str | None = None
_looked: float | None = None
_no_methods_logged = False


def reset_for_tests() -> None:
    global _status, _thread, _failed_space, _looked, _no_methods_logged
    with _lock:
        _status = Status()
    _failed.clear()
    _thread = _failed_space = _looked = None
    _no_methods_logged = False


def status() -> Status:
    with _lock:
        return _status


def _set(**changes: Any) -> None:
    global _status
    with _lock:
        _status = replace(_status, **changes)


def _rest_state() -> str:
    return "failed_some" if _failed else "idle"


# --------------------------------------------------------------------- the space


def _cosine(a: list[float], b: list[float]) -> float:
    norm = math.hypot(*a) * math.hypot(*b)
    return sum(x * y for x, y in zip(a, b)) / norm if norm else 0.0


def _same_space(entry: dict, size: int, probes: list[list[float]]) -> bool:
    try:
        return entry["size"] == size and all(
            _cosine(a, b) >= MATCH for a, b in zip(entry["probes"], probes, strict=True)
        )
    except (KeyError, TypeError, ValueError):
        return False


def resolve_space(embedder, ms) -> Space:
    """The id of the space the embedder works in now; stored when it is a new one.

    Raises when the embedder or ``app_settings`` fails: without a stored space
    nothing may be marked.
    """
    global _looked
    probes = [[round(x, 5) for x in embedder.embed(text)] for text in _PROBES]
    size = len(probes[0])
    try:
        known = json.loads(settings_store.get_setting(SETTING, ms) or "[]")
    except ValueError:
        known = []
    if not isinstance(known, list):
        known = []
    entry = next((e for e in known if _same_space(e, size, probes)), None)
    if entry is None:
        entry = {
            "id": uuid.uuid4().hex,
            "model": os.environ.get("EMBEDDING_MODEL", "nomic-embed-text"),
            "size": size,
            "probes": probes,
        }
        settings_store.put_settings(ms, {SETTING: json.dumps([entry, *known][:KEEP_SPACES])})
        if known:
            _log.info("search_refresh: the embedding model behaves differently from before")
    _looked = time.monotonic()
    return Space(id=entry["id"], model=entry.get("model", ""), size=size)


def _other_size(vs, size: int) -> int | None:
    """The size of a collection that does not fit vectors of ``size``, if there is one."""
    vector_size = getattr(vs, "vector_size", None)
    if vector_size is None:
        return None
    for collection in COLLECTIONS:
        old = vector_size(collection)
        if isinstance(old, int) and old != size:
            return old
    return None


def activate(embedder, vs) -> None:
    """Tell the store which space new vectors are in, before anything is written.

    Never raises: a store that is not told marks nothing, and the worker tries again.
    """
    try:
        size = embedder.vector_size
        old = _other_size(vs, size)
        if old is not None:
            _set(state="wrong_size", old_size=old, new_size=size)
            _log.error(
                "The search index holds vectors of %d numbers, EMBEDDING_MODEL=%s makes %d. "
                "Search and saving don't work until EMBEDDING_MODEL in .env is set back.",
                old,
                os.environ.get("EMBEDDING_MODEL", "nomic-embed-text"),
                size,
            )
        space = resolve_space(embedder, config.get_metadata_store())
        set_space = getattr(vs, "set_embedding_space", None)
        if set_space is not None:
            set_space(space.id)
    except Exception as exc:  # noqa: BLE001 - never blocks embedding_ready
        _log.warning("search_refresh: the search index is not marked yet (%s)", type(exc).__name__)


# ----------------------------------------------------------------------- the texts


def _is_uuid(value: object) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def _payload_text(collection: str, payload: dict) -> str | None:
    """The text of a point whose payload holds it (documents, chats and notes, entries)."""
    if collection == "documents":
        text = payload.get("text")
        return embed_text.document_chunk(payload.get("heading_path"), text) if text else None
    if collection == "conversations":
        # Older shared notes and voice memos hold their text under other keys (LUM-954).
        summary = payload.get("summary") or payload.get("text") or payload.get("transcript")
        topics = payload.get("topics")
        if isinstance(topics, list):
            return embed_text.session(summary or "", topics)
        return summary or None
    name, kind = payload.get("name"), payload.get("entity_type")
    if not name:
        return None
    if payload.get("published_from"):
        return embed_text.shared_entity(name, kind or "")
    return embed_text.entity(name, kind or "", payload.get("context_tags") or [])


def _texts(collection: str, points: dict[str, dict], ms) -> dict[str, str]:
    """``{point id: text}``; a point without a text to embed is left out."""
    texts: dict[str, Any] = {}
    if collection == "memories":
        ids = [str(p["memory_id"]) for p in points.values() if p.get("memory_id")]
        rows = ms.fetch_all(
            # SCOPE-EXEMPT: the text only becomes the vector of the point that already
            # stands for this row; nothing is shown or logged.
            "SELECT id, content FROM memories WHERE id = ANY(%s)",
            (ids,),
        )
        content = {str(r["id"]): r["content"] for r in rows}
        texts = {i: content.get(str(p.get("memory_id"))) for i, p in points.items()}
    elif collection == "signals":
        ids = [str(p["signal_id"]) for p in points.values() if _is_uuid(p.get("signal_id"))]
        rows = ms.fetch_all(
            # SCOPE-EXEMPT: the text only becomes the vector of the point that already
            # stands for this row; nothing is shown or logged.
            "SELECT signal_id::text AS signal_id, title, content_summary, published_from "
            "FROM signals WHERE signal_id = ANY(%s::uuid[])",
            (ids,),
        )
        found = {
            str(r["signal_id"]): embed_text.shared_signal(
                r["title"] or "", r["content_summary"] or ""
            )
            if r["published_from"]
            else r["content_summary"]
            for r in rows
        }
        texts = {i: found.get(str(p.get("signal_id"))) for i, p in points.items()}
    else:
        for point_id, payload in points.items():
            try:
                texts[point_id] = _payload_text(collection, payload)
            except TypeError:  # a payload from an archive with the wrong types
                continue
    return {i: t for i, t in texts.items() if isinstance(t, str) and t}


# ------------------------------------------------------------------------ the pass


def _embed(embedder, collection: str, texts: dict[str, str]) -> dict[str, list[float]]:
    """Vectors by point id. A text that alone can't be embedded goes into ``_failed``;
    raises when the embedder does not answer at all."""
    errors = (httpx.TransportError, httpx.HTTPStatusError)
    try:
        return dict(zip(texts, _embed_batch_halving(embedder, list(texts.values())), strict=True))
    except errors:
        vectors = {}
        for point_id, text in texts.items():
            try:
                vectors[point_id] = embedder.embed(text)
            except errors:
                embedder.embed(_PROBE)
                try:  # again: a short outage is over by now
                    vectors[point_id] = embedder.embed(text)
                except errors:
                    _give_up(collection, point_id)
        return vectors


def _give_up(collection: str, point_id: int | str) -> None:
    _failed.add((collection, point_id))
    _set(failed=len(_failed))


def _reread(vs, collection: str, ids: list) -> dict:
    """``{point id: payload}`` of those still there, under the ids as given."""
    found = vs.retrieve_payloads(collection, ids, payload_fields=None)
    return {i: found[str(i)] for i in ids if str(i) in found}


def _renew(collection: str, points: dict[str, dict], space: Space, vs, ms, embedder) -> None:
    texts = _texts(collection, points, ms)
    vs.mark_points(collection, [i for i in points if i not in texts], "-" + space.id)
    if not texts:
        return
    vectors = _embed(embedder, collection, texts)
    for vector in vectors.values():
        if len(vector) != space.size:
            raise _WrongSize(space.size, len(vector))
    # Ollama may have been replaced since the pass began, and these vectors are then
    # not of its space.
    now_id = resolve_space(embedder, ms).id
    if now_id != space.id:
        vs.set_embedding_space(now_id)
        raise _SpaceChanged
    # A point rewritten since the scroll has a newer vector, and a signal's writer writes
    # it before its row, so the text alone can't tell. Leave it to the next pass.
    present = _reread(vs, collection, list(vectors))
    vectors = {i: v for i, v in vectors.items() if present.get(i) == points[i]}
    vs.update_vectors(collection, vectors, RENEWING)
    present = _reread(vs, collection, list(vectors))
    now = _texts(collection, present, ms)
    # Another mark is a writer's own, on its own vector: don't touch it.
    same = [i for i, p in present.items() if now.get(i) == texts[i] and p.get(_MARK) == RENEWING]
    vs.mark_points(collection, same, space.id)


def _all_answer(vs, ms, embedder) -> bool:
    """A cheap call each: is a failed batch the fault of one of its points?"""
    try:
        return bool(vs.ping() and ms.ping() and embedder.embed(_PROBE))
    except Exception:  # noqa: BLE001
        return False


def _renew_batch(collection: str, points: dict, space: Space, vs, ms, embedder) -> None:
    """``_renew``; one bad point must not stop the renewal for good."""
    try:
        _renew(collection, points, space, vs, ms, embedder)
        return
    except (_WrongSize, _SpaceChanged):
        raise
    except Exception:
        if not _all_answer(vs, ms, embedder):
            raise
    for point_id, payload in points.items():
        try:
            _renew(collection, {point_id: payload}, space, vs, ms, embedder)
        except (_WrongSize, _SpaceChanged):
            raise
        except Exception as exc:
            if not _all_answer(vs, ms, embedder):
                raise
            _log.warning("search_refresh: a piece could not be renewed (%s)", type(exc).__name__)
            _give_up(collection, point_id)


def _must_wait() -> bool:
    """An unfinished update could still go back, and going back would not undo this."""
    return app_update.update_unfinished() or ollama_model_install.in_progress()


def _left(vs, space_id: str) -> dict[str, int]:
    """Out-of-date points per collection, without those known to fail."""
    for collection in COLLECTIONS:
        ids = [i for c, i in _failed if c == collection]
        if not ids:
            continue
        present = _reread(vs, collection, ids)
        for i in ids:  # gone, or renewed by a writer: no longer part of the count
            if i not in present or present[i].get(_MARK) in (space_id, f"-{space_id}"):
                _failed.discard((collection, i))
    _set(failed=len(_failed))
    if not _failed and status().state == "failed_some":
        _set(state="idle")
    return {
        c: max(vs.count_outdated(c, space_id) - sum(1 for f, _ in _failed if f == c), 0)
        for c in COLLECTIONS
    }


def run_pass() -> None:
    """Renew every out-of-date point, a batch at a time. A failure ends the pass."""
    global _failed_space
    try:
        vs = config.get_vector_store()
        ms = config.get_metadata_store()
        embedder = config.get_embedder()
        space = resolve_space(embedder, ms)
        vs.set_embedding_space(space.id)
        if space.id != _failed_space:
            _failed.clear()
            _failed_space = space.id
            _set(failed=0)
        old = _other_size(vs, space.size)
        if old is not None:
            raise _WrongSize(old, space.size)
        total = sum(_left(vs, space.id).values())
        if not total:
            _set(state=_rest_state())
            return
        _set(state="running", done=0, total=total)
        done = 0
        for collection in COLLECTIONS:
            for batch in vs.outdated_points(collection, space.id, BATCH):
                if _must_wait():
                    _set(state="waiting")
                    return
                points = {
                    p["id"]: p["payload"] for p in batch if (collection, p["id"]) not in _failed
                }
                if not points:
                    continue
                started = time.monotonic()
                _renew_batch(collection, points, space, vs, ms, embedder)
                done += len(points)
                _set(done=min(done, total))
                # As long again as the batch took, so chat keeps half the processor.
                time.sleep(min(time.monotonic() - started, MAX_PAUSE_S))
        _set(state=_rest_state())
        if _failed:
            _log.warning("search_refresh: %d pieces could not be renewed", len(_failed))
    except _WrongSize as exc:
        _set(state="wrong_size", old_size=exc.old, new_size=exc.new)
    except _SpaceChanged:
        # What failed may work now; kept, it could leave the next tick without work.
        _failed.clear()
        _set(failed=0)
    except Exception as exc:  # noqa: BLE001 - the next tick goes on
        _log.warning("search_refresh: the pass stopped (%s)", type(exc).__name__)


def tick(app_state: Any) -> None:
    """The scheduler job: start a pass when there is something to do."""
    global _thread, _no_methods_logged
    if not getattr(app_state, "embedding_ready", False):
        return
    if (_thread is not None and _thread.is_alive()) or status().state == "wrong_size":
        return
    try:
        vs = config.get_vector_store()
        if getattr(vs, "update_vectors", None) is None:
            if not _no_methods_logged:
                _log.info("search_refresh: this vector store can't renew vectors")
                _no_methods_logged = True
            return
        space_id = vs.embedding_space()
        work = space_id is None or any(_left(vs, space_id).values())
        if work and _must_wait():
            if space_id is not None:
                _set(state="waiting")
            return
        if not work:
            if status().state in ("running", "waiting"):
                _set(state=_rest_state())
            # Once an hour: Ollama may have been changed while Core runs.
            looked_lately = _looked is not None and time.monotonic() - _looked < LOOK_EVERY_S
            if looked_lately or _must_wait():
                return
    except Exception as exc:  # noqa: BLE001
        _log.warning("search_refresh: could not look at the index (%s)", type(exc).__name__)
        return
    _thread = threading.Thread(target=run_pass, name="search-refresh", daemon=True)
    _thread.start()


def warnings() -> list[AdminDiagnosticsWarning]:
    """What Settings → Health and backups says about the search index."""
    s = status()
    messages = {
        "running": (
            "search_index_refreshing",
            f"Lumogis is renewing its search index: {s.done} of {s.total} pieces done. You can "
            "use everything meanwhile, but search may miss things until it is finished.",
        ),
        "waiting": (
            "search_index_waiting",
            "The search index will be renewed once the update or model download has finished.",
        ),
        "failed_some": (
            "search_index_some_failed",
            f"{s.failed} pieces could not be renewed and may not be found by meaning. Lumogis "
            "tries again after its next restart.",
        ),
        "wrong_size": (
            "search_index_other_model",
            f"The search index was made with another embedding model ({s.old_size} numbers per "
            f"piece, the model set now gives {s.new_size}). Search and saving don't work until "
            "EMBEDDING_MODEL in .env is set back. See the troubleshooting guide.",
        ),
    }
    if s.state not in messages:
        return []
    code, message = messages[s.state]
    return [AdminDiagnosticsWarning(code=code, message=message)]
