# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""First-admin setup against real Postgres (LUM-981, L1-L8).

Each test gets a scratch database (``tests/_fresh_db.fresh_db``), runs the real
migration runner against it, and points ``config``'s metadata store at it. Both
claim threads share that store; ``transaction()`` binds a connection per thread.

The single-admin guarantee is proven here, not in the browser (vacuous-test
principle): L1/L2 race real transactions, L3 removes the advisory lock and shows
the singleton primary key alone still gives exactly one admin, L6 shows the
rollback of the user when the singleton row turns out to exist.

``LUMOGIS_REQUIRE_INTEGRATION_DB=1`` turns a skip into a failure.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import db_default_user_remap as remap
import db_migrations
import psycopg2
import pytest
import services.instance_setup as setup
from services.instance_setup import BootState
from services.instance_setup import SetupNotOpen
from tests._fresh_db import fresh_db  # noqa: F401 — fixture
from tests._fresh_db import superuser  # noqa: F401 — fixture

import config

# conftest's autouse fixture stubs ``remap.main`` for every test; bound at import,
# before any fixture runs, this is the real one.
_REAL_REMAP_MAIN = remap.main

_MIGRATIONS = Path(__file__).resolve().parents[3] / "postgres" / "migrations"
PASSWORD = "correct-horse-battery"


@pytest.fixture
def live(fresh_db, monkeypatch):  # noqa: F811
    """A scratch database with every migration applied, wired in as the store."""
    from adapters.postgres_store import PostgresStore

    name = fresh_db()
    monkeypatch.setenv("POSTGRES_DB", name)
    monkeypatch.setenv("LUMOGIS_MIGRATIONS_DIR", str(_MIGRATIONS))
    monkeypatch.delenv("LUMOGIS_BASELINE_SQL", raising=False)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.delenv("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", raising=False)
    # The remap prefers INBOX_OWNER_USER_ID over everything else; a developer .env
    # that sets it would send the 'default' rows there instead of to the new admin.
    monkeypatch.delenv("INBOX_OWNER_USER_ID", raising=False)
    assert db_migrations.main([]) == 0

    store = PostgresStore(
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        user=os.environ.get("POSTGRES_USER", "lumogis"),
        password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        dbname=name,
    )
    monkeypatch.setitem(config._instances, "metadata_store", store)
    setup._reset_for_tests(BootState.OPEN)
    yield store
    setup._reset_for_tests()
    store.close()


def _admins(ms) -> int:
    return ms.fetch_one("SELECT COUNT(*) AS n FROM users WHERE role = 'admin'")["n"]


def _setup_rows(ms) -> int:
    return ms.fetch_one("SELECT COUNT(*) AS n FROM instance_setup")["n"]


def _race_two_claims(monkeypatch):
    """A holds its transaction open (after create_user, before the INSERT); B starts then.

    Returns ``(outcome_a, outcome_b)``: a user, or the exception raised.
    """
    a_in_txn = threading.Event()
    state = {"first": True}
    guard = threading.Lock()

    def hook():
        with guard:
            mine, state["first"] = state["first"], False
        if mine:
            a_in_txn.set()
            time.sleep(0.5)

    monkeypatch.setattr(setup, "_before_insert_hook", hook)
    out: dict[str, object] = {}

    def go(key: str, email: str) -> None:
        try:
            out[key] = setup.claim(email, PASSWORD)
        except Exception as exc:  # noqa: BLE001 — the outcome is what the test asserts
            out[key] = exc

    ta = threading.Thread(target=go, args=("a", "first@example.com"))
    tb = threading.Thread(target=go, args=("b", "second@example.com"))
    ta.start()
    assert a_in_txn.wait(10)
    tb.start()
    ta.join(30)
    tb.join(30)
    return out["a"], out["b"]


def test_l1_two_concurrent_claims_create_one_admin(live, monkeypatch):
    a, b = _race_two_claims(monkeypatch)
    assert not isinstance(a, Exception), a
    assert isinstance(b, SetupNotOpen), b
    assert _admins(live) == 1
    assert _setup_rows(live) == 1
    row = live.fetch_one("SELECT admin_user_id FROM instance_setup WHERE id = 1")
    assert row["admin_user_id"] == a.id


def test_l2_ten_concurrent_claims_create_one_admin(live):
    barrier = threading.Barrier(10)
    out: list[object] = []
    guard = threading.Lock()

    def go(i: int) -> None:
        barrier.wait(10)
        try:
            res: object = setup.claim(f"admin{i}@example.com", PASSWORD)
        except Exception as exc:  # noqa: BLE001
            res = exc
        with guard:
            out.append(res)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    winners = [r for r in out if not isinstance(r, Exception)]
    losers = [r for r in out if isinstance(r, Exception)]
    assert len(out) == 10
    assert len(winners) == 1
    assert all(isinstance(r, SetupNotOpen) for r in losers), losers
    assert _admins(live) == 1
    assert _setup_rows(live) == 1


def test_l3_without_the_lock_the_primary_key_still_gives_one_admin(live, monkeypatch):
    """Negative control: the advisory lock is a no-op. The singleton PK is the guarantee;
    the lock only turns the loser's failure into a clean 409."""
    monkeypatch.setattr(setup, "_LOCK_SQL", "SELECT %s::integer, %s::integer")
    a, b = _race_two_claims(monkeypatch)
    # Without the lock B does not wait for A: B can commit first and A then loses at
    # the singleton INSERT. Either order is fine; exactly one claim wins.
    winners = [r for r in (a, b) if not isinstance(r, Exception)]
    losers = [r for r in (a, b) if isinstance(r, Exception)]
    assert len(winners) == 1, (a, b)
    assert isinstance(losers[0], (SetupNotOpen, psycopg2.IntegrityError)), losers[0]
    assert _admins(live) == 1
    assert _setup_rows(live) == 1
    assert (
        live.fetch_one("SELECT COUNT(*) AS n FROM users")["n"] == 1
    )  # the loser's user rolled back
    row = live.fetch_one("SELECT admin_user_id FROM instance_setup WHERE id = 1")
    assert row["admin_user_id"] == winners[0].id


def test_l4_the_row_survives_deleting_the_admin_and_setup_stays_closed(live):
    user = setup.claim("admin@example.com", PASSWORD)
    live.execute("DELETE FROM users WHERE id = %s", (user.id,))
    row = live.fetch_one("SELECT admin_user_id FROM instance_setup WHERE id = 1")
    assert row is not None and row["admin_user_id"] is None
    assert setup.evaluate_boot_state() is BootState.BLOCKED_SETUP_DONE_NO_USERS
    assert setup.is_open() is False


def test_l5_migration_085_applies_once_and_is_idempotent(live):
    assert db_migrations.main([]) == 0  # the fixture ran it once already
    rows = live.fetch_all(
        "SELECT filename FROM schema_migrations WHERE filename = %s",
        ("085-instance-setup.sql",),
    )
    assert len(rows) == 1
    assert live.fetch_one("SELECT to_regclass('public.instance_setup') AS t")["t"] is not None


def test_l6_a_lost_insert_rolls_back_the_new_user(live, monkeypatch):
    """Another claim committed between the re-check and the INSERT: the user this
    claim created must not survive. (The unit store's transaction() is a no-op, so
    only a real database can show this.)"""
    live.execute("INSERT INTO instance_setup (id, admin_user_id) VALUES (1, NULL)")
    monkeypatch.setattr(setup, "_row_exists", lambda: False)  # the re-check misses it
    with pytest.raises(SetupNotOpen):
        setup.claim("late@example.com", PASSWORD)
    assert live.fetch_one("SELECT COUNT(*) AS n FROM users")["n"] == 0
    assert _setup_rows(live) == 1


def _insert_default_rows(ms) -> None:
    ms.execute(
        "INSERT INTO audit_log (user_id, action_name, connector, mode) "
        "VALUES ('default', 'x', 'y', 'DO')"
    )
    ms.execute(
        "INSERT INTO action_log (connector, action_type, mode, user_id) "
        "VALUES ('y', 'x', 'DO', 'default')"
    )
    ms.execute(
        "INSERT INTO auth_sessions (id, user_id, family_id, refresh_token_hash, expires_at, "
        "device_label, ip_hash, ua_hash) VALUES (%s, 'default', 'f', %s, now() + interval '1 day', "
        "'d', %s, %s)",
        ("s" * 32, "a" * 64, "b" * 64, "c" * 64),
    )


def test_l7_the_claim_moves_default_rows_to_the_new_admin(live, monkeypatch):
    live.execute(
        "INSERT INTO audit_log (user_id, action_name, connector, mode) "
        "VALUES ('default', 'x', 'y', 'DO')"
    )
    assert setup.evaluate_boot_state() is BootState.OPEN  # default rows do not close setup

    user = setup.claim("admin@example.com", PASSWORD)

    results: list[int] = []

    def real_remap(**kwargs):
        rc = _REAL_REMAP_MAIN(**kwargs)
        results.append(rc)
        return rc

    monkeypatch.setattr(remap, "main", real_remap)
    import routes.setup as setup_routes

    setup_routes._remap_after_claim()

    assert results == [0]
    row = live.fetch_one("SELECT user_id FROM audit_log")
    assert row["user_id"] == user.id
    assert live.fetch_one("SELECT COUNT(*) AS n FROM audit_log WHERE user_id = 'default'")["n"] == 0


def test_l8_default_rows_do_not_close_setup_across_a_restart(live):
    """The restart-before-claim case: background work wrote audit, action and session
    rows under ``default`` while setup waited. A "holds data" refusal would brick it."""
    _insert_default_rows(live)
    assert setup.evaluate_boot_state() is BootState.OPEN
    assert setup.is_open() is True
    # and the remap, run before the claim, waits instead of warning (exit 0)
    assert _REAL_REMAP_MAIN(post_bootstrap=True) == 0


# --- LUM-31: an install that ran without sign-in ----------------------------------


def _mcp_token(ms, user_id: str) -> str:
    from services import mcp_tokens

    _, plaintext = mcp_tokens.mint(user_id, "made without sign-in")
    assert ms.fetch_one("SELECT revoked_at FROM mcp_tokens")["revoked_at"] is None
    return plaintext


@pytest.fixture
def ran_without_sign_in(live, monkeypatch):
    """The real always-on rule, over an env that still says ``AUTH_ENABLED=false``."""
    import auth

    monkeypatch.setattr(auth, "_env_switch_for_tests", False)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("INBOX_OWNER_USER_ID", "default")  # what old .env files carried
    monkeypatch.setattr(remap, "_remap_qdrant", lambda target: 0)
    return live


def test_l9_no_account_yet_setup_opens_and_the_claim_takes_everything(
    ran_without_sign_in, monkeypatch
):
    import routes.setup as setup_routes

    from services import mcp_tokens

    ms = ran_without_sign_in
    _insert_default_rows(ms)
    token = _mcp_token(ms, "default")

    assert _REAL_REMAP_MAIN() == 0  # first boot: waits for the claim
    assert setup.evaluate_boot_state() is BootState.OPEN
    assert mcp_tokens.verify(token) is None  # no user behind it, so no way in meanwhile

    user = setup.claim("admin@example.com", PASSWORD)
    monkeypatch.setattr(remap, "main", _REAL_REMAP_MAIN)
    setup_routes._remap_after_claim()

    assert (
        ms.fetch_one("SELECT user_id FROM audit_log WHERE action_name = 'x'")["user_id"] == user.id
    )
    with remap._conn() as conn:
        assert remap._count_default_rows(conn) == 0
    # The old token must not have become an admin token by moving along.
    row = ms.fetch_one("SELECT user_id, revoked_at FROM mcp_tokens")
    assert row["user_id"] == user.id and row["revoked_at"] is not None
    assert mcp_tokens.verify(token) is None


def test_l10_one_account_already_there_gets_everything_at_the_next_start(ran_without_sign_in):
    import services.users as users_svc

    from services import mcp_tokens

    ms = ran_without_sign_in
    _insert_default_rows(ms)
    admin = users_svc.create_user("admin@example.com", PASSWORD, "admin")
    old = _mcp_token(ms, "default")
    _, own = mcp_tokens.mint(admin.id, "made by the admin")

    assert _REAL_REMAP_MAIN() == 0

    assert setup.evaluate_boot_state() is not BootState.OPEN
    assert (
        ms.fetch_one("SELECT user_id FROM audit_log WHERE action_name = 'x'")["user_id"] == admin.id
    )
    assert mcp_tokens.verify(old) is None
    assert mcp_tokens.verify(own) is not None  # only tokens under 'default' end


def test_l11_two_accounts_are_never_guessed_between(ran_without_sign_in):
    import services.users as users_svc

    ms = ran_without_sign_in
    _insert_default_rows(ms)
    users_svc.create_user("admin@example.com", PASSWORD, "admin")
    users_svc.create_user("kid@example.com", PASSWORD, "user")
    assert _REAL_REMAP_MAIN() == 2
    assert (
        ms.fetch_one("SELECT user_id FROM audit_log WHERE action_name = 'x'")["user_id"]
        == "default"
    )


@pytest.fixture
def used_side_by_side(ran_without_sign_in):
    """One admin account, on an install that was also used without sign-in."""
    import services.users as users_svc

    ms = ran_without_sign_in
    return ms, users_svc.create_user("admin@example.com", PASSWORD, "admin").id


def _file(ms, owner: str, path: str, published_from: int | None = None) -> int:
    return ms.fetch_one(
        "INSERT INTO file_index (file_path, file_hash, file_type, user_id, scope, published_from) "
        "VALUES (%s, 'h', 'md', %s, %s, %s) RETURNING id",
        (path, owner, "personal" if published_from is None else "shared", published_from),
    )["id"]


def _source(ms, owner: str, url: str, source_type: str = "rss") -> str:
    return ms.fetch_one(
        "INSERT INTO sources (name, source_type, url, user_id) VALUES ('f', %s, %s, %s) "
        "RETURNING id::text AS id",
        (source_type, url, owner),
    )["id"]


def _owned(ms, table: str, column: str, owner: str) -> list:
    rows = ms.fetch_all(f"SELECT {column} AS v FROM {table} WHERE user_id = %s", (owner,))
    return sorted(r["v"] for r in rows)


def _default_rows_left() -> int:
    with remap._conn() as conn:
        return remap._count_default_rows(conn)


def test_l12_what_the_account_already_has_does_not_hold_back_the_rest(used_side_by_side, caplog):
    """The account's own file, feed and setting win; every other row moves, on the first run."""
    ms, admin = used_side_by_side
    for n in range(5):
        _file(ms, "default", f"/data/{n}.md")
    own_file = _file(ms, admin, "/data/3.md")
    _source(ms, "default", "https://a.example")
    _source(ms, "default", "https://b.example")
    own_feed = _source(ms, admin, "https://a.example")
    for owner, text in (("default", "old"), (admin, "own")):
        ms.execute(
            "INSERT INTO member_instructions (user_id, about_you) VALUES (%s, %s)", (owner, text)
        )

    assert _REAL_REMAP_MAIN() == 0

    assert _owned(ms, "file_index", "file_path", admin) == [f"/data/{n}.md" for n in range(5)]
    assert own_file in _owned(ms, "file_index", "id", admin)
    active = ms.fetch_all("SELECT id::text AS id, url FROM sources WHERE active ORDER BY url")
    assert [r["url"] for r in active] == ["https://a.example", "https://b.example"]
    assert active[0]["id"] == own_feed
    assert _owned(ms, "member_instructions", "about_you", admin) == ["own"]
    for table in ("file_index", "member_instructions"):
        assert f"{table}: 1 row(s)" in caplog.text


def test_l13_what_the_account_deletes_later_does_not_come_back(used_side_by_side):
    ms, admin = used_side_by_side
    for owner in ("default", admin):
        _file(ms, owner, "/data/a.md")
        ms.execute(
            "INSERT INTO member_instructions (user_id, about_you) VALUES (%s, 'x')", (owner,)
        )
        ms.execute(
            "INSERT INTO user_connector_credentials "
            "(user_id, connector, ciphertext, key_version, created_by, updated_by) "
            "VALUES (%s, 'ntfy', 'x', 1, 'self', 'self')",
            (owner,),
        )
    tables = ("file_index", "member_instructions", "user_connector_credentials")

    assert _REAL_REMAP_MAIN() == 0
    assert _default_rows_left() == 0
    for table in tables:
        assert len(_owned(ms, table, "user_id", admin)) == 1
        ms.execute(f"DELETE FROM {table} WHERE user_id = %s", (admin,))
    assert _REAL_REMAP_MAIN() == 0
    for table in tables:
        assert ms.fetch_one(f"SELECT COUNT(*) AS n FROM {table}")["n"] == 0


def test_l14_a_second_account_does_not_bring_the_warning_back(used_side_by_side):
    import services.users as users_svc

    ms, admin = used_side_by_side
    _file(ms, "default", "/data/a.md")
    _file(ms, admin, "/data/a.md")
    assert _REAL_REMAP_MAIN() == 0
    users_svc.create_user("kid@example.com", PASSWORD, "user")
    assert _REAL_REMAP_MAIN() == 0


@pytest.mark.parametrize("own_is_shared", [False, True])
def test_l15_a_shared_file_stays_shared_under_the_accounts_own_row(
    used_side_by_side, monkeypatch, own_is_shared
):
    ms, admin = used_side_by_side
    old, own = _file(ms, "default", "/data/a.md"), _file(ms, admin, "/data/a.md")
    _file(ms, "default", "/data/a.md", published_from=old)
    if own_is_shared:
        _file(ms, admin, "/data/a.md", published_from=own)
    repointed = []
    monkeypatch.setattr(remap, "_repoint_shared_chunks", lambda *a: repointed.append(a))

    assert _REAL_REMAP_MAIN() == 0

    rows = ms.fetch_all("SELECT id, user_id, published_from FROM file_index ORDER BY id")
    assert [(r["user_id"], r["published_from"]) for r in rows] == [(admin, None), (admin, own)]
    assert repointed == [(old, None if own_is_shared else own)]


def test_l16_no_search_index_keeps_the_files_for_the_next_start(used_side_by_side, monkeypatch):
    ms, admin = used_side_by_side
    old = _file(ms, "default", "/data/a.md")
    _file(ms, admin, "/data/a.md")
    _file(ms, "default", "/data/a.md", published_from=old)

    def down(*_):
        raise ConnectionError("qdrant down")

    with monkeypatch.context() as m:
        m.setattr(remap, "_repoint_shared_chunks", down)
        assert _REAL_REMAP_MAIN() == 0
        assert len(_owned(ms, "file_index", "id", "default")) == 2
    monkeypatch.setattr(remap, "_repoint_shared_chunks", lambda *_: None)
    assert _REAL_REMAP_MAIN() == 0
    assert _default_rows_left() == 0


def _connection_with_everything(ms, owner: str, source_type: str) -> tuple[str, list[str]]:
    """A connection and one of each thing that belongs to it; returns its id and paths."""
    source = _source(ms, owner, f"{source_type}://home.example", source_type)
    signal = ms.fetch_one(
        "INSERT INTO signals (signal_id, user_id, source_id, title, url) "
        "VALUES (gen_random_uuid(), %s, %s, 't', 'u') RETURNING signal_id::text AS id",
        (owner, source),
    )["id"]
    paperless = f"paperless://{source}/documents/42"
    attachment = f"email-attachment://{source}/{signal}/0"
    for path in (paperless, attachment):
        _file(ms, owner, path, published_from=_file(ms, owner, path))
    for sql, params in (
        (
            "INSERT INTO external_documents (user_id, source_id, external_kind, external_id, "
            "content_hash, logical_path) VALUES (%s, %s, 'paperless', '42', 'h', %s)",
            (owner, source, paperless),
        ),
        (
            "INSERT INTO email_attachment_ingest_log (user_id, source_id, signal_id, part_index, "
            "filename, content_sha256, logical_path) VALUES (%s, %s, %s, 0, 'a.pdf', 'h', %s)",
            (owner, source, signal, attachment),
        ),
        (
            "INSERT INTO email_attachment_rule (user_id, source_id, match_type, match_value) "
            "VALUES (%s, %s, 'sender', 'a@x.example')",
            (owner, source),
        ),
        (
            "INSERT INTO email_cleanup_job (user_id, source_id, state) "
            "VALUES (%s, %s, 'executing')",
            (owner, source),
        ),
        ("INSERT INTO email_sent_log (user_id, source_id) VALUES (%s, %s)", (owner, source)),
        (
            "INSERT INTO user_connector_credentials (user_id, connector, instance, ciphertext, "
            "key_version, created_by, updated_by) VALUES (%s, 'imap', %s, 'x', 1, 'self', 'self')",
            (owner, source),
        ),
    ):
        ms.execute(sql, params)
    return source, [paperless, attachment]


_BELONGS_TO_A_SOURCE = (
    ("signals", "source_id"),
    ("external_documents", "source_id"),
    ("email_attachment_ingest_log", "source_id"),
    ("email_attachment_rule", "source_id"),
    ("email_cleanup_job", "source_id"),
    ("email_sent_log", "source_id"),
    ("user_connector_credentials", "instance"),
)


@pytest.mark.parametrize("source_type", ["imap", "paperless", "rss", "page"])
def test_l17_a_doubled_connection_moves_whole_and_paused(
    used_side_by_side, monkeypatch, source_type
):
    """Both have the same address, message, document number and attachment."""
    from services.document_purge import purge_source_documents

    ms, admin = used_side_by_side
    old, old_paths = _connection_with_everything(ms, "default", source_type)
    own, own_paths = _connection_with_everything(ms, admin, source_type)

    assert _REAL_REMAP_MAIN() == 0

    assert _default_rows_left() == 0
    rows = ms.fetch_all(
        "SELECT id::text AS id, url, active FROM sources WHERE user_id = %s", (admin,)
    )
    assert {r["id"]: (r["url"], r["active"]) for r in rows} == {
        own: (f"{source_type}://home.example", True),
        old: (f"{source_type}://home.example#before-sign-in-{old[:8]}", False),
    }
    for table, column in _BELONGS_TO_A_SOURCE:
        assert _owned(ms, table, f"{column}::text", admin) == sorted([old, own]), table

    # Removing it takes every document it filed along, and none of the account's own.
    removed = []

    class _Store:
        def delete_where(self, collection, filter):  # noqa: A002 - the port's name
            removed.append({m["key"]: m["match"]["value"] for m in filter["must"]})

    monkeypatch.setitem(config._instances, "vector_store", _Store())
    purge_source_documents(user_id=admin, source_id=old)
    assert sorted(r["file_path"] for r in removed if "file_path" in r) == sorted(old_paths)
    assert set(_owned(ms, "file_index", "file_path", admin)) == set(own_paths)


def test_l18_a_capture_sent_to_both_is_kept(used_side_by_side):
    ms, admin = used_side_by_side
    for owner, text in (("default", "old"), (admin, "own")):
        ms.execute(
            "INSERT INTO captures (user_id, capture_type, text, local_client_id) "
            "VALUES (%s, 'text', %s, 'phone-1')",
            (owner, text),
        )
    assert _REAL_REMAP_MAIN() == 0
    assert _owned(ms, "captures", "text", admin) == ["old", "own"]


def test_l19_thousands_of_doubled_settings_do_not_run_out_of_locks(used_side_by_side):
    """Each savepoint left open holds a lock until the commit (10,000 were too many)."""
    ms, admin = used_side_by_side
    for owner in ("default", admin):
        ms.execute(
            "INSERT INTO entity_name_rules (user_id, name_norm, from_type, action) "
            "SELECT %s, 'n' || g, 'PERSON', 'block' FROM generate_series(1, 12000) g",
            (owner,),
        )
    ms.execute(
        "INSERT INTO entity_name_rules (user_id, name_norm, from_type, action) "
        "VALUES ('default', 'only-old', 'PERSON', 'block')"
    )
    assert _REAL_REMAP_MAIN() == 0
    assert _default_rows_left() == 0
    assert len(_owned(ms, "entity_name_rules", "name_norm", admin)) == 12001


def test_l20_every_table_that_can_clash_has_a_rule(live):
    """A new table with a per-account unique key must be put in one of these groups."""
    unique = live.fetch_all(
        "SELECT DISTINCT c.relname AS t FROM pg_index i "
        "JOIN pg_class c ON c.oid = i.indrelid "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ANY(i.indkey) "
        "WHERE i.indisunique AND a.attname = ANY(%s)",
        (["user_id", *remap._ACCOUNT_COLUMN.values()],),
    )
    # ``library_spaces`` and ``library_private_folders`` hold one row per household, not per
    # account, and ``calendar_events`` one per signal: no key there names an account.
    can_clash = {r["t"] for r in unique} & {*remap._SCOPED_TABLES, *remap._ACCOUNT_COLUMN}
    own_rule = {"file_index", "sources", *remap._CLIENT_ID_COLUMN}
    # The key holds the id of a source, message, conversation or entry that belongs to one
    # account and moves with it, so two accounts never hold the same key.
    key_belongs_to_one_account = {
        "email_attachment",
        "email_attachment_ingest_log",
        "email_attachment_rule",
        "email_sender_rule",
        "email_unsubscribe_target",
        "entity_edges",
        "entity_relations",
        "external_documents",
        "purged_conversations",
        "purged_documents",
        "webpush_subscriptions",  # foreign key to users: never under 'default'
    }
    assert can_clash == own_rule | remap._ONE_PER_ACCOUNT | key_belongs_to_one_account

    # Deleting a row of the first group must take nothing with it.
    referenced = live.fetch_all(
        "SELECT DISTINCT confrelid::regclass::text AS t FROM pg_constraint WHERE contype = 'f'"
    )
    assert not remap._ONE_PER_ACCOUNT & {r["t"] for r in referenced}


def test_l21_every_column_that_names_a_file_by_number_is_known(live):
    """``_fold_doubled_files`` drops a row; whatever names it by id must follow."""
    rows = live.fetch_all(
        "SELECT table_name || '.' || column_name AS c FROM information_schema.columns "
        "WHERE table_schema = 'public' "
        "AND column_name IN ('document_id', 'file_index_id', 'file_id')"
    )
    assert {r["c"] for r in rows} == {
        "chat_attachments.document_id",  # follows: test_l22
        "integrity_findings.file_index_id",  # the next Data check renews it
        "purged_documents.document_id",  # names a file that is gone already
    }


def test_l22_chat_and_project_files_follow_to_the_accounts_own_row(used_side_by_side):
    ms, admin = used_side_by_side
    old, own = _file(ms, "default", "/data/a.md"), _file(ms, admin, "/data/a.md")

    def project() -> str:
        return ms.fetch_one(
            "INSERT INTO projects (project_id, user_id, name) "
            "VALUES (gen_random_uuid(), 'default', 'p') "
            "RETURNING project_id::text AS id"
        )["id"]

    def attach(project_id: str, document: int) -> None:
        ms.execute(
            "INSERT INTO chat_attachments (id, user_id, project_id, document_id, source, status, "
            "original_filename, stored_suffix, mime_type, size_bytes, kind) "
            "VALUES (gen_random_uuid(), 'default', %s, %s, 'library', 'ready', "
            "'a.md', '.md', 'text/markdown', 0, 'document')",
            (project_id, document),
        )

    only_old, both = project(), project()
    attach(only_old, old)
    attach(both, old)
    attach(both, own)

    assert _REAL_REMAP_MAIN() == 0
    rows = ms.fetch_all("SELECT project_id::text AS p, document_id AS d FROM chat_attachments")
    assert sorted((r["p"], r["d"]) for r in rows) == sorted([(only_old, own), (both, own)])


def test_l23_a_clash_without_a_rule_is_reported_and_deletes_nothing(
    used_side_by_side, monkeypatch, caplog
):
    ms, admin = used_side_by_side
    monkeypatch.setattr(remap, "_ONE_PER_ACCOUNT", frozenset())
    for owner in ("default", admin):
        ms.execute("INSERT INTO member_instructions (user_id) VALUES (%s)", (owner,))
    assert _REAL_REMAP_MAIN() == 0
    assert _default_rows_left() == 1
    assert "member_instructions: 1 row(s)" in caplog.text and "stay unassigned" in caplog.text


def test_l24_the_family_folder_and_calendar_events_move_along(used_side_by_side):
    """The tables that joined with the family folder (LUM-891) and calendar events (LUM-1132)."""
    ms, admin = used_side_by_side
    ms.execute(
        "INSERT INTO library_spaces (space, mode, path, owner_user_id, updated_by) "
        "VALUES ('family', 'family', '/data/Family', 'default', 'default')"
    )
    ms.execute(
        "INSERT INTO library_private_folders (path, kept_by, folder_id) "
        "VALUES ('/data/Family/Mine', 'default', '7')"
    )
    for owner in ("default", admin):
        ms.execute(
            "WITH s AS (INSERT INTO signals (signal_id, user_id, source_id, title, url) "
            "VALUES (gen_random_uuid(), %s, '__caldav__', 't', 'u') RETURNING signal_id) "
            "INSERT INTO calendar_events (signal_id, user_id, uid, starts_at, ends_at, "
            "fingerprint) SELECT signal_id, %s, 'same-event', NOW(), NOW(), 'f' FROM s",
            (owner, owner),
        )
    # The folder shared this file; the account has it too, unshared.
    old, own = _file(ms, "default", "/data/Family/a.md"), _file(ms, admin, "/data/Family/a.md")
    copy = _file(ms, "default", "/data/Family/a.md", published_from=old)
    ms.execute("UPDATE file_index SET folder_share = 'done' WHERE id = %s", (copy,))

    with pytest.MonkeyPatch.context() as m:
        m.setattr(remap, "_repoint_shared_chunks", lambda *_: None)
        assert _REAL_REMAP_MAIN() == 0

    assert _default_rows_left() == 0
    assert ms.fetch_one("SELECT owner_user_id AS o FROM library_spaces")["o"] == admin
    assert ms.fetch_one("SELECT kept_by AS o FROM library_private_folders")["o"] == admin
    assert _owned(ms, "calendar_events", "uid", admin) == ["same-event", "same-event"]
    shared = ms.fetch_one("SELECT * FROM file_index WHERE published_from IS NOT NULL")
    assert (shared["id"], shared["published_from"]) == (copy, own)
    assert (shared["user_id"], shared["folder_share"]) == (admin, "done")
