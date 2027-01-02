#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Legacy ``user_id='default'`` row remap.

Runs once on every container boot, immediately after ``db_migrations.py``
(see ``docker-entrypoint.sh``). Remaps any leftover ``user_id='default'``
rows on every scoped table to a real user, so the post-013 scope model
(``visible_filter`` union of personal-mine + shared + system) does not
silently strand legacy rows under nobody's account.

Resolution order for the target user (first non-empty wins):

1. ``INBOX_OWNER_USER_ID`` env var — explicit operator choice.
2. ``LUMOGIS_BOOTSTRAP_ADMIN_EMAIL`` env var → resolved to ``users.id``
   for that email.
3. The admin created on the setup page (LUM-981).
4. The only account, when ``users`` holds exactly one and it is an enabled
   admin (LUM-31): an install that ran without sign-in but already had an
   account. With two or more accounts nothing is guessed.
5. Otherwise → log a remediation ``WARN`` line and exit non-zero. The
   entrypoint catches non-zero and continues boot in degraded mode.

The WARN is only for real leftovers (LUM-916). No target is not a problem
when no ``user_id='default'`` row is left, which is every boot after the
switch once the bootstrap env is unset. Nor is it one in the pre-uvicorn
pass of the switch itself: ``LUMOGIS_BOOTSTRAP_ADMIN_EMAIL`` is set but the
``users`` table is still empty because the orchestrator creates the admin
later, then runs this script again (``post_bootstrap=True``). Both cases
log INFO and exit 0.

This script is **idempotent** — a second run is a no-op (no rows match
``user_id='default'`` after the first remap). The entrypoint invokes it
on every boot, and once more right after the first admin is created.

Rows under ``'default'`` were made while anybody who reached the install was
its admin (LUM-31). MCP tokens among them would act as the real admin from now on,
for whoever made them, so they are revoked as they move (``_REVOKE_MCP_TOKENS``).
Invites made then cannot be redeemed (their creator is not a user) and push
subscriptions cannot exist (foreign key to ``users``).

An account that was used beside the open install can have the same entry already
(LUM-31). Nothing is merged piecemeal: a feed, mailbox or Paperless connection moves
whole, as a second, paused one; a file has one index row, the account's own, which takes
over the sharing; of a mere setting the account's own stays and the old one is deleted.

Per-table writes are individually transactional, so a transient DB error
on table N leaves tables 1..N-1 done and tables N+1.. untouched. The
next boot continues from where this one left off.

Exit codes:
  0  success (rows remapped, no rows to remap, or no ``users`` table yet)
  1  could not reach Postgres after the boot timeout
  2  cleanup is genuinely ambiguous and operator action is required
     (logs the symptom + remediation env var names; entrypoint warns
     but continues)
"""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path  # noqa: F401  (kept for parity with db_migrations.py)

import psycopg2

_log = logging.getLogger("db_default_user_remap")
logging.basicConfig(level=logging.INFO, format="[remap] %(message)s")

WAIT_TIMEOUT_S = int(os.environ.get("LUMOGIS_DB_WAIT_TIMEOUT_S", "120"))

# Tables that carry a `user_id` column and may contain legacy
# `'default'`-attributed rows from the pre-multi-user period. Order is
# parent → child for cosmetic per-table summaries; functionally each
# UPDATE is independent because no FK references `user_id`.
_SCOPED_TABLES: tuple[str, ...] = (
    # Core library / inbox surfaces
    "file_index",
    "sessions",
    "notes",
    "audio_memos",
    "projects",  # LUM-1040
    "web_conversations",
    "web_messages",
    "facts",  # LUM-1222
    "fact_marks",
    "chat_attachments",  # LUM-1017: files and photos attached in a chat
    "web_message_ratings",  # LUM-1047: per-member answer ratings
    "captures",
    "capture_attachments",
    "capture_transcripts",
    "capture_links",  # LUM-1102: pages read from links saved in notes
    # Knowledge graph + memory
    "entities",
    "entity_relations",
    "entity_edges",
    "memories",
    "sources",
    "external_documents",
    "signals",
    "calendar_events",  # LUM-1132: details of the member's calendar signals
    "signal_triage",  # LUM-643: per-(user, signal) triage state
    "relevance_profiles",
    "edge_scores",
    "known_distinct_entity_pairs",
    "entity_name_rules",  # LUM-967
    "entity_merges",  # LUM-965: undo records (user_id column only; JSONB copies re-keyed at undo)
    "entity_hidden",  # LUM-966: a member's Hide of another member's shared entry
    "entity_deletions",  # LUM-966: ids-only delete retry tombstones
    "entity_map_places",  # where entries stand on the member's map
    # KG quality / review
    "review_queue",
    "review_decisions",
    "constraint_violations",
    "deduplication_runs",
    "dedup_candidates",
    "feedback_log",
    # Connectors, routines, jobs
    "connector_permissions",
    "routine_do_tracking",
    "routines",
    "user_batch_jobs",
    "action_proposals",
    # Email taxonomy + rules (user-editable classification config, LUM-629)
    "email_category_taxonomy",
    "email_classification_rule",
    # Label suggestions the user turned down (migration 123).
    "email_label_turned_down",
    # The folders Lumogis made or uses in a mailbox (migration 121).
    "email_mailbox_folder",
    # Sorting steps of the last 30 days (migration 122).
    "email_sort_step",
    # Email operational logs/jobs (migrations 060-062)
    "email_organize_log",
    "email_cleanup_job",
    "email_sent_log",
    # LUM-819 — stored message text for search. Carries user_id, so omitting it
    # would strand legacy 'default'-attributed body rows on the AUTH_ENABLED
    # false->true flip and silently empty a user's body search.
    "email_body_text",
    # LUM-820 — bounce records follow their sends. Without this a default
    # install that becomes multi-user would strand them on the old id, and
    # the user's sends would silently look delivered again.
    "email_bounce",
    # LUM-697 — both are user-scoped; omitting them here silently orphans
    # rows on the AUTH_ENABLED false->true remap (the bug fixed in d235447).
    "email_unsubscribe_target",
    "email_sender_rule",
    # LUM-695 — inbound attachment metadata + the outbound staging index. Both
    # carry user_id and both must be remapped, or a staged file becomes
    # unresolvable and an attachment list silently empties after the flip.
    "email_attachment",
    "email_attachment_staged",
    # LUM-702 — the auto-ingest provenance/reversal ledger. Without the remap a
    # filed document survives the flip while its undo path does not, leaving the
    # user a library row they cannot take back.
    "email_attachment_ingest_log",
    # LUM-727 — the "always file this" rules. Without the remap a user's
    # filing rules stop firing after the flip while their mail keeps arriving.
    "email_attachment_rule",
    # Credentials + tokens (per-user rows; export may omit but remap must run)
    "user_connector_credentials",
    "mcp_tokens",
    # Auth/session bookkeeping tied to a user_id
    "auth_sessions",
    "auth_refresh_revocations",
    # LUM-65 — forgot-password tokens. Today the email reset path requires
    # AUTH_ENABLED, so a user_id='default' row should be unreachable; it is
    # listed anyway because the cost of a no-op remap is nothing and the cost
    # of the LUM-697 failure mode (silently orphaned rows after the flip) is a
    # user holding a reset link that resolves to nobody.
    "password_reset_tokens",
    # Notifications + privacy prefs
    "notification_preferences",
    "notification_user_settings",
    "privacy_user_settings",
    "member_instructions",
    "reminders",  # LUM-1143
    "browser_searches",  # LUM-1211
    # LUM-1111: speakers need sign-in, so a ``default`` row should not exist; listed because
    # every exported table is (a no-op remap costs nothing).
    "speaker_member_identity",
    "speaker_identity_log",
    "webpush_subscriptions",
    # Purge tombstones + audit
    "purged_conversations",
    "purged_documents",
    # Why a file became no document.
    "unread_files",
    "action_log",
    "audit_log",
)

# LUM-891: tables that name the account in another column than user_id.
_ACCOUNT_COLUMN = {"library_spaces": "owner_user_id", "library_private_folders": "kept_by"}


# Runs in the same transaction as the remap of ``mcp_tokens``, before it (LUM-31). The
# rows stay, revoked, so the admin sees them on the tokens page.
_REVOKE_MCP_TOKENS = (
    "UPDATE mcp_tokens SET revoked_at = NOW() WHERE user_id = 'default' AND revoked_at IS NULL"
)


# The id a phone or browser gave a capture, unique per account. A clash means the same
# capture was sent twice: it moves without that id (``_remap_around_doubles``).
_CLIENT_ID_COLUMN = {
    "captures": "local_client_id",
    "capture_attachments": "client_attachment_id",
}


# Settings and marks of which an account has one per name or item. No other row, file,
# search entry or graph node depends on them, so an old one that clashes may be deleted.
# ``test_l20`` checks that every table with such a unique key is covered.
_ONE_PER_ACCOUNT = frozenset(
    {
        "browser_searches",
        "connector_permissions",
        "edge_scores",
        "email_bounce",
        "email_category_taxonomy",
        "email_classification_rule",
        "email_label_turned_down",
        "entity_hidden",
        "entity_map_places",
        "entity_name_rules",
        "known_distinct_entity_pairs",
        "member_instructions",
        "notification_preferences",
        "notification_user_settings",
        "privacy_user_settings",
        "relevance_profiles",
        "routine_do_tracking",
        "routines",
        "signal_triage",
        "speaker_member_identity",
        "unread_files",
        "user_connector_credentials",
        "web_message_ratings",
    }
)


# Ends the address of a connection that was set aside (``_set_aside_doubled_sources``).
_SET_ASIDE = "#before-sign-in-"


def real_address(url: str) -> str:
    """A ``sources.url`` without the ending of a set-aside connection (LUM-31)."""
    return url.partition(_SET_ASIDE)[0]


def _conn():
    return psycopg2.connect(
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        user=os.environ.get("POSTGRES_USER", "lumogis"),
        password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        dbname=os.environ.get("POSTGRES_DB", "lumogis"),
    )


def _wait_for_postgres() -> None:
    deadline = time.monotonic() + WAIT_TIMEOUT_S
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with _conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    cur.fetchone()
            return
        except Exception as exc:
            last_err = exc
            time.sleep(2)
    _log.error("ERROR: Postgres unreachable after %ds: %s", WAIT_TIMEOUT_S, last_err)
    sys.exit(1)


def _users_table_exists(conn) -> bool:
    """Return True iff `users` table is present (post-010 migration)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_name = 'users'"
        )
        return cur.fetchone() is not None


def _users_is_empty(conn) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM users LIMIT 1")
        return cur.fetchone() is None


def _setup_admin_user_id(conn) -> str | None:
    """The enabled admin recorded in ``instance_setup`` (LUM-981), or ``None``.

    ``to_regclass`` guards the query because the remap also runs on databases
    where migration 085 has not applied yet.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.instance_setup')")
        row = cur.fetchone()
        if not row or row[0] is None:
            return None
        cur.execute(
            "SELECT s.admin_user_id FROM instance_setup s "
            "JOIN users u ON u.id = s.admin_user_id "
            "WHERE s.id = 1 AND NOT u.disabled"
        )
        row = cur.fetchone()
    return row[0] if row and row[0] else None


def _only_admin_user_id(conn) -> str | None:
    """The single account of the install when it is an enabled admin, else ``None``."""
    if not _users_table_exists(conn):
        return None
    with conn.cursor() as cur:
        cur.execute("SELECT id, email, role, disabled FROM users LIMIT 2")
        rows = cur.fetchall()
    if len(rows) != 1:
        return None
    user_id, email, role, disabled = rows[0]
    if role != "admin" or disabled:
        return None
    _log.info("Resolved target via the only account '%s' → user_id=%s", email, user_id)
    return user_id


def _resolve_target_user_id(conn) -> str | None:
    """Resolve the target user_id per the documented precedence order.

    Returns the user_id string, or ``None`` if cleanup is genuinely
    ambiguous (caller will log a remediation message and exit 2). Without a
    ``users`` table it returns the sentinel ``__DEV_NOOP__`` so the caller can
    distinguish "nothing to do" from "ambiguous".
    """
    explicit = os.environ.get("INBOX_OWNER_USER_ID", "").strip()
    if explicit:
        if explicit == "default":
            _log.warning(
                "INBOX_OWNER_USER_ID='default' is ignored: nobody can sign in as "
                "'default'. Falling through to the other ways to find the admin."
            )
        else:
            _log.info("Resolved target via INBOX_OWNER_USER_ID = %s", explicit)
            return explicit

    bootstrap_email = os.environ.get("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "").strip()
    if bootstrap_email:
        if not _users_table_exists(conn):
            _log.warning(
                "LUMOGIS_BOOTSTRAP_ADMIN_EMAIL is set but the `users` table does not "
                "exist (migration 010 not yet applied). Skipping remap."
            )
            return "__DEV_NOOP__"
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM users WHERE LOWER(email) = LOWER(%s) AND disabled = FALSE",
                (bootstrap_email,),
            )
            row = cur.fetchone()
        if row:
            _log.info(
                "Resolved target via LUMOGIS_BOOTSTRAP_ADMIN_EMAIL='%s' → user_id=%s",
                bootstrap_email,
                row[0],
            )
            return row[0]
        if _users_is_empty(conn):
            # The switch to sign-in: the orchestrator has not created the
            # bootstrap admin yet. Not a misconfiguration (LUM-916).
            _log.info(
                "LUMOGIS_BOOTSTRAP_ADMIN_EMAIL='%s' is set and `users` is empty — "
                "the bootstrap admin is not created yet.",
                bootstrap_email,
            )
        else:
            _log.warning(
                "LUMOGIS_BOOTSTRAP_ADMIN_EMAIL='%s' is set but no enabled user with "
                "that email was found in `users`. Falling through to the setup admin.",
                bootstrap_email,
            )

    # LUM-981: the admin created at first-visit setup. After the env tiers,
    # so a set bootstrap email still wins; parity with bootstrap-env installs.
    setup_admin = _setup_admin_user_id(conn)
    if setup_admin:
        _log.info("Resolved target via instance_setup admin → user_id=%s", setup_admin)
        return setup_admin
    return _only_admin_user_id(conn)


def _remap_table(conn, table: str, target: str) -> int:
    """Remap one table, in its own transaction. Returns the row count."""
    column = _ACCOUNT_COLUMN.get(table, "user_id")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_name = %s",
            (table,),
        )
        if cur.fetchone() is None:
            return 0
        if not _scoped_table_has_user_id(cur, table):
            return 0
        if table == "mcp_tokens":
            cur.execute(_REVOKE_MCP_TOKENS)
            if cur.rowcount and cur.rowcount > 0:
                _log.warning(
                    "Revoked %d MCP token(s) made without sign-in. Create new ones in Settings.",
                    cur.rowcount,
                )
        if table == "file_index":
            _fold_doubled_files(cur, target)
        elif table == "sources":
            _set_aside_doubled_sources(cur, target)
        try:
            cur.execute("SAVEPOINT whole_table")
            cur.execute(
                f"UPDATE {table} SET {column} = %s WHERE {column} = 'default'",
                (target,),
            )
            return cur.rowcount or 0
        except psycopg2.errors.UniqueViolation:
            cur.execute("ROLLBACK TO SAVEPOINT whole_table")
        return _remap_around_doubles(cur, table, target, column)


def _remap_around_doubles(cur, table: str, target: str, column: str = "user_id") -> int:
    """Move what does not clash with a row the account already has (LUM-31).

    An account that was there before the move can hold the same setting. Its own row
    wins and the old one is deleted: left behind, it would move in as soon as the
    account deletes its own. Only for tables where nothing hangs on the row
    (``_ONE_PER_ACCOUNT``); elsewhere the row waits under ``default`` and is reported.
    """
    cur.execute(f"SELECT ctid::text FROM {table} WHERE {column} = 'default'")
    rows = [str(row[0]) for row in cur.fetchall()]
    doubles = _update_or_split(
        cur,
        f"UPDATE {table} SET {column} = %s WHERE ctid = ANY(%s::tid[]) AND {column} = 'default'",
        (target,),
        rows,
    )
    client_id = _CLIENT_ID_COLUMN.get(table)
    if client_id and doubles:  # what somebody captured is never a mere setting
        cur.execute(
            f"UPDATE {table} SET {column} = %s, {client_id} = NULL "
            f"WHERE ctid = ANY(%s::tid[]) AND {column} = 'default'",
            (target, doubles),
        )
        return len(rows)
    if doubles and table in _ONE_PER_ACCOUNT:
        cur.execute(
            f"DELETE FROM {table} WHERE ctid = ANY(%s::tid[]) AND {column} = 'default'", (doubles,)
        )
        _log_left_out(table, len(doubles))
    elif doubles:
        _log.error(
            "%s: %d row(s) from the time without sign-in clash with rows of the account and "
            "stay unassigned.",
            table,
            len(doubles),
        )
    return len(rows) - len(doubles)


def _update_or_split(cur, sql: str, params: tuple, rows: list[str]) -> list[str]:
    """Run ``sql`` (``params``, then the row ids) on ``rows``; return those that clash.

    Halving finds the clashing rows without one statement per row. Every savepoint is
    released, also after a rollback: each one kept holds a lock until the commit, and
    ten thousand of them run Postgres out of shared memory.
    """
    clashing: list[str] = []
    waiting = [rows]
    while waiting:
        part = waiting.pop()
        if not part:
            continue
        cur.execute("SAVEPOINT some_rows")
        try:
            cur.execute(sql, (*params, part))
        except psycopg2.errors.UniqueViolation:
            cur.execute("ROLLBACK TO SAVEPOINT some_rows")
            if len(part) == 1:
                clashing += part
            else:
                middle = len(part) // 2
                waiting += [part[:middle], part[middle:]]
        cur.execute("RELEASE SAVEPOINT some_rows")
    return clashing


def _log_left_out(table: str, count: int) -> None:
    _log.warning(
        "%s: %d row(s) from the time without sign-in were left out, because the account "
        "already has the same entry (its own is kept).",
        table,
        count,
    )


def _fold_doubled_files(cur, target: str) -> None:
    """Drop the old index row of a file the account has too, and keep its sharing.

    A shared copy belongs to the row it was made from. It is handed to the account's
    own row, so the account sees that the file is shared and can stop it; where the
    account shares the file already, the old copy goes. The search entries are changed
    first: when that fails nothing of this table moves, and the next start tries again.
    """
    cur.execute(
        "SELECT old.id, own.id, "
        "EXISTS (SELECT 1 FROM file_index c WHERE c.published_from = old.id), "
        "EXISTS (SELECT 1 FROM file_index c WHERE c.published_from = own.id) "
        "FROM file_index old JOIN file_index own ON own.file_path = old.file_path "
        "WHERE old.user_id = 'default' AND old.published_from IS NULL "
        "AND own.user_id = %s AND own.published_from IS NULL",
        (target,),
    )
    pairs = cur.fetchall()
    if not pairs:
        return
    for old_id, own_id, old_shared, own_shared in pairs:
        if not old_shared:
            continue
        _repoint_shared_chunks(old_id, None if own_shared else own_id)
        if not own_shared:
            cur.execute(
                "UPDATE file_index SET published_from = %s WHERE published_from = %s",
                (own_id, old_id),
            )
    old_ids = [pair[0] for pair in pairs]
    # Files from the Library that are attached to a chat or a project.
    cur.execute(
        "SELECT ctid::text FROM chat_attachments WHERE document_id = ANY(%s::bigint[])", (old_ids,)
    )
    twice = _update_or_split(
        cur,
        "UPDATE chat_attachments a SET document_id = p.own_id "
        "FROM unnest(%s::bigint[], %s::bigint[]) AS p(old_id, own_id) "
        "WHERE a.document_id = p.old_id AND a.ctid = ANY(%s::tid[])",
        (old_ids, [pair[1] for pair in pairs]),
        [str(row[0]) for row in cur.fetchall()],
    )
    if twice:  # the project has the account's row of this file already
        cur.execute(
            "DELETE FROM chat_attachments "
            "WHERE ctid = ANY(%s::tid[]) AND document_id = ANY(%s::bigint[])",
            (twice, old_ids),
        )
    cur.execute("DELETE FROM file_index WHERE id = ANY(%s)", (old_ids,))
    _log_left_out("file_index", len(old_ids))


def _repoint_shared_chunks(old_id: int, own_id: int | None) -> None:
    """Hand the shared search entries of one file to ``own_id``, or delete them."""
    if os.environ.get("VECTOR_STORE_BACKEND", "qdrant") != "qdrant":
        return
    from qdrant_client.models import FieldCondition
    from qdrant_client.models import Filter
    from qdrant_client.models import FilterSelector
    from qdrant_client.models import MatchValue

    client = _qdrant_client()
    if not client.collection_exists("documents"):
        return
    copies = Filter(must=[FieldCondition(key="published_from", match=MatchValue(value=old_id))])
    if own_id is None:
        client.delete("documents", points_selector=FilterSelector(filter=copies), wait=True)
    else:
        client.set_payload("documents", {"published_from": own_id}, points=copies, wait=True)


def _set_aside_doubled_sources(cur, target: str) -> None:
    """Keep an old feed, mailbox or Paperless connection the account has too, paused.

    Its messages, rules, password, clean-up jobs and filed documents (rows, search
    entries, graph nodes) all name it by id, some only inside a path. So it stays whole
    and moves as a second connection. The account sees it in its list, and removing it
    there takes all of that along. Paused, or each new item would be saved twice. The
    address must be unique per account; ``real_address`` gives the plain one when it is
    checked, so a resumed connection works as before.
    """
    cur.execute(
        "UPDATE sources old SET url = old.url || %s || left(old.id::text, 8), "
        "name = old.name || ' (from before sign-in)', "
        "active = FALSE, attachment_ingest_enabled = FALSE "
        "WHERE old.user_id = 'default' AND EXISTS "
        "(SELECT 1 FROM sources own WHERE own.user_id = %s AND own.url = old.url)",
        (_SET_ASIDE, target),
    )
    if cur.rowcount and cur.rowcount > 0:
        _log.warning(
            "sources: %d connection(s) from the time without sign-in were set aside (paused), "
            "because the account already has the same address.",
            cur.rowcount,
        )


def _scoped_table_has_user_id(cur, table: str) -> bool:
    cur.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = current_schema() "
        "  AND table_name = %s AND column_name = %s",
        (table, _ACCOUNT_COLUMN.get(table, "user_id")),
    )
    return cur.fetchone() is not None


def _count_default_rows(conn) -> int:
    """Number of ``user_id='default'`` rows left across ``_SCOPED_TABLES``."""
    total = 0
    with conn.cursor() as cur:
        for table in (*_SCOPED_TABLES, *_ACCOUNT_COLUMN):
            if not _scoped_table_has_user_id(cur, table):
                continue
            column = _ACCOUNT_COLUMN.get(table, "user_id")
            cur.execute(f"SELECT COUNT(*) FROM {table} WHERE {column} = 'default'")
            row = cur.fetchone()
            total += int(row[0]) if row else 0
    return total


def _bootstrap_admin_pending(conn) -> bool:
    """True when the bootstrap admin email is set but no user exists yet."""
    if not os.environ.get("LUMOGIS_BOOTSTRAP_ADMIN_EMAIL", "").strip():
        return False
    return _users_table_exists(conn) and _users_is_empty(conn)


def _setup_pending(conn) -> bool:
    """True with no users and no bootstrap setting: setup will create the admin.

    Mirrors ``services.users.bootstrap_env_intended`` (this script runs before
    the app and keeps its imports minimal): any of email, password or password
    file means the admin comes from the environment, not from setup.
    """
    if any(
        os.environ.get(name, "").strip()
        for name in (
            "LUMOGIS_BOOTSTRAP_ADMIN_EMAIL",
            "LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD",
            "LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD_FILE",
        )
    ):
        return False
    return _users_table_exists(conn) and _users_is_empty(conn)


def run_post_bootstrap_safely(context: str) -> int:
    """Run the in-app remap pass without ever raising (main.py and the setup claim).

    ``main()`` can end in ``sys.exit`` (``_wait_for_postgres``) and can return 2;
    both are logged here, once, with ``context`` naming the caller. Returns the
    exit code, or 1 when it raised.
    """
    try:
        rc = main(post_bootstrap=True)
    except (Exception, SystemExit):  # _wait_for_postgres() ends in sys.exit(1)
        _log.exception("%s: default-user remap failed", context)
        return 1
    if rc != 0:
        _log.warning(
            "%s: default-user remap exited %d — legacy 'default' rows may remain "
            "until the next restart",
            context,
            rc,
        )
    return rc


def _qdrant_client():
    from qdrant_client import QdrantClient

    return QdrantClient(url=os.environ.get("QDRANT_URL", "http://qdrant:6333"))


def _remap_qdrant(target: str) -> int:
    """Re-tag Qdrant points whose payload says ``user_id='default'``.

    The Postgres remap alone leaves every indexed chunk, conversation, entity,
    signal and memory vector under ``default``. Search shows personal points
    only to their owner, so after the claim an updating household's whole
    library disappeared from search (found by the 0.14.0-rc.1 release smoke,
    LUM-997). Every collection is covered, not a fixed list, so a collection
    added later cannot be missed. Best effort and idempotent: Qdrant down at
    the entrypoint pass is logged, and the in-app pass or the next boot retries.
    """
    if os.environ.get("VECTOR_STORE_BACKEND", "qdrant") != "qdrant":
        return 0
    try:
        from qdrant_client.models import FieldCondition
        from qdrant_client.models import Filter
        from qdrant_client.models import MatchValue

        client = _qdrant_client()
        legacy = Filter(must=[FieldCondition(key="user_id", match=MatchValue(value="default"))])
        total = 0
        for coll in client.get_collections().collections:
            name = coll.name
            try:
                n = client.count(collection_name=name, count_filter=legacy, exact=True).count
                if n:
                    client.set_payload(
                        collection_name=name,
                        payload={"user_id": target},
                        points=legacy,
                        wait=True,
                    )
                    _log.info("qdrant %-25s %s points", name, n)
                    total += n
            except Exception as exc:  # noqa: BLE001
                _log.error("qdrant remap of %s failed: %s — next run will retry", name, exc)
        return total
    except Exception as exc:  # noqa: BLE001
        _log.warning("qdrant remap skipped (%s) — next run will retry", exc)
        return -1


def main(post_bootstrap: bool = False) -> int:
    """Run the remap. ``post_bootstrap`` is True for the orchestrator's second pass."""
    _wait_for_postgres()
    with _conn() as conn:
        conn.autocommit = False
        target = _resolve_target_user_id(conn)
        conn.commit()

        if target is None:
            leftover = _count_default_rows(conn)
            conn.commit()
            if leftover == 0:
                _log.info("No legacy user_id='default' rows remain. Nothing to remap.")
                return 0
            if not post_bootstrap and _bootstrap_admin_pending(conn):
                conn.commit()
                _log.info(
                    "%d legacy user_id='default' rows wait for the bootstrap admin. "
                    "The orchestrator remaps them after it creates the admin.",
                    leftover,
                )
                return 0
            if _setup_pending(conn):
                conn.commit()
                _log.info(
                    "%d legacy user_id='default' rows wait for the admin created at "
                    "setup. The claim moves them as soon as the account exists.",
                    leftover,
                )
                return 0
            _log.warning(
                "db_default_user_remap.py exited non-zero — %d legacy 'default'-user "
                "rows remain unattributed. Symptom: ALL users will see the "
                "inbox/sessions/notes/etc. of the legacy single-user period appear "
                "under nobody's account (their own retrieval surfaces will be "
                "missing those rows). Remediation: set "
                "INBOX_OWNER_USER_ID=<real-user-id> in .env and restart, OR set "
                "LUMOGIS_BOOTSTRAP_ADMIN_EMAIL=<existing-admin-email>.",
                leftover,
            )
            return 2

        if target == "__DEV_NOOP__":
            return 0

        total = 0
        per_table: list[tuple[str, int]] = []
        for table in (*_SCOPED_TABLES, *_ACCOUNT_COLUMN):
            try:
                count = _remap_table(conn, table, target)
                conn.commit()
            except Exception as exc:
                conn.rollback()
                _log.error(
                    "remap of %s failed: %s — skipping; next boot will retry",
                    table,
                    exc,
                )
                count = -1
            per_table.append((table, count))
            if count > 0:
                total += count
            _log.info("%-32s %s rows", table, count if count >= 0 else "ERROR")

        _log.info("remap target user_id=%s; total rows updated = %d", target, total)
        points = _remap_qdrant(target)
        if points > 0:
            _log.info("remap target user_id=%s; qdrant points re-tagged = %d", target, points)
        return 0


if __name__ == "__main__":
    sys.exit(main())
