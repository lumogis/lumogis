# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The speaker credential, the conversation copy and settings, on real Postgres (LUM-907).

Skips without a backend on a laptop; fails under ``scripts/test-env.sh run --tier 2``.
"""

from __future__ import annotations

import os
import uuid

import permissions
import pytest
from tests.integration._pgguard import require_postgres

import config


@pytest.fixture(scope="module")
def _pg():
    """One store for the module: a store per test would exhaust Postgres' connections."""
    try:
        from adapters.postgres_store import PostgresStore

        store = PostgresStore(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            user=os.environ.get("POSTGRES_USER", "lumogis"),
            password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
            dbname=os.environ.get("POSTGRES_DB", "lumogis"),
        )
        if not store.ping():
            raise RuntimeError("postgres ping failed")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres")
    return store


@pytest.fixture
def ms(_pg, monkeypatch):
    monkeypatch.setattr(config, "get_metadata_store", lambda: _pg)
    store = _pg
    for table in ("speaker_tokens", "house_speakers", "speaker_conversations"):
        store.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed names
    store.execute("DELETE FROM connector_permissions WHERE user_id = 'ha-speakers'")
    permissions.invalidate_cache("ha-speakers", "homeassistant")
    # The token's maker is checked at use. An enabled admin, because other modules' fixtures
    # disable every other user in a shared database.
    store.execute(
        "INSERT INTO users (id, email, password_hash, role, disabled, allows_shared) "
        "VALUES ('admin1', 'speaker-store-admin1@home.lan', 'x', 'admin', FALSE, TRUE) "
        "ON CONFLICT (id) DO UPDATE SET role = 'admin', disabled = FALSE"
    )
    yield store
    store.execute("DELETE FROM users WHERE id = 'admin1'")
    for table in ("speaker_tokens", "house_speakers", "speaker_conversations"):
        store.execute(f"DELETE FROM {table}")  # noqa: S608
    store.execute("DELETE FROM connector_permissions WHERE user_id = 'ha-speakers'")
    permissions.invalidate_cache("ha-speakers", "homeassistant")


# -- tokens ---------------------------------------------------------------------------------


def test_a_minted_token_verifies_until_it_is_revoked(ms):
    from services.speaker import tokens

    token, plaintext = tokens.mint("Kitchen", actor_user_id="admin1")
    assert plaintext.startswith("lspk_") and len(plaintext) == 5 + 45
    assert tokens.verify(plaintext).id == token.id
    assert tokens.revoke(token.id, actor_user_id="admin1") is True
    assert tokens.verify(plaintext) is None
    assert tokens.revoke(token.id, actor_user_id="admin1") is False


def test_a_token_is_stored_only_as_a_hash(ms):
    from services.speaker import tokens

    _token, plaintext = tokens.mint("Kitchen", actor_user_id="admin1")
    row = ms.fetch_one("SELECT * FROM speaker_tokens")
    assert plaintext not in str(row) and plaintext[5:] not in str(row["token_hash"])
    assert len(row["token_hash"]) == 64 and row["token_prefix"] == plaintext[5:21]


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "lspk_",
        "lspk_short",
        "lmcp_" + "a" * 45,
        "lspk_" + "a" * 45,
        "lspk_ü" + "a" * 45,
        None,
        5,
    ],
)
def test_malformed_or_unknown_bearers_verify_as_none(ms, bad):
    from services.speaker import tokens

    assert tokens.verify(bad) is None


def test_the_right_prefix_with_the_wrong_rest_is_refused(ms):
    from services.speaker import tokens

    _t, plaintext = tokens.mint("Kitchen", actor_user_id="admin1")
    assert tokens.verify(plaintext[:21] + "b" * 29) is None


def test_a_storage_error_raises_it_is_not_an_invalid_token(ms, monkeypatch):
    from services.speaker import tokens

    _t, plaintext = tokens.mint("Kitchen", actor_user_id="admin1")

    def boom(*_a, **_k):
        raise RuntimeError("db down")

    monkeypatch.setattr(ms, "fetch_one", boom)
    with pytest.raises(tokens.SpeakerTokenStoreError):
        tokens.verify(plaintext)


def test_at_most_five_active_tokens(ms):
    from services.speaker import tokens

    for i in range(5):
        tokens.mint(f"t{i}", actor_user_id="admin1")
    with pytest.raises(tokens.TooManyTokens):
        tokens.mint("one too many", actor_user_id="admin1")
    first = tokens.list_tokens()[0]
    tokens.revoke(first.id, actor_user_id="admin1")
    tokens.mint("fits again", actor_user_id="admin1")


@pytest.mark.parametrize("label", ["", "   ", "x" * 61])
def test_a_label_is_one_to_sixty_characters(ms, label):
    from services.speaker import tokens

    with pytest.raises(ValueError):
        tokens.mint(label, actor_user_id="admin1")


def test_the_first_mint_sets_the_principal_to_do_and_keeps_an_admin_choice(ms):
    from services.speaker import tokens

    tokens.mint("one", actor_user_id="admin1")
    assert permissions.get_connector_mode(user_id="ha-speakers", connector="homeassistant") == "DO"
    permissions.set_connector_mode(user_id="ha-speakers", connector="homeassistant", mode="ASK")
    tokens.mint("two", actor_user_id="admin1")
    assert permissions.get_connector_mode(user_id="ha-speakers", connector="homeassistant") == "ASK"


def test_mint_and_revoke_are_audited_without_the_token(ms):
    from services.speaker import tokens

    token, plaintext = tokens.mint("Kitchen", actor_user_id="admin1")
    tokens.revoke(token.id, actor_user_id="admin1")
    rows = ms.fetch_all(
        "SELECT action_name, input_summary FROM audit_log "
        "WHERE action_name LIKE '__speaker_token__.%%'"
    )
    assert {r["action_name"] for r in rows} == {
        "__speaker_token__.minted",
        "__speaker_token__.revoked",
    }
    assert all(plaintext not in str(r) for r in rows)


def test_revoking_something_that_is_not_a_uuid_is_false(ms):
    from services.speaker import tokens

    assert tokens.revoke("not-a-uuid", actor_user_id="a") is False


def _maker(ms, uid: str, role: str, disabled: bool) -> None:
    ms.execute(
        "INSERT INTO users (id, email, password_hash, role, disabled, allows_shared) "
        "VALUES (%s, %s, 'x', %s, %s, TRUE)",
        (uid, f"{uid}@home.lan", role, disabled),
    )


@pytest.fixture
def orphans(ms):
    """One token of each kind of maker, written as the database would hold them."""
    from services.speaker import tokens

    tag = uuid.uuid4().hex[:8]
    _maker(ms, f"off-{tag}", "admin", True)
    _maker(ms, f"member-{tag}", "user", False)
    plain = {
        who: tokens.mint(who, actor_user_id=maker)[1]
        for who, maker in (
            ("missing", f"gone-{tag}"),
            ("disabled", f"off-{tag}"),
            ("member", f"member-{tag}"),
            ("live", "admin1"),
        )
    }
    yield plain
    ms.execute("DELETE FROM users WHERE id IN (%s, %s)", (f"off-{tag}", f"member-{tag}"))


def test_verify_refuses_a_token_whose_maker_is_no_longer_an_admin(ms, orphans):
    from services.speaker import tokens

    assert tokens.verify(orphans["live"]) is not None
    for who in ("missing", "disabled", "member"):
        assert tokens.verify(orphans[who]) is None, who
    left = ms.fetch_one("SELECT count(*) AS n FROM speaker_tokens WHERE revoked_at IS NULL")
    assert left["n"] == 4  # nothing revoked them: the check at use did the refusing


def test_end_orphans_ends_exactly_those_and_tells_the_admins_once(ms, orphans, monkeypatch):
    from services.notifications import dispatcher
    from services.speaker import tokens

    notes: list = []
    monkeypatch.setattr(dispatcher, "emit", notes.append)

    assert tokens.end_orphans() == 3
    assert [t.label for t in tokens.list_tokens()] == ["live"]
    by = ms.fetch_all("SELECT DISTINCT revoked_by FROM speaker_tokens WHERE revoked_at IS NOT NULL")
    assert [r["revoked_by"] for r in by] == ["ha-speakers"]
    assert [n.user_id for n in notes].count("admin1") == 1

    told = len(notes)
    assert tokens.end_orphans() == 0
    assert len(notes) == told


# -- the conversation copy --------------------------------------------------------------------


def test_the_copy_keeps_the_last_twenty_messages_oldest_first(ms):
    from services.speaker import store

    cid = store.get_or_create("conv-1", "assist_satellite.kitchen", None, None)
    for i in range(25):
        store.append(cid, "member" if i % 2 == 0 else "lumogis", f"m{i}", clean=i % 2 == 1)
    got = store.history(cid)
    assert [c for _r, c, _k in got] == [f"m{i}" for i in range(5, 25)]
    assert got[0][0] == "lumogis" and got[1] == ("member", "m6", False)


def test_the_same_home_assistant_id_is_the_same_copy_and_a_new_room_starts_fresh(ms):
    from services.speaker import store

    a = store.get_or_create("conv-1", "assist_satellite.kitchen", None, None)
    store.append(a, "member", "hello", clean=False)
    assert store.get_or_create("conv-1", "assist_satellite.kitchen", None, None) == a
    assert store.history(a) != []
    b = store.get_or_create("conv-1", "assist_satellite.hall", None, None)
    assert b != a and store.history(b) == []
    assert ms.fetch_one("SELECT count(*) AS n FROM speaker_messages")["n"] == 0  # the old copy went


def test_a_claim_is_stored_with_its_turn_only(ms):
    from models.speaker import SpeakerClaim
    from services.speaker import store

    cid = store.get_or_create("conv-1", None, None, None)
    store.append(cid, "member", "hi", clean=False, claim=SpeakerClaim(speaker="anna", score=0.9))
    store.append(cid, "lumogis", "hello", clean=True)
    rows = ms.fetch_all("SELECT role, speaker_claim FROM speaker_messages ORDER BY seq")
    assert rows[0]["speaker_claim"]["speaker"] == "anna" and rows[1]["speaker_claim"] is None


def test_an_idle_conversation_is_purged_with_its_messages_and_a_fresh_one_is_kept(ms):
    from services.speaker import store

    old = store.get_or_create("old", None, None, None)
    store.append(old, "member", "secret", clean=False)
    store.get_or_create("new", None, None, None)
    ms.execute(
        "UPDATE speaker_conversations SET last_turn_at = now() - interval '11 minutes' "
        "WHERE ha_conversation_id = 'old'"
    )
    assert store.purge_old() == 1
    left = [
        r["ha_conversation_id"]
        for r in ms.fetch_all("SELECT ha_conversation_id FROM speaker_conversations")
    ]
    assert left == ["new"]
    assert ms.fetch_one("SELECT count(*) AS n FROM speaker_messages")["n"] == 0


def test_purge_tick_never_raises(ms, monkeypatch):
    from services.speaker import store

    monkeypatch.setattr(store, "purge_old", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    store.purge_tick()


# -- speaker settings -------------------------------------------------------------------------

KNOWN = frozenset({"assist_satellite.kitchen", "assist_satellite.hall", "light.kitchen"})


def test_a_speaker_row_is_made_only_for_a_known_assist_satellite(ms):
    from services.speaker import settings

    assert settings.touch_speaker("assist_satellite.kitchen", "kitchen", known_ids=KNOWN) is True
    assert settings.touch_speaker("assist_satellite.ghost", None, known_ids=KNOWN) is False
    assert settings.touch_speaker("light.kitchen", None, known_ids=KNOWN) is False
    assert settings.touch_speaker(None, None, known_ids=KNOWN) is False
    assert [s.satellite_id for s in settings.list_speakers()] == ["assist_satellite.kitchen"]


def test_no_more_than_fifty_speaker_rows(ms):
    from services.speaker import settings

    known = frozenset(f"assist_satellite.s{i}" for i in range(60))
    for i in range(60):
        settings.touch_speaker(f"assist_satellite.s{i}", None, known_ids=known)
    assert len(settings.list_speakers()) == 50
    assert (
        settings.touch_speaker("assist_satellite.s3", None, known_ids=known) is True
    )  # still seen


def test_the_admin_sets_the_label(ms):
    from services.speaker import settings

    settings.touch_speaker("assist_satellite.kitchen", None, known_ids=KNOWN)
    got = settings.set_speaker("assist_satellite.kitchen", label="  Kitchen  ")
    assert got.label == "Kitchen"
    assert settings.get_speaker("assist_satellite.kitchen").label == "Kitchen"
    assert settings.set_speaker("assist_satellite.nope", label="x") is None


def test_the_off_limits_list_is_validated_lowercased_and_round_trips(ms):
    from services.speaker import settings

    ms.execute("DELETE FROM app_settings WHERE key = 'house.off_limits_entities'")
    assert settings.off_limits_entities() == []
    assert settings.set_off_limits_entities([" Switch.Freezer ", "switch.freezer", "light.a"]) == [
        "switch.freezer",
        "light.a",
    ]
    assert settings.off_limits_entities() == ["switch.freezer", "light.a"]
    for bad in (["no dot"], ["Light.A b"], ["x.y"] * 0 + [f"light.l{i}" for i in range(201)]):
        with pytest.raises(ValueError):
            settings.set_off_limits_entities(bad)
    assert settings.off_limits_entities() == ["switch.freezer", "light.a"]  # unchanged by a refusal
