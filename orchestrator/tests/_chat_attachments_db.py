# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A scratch Postgres database with the chat-attachment schema, for LUM-1017 tests.

The chat attachment service is SQL all the way down (guards on ``read_attempt``, ``RETURNING``,
sweeps), so its tests run on a real Postgres and skip (fail under
``LUMOGIS_REQUIRE_INTEGRATION_DB=1``) when none is reachable. This module builds the schema
the way migrations 027, 029, 034, 047, 086, 089, 091, 093, 094, 095 and 099 do, behind the
stubs those migrations need.

Not a fixture module (importing a fixture into the file that uses it trips ruff F811):
each test file wraps :func:`scratch_attachments_db` in its own fixture.
"""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from pathlib import Path

import psycopg2
from tests.integration._pgguard import require_postgres

_REPO = Path(__file__).resolve().parent.parent.parent
_MIGRATIONS = _REPO / "postgres" / "migrations"
_SCHEMA_FILES = [
    "029-purged-conversations.sql",
    "034-purged-conversations-sweeper-columns.sql",
    "027-web-conversations.sql",
    "047-web-messages-refs.sql",
    "086-web-chat-saved.sql",
    "089-web-messages-cut-off.sql",
    "091-chat-attachments.sql",
    # VERIFY-PLAN: updated to match implementation — LUM-1013 reads web_messages.thinking/steps.
    "093-web-messages-thinking-steps.sql",
    # LUM-1014: the message tree, the shown leaf and pins.
    "094-web-messages-tree.sql",
    # LUM-1047: per-member answer ratings.
    "095-web-message-ratings.sql",
    # LUM-878: where each answer was made (begin_turn writes the route columns).
    "099-web-messages-route.sql",
    # LUM-1030: a Library document attached by id (source, document_id, the shape CHECK).
    "101-chat-attachments-library.sql",
    # LUM-1037: entry-name link hints on an answer (finish_turn writes entity_refs).
    "102-web-messages-entity-refs.sql",
    # LUM-1040: projects, the chat and file pointers into them.
    "104-projects.sql",
    # LUM-1126: what an answer sent online (begin_turn writes it).
    "117-cleaned-answers.sql",
    # Archived chats (begin_turn and the chat list read the column).
    "138-chat-archive.sql",
    "139-browser-searches.sql",  # queue_chat_summary waits for a search (LUM-1211)
    "140-chat-proposals.sql",  # web_messages.proposal (LUM-1212)
    "148-facts.sql",  # facts, web_messages.fact_refs and .seeded (LUM-1222)
]
_STUBS = """
CREATE FUNCTION update_updated_at_column() RETURNS TRIGGER AS $$
BEGIN NEW.updated_at = NOW(); RETURN NEW; END; $$ LANGUAGE plpgsql;
CREATE TABLE action_proposals (id BIGSERIAL PRIMARY KEY);
CREATE TABLE privacy_user_settings (user_id TEXT PRIMARY KEY, restriction TEXT NOT NULL);
CREATE TABLE sessions (
    session_id UUID PRIMARY KEY, user_id TEXT NOT NULL DEFAULT 'default',
    scope TEXT NOT NULL DEFAULT 'personal', published_from UUID,
    summary TEXT NOT NULL DEFAULT '', topics TEXT[] NOT NULL DEFAULT '{}',
    entities TEXT[] NOT NULL DEFAULT '{}', updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE user_batch_jobs (
    id BIGSERIAL PRIMARY KEY, user_id TEXT NOT NULL DEFAULT 'default', kind TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb, status TEXT NOT NULL DEFAULT 'pending',
    finished_at TIMESTAMPTZ, error TEXT, worker_id TEXT, started_at TIMESTAMPTZ,
    attempt INTEGER NOT NULL DEFAULT 0, run_after TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    enqueued_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), progress_stage TEXT,
    progress_pct SMALLINT, progress_message TEXT
);
CREATE TABLE users (
    id TEXT PRIMARY KEY, allows_shared BOOLEAN NOT NULL DEFAULT TRUE, last_seen_at TIMESTAMPTZ
);
CREATE TABLE file_index (
    id SERIAL PRIMARY KEY, file_path TEXT NOT NULL, file_hash TEXT NOT NULL DEFAULT 'h',
    file_type TEXT NOT NULL DEFAULT 'txt', chunk_count INTEGER NOT NULL DEFAULT 0,
    ocr_used BOOLEAN NOT NULL DEFAULT FALSE, user_id TEXT NOT NULL DEFAULT 'default',
    scope TEXT NOT NULL DEFAULT 'personal', published_from INTEGER,
    display_name TEXT NULL
);
"""


def pg_kwargs(dbname: str | None = None) -> dict:
    return {
        "host": os.environ.get("POSTGRES_HOST", "postgres"),
        "port": int(os.environ.get("POSTGRES_PORT", "5432")),
        "user": os.environ.get("POSTGRES_USER", "lumogis"),
        "password": os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        "dbname": dbname or os.environ.get("POSTGRES_DB", "lumogis"),
    }


@contextmanager
def scratch_attachments_db():
    """Yield a ``PostgresStore`` on a fresh database holding the attachment schema."""
    from adapters.postgres_store import PostgresStore

    try:
        admin = psycopg2.connect(connect_timeout=3, **pg_kwargs())
    except Exception as exc:  # noqa: BLE001
        require_postgres(exc, what="Postgres for the chat attachment tests")
        return
    admin.autocommit = True
    name = f"t1017_{uuid.uuid4().hex[:12]}"
    try:
        with admin.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{name}"')
    except Exception as exc:  # noqa: BLE001
        admin.close()
        require_postgres(exc, what="a scratch database")
        return
    store = None
    try:
        conn = psycopg2.connect(connect_timeout=3, **pg_kwargs(name))
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(_STUBS)
            for fname in _SCHEMA_FILES:
                cur.execute((_MIGRATIONS / fname).read_text())
        conn.close()
        store = PostgresStore(**{k: v for k, v in pg_kwargs(name).items()})
        yield store
    finally:
        if store is not None:
            store.close()
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


class FakeExecutor:
    """Stands in for the single read worker thread.

    ``inline=True`` runs a submitted job at once on the caller's thread (the job itself
    never raises, like the real ``_run``); ``inline=False`` queues jobs for ``run_all`` so a
    test can order reads against retries and deletes.
    """

    def __init__(self, *, inline: bool = True) -> None:
        self.inline = inline
        self.jobs: list = []
        self.is_shut_down = False

    def submit(self, fn, *args, **kwargs):
        if self.inline:
            fn(*args, **kwargs)
        else:
            self.jobs.append((fn, args, kwargs))

    def run_all(self) -> None:
        jobs, self.jobs = self.jobs, []
        for fn, args, kwargs in jobs:
            fn(*args, **kwargs)

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        self.is_shut_down = True
        if cancel_futures:
            self.jobs = []


_BIG = 1_000_000


class FakeVectorStore:
    """`scroll_collection`` over ``{(owner, path, scope): [chunk texts]}``."""

    def __init__(self, honour_scope: bool = True, reverse: bool = False) -> None:
        self.docs: dict[tuple[str, str, str], list[str]] = {}
        self.honour_scope = honour_scope
        self.reverse = reverse
        self.calls: list[dict] = []

    def put(self, owner: str, path: str, scope: str, texts: list[str]) -> None:
        self.docs[(owner, path, scope)] = texts

    def scroll_collection(
        self,
        name,
        user_id=None,
        with_vectors=False,
        batch_size=100,
        file_path=None,
        scope=None,
        chunk_index_range=None,
    ):
        self.calls.append({"user_id": user_id, "path": file_path, "scope": scope})
        lo, hi = chunk_index_range or (0, _BIG)
        out = []
        for (owner, path, sc), texts in self.docs.items():
            if owner != user_id or path != file_path:
                continue
            if self.honour_scope and scope is not None and sc != scope:
                continue
            for i, text in enumerate(texts):
                if lo <= i < hi:
                    out.append(
                        {
                            "id": f"{sc}-{i}",
                            "payload": {
                                "chunk_index": i,
                                "text": text,
                                "scope": sc,
                                "user_id": owner,
                                "file_path": path,
                            },
                            "vector": None,
                        }
                    )
        return list(reversed(out)) if self.reverse else out


def prepare_env(monkeypatch, tmp_path, store, *, inline: bool = True) -> FakeExecutor:
    """Point config at ``store`` and a tmp uploads folder; swap the read worker for a fake."""
    import config
    from services import chat_attachments as svc

    monkeypatch.setenv("WORKSPACE_PATH", str(tmp_path / "workspace"))
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(tmp_path / "uploads"))
    store.execute("TRUNCATE chat_attachments, web_messages, web_conversations CASCADE")
    monkeypatch.setitem(config._instances, "metadata_store", store)
    executor = FakeExecutor(inline=inline)
    monkeypatch.setattr(svc, "_EXECUTOR", executor)
    monkeypatch.setattr(svc, "_current", None)
    monkeypatch.setattr(svc, "_replacements", 0)
    monkeypatch.setattr(svc, "_reader_wedged", False)
    return executor


def fake_tesseract(monkeypatch, *, words: list[str] | None = None) -> list:
    """Replace ``pytesseract.image_to_data`` (the third-party seam) with a canned result.

    Returns what was passed to it, so a test can read the image Tesseract was given.
    Like the real function, it returns a dict of parallel lists (empty when nothing was read).
    """
    import pytesseract

    seen: list = []
    words = words or []

    def image_to_data(img, **kwargs):
        seen.append((img.size, kwargs))
        return {
            "text": list(words),
            "conf": ["95"] * len(words),
            "block_num": [1] * len(words),
            "par_num": [1] * len(words),
            "line_num": [1] * len(words),
        }

    monkeypatch.setattr(pytesseract, "image_to_data", image_to_data)
    return seen
