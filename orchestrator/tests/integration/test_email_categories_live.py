# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Four mail categories against REAL Postgres: migration 121, and the extra labels of a
mail from storing it to the household copy and ``GET /signals``. Skips without a server.
"""

# ruff: noqa: F811  (fixtures imported from _fresh_db are used as test parameters)

from __future__ import annotations

import shutil
import uuid
from datetime import datetime
from datetime import timezone
from pathlib import Path

import db_migrations
import pytest
from adapters.postgres_store import PostgresStore
from auth import UserContext
from models.signals import Signal
from tests._fresh_db import _conn_kwargs
from tests._fresh_db import fresh_db  # noqa: F401 — fixture
from tests._fresh_db import superuser  # noqa: F401 — fixture

import config
from services import email_taxonomy
from services import projection
from services import signal_processor

_REPO_ROOT = Path(__file__).resolve().parents[3]
_MIGRATIONS = _REPO_ROOT / "postgres" / "migrations"
_MIGRATION_121 = _MIGRATIONS / "121-email-categories.sql"


def _database(fresh_db, monkeypatch, migrations: Path) -> PostgresStore:
    kwargs = _conn_kwargs(fresh_db())
    monkeypatch.setenv("POSTGRES_DB", kwargs["dbname"])
    monkeypatch.setenv("LUMOGIS_MIGRATIONS_DIR", str(migrations))
    assert db_migrations.main([]) == 0
    store = PostgresStore(**{k: kwargs[k] for k in ("host", "port", "user", "password", "dbname")})
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    config.invalidate_email_taxonomy_cache()
    return store


@pytest.fixture(autouse=True)
def _no_cached_taxonomy():
    yield
    config.invalidate_email_taxonomy_cache()


def test_migration_keeps_names_choices_and_mail(fresh_db, monkeypatch, tmp_path):
    at_119 = tmp_path / "migrations"
    shutil.copytree(_MIGRATIONS, at_119, ignore=shutil.ignore_patterns("121-*", "122-*"))
    shutil.copy(_REPO_ROOT / "postgres" / "init.sql", tmp_path)  # the baseline sits beside them
    store = _database(fresh_db, monkeypatch, at_119)
    for slug, label, enabled in (
        ("receipts", "Receipts", True),
        ("admin", "Paperwork", False),
        ("promotional_bulk", "Promotional / bulk", False),
        ("family_personal", "Home", True),
    ):
        store.execute(
            "INSERT INTO email_category_taxonomy (user_id, slug, label, enabled, sort) "
            "VALUES ('u', %s, %s, %s, 0)",
            (slug, label, enabled),
        )
    store.execute(
        "INSERT INTO email_classification_rule (user_id, rule_id, priority, match, category, "
        "enabled) VALUES ('u', 'r', 1, '{}'::jsonb, 'promotional_bulk', TRUE)"
    )
    store.execute(
        "INSERT INTO signals (signal_id, user_id, source_id, title, url, category) "
        "VALUES (%s, 'u', 's', 't', 'imap://s/1/1', 'school')",
        (str(uuid.uuid4()),),
    )

    shutil.copy(_MIGRATION_121, at_119)
    assert db_migrations.main([]) == 0

    def rows() -> dict:
        found = store.fetch_all(
            "SELECT slug, label, enabled, parent FROM email_category_taxonomy WHERE user_id = 'u'"
        )
        return {r["slug"]: (r["label"], r["enabled"], r["parent"]) for r in found}

    assert rows() == {
        "receipts": ("Receipts", True, None),
        "admin": ("Paperwork", True, None),  # the new category starts switched on
        "promotional_bulk": ("Offers", False, None),
        "family_personal": ("Home", True, None),
    }
    cats = {c["slug"]: c for c in email_taxonomy.load_taxonomy("u")}
    assert (cats["admin"]["parent"], cats["receipts"]["parent"]) == ("", "admin")
    mail = store.fetch_one("SELECT category, extra_labels FROM signals")
    assert (mail["category"], mail["extra_labels"]) == ("school", [])
    rule = store.fetch_one("SELECT category FROM email_classification_rule")
    assert rule["category"] == "promotional_bulk"

    # Run again after the user has made a category of their own and switched Admin off.
    store.execute(
        "INSERT INTO email_category_taxonomy (user_id, slug, label, enabled, sort, parent) "
        "VALUES ('u', 'clubs', 'Clubs', TRUE, 0, '')"
    )
    store.execute("UPDATE email_category_taxonomy SET enabled = FALSE WHERE slug = 'admin'")
    before = rows()
    store.execute(_MIGRATION_121.read_text(encoding="utf-8"))
    assert rows() == before
    store.close()


def test_extra_labels_are_stored_shared_and_listed(fresh_db, monkeypatch):
    from routes.signals import list_signals

    store = _database(fresh_db, monkeypatch, _MIGRATIONS)
    monkeypatch.setattr(config, "get_embedder", lambda: (_ for _ in ()).throw(OSError("off")))
    monkeypatch.setattr(projection, "_embed_for_projection", lambda text: None)
    monkeypatch.setattr(projection, "_qdrant_upsert_safe", lambda *a, **k: None)
    signal_processor._persist(
        Signal(
            signal_id=str(uuid.uuid4()),
            source_id=str(uuid.uuid4()),
            title="Fees",
            url="imap://s/1/1",
            published_at=None,
            content_summary="Fees",
            raw_content="",
            entities=[],
            topics=[],
            importance_score=0.5,
            relevance_score=0.0,
            notified=False,
            created_at=datetime.now(timezone.utc),
            user_id="u",
            category="school",
            extra_labels=["bills_finance"],
        )
    )
    row = store.fetch_one("SELECT * FROM signals WHERE user_id = 'u'")
    me = UserContext(user_id="u", is_authenticated=True, role="user", allows_shared=True)

    projection.project_signal(row, target_scope="shared", actor=me)

    listed = list_signals(
        topic=None,
        entity=None,
        source_id=None,
        source_type=None,
        min_relevance_score=None,
        scope=None,
        triaged=None,
        triaged_before=None,
        limit=20,
        user=me,
    )["signals"]
    assert sorted(s["scope"] for s in listed) == ["personal", "shared"]
    for s in listed:
        assert s["top_category"] == "admin"
        assert [x["slug"] for x in s["labels"]] == ["school", "bills_finance"]
    store.close()
