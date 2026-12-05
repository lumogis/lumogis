# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Personal instructions on a real Postgres (LUM-1018).

I1 migration 092 and its CHECK, I2 the upsert, I3 ``delete_user``, I4 export then import
into a fresh member, I5 an archive row over the limit. The in-memory fakes cannot model
a CHECK violation or a transaction that a failed statement has poisoned, so these are
the proof of both.

Skips when Postgres is unreachable on a laptop; **fails** where CI sets
``LUMOGIS_REQUIRE_INTEGRATION_DB=1``.
"""

from __future__ import annotations

import json
import os
import uuid
import zipfile
from pathlib import Path

import pytest
from tests.integration._pgguard import require_postgres

import config
from services import member_instructions as svc
from services import user_export
from services import users as users_svc

PW = "verylongpassword12"


@pytest.fixture(scope="module")
def pg_available():
    from adapters.postgres_store import PostgresStore

    try:
        ms = PostgresStore(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            user=os.environ.get("POSTGRES_USER", "lumogis"),
            password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
            dbname=os.environ.get("POSTGRES_DB", "lumogis"),
        )
        if not ms.ping():
            raise RuntimeError("postgres ping failed")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres")
    yield ms
    ms.close()


@pytest.fixture
def ms(pg_available, monkeypatch, tmp_path):
    monkeypatch.setitem(config._instances, "metadata_store", pg_available)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "member-instructions-live-secret")
    monkeypatch.setattr(user_export, "_USER_EXPORT_DIR", tmp_path)
    return pg_available


def _uid() -> str:
    return f"mi-live-{uuid.uuid4().hex[:12]}"


def _cleanup(ms, *ids):
    for i in ids:
        # SCOPE-EXEMPT: test teardown of rows this module created.
        ms.execute("DELETE FROM member_instructions WHERE user_id = %s", (i,))


def test_i1_migration_applied_and_check_holds(ms):
    uid = _uid()
    try:
        row = ms.fetch_one(
            "SELECT 1 AS ok FROM pg_constraint WHERE conname = 'member_instructions_length'"
        )
        assert row, "migration 092 was not applied"
        svc.put(uid, about_you="a" * 1000, answer_style="b" * 1000, enabled=True)
        with pytest.raises(Exception) as exc:
            svc.put(uid, about_you="a" * 1001, answer_style="", enabled=True)
        assert "member_instructions_length" in str(exc.value)
        # Emoji are one code point each: 1,000 fit, as the route and the counter agree.
        svc.put(uid, about_you="😀" * 1000, answer_style="", enabled=True)
    finally:
        _cleanup(ms, uid)


def test_i2_put_twice_is_one_row_and_updated_at_advances(ms):
    uid = _uid()
    try:
        first = svc.put(uid, about_you="one", answer_style="", enabled=True)
        second = svc.put(uid, about_you="two", answer_style="x", enabled=False)
        n = ms.fetch_one(
            # SCOPE-EXEMPT: test count of the member's own row.
            "SELECT COUNT(*) AS n FROM member_instructions WHERE user_id = %s",
            (uid,),
        )["n"]
        assert n == 1
        assert second.about_you == "two" and second.enabled is False
        assert second.updated_at > first.updated_at
    finally:
        _cleanup(ms, uid)


def test_i3_delete_user_removes_only_that_members_row(ms):
    a = users_svc.create_user(f"{_uid()}@home.lan", PW, "user")
    b = users_svc.create_user(f"{_uid()}@home.lan", PW, "user")
    try:
        svc.put(a.id, about_you="A", answer_style="", enabled=True)
        svc.put(b.id, about_you="B", answer_style="", enabled=True)
        assert users_svc.delete_user(a.id) is True
        assert svc.get(a.id).updated_at is None  # no row: defaults
        assert svc.get(b.id).about_you == "B"
    finally:
        users_svc.delete_user(b.id)
        _cleanup(ms, a.id, b.id)


def _export(uid: str) -> Path:
    data, name = user_export.export_user(uid)
    path = user_export._USER_EXPORT_DIR / name
    path.write_bytes(data)
    return path


def test_i4_export_then_import_restores_under_the_new_id(ms):
    src = users_svc.create_user(f"{_uid()}@home.lan", PW, "user")
    new_id = None
    try:
        svc.put(src.id, about_you="I am a nurse", answer_style="Be brief", enabled=False)
        archive = _export(src.id)
        with zipfile.ZipFile(archive) as zf:
            rows = json.loads(zf.read("postgres/member_instructions.json"))
        assert [(r["about_you"], r["answer_style"], r["enabled"]) for r in rows] == [
            ("I am a nurse", "Be brief", False)
        ]
        receipt = user_export.import_user(archive, f"{_uid()}@home.lan", PW)
        new_id = receipt.new_user_id
        restored = svc.get(new_id)
        assert (restored.about_you, restored.answer_style, restored.enabled) == (
            "I am a nurse",
            "Be brief",
            False,
        )
    finally:
        users_svc.delete_user(src.id)
        if new_id:
            users_svc.delete_user(new_id)
        _cleanup(ms, src.id, *([new_id] if new_id else []))


def test_i5_oversize_archive_row_is_skipped_and_the_import_survives(ms):
    src = users_svc.create_user(f"{_uid()}@home.lan", PW, "user")
    new_id = None
    try:
        svc.put(src.id, about_you="fine", answer_style="", enabled=True)
        archive = _export(src.id)
        # Rewrite the one table file with a row over the CHECK; everything else stays.
        tampered = archive.with_name("tampered.zip")
        with zipfile.ZipFile(archive) as zin, zipfile.ZipFile(tampered, "w") as zout:
            for item in zin.infolist():
                body = zin.read(item.filename)
                if item.filename == "postgres/member_instructions.json":
                    row = json.loads(body)[0]
                    row["about_you"] = "x" * 1001
                    body = json.dumps([row]).encode()
                zout.writestr(item, body)
        receipt = user_export.import_user(tampered, f"{_uid()}@home.lan", PW)
        new_id = receipt.new_user_id
        assert users_svc.get_user_by_id(new_id) is not None, "the member must still be created"
        assert svc.get(new_id) == svc.MemberInstructions("", "", True, None)
    finally:
        users_svc.delete_user(src.id)
        if new_id:
            users_svc.delete_user(new_id)
        _cleanup(ms, src.id, *([new_id] if new_id else []))
