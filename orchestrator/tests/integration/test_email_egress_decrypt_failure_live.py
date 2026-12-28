# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-779 — a mailbox with a usable ``sources.url`` stays allowed when it cannot decrypt.

Host enumeration used to decrypt every credential, so one that would not decrypt
dropped its host from the Layer-2 allow file and the proxy then refused a valid
mailbox (a phantom ``egress_blocked``). LUM-634 / ADR-199 reads ``sources.url``
first. The unit tests prove that with the records, the url and the decrypt all
faked; this one seals real credentials into real Postgres, breaks the stored
tokens, and reads the regenerated file.

It stops at the file: what Squid does with a listed or unlisted host is proved by
the repo-root ``tests/integration/test_email_imap_egress.py``.
"""

from __future__ import annotations

import os
import uuid

import pytest
from connectors.registry import IMAP
from cryptography.fernet import Fernet
from tests.integration._pgguard import require_postgres

import config
from services import connector_credentials as ccs
from services import email_egress_acl as acl
from services import users

pytest.importorskip("psycopg2")


@pytest.fixture
def store(monkeypatch):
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
    except Exception as exc:  # noqa: BLE001 — routed through the LUM-718 guard
        require_postgres(exc)

    # tests/conftest.py injects a mock store for every test; displace it and check.
    monkeypatch.setitem(config._instances, "metadata_store", ms)
    assert config.get_metadata_store() is ms

    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEYS", raising=False)
    monkeypatch.setenv("LUMOGIS_CREDENTIAL_KEY", Fernet.generate_key().decode())
    ccs.reset_for_tests()
    try:
        yield ms
    finally:
        ccs.reset_for_tests()
        ms.close()


@pytest.fixture
def member(store):
    user = users.create_user(f"lum779-{uuid.uuid4().hex[:12]}@example.com", uuid.uuid4().hex)
    try:
        yield user.id
    finally:
        store.execute("DELETE FROM user_connector_credentials WHERE user_id = %s", (user.id,))
        store.execute("DELETE FROM sources WHERE user_id = %s", (user.id,))
        store.execute("DELETE FROM audit_log WHERE user_id = %s", (user.id,))
        store.execute("DELETE FROM users WHERE id = %s", (user.id,))


def _seal_mailbox(user_id: str, payload_host: str) -> str:
    # A UUID even without a `sources` row: the url read compares it to a UUID column.
    instance = str(uuid.uuid4())
    ccs.put_payload(
        user_id,
        IMAP,
        {"host": payload_host, "port": 993, "username": "member", "password": "unused"},
        actor="self",
        instance=instance,
    )
    return instance


def _break_token(store, user_id: str, instance: str) -> None:
    store.execute(
        "UPDATE user_connector_credentials SET ciphertext = %s "
        "WHERE user_id = %s AND connector = %s AND instance = %s",
        (b"not-a-fernet-token", user_id, IMAP, instance),
    )
    with pytest.raises(ccs.CredentialUnavailable):
        ccs.get_payload(user_id, IMAP, instance=instance)


def test_undecryptable_mailbox_stays_in_regenerated_allow_file(store, member, tmp_path):
    run = uuid.uuid4().hex[:12]
    url_host = f"url-{run}.example.com"
    # Differs from the url host, so the file shows which of the two was read.
    shadowed_host = f"shadowed-{run}.example.com"
    no_source_broken_host = f"nosource-broken-{run}.example.com"
    no_source_healthy_host = f"nosource-healthy-{run}.example.com"

    with_source = _seal_mailbox(member, shadowed_host)
    store.execute(
        "INSERT INTO sources (id, user_id, name, source_type, url) VALUES (%s, %s, %s, %s, %s)",
        (with_source, member, "mailbox", "imap", f"imap://{url_host}:993/INBOX"),
    )
    no_source_broken = _seal_mailbox(member, no_source_broken_host)
    no_source_healthy = _seal_mailbox(member, no_source_healthy_host)

    def regenerated_hosts() -> set[str]:
        # The union covers every user in this shared database: look at this run's only.
        path = acl.regenerate(allow_dir=tmp_path)
        return {h for h in acl.read_allow_hosts(path) if run in h}

    assert regenerated_hosts() == {url_host, no_source_broken_host, no_source_healthy_host}

    _break_token(store, member, with_source)
    _break_token(store, member, no_source_broken)
    healthy = ccs.get_payload(member, IMAP, instance=no_source_healthy)
    assert healthy is not None and healthy["host"] == no_source_healthy_host

    # The two mailboxes without a source are the controls: they can only be listed
    # by decrypting, so the broken one goes and the healthy one stays.
    assert regenerated_hosts() == {url_host, no_source_healthy_host}
