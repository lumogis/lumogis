# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-646 — email_cleanup against REAL Postgres.

The house fake string-matches SQL and cannot execute the pending-move LEFT JOIN, the
cleanup_job_id attribution filter, the partial-unique idempotency index, or the
per-source single-active-job unique index. Those correctness-critical mechanics are proven
here against the migration 060 + 061 schema with a recording adapter (no real IMAP).

Crucially loads migration 060 (creates email_organize_log) THEN 061 (ALTERs it to add
cleanup_job_id) — 061 depends on 060. Skips when no Postgres is reachable.
"""

# ruff: noqa: F811  (fixtures imported from _fresh_db are used as test parameters)

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from contextlib import contextmanager
from datetime import datetime
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace

import db_migrations
import pytest
from actions.errors import PermanentActionError
from adapters.postgres_store import PostgresStore
from models.signals import Signal
from tests._folder_fake import FolderCalls
from tests._fresh_db import _conn_kwargs as _fresh_kwargs
from tests._fresh_db import fresh_db  # noqa: F401 — fixture
from tests._fresh_db import superuser  # noqa: F401 — fixture
from tests.integration._pgguard import require_postgres

import config

psycopg2 = pytest.importorskip("psycopg2")
pytest.importorskip("psycopg2.extras")

from services import email_classifier  # noqa: E402
from services import email_cleanup as ec  # noqa: E402
from services import email_organize as eo  # noqa: E402
from services import email_sender_rules  # noqa: E402
from services import external_consumer_guard  # noqa: E402
from services import signal_processor  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_MIGRATION_059 = _REPO_ROOT / "postgres" / "migrations" / "059-email-import-backfill.sql"
_MIGRATION_060 = _REPO_ROOT / "postgres" / "migrations" / "060-email-organize.sql"
_MIGRATION_061 = _REPO_ROOT / "postgres" / "migrations" / "061-email-cleanup.sql"

_MIGRATION_055 = _REPO_ROOT / "postgres" / "migrations" / "055-email-category-taxonomy.sql"
_MIGRATION_119 = _REPO_ROOT / "postgres" / "migrations" / "119-email-cleanup-asks-first.sql"
_MIGRATION_121 = _REPO_ROOT / "postgres" / "migrations" / "121-email-categories.sql"

_SID = "11111111-1111-1111-1111-111111111111"

_SOURCES_DDL = """
CREATE TABLE sources (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id       TEXT NOT NULL DEFAULT 'default',
    url           TEXT NOT NULL DEFAULT '',
    poll_cursor   TEXT,  -- the full poll reads it
    organize_label_enabled BOOLEAN NOT NULL DEFAULT FALSE
);
"""
_SIGNALS_DDL = """
CREATE TABLE signals (
    signal_id   UUID PRIMARY KEY,
    user_id     TEXT NOT NULL DEFAULT 'default',
    sender_hidden BOOLEAN NOT NULL DEFAULT FALSE,
    source_id   TEXT NOT NULL DEFAULT '',
    url         TEXT NOT NULL DEFAULT '',
    category    TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    scope       TEXT NOT NULL DEFAULT 'personal',
    email_message_id TEXT NOT NULL DEFAULT ''
);
"""


def _conn_kwargs() -> dict:
    return {
        "host": os.environ.get("POSTGRES_HOST", "postgres"),
        "port": int(os.environ.get("POSTGRES_PORT", "5432")),
        "user": os.environ.get("POSTGRES_USER", "lumogis"),
        "password": os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        "dbname": os.environ.get("POSTGRES_DB", "lumogis"),
        "connect_timeout": 3,
    }


class _SchemaStore:
    def __init__(self, conn):
        self._conn = conn

    def transaction(self):
        return self._conn_transaction()

    @contextmanager
    def _conn_transaction(self):
        self._conn.autocommit = False
        try:
            yield
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise
        finally:
            self._conn.autocommit = True

    def fetch_one(self, query, params=None):
        with self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(query, params)
            row = cur.fetchone() if cur.description else None
            return dict(row) if row else None

    def fetch_all(self, query, params=None):
        with self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(query, params)
            return [dict(r) for r in cur.fetchall()]

    def execute(self, query, params=None):
        with self._conn.cursor() as cur:
            cur.execute(query, params)


class _RecordingAdapter(FolderCalls):
    def __init__(self, *, junk="Junk", trash="Trash", junk_uids=(1, 2)):
        self.junk, self.trash, self.junk_uids = junk, trash, list(junk_uids)
        self.applied, self.reversed = [], []

    def organize_session(self):
        return object()

    def close_session(self, client):
        pass

    def inbox_seed(self):
        return 100, 0

    def _role_folder(self, client, role):
        return {"junk": self.junk, "trash": self.trash}.get(role)

    def folder_uidnext(self, client, folder):
        return 100, 10

    def enumerate_role_folder(self, client, *, role, after_uid, max_uid, limit=200):
        if self._role_folder(client, role) is None:
            return None, 0, [], after_uid, True
        if not self.junk_uids:
            return self.junk, 100, [], after_uid, True
        return self.junk, 100, list(self.junk_uids), max(self.junk_uids), False

    def apply_organize(
        self, *, uidvalidity, uid, op, path="", slug="", extra=(), mailbox="INBOX", client=None
    ):
        self.applied.append((op, uid, mailbox))
        return {
            "op": "move" if op == "trash" else op,
            "mailbox": mailbox,
            "message_id": f"<mid-{mailbox}-{uid}>",
            "target": self.trash if op == "trash" else path,
            "label_kind": None,
        }

    def reverse_writeback(
        self, *, op, mailbox, message_id, target=None, flag=None, added=None, client=None
    ):
        self.reversed.append((op, mailbox, message_id))


class _Src:
    id = _SID
    user_id = "u"
    url = "imap://imap.gmail.com:993/p"


@pytest.fixture
def env(monkeypatch):
    try:
        conn = psycopg2.connect(**_conn_kwargs())
    except Exception as exc:  # noqa: BLE001
        require_postgres(exc)
    conn.autocommit = True
    name = f"test_email_cleanup_{uuid.uuid4().hex[:12]}"
    with conn.cursor() as cur:
        cur.execute(f'CREATE SCHEMA "{name}"')
        cur.execute(f'SET search_path TO "{name}"')
        cur.execute(_SOURCES_DDL)
        cur.execute(_SIGNALS_DDL)
        cur.execute(_MIGRATION_055.read_text(encoding="utf-8"))  # undo reads the labels
        cur.execute(_MIGRATION_059.read_text(encoding="utf-8"))  # the full poll reads it
        cur.execute(_MIGRATION_060.read_text(encoding="utf-8"))  # creates email_organize_log
        cur.execute(_MIGRATION_061.read_text(encoding="utf-8"))  # ALTERs it + adds cleanup tables
        cur.execute(_MIGRATION_119.read_text(encoding="utf-8"))
        cur.execute(_MIGRATION_121.read_text(encoding="utf-8"))
        cur.execute((_MIGRATION_121.parent / "122-email-sort-steps.sql").read_text("utf-8"))
        cur.execute(
            "INSERT INTO sources (id, user_id, url) VALUES (%s, 'u', %s)",
            (_SID, "imap://imap.gmail.com:993/p"),
        )
    store = _SchemaStore(conn)
    adapter = _RecordingAdapter()
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    monkeypatch.setattr(eo, "_adapter_for", lambda sid, uid: adapter)
    monkeypatch.setattr(
        eo,
        "_label_for",
        lambda uid, slug: {
            "promotional_bulk": "Promotional / bulk",
            "bills_finance": "Bills & finance",
        }.get(slug),
    )
    try:
        yield store, conn, adapter, name
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP SCHEMA "{name}" CASCADE')
        conn.close()


def _seed_ready_window_job(conn, name, *, items):
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(f'SET search_path TO "{name}"')
        cur.execute(
            "INSERT INTO email_cleanup_job (user_id, source_id, kind, state, "
            "backfill_max_uid) VALUES ('u', %s, 'window', 'ready', 100) RETURNING id",
            (_SID,),
        )
        jid = cur.fetchone()["id"]
        for url, cat in items:
            cur.execute(
                "INSERT INTO email_cleanup_item (job_id, signal_url, category) VALUES (%s,%s,%s)",
                (jid, url, cat),
            )
    return str(jid)


def _active_rows(conn, name, *, cleanup_job_id=None):
    with conn.cursor() as cur:
        cur.execute(f'SET search_path TO "{name}"')
        if cleanup_job_id is None:
            cur.execute(
                "SELECT signal_url, op FROM email_organize_log "
                "WHERE reversed_at IS NULL AND cleanup_job_id IS NULL ORDER BY signal_url"
            )
        else:
            cur.execute(
                "SELECT signal_url, op FROM email_organize_log "
                "WHERE reversed_at IS NULL AND cleanup_job_id = %s ORDER BY signal_url",
                (cleanup_job_id,),
            )
        return cur.fetchall()


def test_execute_moves_selected_and_undo_is_job_scoped(env):
    store, conn, adapter, name = env
    jid = _seed_ready_window_job(
        conn,
        name,
        items=[
            (f"imap://{_SID}/100/1", "promotional_bulk"),
            (f"imap://{_SID}/100/2", "bills_finance"),
        ],
    )
    # A STANDING organize row (cleanup_job_id NULL) on the SAME signal as an item.
    with conn.cursor() as cur:
        cur.execute(f'SET search_path TO "{name}"')
        cur.execute(
            "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, reverse_token) "
            "VALUES ('u', %s, %s, 'label', %s::jsonb)",
            (
                _SID,
                f"imap://{_SID}/100/1",
                '{"op":"label","mailbox":"INBOX","message_id":"<standing>","target":"Lumogis/x"}',
            ),
        )
    # Approve move for promotional_bulk only, then run the execute tick.
    ec.approve(jid, "u", _SID, [{"category": "promotional_bulk", "move": True}])
    ec.run_cleanup_tick(_Src())
    # Only promotional_bulk moved; a cleanup_job_id-attributed move row exists.
    cleanup_rows = _active_rows(conn, name, cleanup_job_id=jid)
    assert (f"imap://{_SID}/100/1", "move") in cleanup_rows
    assert all(op != "move" or url == f"imap://{_SID}/100/1" for url, op in cleanup_rows)
    # The standing label row is untouched by the cleanup.
    assert (f"imap://{_SID}/100/1", "label") in _active_rows(conn, name)  # cleanup_job_id IS NULL

    # Undo the job: reverses ONLY the cleanup rows; the standing label survives.
    ec.undo_job(jid, "u", _SID, ["label", "move", "trash"])
    ec.run_cleanup_tick(_Src())
    assert _active_rows(conn, name, cleanup_job_id=jid) == []  # cleanup rows reversed
    assert (f"imap://{_SID}/100/1", "label") in _active_rows(conn, name)  # standing STILL active


def test_spam_job_trashes_junk_and_records_membership(env):
    store, conn, adapter, name = env
    res = ec.start_spam_job(_SID, "u")
    jid = res["job_id"]
    ec.run_cleanup_tick(_Src())  # kind='spam' walk
    # Both \Junk uids trashed, sourced from the junk folder, attributed to the job.
    assert [op for op, _uid, _mb in adapter.applied] == ["trash", "trash"]
    assert all(mb == "Junk" for _op, _uid, mb in adapter.applied)
    with conn.cursor() as cur:
        cur.execute(f'SET search_path TO "{name}"')
        cur.execute("SELECT DISTINCT category FROM email_cleanup_item WHERE job_id = %s", (jid,))
        assert cur.fetchall() == [("__spam__",)]
        cur.execute("SELECT count(*) FROM email_organize_log WHERE cleanup_job_id = %s", (jid,))
        assert cur.fetchone()[0] == 2


def test_second_job_while_active_is_409(env):
    store, conn, adapter, name = env
    _seed_ready_window_job(conn, name, items=[(f"imap://{_SID}/100/1", "promotional_bulk")])
    # A window job is active (ready) → starting a spam job is rejected (mutual exclusion).
    with pytest.raises(ec.CleanupError) as exc:
        ec.start_spam_job(_SID, "u")
    assert exc.value.code == "cleanup_active"


def test_full_messages_poll_runs_and_undoes_a_cleanup(env, monkeypatch):
    from types import SimpleNamespace

    from signals import feed_monitor as fm

    store, conn, adapter, name = env
    inbox = SimpleNamespace(
        result_cursor="100:0", poll=lambda **kw: [], fetch_bodies=lambda uids: {}
    )
    monkeypatch.setenv("EMAIL_FULL_INGEST_ENABLED", "true")
    monkeypatch.setattr("adapters.email_imap_source.EmailImapSource", lambda source: inbox)
    source = SimpleNamespace(
        id=_SID, user_id="u", name="Mail", url=_Src.url, extraction_method="imap_full_ingest"
    )

    jid = ec.start_spam_job(_SID, "u")["job_id"]
    fm._poll_email_dispatch(source)
    assert [(op, uid) for op, uid, _mb in adapter.applied] == [("trash", 1), ("trash", 2)]

    ec.undo_job(jid, "u", _SID, ["trash"])
    fm._poll_email_dispatch(source)
    assert len(adapter.reversed) == 2
    assert _active_rows(conn, name, cleanup_job_id=jid) == []


def _add_job(conn, *, state, created, user_id="u"):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO email_cleanup_job (user_id, source_id, state, created_at) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (user_id, _SID, state, created),
        )
        return str(cur.fetchone()[0])


def test_latest_job_prefers_the_open_one_and_is_per_user(env):
    store, conn, adapter, name = env
    assert ec.latest_job(_SID, "u") == {"job": None}
    _add_job(conn, state="done", created="2026-01-01")
    newest = _add_job(conn, state="done", created="2026-03-01")
    assert ec.latest_job(_SID, "u")["job"]["job_id"] == newest
    open_job = _add_job(conn, state="ready", created="2026-02-01")
    assert ec.latest_job(_SID, "u")["job"]["job_id"] == open_job
    assert ec.latest_job(_SID, "someone-else") == {"job": None}


def test_second_open_job_is_refused_by_the_database_too(env, monkeypatch):
    store, conn, adapter, name = env
    old = _add_job(conn, state="executing", created="2026-01-01")
    with conn.cursor() as cur:
        cur.execute("UPDATE email_cleanup_job SET state = 'done' WHERE id = %s", (old,))
        cur.execute(
            "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, reverse_token, "
            "cleanup_job_id) VALUES ('u', %s, 'x', 'move', '{}'::jsonb, %s)",
            (_SID, old),
        )
    _add_job(conn, state="ready", created="2026-02-01")
    with pytest.raises(ec.CleanupError) as undo:
        ec.undo_job(old, "u", _SID, [])
    monkeypatch.setattr(ec, "_active_job", lambda ms, sid: None)  # both starts passed the check
    with pytest.raises(ec.CleanupError) as start:
        ec.start_spam_job(_SID, "u")
    assert undo.value.code == start.value.code == "cleanup_active"


def test_choice_made_after_an_undo_is_refused(env, monkeypatch):
    store, conn, adapter, name = env
    jid = _add_job(conn, state="ready", created="2026-01-01")
    as_loaded = store.fetch_one("SELECT * FROM email_cleanup_job WHERE id = %s", (jid,))
    ec.undo_job(jid, "u", _SID, [])
    monkeypatch.setattr(ec, "_owned_job", lambda *a: as_loaded)
    with pytest.raises(ec.CleanupError) as exc:
        ec.approve(jid, "u", _SID, [{"category": "bills_finance", "move": True}])
    assert exc.value.code == "job_not_ready"


def test_closing_a_job_that_was_approved_meanwhile_is_refused(env, monkeypatch):
    store, conn, adapter, name = env
    jid = _add_job(conn, state="ready", created="2026-01-01")
    as_loaded = store.fetch_one("SELECT * FROM email_cleanup_job WHERE id = %s", (jid,))
    ec.approve(
        jid,
        "u",
        _SID,
        [{"category": "bills_finance", "move": True}],
        acknowledge_external_consumer=True,
    )
    monkeypatch.setattr(ec, "_owned_job", lambda *a: as_loaded)
    with pytest.raises(ec.CleanupError) as exc:
        ec.undo_job(jid, "u", _SID, [])
    assert exc.value.code == "job_not_ready"


def _undoing_job_with_moves(conn, monkeypatch, *, rows, gone):
    """An undo over ``rows`` moved mails, of which the first ``gone`` can never be put back."""
    jid = _add_job(conn, state="done", created="2026-01-01")
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, reverse_token, "
            "cleanup_job_id) SELECT 'u', %s, 'm' || n, 'move', "
            "jsonb_build_object('op', 'move', 'message_id', n::text), %s "
            "FROM generate_series(1, %s) AS n ORDER BY n",
            (_SID, jid, rows),
        )
    tried = set()

    class _Gone(_RecordingAdapter):
        def reverse_writeback(self, *, message_id, **kw):
            tried.add(int(message_id))
            if int(message_id) <= gone:
                raise eo.PermanentActionError("reverse_not_found", "gone")

    monkeypatch.setattr(eo, "_adapter_for", lambda sid, uid: _Gone())
    ec.undo_job(jid, "u", _SID, ["move"])
    return jid, tried


def _job_row(store, jid):
    return store.fetch_one("SELECT state, reversed FROM email_cleanup_job WHERE id = %s", (jid,))


def test_undo_gets_past_a_full_page_that_can_never_be_put_back(env, monkeypatch):
    store, conn, adapter, name = env
    jid, tried = _undoing_job_with_moves(conn, monkeypatch, rows=250, gone=200)
    checks = 0
    while _job_row(store, jid)["state"] == "undoing" and checks < ec._UNDO_MAX_TICKS:
        ec.run_cleanup_tick(_Src())
        checks += 1
    assert _job_row(store, jid) == {"state": "failed", "reversed": 50}
    assert len(_active_rows(conn, name, cleanup_job_id=jid)) == 200
    assert checks == 3


def test_undo_tries_every_page_before_giving_up(env, monkeypatch):
    store, conn, adapter, name = env
    jid, tried = _undoing_job_with_moves(conn, monkeypatch, rows=400, gone=400)
    ec.run_cleanup_tick(_Src())
    assert _job_row(store, jid)["state"] == "undoing"
    ec.run_cleanup_tick(_Src())
    assert tried == set(range(1, 401))


def test_undo_is_not_given_up_before_the_last_page_was_tried(env, monkeypatch):
    """More pages than the number of empty checks allowed: the one that works is last."""
    store, conn, adapter, name = env
    monkeypatch.setattr(ec, "_TICK_LIMIT", 2)
    monkeypatch.setattr(ec, "_UNDO_MAX_TICKS", 3)
    jid, _ = _undoing_job_with_moves(conn, monkeypatch, rows=10, gone=8)
    for _check in range(5):
        ec.run_cleanup_tick(_Src())
    assert _job_row(store, jid)["reversed"] == 2


# ---- reading, asking, applying, remembering, undoing: on a fully migrated database ----

_ME = "u1"
_GMAIL = "imap://imap.gmail.com:993/p"
_BILLS = "bills_finance"
_SCHOOL = "school"
_BULK = "promotional_bulk"


class _Mailbox(FolderCalls):
    """A provider that shows labels. ``fail`` holds the errors the next calls raise."""

    def __init__(self, sid):
        self.sid, self.mails, self.calls, self.fail = sid, {}, [], {}
        self.no_session = False

    def add(self, uid, subject, sender="someone@x.example", **headers):
        self.mails[uid] = {
            "From": sender,
            "Subject": subject,
            "Message-ID": f"<m{uid}>",
            **headers,
        }

    def url(self, uid):
        return f"imap://{self.sid}/100/{uid}"

    def signal(self, uid):
        headers = self.mails[uid]
        return Signal(
            signal_id=str(uuid.uuid5(uuid.NAMESPACE_URL, self.url(uid))),
            source_id=self.sid,
            title=headers["Subject"],
            url=self.url(uid),
            published_at=None,
            content_summary="",
            raw_content="",
            entities=[],
            topics=[],
            importance_score=0.0,
            relevance_score=0.0,
            notified=False,
            created_at=datetime.now(timezone.utc),
            user_id=_ME,
            source_type="imap",
            category="",
            headers=headers,
        )

    def inbox_seed(self):
        return 100, max(self.mails, default=0)

    def backfill_slice(self, *, since, before, after_uid, max_uid):
        uids = sorted(u for u in self.mails if after_uid < u <= max_uid)[:200]
        if not uids:
            return 100, [], after_uid, True
        return 100, [self.signal(u) for u in uids], uids[-1], False

    def organize_session(self):
        if self.no_session:
            raise OSError("no connection")
        return object()

    def close_session(self, client):
        pass

    def _raise(self, key):
        errors = self.fail.get(key)
        if errors:
            raise errors.pop(0)

    def apply_organize(
        self, *, uidvalidity, uid, op, path="", slug="", extra=(), mailbox="INBOX", client=None
    ):
        self._raise((op, uid))
        self.calls.append((op, uid))
        target = path
        return {
            "op": op,
            "mailbox": mailbox,
            "message_id": f"<m{uid}>",
            "target": target,
            "label_kind": "gmail" if op == "label" else None,
        }

    def reverse_writeback(
        self, *, op, mailbox, message_id, target=None, flag=None, added=None, client=None
    ):
        self._raise(("reverse", message_id))
        self.calls.append((f"undo-{op}", target))

    def set_labels(self, client, *, folder, message_id, remove, add):
        self._raise(("relabel", message_id))
        paths = [path for _slug, path in add]
        self.calls.append(("relabel", list(remove), paths))
        return {"target": paths[0], "targets": paths, "added": paths, "label_kind": "gmail"}


_CATEGORY_WORDS = {
    "school": "admin",
    "bills_finance": "admin",
    "promotional_bulk": "offers",
    "other": "unsure",
}
_LABEL_NAMES = {"school": "School", "bills_finance": "Bills & finance"}


class _World:
    def __init__(self, ms, sid):
        self.ms, self.sid, self.box = ms, sid, _Mailbox(sid)
        self.source = SimpleNamespace(id=sid, user_id=_ME, url=_GMAIL)
        self.answers, self.asked, self.model = {}, [], "local-model"

    def chat(self, messages, **kw):
        """The model as ``email_sorter`` asks it: the category, then the label inside it."""
        prompt = messages[0]["content"]
        title = re.search(r"^Subject: (.*)$", prompt, re.M).group(1)
        answer = self.answers.get(title, "other")
        if prompt.startswith("Sort one email into exactly one label."):
            return SimpleNamespace(text=_LABEL_NAMES.get(answer, "none"))
        text = re.search(r"^Text: (.*)$", prompt, re.M)
        self.asked.append((title, text.group(1) if text else ""))
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(text=_CATEGORY_WORDS.get(answer, answer))

    def rule(self, category, rule_id="r1", **match):
        self.ms.execute(
            "INSERT INTO email_classification_rule "
            "(user_id, rule_id, priority, match, category, enabled) "
            "VALUES (%s, %s, 10, %s::jsonb, %s, TRUE)",
            (_ME, rule_id, json.dumps(match), category),
        )
        config.invalidate_email_taxonomy_cache(_ME)

    def relabel_taxonomy(self, slug, label, enabled=True):
        self.ms.execute(
            "INSERT INTO email_category_taxonomy (user_id, slug, label, enabled, sort) "
            "VALUES (%s, %s, %s, %s, 9) ON CONFLICT (user_id, slug) DO UPDATE SET "
            "label = EXCLUDED.label, enabled = EXCLUDED.enabled",
            (_ME, slug, label, enabled),
        )
        config.invalidate_email_taxonomy_cache(_ME)

    def arrive(self, uid, category=None):
        """A live poll stores the mail, sorted as given."""
        signal_processor.process_signal(self.box.signal(uid), user_id=_ME)
        if category:
            self.ms.execute(
                "UPDATE signals SET category = %s WHERE url = %s", (category, self.box.url(uid))
            )

    def job(self, jid):
        return self.ms.fetch_one("SELECT * FROM email_cleanup_job WHERE id = %s", (jid,))

    def read(self):
        jid = ec.start_job(self.sid, _ME, None, None)["job_id"]
        for _ in range(9):
            ec.run_cleanup_tick(self.source)
            if self.job(jid)["state"] != "backfilling":
                break
        assert self.job(jid)["state"] == "ready"
        return jid

    def apply(self, jid, *actions, **kw):
        out = ec.approve(
            jid,
            _ME,
            self.sid,
            [{"category": c, "label": lb, "move": mv} for c, lb, mv in actions],
            **kw,
        )
        eo.invalidate_opt_in_cache(self.sid)
        return out

    def tick(self):
        ec.run_cleanup_tick(self.source)

    def finish(self, jid):
        for _ in range(12):
            if self.job(jid)["state"] in ("done", "failed"):
                return self.job(jid)
            self.tick()
        raise AssertionError("the job never ended")

    def undo(self, jid):
        ec.undo_job(jid, _ME, self.sid, [])
        return self.finish(jid)

    def items(self, jid):
        rows = self.ms.fetch_all(
            "SELECT signal_url, category, previous_category, reason FROM email_cleanup_item "
            "WHERE job_id = %s",
            (jid,),
        )
        return {
            int(r["signal_url"].rsplit("/", 1)[1]): (
                r["category"],
                r["reason"],
                r["previous_category"],
            )
            for r in rows
        }

    def categories(self):
        rows = self.ms.fetch_all("SELECT url, category FROM signals WHERE scope = 'personal'")
        return {int(r["url"].rsplit("/", 1)[1]): r["category"] for r in rows}

    def sweep(self):
        eo.invalidate_opt_in_cache(self.sid)
        return eo.reconcile_tick(source_id=self.sid, user_id=_ME)

    def organize(self, **cols):
        for name, value in cols.items():
            self.ms.execute(f"UPDATE sources SET {name} = %s WHERE id = %s", (value, self.sid))
        eo.invalidate_opt_in_cache(self.sid)

    def choices(self):
        return self.ms.fetch_one(
            "SELECT organize_label_enabled AS label_on, organize_folder_enabled AS folder_on, "
            "organize_label_categories AS labels, organize_folder_categories AS folders, "
            "organize_category_since AS since FROM sources WHERE id = %s",
            (self.sid,),
        )


@pytest.fixture
def world(fresh_db, monkeypatch):
    kwargs = _fresh_kwargs(fresh_db())
    monkeypatch.setenv("POSTGRES_DB", kwargs["dbname"])
    monkeypatch.setenv("LUMOGIS_MIGRATIONS_DIR", str(_REPO_ROOT / "postgres" / "migrations"))
    assert db_migrations.main([]) == 0
    store = PostgresStore(**{k: kwargs[k] for k in ("host", "port", "user", "password", "dbname")})
    sid = str(uuid.uuid4())
    store.execute(
        "INSERT INTO sources (id, user_id, name, source_type, url, extraction_method) "
        "VALUES (%s, %s, 'Mail', 'imap', %s, 'imap')",
        (sid, _ME, _GMAIL),
    )
    w = _World(store, sid)
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    monkeypatch.setattr(config, "get_embedder", lambda: (_ for _ in ()).throw(OSError("off")))
    monkeypatch.setattr(signal_processor.hooks, "fire_background", lambda *a, **k: None)
    monkeypatch.setattr(signal_processor, "_call_llm", lambda *a, **k: {})
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **k: w)
    monkeypatch.setattr(signal_processor, "_input_budget", lambda *a: 1000)
    monkeypatch.setattr(email_classifier, "require_local_model", lambda *a, **k: w.model)
    monkeypatch.setattr(external_consumer_guard, "has_external_consumer", lambda uid: False)
    monkeypatch.setattr(eo, "_adapter_for", lambda *a: w.box)
    email_sender_rules.invalidate_cache()
    config.invalidate_email_taxonomy_cache(_ME)
    eo._opt_in_cache.clear()
    yield w
    store.close()
    email_sender_rules.invalidate_cache()
    config.invalidate_email_taxonomy_cache(_ME)
    eo._opt_in_cache.clear()


@pytest.mark.parametrize("standing", [False, True])
def test_nothing_is_written_while_reading_or_waiting(world, standing):
    if standing:
        world.organize(
            organize_label_enabled=True,
            organize_folder_enabled=True,
            organize_folder_categories=json.dumps([_BILLS]),
            organize_since="epoch",
        )
    world.box.add(1, "Your invoice")
    world.box.add(2, "Hello")
    world.arrive(2)

    jid = world.read()
    world.tick()
    world.sweep()  # nor does the standing sorting go round the question

    assert world.items(jid)[1][0] == _BILLS
    assert world.box.calls == []


def test_known_mail_gets_todays_rules_and_labels_and_keeps_its_category_until_apply(world):
    world.box.add(1, "Newsletter from the club", sender="club@x.example")
    world.box.add(2, "Weekly offers", sender="shop@y.example")
    world.arrive(1, "other")
    world.arrive(2, "other")
    world.relabel_taxonomy("club", "Club")
    world.rule("club", sender=["club@x.example"])
    world.rule(_BULK, "r2", sender_domain=["y.example"])

    jid = world.read()

    assert world.items(jid) == {1: ("club", "rule", "other"), 2: (_BULK, "rule", "other")}
    assert world.categories() == {1: "other", 2: "other"}

    world.apply(jid, ("club", True, False))
    assert world.categories() == {1: "club", 2: "other"}


def test_reasons_for_known_mail(world):
    for uid, subject in enumerate(["by rule", "Your invoice", "by model", "old", "nothing"], 1):
        world.box.add(uid, subject)
        world.arrive(uid, "family_personal" if subject == "old" else "other")
    world.rule(_SCHOOL, subject_contains=["by rule"])
    world.answers["by model"] = _SCHOOL

    jid = world.read()

    assert {uid: i[:2] for uid, i in world.items(jid).items()} == {
        1: (_SCHOOL, "rule"),
        2: (_BILLS, "pattern"),
        3: (_SCHOOL, "model"),
        4: ("family_personal", "earlier"),
        5: ("other", "none"),
    }


def test_reasons_for_new_mail(world):
    for uid, subject in enumerate(["by rule", "Your invoice", "by model", "nothing"], 1):
        world.box.add(uid, subject)
    world.rule(_SCHOOL, subject_contains=["by rule"])
    world.answers["by model"] = _SCHOOL

    jid = world.read()

    assert world.items(jid) == {
        1: (_SCHOOL, "rule", _SCHOOL),
        2: (_BILLS, "pattern", _BILLS),
        3: (_SCHOOL, "model", _SCHOOL),
        4: ("other", "none", "other"),
    }


def test_stored_text_reaches_body_rules_and_the_model(world):
    world.box.add(1, "one")
    world.box.add(2, "two")
    world.arrive(1)
    world.arrive(2)
    for uid, text in ((1, "the field trip is on"), (2, "see attached")):
        world.ms.execute(
            "INSERT INTO email_body_text (signal_id, user_id, text, truncated, text_stripped) "
            "VALUES (%s, %s, %s, FALSE, %s)",
            (world.box.signal(uid).signal_id, _ME, text, text),
        )
    world.rule(_SCHOOL, body_contains=["field trip"])
    world.asked.clear()

    jid = world.read()

    assert world.items(jid)[1][:2] == (_SCHOOL, "rule")
    assert world.asked == [("two", "see attached")]


@pytest.mark.parametrize("answer", [RuntimeError("model down"), "other", "made_up"])
def test_a_model_without_an_answer_keeps_the_stored_category(world, answer):
    world.box.add(1, "one")
    world.box.add(2, "two")
    world.arrive(1, _SCHOOL)
    world.arrive(2, _SCHOOL)
    world.answers["one"] = answer

    jid = world.read()

    assert world.items(jid)[1][:2] == (_SCHOOL, "earlier")
    assert 2 in world.items(jid)


def test_a_model_that_is_not_on_this_machine_is_never_asked(world):
    world.box.add(1, "one")
    world.arrive(1, _SCHOOL)
    world.asked.clear()
    world.model = None

    jid = world.read()

    assert world.asked == []
    assert world.items(jid)[1][:2] == (_SCHOOL, "earlier")


def test_a_slice_read_twice_keeps_the_first_previous_category(world, monkeypatch):
    world.box.add(1, "one")
    world.box.add(2, "two")
    world.box.add(3, "three")
    world.arrive(1, _SCHOOL)
    world.answers["one"] = _BILLS
    jid = ec.start_job(world.sid, _ME, None, None)["job_id"]

    real = signal_processor.process_signal

    def stops_at_three(raw, **kw):
        if raw.title == "three":
            raise KeyboardInterrupt
        return real(raw, **kw)

    monkeypatch.setattr(signal_processor, "process_signal", stops_at_three)
    with pytest.raises(KeyboardInterrupt):
        world.tick()
    # Every mail that was stored or sorted has its item already.
    assert sorted(world.items(jid)) == [1, 2]
    assert world.job(jid)["backfill_cursor"] == 0

    monkeypatch.setattr(signal_processor, "process_signal", real)
    world.answers["one"] = _BULK
    world.tick()
    assert world.items(jid)[1] == (_BULK, "model", _SCHOOL)
    assert sorted(world.items(jid)) == [1, 2, 3]
    assert world.job(jid)["classified"] == 3


def _three_bills(world):
    for uid in (1, 2, 3):
        world.box.add(uid, f"invoice {uid}")
    return world.read()


def test_apply_labels_first_then_moves(world):
    world.box.add(1, "invoice")
    jid = world.read()

    world.apply(jid, (_BILLS, True, True))
    job = world.finish(jid)

    assert world.box.calls == [("label", 1), ("move", 1)]
    assert (job["labeled"], job["executed"], job["not_changed"]) == (1, 1, 0)


@pytest.mark.parametrize("label, move, op", [(True, False, "label"), (False, True, "move")])
def test_one_operation_alone_ends(world, label, move, op):
    world.box.add(1, "invoice")
    jid = world.read()

    world.apply(jid, (_BILLS, label, move))
    world.finish(jid)

    assert world.box.calls == [(op, 1)]


def test_no_label_where_labels_do_not_show(world):
    world.ms.execute("UPDATE sources SET url = 'imap://imap.fastmail.com:993/p'")
    world.box.add(1, "invoice")
    jid = world.read()

    assert world.apply(jid, (_BILLS, True, False)) == {"approved": 0}
    assert world.job(jid)["state"] == "done"
    assert ec.job_summary(jid, _ME, world.sid)["proposals"][0]["can_label"] is False


def test_a_label_deleted_before_apply_is_dropped(world):
    world.relabel_taxonomy("club", "Club")
    world.rule("club", subject_contains=["club"])
    world.box.add(1, "club news")
    jid = world.read()
    world.ms.execute("DELETE FROM email_category_taxonomy")
    config.invalidate_email_taxonomy_cache(_ME)

    assert world.apply(jid, ("club", True, True)) == {"approved": 0}


@pytest.mark.parametrize("gone", ["label", "sender"])
def test_what_vanishes_after_apply_ends_the_job(world, gone):
    world.relabel_taxonomy("club", "Club")
    world.rule("club", subject_contains=["club"])
    world.box.add(1, "club news")
    jid = world.read()
    world.apply(jid, ("club", True, True))
    if gone == "label":
        world.ms.execute("DELETE FROM email_category_taxonomy")
        config.invalidate_email_taxonomy_cache(_ME)
    else:
        world.ms.execute("UPDATE signals SET sender_hidden = TRUE")

    job = world.finish(jid)

    assert world.box.calls == []
    assert job["not_changed"] == 1


def test_a_passing_failure_is_tried_again(world):
    world.box.add(1, "invoice")
    jid = world.read()
    world.apply(jid, (_BILLS, True, True))
    world.box.fail[("label", 1)] = [OSError("lost")]

    world.tick()
    assert world.box.calls == []  # the move waits for the label
    job = world.finish(jid)

    assert world.box.calls == [("label", 1), ("move", 1)]
    assert job["not_changed"] == 0


def test_three_failures_in_a_row_end_the_check(world):
    jid = _three_bills(world)
    world.box.add(4, "invoice 4")
    world.apply(jid, (_BILLS, False, True))
    world.box.fail = {("move", uid): [OSError("lost")] for uid in (1, 2, 3, 4)}
    # mail 4 was read after the fact: put it in the job by hand
    world.ms.execute(
        "INSERT INTO email_cleanup_item (job_id, signal_url, category, move_tries_left) "
        "VALUES (%s, %s, %s, 3)",
        (jid, world.box.url(4), _BILLS),
    )

    world.tick()
    assert sum(map(len, world.box.fail.values())) == 1  # the fourth wasn't tried
    assert world.job(jid)["state"] == "executing"
    world.finish(jid)
    assert len(world.box.calls) == 4


def test_a_job_where_everything_fails_still_ends(world):
    jid = _three_bills(world)
    world.apply(jid, (_BILLS, True, True))
    world.box.fail = {
        (op, uid): [OSError("lost")] * 3 for op in ("label", "move") for uid in (1, 2, 3)
    }

    job = world.finish(jid)

    assert world.box.calls == []
    assert job["not_changed"] == 3  # each mail once, whatever it lost


def test_a_refusal_ends_that_mail_only(world):
    jid = _three_bills(world)
    world.apply(jid, (_BILLS, False, True))
    world.box.fail[("move", 2)] = [PermanentActionError("gone", "gone")]

    world.tick()

    assert sorted(world.box.calls) == [("move", 1), ("move", 3)]
    assert (world.job(jid)["state"], world.job(jid)["not_changed"]) == ("done", 1)


def test_a_name_no_server_takes_ends_that_mail_only(world):
    world.relabel_taxonomy("club", "Bad\nname")
    world.rule("club", subject_contains=["club"])
    world.box.add(1, "club news")
    world.box.add(2, "invoice")
    jid = world.read()
    world.apply(jid, ("club", True, False), (_BILLS, True, False))

    job = world.finish(jid)

    assert world.box.calls == [("label", 2)]
    assert job["not_changed"] == 1


def test_no_session_counts_no_try(world):
    world.box.add(1, "invoice")
    jid = world.read()
    world.apply(jid, (_BILLS, False, True))
    world.box.no_session = True

    with pytest.raises(OSError):
        world.tick()

    assert world.ms.fetch_one("SELECT move_tries_left AS n FROM email_cleanup_item")["n"] == 3


def test_more_than_one_check_of_mail(world):
    for uid in range(1, 251):
        world.box.add(uid, f"invoice {uid}")
    jid = world.read()
    world.apply(jid, (_BILLS, False, True))

    world.tick()
    assert (len(world.box.calls), world.job(jid)["state"]) == (200, "executing")
    assert world.finish(jid)["executed"] == 250


def _labelled_as_school(world):
    world.box.add(1, "invoice")
    world.arrive(1, _SCHOOL)
    eo._safe_apply(
        world.box,
        source_id=world.sid,
        user_id=_ME,
        signal_url=world.box.url(1),
        op="label",
        slug=_SCHOOL,
    )
    world.box.calls.clear()


def test_relabel_swaps_the_old_label_and_undo_restores_the_category(world):
    _labelled_as_school(world)
    jid = world.read()
    world.apply(jid, (_BILLS, True, False))
    world.finish(jid)
    assert world.box.calls == [("relabel", ["Admin/School"], ["Admin/Bills & finance"])]
    assert world.categories() == {1: _BILLS}
    world.box.calls.clear()

    job = world.undo(jid)

    assert world.box.calls == [("undo-label", "Admin/Bills & finance")]
    assert world.categories() == {1: _SCHOOL}
    assert job["not_changed"] == 0


@pytest.mark.parametrize(
    "error, calls, lost",
    [
        (PermanentActionError("reverse_not_found", "gone"), [], 1),
        (OSError("lost"), [("relabel", ["Admin/School"], ["Admin/Bills & finance"])], 0),
    ],
)
def test_swapping_the_old_label_fails(world, error, calls, lost):
    _labelled_as_school(world)
    jid = world.read()
    world.apply(jid, (_BILLS, True, False))
    world.box.fail[("relabel", "<m1>")] = [error]

    job = world.finish(jid)

    assert world.box.calls == calls
    assert job["not_changed"] == lost


@pytest.mark.parametrize("ends", ["at once", "nothing left", "given up"])
def test_every_end_of_an_undo_restores_the_category(world, ends):
    world.box.add(1, "invoice")
    world.box.add(2, "invoice too")
    world.arrive(1, _SCHOOL)
    world.arrive(2, _SCHOOL)
    jid = world.read()
    world.apply(jid, (_BILLS, False, True))
    if ends == "at once":  # nothing could be moved, so there is nothing to take back
        world.box.fail = {("move", u): [PermanentActionError("no", "no")] for u in (1, 2)}
        world.finish(jid)
    else:
        if ends == "given up":
            world.box.fail = {("reverse", "<m2>"): [PermanentActionError("gone", "gone")] * 9}
        world.finish(jid)

    world.undo(jid)

    # A mail that is still where the clean-up put it keeps the clean-up's category.
    assert world.categories() == {1: _SCHOOL, 2: _BILLS if ends == "given up" else _SCHOOL}


def test_new_mail_is_left_alone_unless_asked(world):
    world.box.add(1, "invoice")
    jid = world.read()
    before = world.choices()

    world.apply(jid, (_BILLS, True, True))

    assert world.choices() == before
    assert ec.job_summary(jid, _ME, world.sid)["remember"] is False


def test_remember_merges_the_choices_into_what_is_on(world):
    world.organize(
        organize_folder_enabled=True,
        organize_folder_categories=json.dumps([_SCHOOL]),
        organize_since="2020-01-01",
    )
    world.organize(organize_label_categories=json.dumps(["left_over"]))  # its switch is off
    world.box.add(1, "invoice")
    jid = world.read()

    world.apply(jid, (_BILLS, True, True), remember=True)

    c = world.choices()
    assert (c["label_on"], c["labels"]) == (True, [_BILLS])
    assert (c["folder_on"], c["folders"]) == (True, sorted([_BILLS, _SCHOOL]))
    assert sorted(c["since"]["label"]) == sorted(c["since"]["move"]) == [_BILLS]
    assert ec.job_summary(jid, _ME, world.sid)["remember"] is True


def test_remember_keeps_every_category(world):
    world.organize(organize_label_enabled=True, organize_since="2020-01-01")
    world.box.add(1, "invoice")
    jid = world.read()

    world.apply(jid, (_BILLS, True, False), remember=True)

    assert (world.choices()["labels"], world.choices()["since"]) == (None, {})


def test_nothing_is_saved_when_the_choice_comes_too_late(world, monkeypatch):
    world.box.add(1, "invoice")
    jid = world.read()
    loaded = world.job(jid)
    ec.undo_job(jid, _ME, world.sid, [])
    monkeypatch.setattr(ec, "_owned_job", lambda *a: loaded)

    with pytest.raises(ec.CleanupError):
        world.apply(jid, (_BILLS, True, True), remember=True)

    assert world.choices()["label_on"] is False


def test_nothing_is_approved_when_the_choices_cannot_be_saved(world, monkeypatch):
    world.box.add(1, "invoice")
    world.arrive(1, _SCHOOL)
    jid = world.read()
    monkeypatch.setattr(eo, "remember", lambda *a: (_ for _ in ()).throw(RuntimeError("db")))

    with pytest.raises(RuntimeError):
        world.apply(jid, (_BILLS, True, True), remember=True)

    assert world.job(jid)["state"] == "ready"
    assert world.categories() == {1: _SCHOOL}


def test_paperless_is_asked_about_before_anything_is_saved(world, monkeypatch):
    monkeypatch.setattr(external_consumer_guard, "has_external_consumer", lambda uid: True)
    world.box.add(1, "invoice")
    jid = world.read()

    with pytest.raises(ec.CleanupError) as exc:
        world.apply(jid, (_BILLS, True, True), remember=True)

    assert exc.value.status == 422
    assert world.choices()["folder_on"] is False
    assert world.apply(jid, (_BILLS, True, False))["approved"] == 1  # labels need no asking


def test_an_added_category_does_not_reach_back_to_older_mail(world):
    world.organize(
        organize_label_enabled=True,
        organize_label_categories=json.dumps([_SCHOOL]),
        organize_since="2020-01-01",
    )
    world.box.add(1, "invoice older")
    world.arrive(1)
    world.ms.execute("UPDATE signals SET created_at = '2024-01-01'")
    world.box.add(2, "invoice")
    jid = ec.start_job(world.sid, _ME, None, None)["job_id"]
    world.ms.execute("UPDATE email_cleanup_job SET backfill_cursor = 1")  # 1 is not in the range
    world.tick()
    world.tick()
    world.apply(jid, (_BILLS, True, False), remember=True)
    world.finish(jid)
    world.box.calls.clear()

    world.box.add(3, "invoice newer")
    world.arrive(3)
    world.sweep()

    assert world.box.calls == [("label", 3)]


def test_the_label_list_holds_for_the_sweep(world):
    world.organize(
        organize_label_enabled=True,
        organize_label_categories=json.dumps([_SCHOOL]),
        organize_since="epoch",
    )
    world.box.add(1, "invoice")
    world.arrive(1)
    world.sweep()
    assert world.box.calls == []

    world.box.add(2, "other")
    world.arrive(2, _SCHOOL)
    world.sweep()
    assert world.box.calls == [("label", 2)]


def _asked_now(*ops):
    """ "Apply to existing mail", chosen now for these operations."""
    now = datetime.now(timezone.utc).isoformat()
    return json.dumps({op: now for op in ops or ("label", "move")})


@pytest.mark.parametrize("state", ["ready", "done"])
def test_the_sweep_leaves_a_clean_ups_mail_to_the_clean_up(world, state):
    world.box.add(1, "invoice")
    jid = world.read()
    if state == "done":
        world.apply(jid)
    world.organize(organize_label_enabled=True, organize_since="epoch")

    world.sweep()
    assert world.box.calls == []

    # "Apply to existing mail", chosen afterwards, asks for finished clean-ups again.
    world.organize(organize_existing_at=_asked_now())
    world.sweep()
    assert world.box.calls == ([("label", 1)] if state == "done" else [])


def test_folder_sorting_leaves_mail_a_cleanup_brought_in(world):
    world.rule(_BULK, subject_contains=["invoice"])  # Offers are filed at once
    # Folder sorting for new mail only, then a clean-up of the old mail.
    world.organize(
        organize_folder_enabled=True,
        organize_folder_categories=json.dumps([_BULK]),
        organize_since=datetime.now(timezone.utc),
    )
    for uid in (10, 11, 12, 13):
        world.box.add(uid, "invoice")

    def moved():
        return sorted(uid for op, uid in world.box.calls if op == "move")

    # Uid 13 is new mail, sorted before the clean-up read it; uids 10-12 are old.
    world.arrive(13)
    world.sweep()
    jid = world.read()
    assert sorted(world.items(jid)) == [10, 11, 12, 13]
    world.sweep()
    assert moved() == [13]  # nothing has been approved
    world.undo(jid)
    world.sweep()
    assert moved() == [13]  # and nor after the clean-up is closed

    # Newer mail is not held up behind the older mail that is left alone.
    world.box.add(20, "invoice")
    world.arrive(20)
    eo.reconcile_tick(source_id=world.sid, user_id=_ME, limit=1)
    assert moved() == [13, 20]

    # "Also apply to existing mail" takes the clean-up's mail too.
    world.organize(organize_since="epoch", organize_existing_at=_asked_now("move"))
    world.sweep()
    assert moved() == [10, 11, 12, 13, 20]


def test_undone_mail_that_comes_back_is_not_sorted_again(world):
    world.rule(_BULK, subject_contains=["invoice"])  # Offers are filed at once
    world.box.add(1, "invoice")
    jid = world.read()
    world.apply(jid, (_BULK, False, True), remember=True)
    world.finish(jid)
    world.undo(jid)
    world.box.calls.clear()
    # The mail is back in the inbox under a new number.
    world.box.add(9, "invoice")
    world.box.mails[9]["Message-ID"] = "<m1>"
    world.arrive(9)
    eo.invalidate_opt_in_cache(world.sid)

    world.sweep()
    assert world.box.calls == []

    # Asking for labels on existing mail doesn't ask for the move.
    world.organize(organize_existing_at=_asked_now("label"), organize_since="epoch")
    world.sweep()
    assert ("move", 9) not in world.box.calls

    world.organize(organize_existing_at=_asked_now())
    world.sweep()
    assert ("move", 9) in world.box.calls


def _household_copy(world, uid):
    world.ms.execute(
        "INSERT INTO signals (signal_id, user_id, source_id, title, url, category, scope, "
        "published_from) SELECT gen_random_uuid(), user_id, source_id, title, url, category, "
        "'shared', signal_id FROM signals WHERE url = %s",
        (world.box.url(uid),),
    )


def test_a_household_copy_is_neither_listed_nor_swept(world):
    world.box.add(1, "invoice", sender="Shop <shop@x.example>")
    world.arrive(1)
    _household_copy(world, 1)
    jid = world.read()

    out = ec.job_items(jid, _ME, world.sid, _BILLS, 50, 0)
    assert (out["total"], len(out["items"])) == (1, 1)

    world.apply(jid, (_BILLS, False, False))
    world.organize(organize_label_enabled=True, organize_since="epoch")
    world.ms.execute("DELETE FROM email_cleanup_job")
    world.sweep()
    assert world.box.calls == [("label", 1)]


def test_the_mails_behind_a_line(world):
    for uid in (1, 2, 3):
        world.box.add(uid, f"invoice {uid}", sender=f"Shop <s{uid}@x.example>")
    world.rule(_BILLS, subject_contains=["invoice 1"])
    jid = world.read()

    first = ec.job_items(jid, _ME, world.sid, _BILLS, 2, 0)
    second = ec.job_items(jid, _ME, world.sid, _BILLS, 2, 2)

    assert first["total"] == second["total"] == 3
    titles = [i["title"] for i in first["items"] + second["items"]]
    assert titles == ["invoice 1", "invoice 2", "invoice 3"]
    assert first["items"][0]["from_display"] == "Shop"
    assert first["items"][0]["rule"] == {"match": {"subject_contains": ["invoice 1"]}}
    assert first["items"][1]["rule"] is None

    world.ms.execute("DELETE FROM email_classification_rule")
    config.invalidate_email_taxonomy_cache(_ME)
    world.ms.execute("UPDATE signals SET sender_hidden = TRUE WHERE title = 'invoice 2'")
    later = ec.job_items(jid, _ME, world.sid, _BILLS, 50, 0)
    assert later["total"] == 2
    assert [(i["reason"], i["rule"]) for i in later["items"]][0] == ("rule", None)

    with pytest.raises(ec.CleanupError) as exc:
        ec.job_items(jid, "someone-else", world.sid, _BILLS, 50, 0)
    assert exc.value.status == 404


def test_migration_keeps_an_open_job_going(fresh_db, monkeypatch, tmp_path):
    kwargs = _fresh_kwargs(fresh_db())
    monkeypatch.setenv("POSTGRES_DB", kwargs["dbname"])
    at_118 = tmp_path / "migrations"
    shutil.copytree(
        _REPO_ROOT / "postgres" / "migrations", at_118, ignore=shutil.ignore_patterns("119-*")
    )
    shutil.copy(_REPO_ROOT / "postgres" / "init.sql", tmp_path)  # the baseline sits beside them
    monkeypatch.setenv("LUMOGIS_MIGRATIONS_DIR", str(at_118))
    assert db_migrations.main([]) == 0
    store = PostgresStore(**{k: kwargs[k] for k in ("host", "port", "user", "password", "dbname")})
    sid = str(uuid.uuid4())
    store.execute(
        "INSERT INTO sources (id, user_id, name, source_type, url, extraction_method, "
        "organize_label_enabled, organize_since) "
        "VALUES (%s, 'u', 'Mail', 'imap', %s, 'imap', TRUE, 'epoch')",
        (sid, _GMAIL),
    )
    jid = store.fetch_one(
        "INSERT INTO email_cleanup_job (user_id, source_id, state, approved_actions) "
        "VALUES ('u', %s, 'executing', %s::jsonb) RETURNING id",
        (sid, json.dumps([{"category": _BILLS, "move": True}])),
    )["id"]
    for url, category in (("a", _BILLS), ("b", _SCHOOL)):
        store.execute(
            "INSERT INTO email_cleanup_item (job_id, signal_url, category) VALUES (%s, %s, %s)",
            (jid, url, category),
        )

    shutil.copy(_MIGRATION_119, at_118)
    assert db_migrations.main([]) == 0

    rows = store.fetch_all(
        "SELECT signal_url, label_tries_left, move_tries_left FROM email_cleanup_item ORDER BY 1"
    )
    assert [tuple(r.values()) for r in rows] == [("a", 0, 3), ("b", 0, 0)]
    asked = store.fetch_one("SELECT organize_existing_at AS at FROM sources")["at"]
    assert set(asked) == {"label"}
    store.close()


@pytest.mark.parametrize("asked_again", [False, True])
def test_migration_leaves_mail_an_undo_put_back(world, asked_again):
    world.rule(_BULK, subject_contains=["invoice"])  # Offers are filed at once
    """The person had folder sorting on for existing mail too, and undid a clean-up."""
    world.box.add(1, "invoice")
    jid = world.read()
    world.apply(jid, (_BULK, False, True))
    world.finish(jid)
    world.undo(jid)
    world.box.calls.clear()
    world.box.add(9, "invoice")
    world.box.mails[9]["Message-ID"] = "<m1>"
    world.arrive(9)
    world.organize(
        organize_folder_enabled=True,
        organize_folder_categories=json.dumps([_BULK]),
        organize_since="epoch",
    )
    if asked_again:  # as the version before this migration recorded it
        world.ms.execute(
            "UPDATE email_organize_log SET reverse_token = reverse_token || '{\"resort\": true}'"
        )

    world.ms.execute(_MIGRATION_119.read_text(encoding="utf-8"))
    world.sweep()

    assert (("move", 9) in world.box.calls) is asked_again


def test_saving_and_undoing_under_organize_keep_the_start_times_true(world):
    from auth import UserContext
    from routes import signals as routes

    user = UserContext(user_id=_ME)
    world.box.add(1, "invoice")
    jid = world.read()
    world.apply(jid, (_BILLS, True, True), remember=True)

    def save(**body):
        routes.set_email_organize(world.sid, routes.EmailOrganizeUpdate(**body), user)
        return world.choices()

    def existing():
        return world.ms.fetch_one("SELECT organize_existing_at AS at FROM sources")["at"]

    kept = save(
        organize_label=True,
        organize_label_categories=[_BILLS, _SCHOOL],
        organize_folder=True,
        organize_folder_categories=[_SCHOOL],
    )
    assert sorted(kept["since"]["label"]) == [_BILLS, _SCHOOL]
    assert list(kept["since"]["move"]) == [_SCHOOL]  # a new choice starts now

    everything = save(organize_label=True, organize_folder=False, apply_to_existing=True)
    assert everything["since"].get("label", {}) == {}
    assert everything["labels"] is None
    assert set(existing()) == {"label"}

    save(
        organize_folder=True,
        organize_folder_categories=[_SCHOOL],
        organize_label=False,
        apply_to_existing=True,
    )
    assert set(existing()) == {"label", "move"}

    world.organize(organize_label_categories=json.dumps([_BILLS]), organize_label_enabled=True)
    routes.undo_email_organize(world.sid, routes.EmailOrganizeUndo(scope="label"), user)
    off = world.choices()
    assert (off["label_on"], off["labels"], "label" in off["since"]) == (False, None, False)
    assert set(existing()) == {"move"}


def test_a_mail_the_database_refuses_is_stepped_over(world):
    for uid, subject in enumerate(["one", "bad \x00 subject", "three"], 1):
        world.box.add(uid, subject)

    jid = world.read()

    assert sorted(world.items(jid)) == [1, 3]


@pytest.mark.parametrize("label", [True, False])
def test_a_job_where_every_mail_fails_ends_within_a_few_checks(world, label):
    for uid in range(1, 31):
        world.box.add(uid, f"invoice {uid}")
    jid = world.read()
    world.apply(jid, (_BILLS, label, True))
    world.box.fail = {
        (op, uid): [OSError("lost")] * 3 for op in ("label", "move") for uid in range(1, 31)
    }

    for _ in range(8):
        world.tick()

    job = world.job(jid)
    assert (job["state"], job["not_changed"], world.box.calls) == ("done", 30, [])


def test_one_success_costs_the_waiting_mail_no_try(world, monkeypatch):
    for uid in range(1, 6):
        world.box.add(uid, f"invoice {uid}")
    jid = world.read()
    world.apply(jid, (_BILLS, False, True))
    real, tried = world.box.apply_organize, []

    def apply_organize(**kw):  # whichever comes first works, the next three fail
        tried.append(kw["uid"])
        if len(tried) > 1:
            raise OSError("lost")
        return real(**kw)

    monkeypatch.setattr(world.box, "apply_organize", apply_organize)

    world.tick()

    untried = world.ms.fetch_one(
        "SELECT COUNT(*) AS n FROM email_cleanup_item WHERE job_id = %s AND move_tries_left = 3",
        (jid,),
    )
    assert (len(tried), untried["n"]) == (4, 1)


@pytest.mark.parametrize("when", ["before apply", "after apply"])
def test_a_switched_off_category_is_left_alone(world, when):
    world.box.add(1, "invoice")
    jid = world.read()
    if when == "after apply":
        world.apply(jid, (_BILLS, True, True))
    world.relabel_taxonomy(_BILLS, "Bills & finance", enabled=False)

    if when == "before apply":
        line = ec.job_summary(jid, _ME, world.sid)["proposals"][0]
        assert (line["can_label"], line["can_move"]) == (False, False)
        assert world.apply(jid, (_BILLS, True, True)) == {"approved": 0}
    else:
        assert world.finish(jid)["not_changed"] == 1
    assert world.box.calls == []


def test_undo_restores_the_category_although_the_standing_sorting_labelled_the_mail(world):
    world.box.add(1, "invoice")
    world.arrive(1, _SCHOOL)
    jid = world.read()
    world.apply(jid, (_BILLS, False, True))
    world.finish(jid)
    eo._safe_apply(
        world.box,
        source_id=world.sid,
        user_id=_ME,
        signal_url=world.box.url(1),
        op="label",
        slug=_BILLS,
    )

    world.undo(jid)

    assert world.categories() == {1: _SCHOOL}


def test_a_taken_back_label_does_not_stop_a_move(world):
    world.rule(_BULK, subject_contains=["invoice"])  # Offers are filed at once
    for op, uid in (("label", 1), ("move", 2)):
        world.box.add(uid, f"invoice {uid}")
        world.arrive(uid)
        world.ms.execute(
            "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, "
            "reverse_token, reversed_at) VALUES (%s, %s, 'gone', %s, %s::jsonb, NOW())",
            (_ME, world.sid, op, json.dumps({"message_id": f"<m{uid}>"})),
        )
    world.organize(
        organize_label_enabled=True,
        organize_folder_enabled=True,
        organize_folder_categories=json.dumps([_BULK]),
        organize_since="epoch",
    )

    world.sweep()
    assert sorted(world.box.calls) == [("move", 1)]


def test_a_very_long_message_id_can_be_taken_back(world):
    long_id = f"<{''.join(uuid.uuid4().hex for _ in range(200))}@x>"
    world.box.add(1, "invoice", **{"Message-ID": long_id})
    world.arrive(1)
    world.ms.execute(
        "INSERT INTO email_organize_log (user_id, source_id, signal_url, op, reverse_token) "
        "VALUES (%s, %s, 'gone', 'move', %s::jsonb)",
        (_ME, world.sid, json.dumps({"message_id": long_id})),
    )

    world.ms.execute("UPDATE email_organize_log SET reversed_at = NOW()")

    world.organize(organize_label_enabled=True, organize_since="epoch")
    world.sweep()
    assert world.box.calls == []


def test_an_undo_pressed_during_a_check_stays(world, monkeypatch):
    world.box.add(1, "invoice")
    jid = world.read()
    world.apply(jid, (_BILLS, False, True))
    real = world.box.apply_organize

    def undo_meanwhile(**kw):
        ec.undo_job(jid, _ME, world.sid, [])
        return real(**kw)

    monkeypatch.setattr(world.box, "apply_organize", undo_meanwhile)
    world.tick()

    assert world.job(jid)["state"] == "undoing"


def test_undo_restores_approved_lines_only(world):
    world.rule(_BULK, subject_contains=["offer"])
    world.box.add(1, "invoice")
    world.box.add(2, "offer")
    world.arrive(1, _SCHOOL)
    world.arrive(2, _SCHOOL)
    jid = world.read()
    world.apply(jid, (_BILLS, False, True))
    world.finish(jid)
    # Sorted that way since, by something else than this clean-up.
    world.ms.execute("UPDATE signals SET category = %s WHERE url = %s", (_BULK, world.box.url(2)))

    world.undo(jid)

    assert world.categories() == {1: _SCHOOL, 2: _BULK}


def test_undo_restores_only_a_category_that_is_still_on(world):
    world.box.add(1, "invoice")
    world.arrive(1, _SCHOOL)
    jid = world.read()
    world.apply(jid, (_BILLS, False, True))
    world.finish(jid)
    world.relabel_taxonomy(_SCHOOL, "School", enabled=False)

    world.undo(jid)

    assert world.categories() == {1: _BILLS}


def test_a_household_copy_is_not_known_mail(world):
    world.box.add(1, "invoice")
    world.arrive(1)
    _household_copy(world, 1)
    world.ms.execute("UPDATE signals SET url = 'elsewhere' WHERE scope = 'personal'")

    assert ec._known_mail(world.ms, world.box.url(1), _ME) is None


def test_a_spam_job_keeps_nothing_from_the_sweep(world):
    world.box.add(1, "invoice")
    world.arrive(1)
    jid = world.ms.fetch_one(
        "INSERT INTO email_cleanup_job (user_id, source_id, kind, state) "
        "VALUES (%s, %s, 'spam', 'backfilling') RETURNING id",
        (_ME, world.sid),
    )["id"]
    world.ms.execute(
        "INSERT INTO email_cleanup_item (job_id, signal_url, category) VALUES (%s, %s, '__spam__')",
        (jid, world.box.url(1)),
    )
    world.organize(organize_label_enabled=True, organize_since="epoch")

    world.sweep()

    assert world.box.calls == [("label", 1)]


def _extras(world):
    row = world.ms.fetch_one("SELECT category, extra_labels FROM signals")
    return row["category"], row["extra_labels"]


@pytest.mark.parametrize("already", [_BULK, _BILLS])
def test_extra_labels_are_set_on_apply_and_restored_on_undo(world, already):
    """``already`` = ``_BILLS``: the category stays and only the labels change."""
    world.box.add(1, "invoice")
    world.arrive(1, already)
    world.rule(_BILLS, "r1", subject_contains=["invoice"])
    world.rule(_SCHOOL, "r2", subject_contains=["invoice"])

    jid = world.read()

    assert _extras(world) == (already, [])
    world.apply(jid, (_BILLS, True, False))
    assert _extras(world) == (_BILLS, [_SCHOOL])
    world.finish(jid)
    world.undo(jid)
    assert _extras(world) == (already, [])


def test_reading_stops_at_the_time_limit_and_goes_on_from_there(world, monkeypatch):
    for uid in (1, 2, 3):
        world.box.add(uid, f"invoice {uid}")
    monkeypatch.setattr(ec, "_SORT_BUDGET_SECONDS", -1)
    jid = ec.start_job(world.sid, _ME, None, None)["job_id"]

    world.tick()

    job = world.job(jid)
    assert (job["state"], job["backfill_cursor"], job["scanned"]) == ("backfilling", 1, 1)
    for _ in range(3):
        world.tick()
    job = world.job(jid)
    assert (job["state"], job["scanned"]) == ("ready", 3)
    assert sorted(world.items(jid)) == [1, 2, 3]


# --- "Empty spam" passes over a mail it can't move (real schema) ------------


class _SpamBox(_Mailbox):
    """A spam folder next to the inbox. ``fail`` holds the errors the next moves raise."""

    def __init__(self, sid):
        super().__init__(sid)
        self.spam, self.no_id, self.moved, self.put_back = set(), set(), [], []
        self.unreadable = False

    def fill(self, *uids):
        self.spam = set(uids)

    def down(self, uid, times=99):
        self.fail[("trash", uid)] = [OSError("lost")] * times

    def _role_folder(self, client, role):
        return {"junk": "Junk", "trash": "Trash"}[role]

    def folder_uidnext(self, client, folder):
        return 100, max(self.spam, default=0) + 1

    def select_folder(self, folder, readonly=False):
        assert (folder, readonly) == ("Junk", True)
        if self.unreadable:
            raise OSError("lost")
        return {b"EXISTS": len(self.spam)}

    def organize_session(self):
        return self

    def enumerate_role_folder(self, client, *, role, after_uid, max_uid, limit=200):
        uids = sorted(u for u in self.spam if after_uid < u <= max_uid)[:limit]
        return "Junk", 100, uids, uids[-1] if uids else after_uid, not uids

    def apply_organize(self, *, uidvalidity, uid, op, mailbox="INBOX", **kw):
        if uid in self.no_id:
            raise PermanentActionError("no_message_id", "message has no Message-ID")
        self._raise((op, uid))
        self.spam.discard(uid)
        self.moved.append(uid)
        return {"op": "move", "mailbox": mailbox, "message_id": f"<m{uid}>", "target": "Trash"}

    def reverse_writeback(self, *, message_id, **kw):
        self.put_back.append(message_id)


@pytest.fixture
def spam(world):
    world.box = _SpamBox(world.sid)  # `_adapter_for` reads it from the world
    return world


def _empty_spam(world):
    return ec.start_spam_job(world.sid, _ME)["job_id"]


def test_a_mail_that_can_never_move_is_passed_over(spam):
    spam.box.fill(1, 2, 3)
    spam.box.no_id = {1}
    jid = _empty_spam(spam)

    spam.tick()
    assert spam.box.moved == [2, 3]
    job = spam.finish(jid)

    assert (job["state"], job["executed"], job["not_changed"]) == ("done", 2, 1)
    assert _empty_spam(spam)


@pytest.mark.parametrize("times, moved, left", [(2, [1, 2, 3], 0), (3, [1, 3], 1)])
def test_a_failing_move_gets_three_tries(spam, times, moved, left):
    spam.box.fill(1, 2, 3)
    spam.box.down(2, times)
    jid = _empty_spam(spam)

    job = spam.finish(jid)

    assert sorted(spam.box.moved) == moved
    assert (job["state"], job["not_changed"]) == ("done", left)


@pytest.mark.parametrize("unreadable, left", [(False, 5), (True, 3)])
def test_three_mails_given_up_in_a_row_end_the_job(spam, unreadable, left):
    spam.box.fill(1, 2, 3, 4, 5)
    for uid in (1, 2, 3, 4, 5):
        spam.box.down(uid)
    jid = _empty_spam(spam)
    spam.box.unreadable = unreadable  # the count of what is left can fail too

    job = spam.finish(jid)

    assert (job["state"], job["not_changed"]) == ("done", left)
    assert len(spam.box.fail[("trash", 4)]) == 99  # never tried


def test_a_move_that_works_between_the_failures_keeps_it_going(spam):
    spam.box.fill(*range(1, 8))
    for uid in (1, 3, 5, 7):
        spam.box.down(uid)
    jid = _empty_spam(spam)

    for _ in range(20):
        spam.tick()

    job = spam.job(jid)
    assert spam.box.moved == [2, 4, 6]
    assert (job["state"], job["not_changed"]) == ("done", 4)


def test_mails_that_worked_on_a_second_try_dont_count_as_given_up(spam):
    spam.box.fill(1, 2, 3, 4, 5)
    for uid in (1, 2, 3):
        spam.box.down(uid, 1)
    spam.box.down(4)
    jid = _empty_spam(spam)

    for _ in range(12):
        spam.tick()

    job = spam.job(jid)
    assert spam.box.moved == [1, 2, 3, 5]
    assert (job["state"], job["not_changed"]) == ("done", 1)


def test_undo_after_a_passed_over_mail_puts_back_what_was_moved(spam):
    spam.box.fill(1, 2, 3)
    spam.box.down(2)
    jid = _empty_spam(spam)
    spam.finish(jid)

    spam.undo(jid)

    assert sorted(spam.box.put_back) == ["<m1>", "<m3>"]
